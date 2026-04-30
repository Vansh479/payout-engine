"""
Tests for the payout engine.

The two critical tests:
1. test_concurrent_payout_prevents_overdraft — two simultaneous 60 INR
   payouts against a 100 INR balance. Exactly one must succeed.
2. test_idempotency_key_returns_same_response — same key called twice
   returns the identical result, no duplicate created.

Note on concurrency tests:
  pytest-django wraps tests in transactions by default. Threads use
  their own database connections and cannot see uncommitted data from
  the main thread. Concurrency tests use the `transactional_db`
  fixture, which uses table truncation for isolation instead of
  transactions — so data committed by the main thread is visible
  to worker threads.
"""
import uuid
import threading
import time

import pytest
from django.db import transaction, connection
from django.test import TransactionTestCase

from accounts.models import Merchant
from payout.models import Transaction, Payout, IdempotencyKey
from payout.services import (
    request_payout,
    get_merchant_balance,
    process_payout,
    InsufficientBalanceError,
)


def _setup_merchant_with_balance():
    """Create a merchant with 100 INR balance. Call outside transaction."""
    m = Merchant.objects.create(
        name="Funded Merchant",
        email="funded@example.com",
        business_name="Funded Corp",
    )
    Transaction.objects.create(
        merchant=m,
        amount_paise=10_00_000,  # INR 10,000
        type=Transaction.Type.CREDIT,
        description="Initial deposit for testing",
    )
    return m


class TestPayoutConcurrency:
    """
    CRITICAL: Test that concurrent payout requests cannot overdraw.

    Uses the `transactional_db` fixture so threads can see committed data.
    """

    @pytest.mark.django_db(transaction=True)
    def test_concurrent_payout_prevents_overdraft(self):
        """
        Two concurrent 60 INR payouts with 100 INR balance.

        Uses real threads hitting the database to verify that
        SELECT FOR UPDATE serializes the requests and the second
        one sees the updated balance after the first holds funds.
        """
        merchant = _setup_merchant_with_balance()
        results = []
        errors = []
        barrier = threading.Barrier(2)
        lock = threading.Lock()

        def make_payout(thread_id):
            from django.db import connections
            # Close any cached connection so the thread gets a fresh one
            for conn in connections.all():
                conn.close()
            barrier.wait()
            try:
                payout, created = request_payout(
                    merchant_id=merchant.id,
                    amount_paise=6_00_000,  # INR 6,000
                    bank_account_id=f"acct_thread_{thread_id}",
                    idempotency_key=str(uuid.uuid4()),
                )
                with lock:
                    results.append((thread_id, payout, created))
            except InsufficientBalanceError as e:
                with lock:
                    errors.append((thread_id, str(e)))

        t1 = threading.Thread(target=make_payout, args=(1,))
        t2 = threading.Thread(target=make_payout, args=(2,))

        t1.start()
        t2.start()
        t1.join()
        t2.join()

        # Exactly one payout must succeed
        assert len(results) == 1, (
            f"Expected exactly 1 successful payout, got {len(results)}. "
            f"Errors: {[e[1] for e in errors]}"
        )
        assert len(errors) == 1, (
            f"Expected exactly 1 rejected payout, got {len(errors)}"
        )

        # Verify the ledger integrity
        balance = get_merchant_balance(merchant.id)
        # 10,000 - 6,000 = 4,000 paise remaining
        assert balance == 4_00_000, (
            f"Balance mismatch: expected 4,00,000 paise, got {balance} paise. "
            "Funds were either double-deducted or leaked."
        )

        from django.db.models import Sum
        agg = Transaction.objects.filter(merchant=merchant).aggregate(
            total=Sum("amount_paise"),
        )
        assert agg["total"] == balance, (
            f"Ledger invariant violated: SUM={agg['total']}, balance={balance}"
        )

    @pytest.mark.django_db(transaction=True)
    def test_concurrent_same_idempotency_key(self):
        """
        Two threads using the SAME idempotency key must not create
        duplicate payouts. Exactly one payout is created, both
        threads receive the same response.
        """
        merchant = _setup_merchant_with_balance()
        shared_key = str(uuid.uuid4())
        results = []
        barrier = threading.Barrier(2)
        lock = threading.Lock()

        def make_payout(thread_id):
            from django.db import connections
            for conn in connections.all():
                conn.close()
            barrier.wait()
            time.sleep(0.01 * thread_id)
            try:
                payout, created = request_payout(
                    merchant_id=merchant.id,
                    amount_paise=5_00_000,  # INR 5,000
                    bank_account_id="acct_shared",
                    idempotency_key=shared_key,
                )
                with lock:
                    results.append((thread_id, payout.id, created))
            except InsufficientBalanceError:
                with lock:
                    results.append((thread_id, "error", False))

        t1 = threading.Thread(target=make_payout, args=(1,))
        t2 = threading.Thread(target=make_payout, args=(2,))

        t1.start()
        t2.start()
        t1.join()
        t2.join()

        assert len(results) == 2, f"Expected 2 results, got {len(results)}"

        payout_ids = [r[1] for r in results if r[1] != "error"]
        assert len(set(payout_ids)) == 1, (
            f"Duplicate payouts created! IDs: {payout_ids}"
        )

        payout_count = Payout.objects.filter(
            merchant=merchant,
            idempotency_key=shared_key,
        ).count()
        assert payout_count == 1, (
            f"Expected 1 payout, found {payout_count} for key {shared_key}"
        )

        balance = get_merchant_balance(merchant.id)
        assert balance == 5_00_000, (
            f"Balance mismatch: expected 5,00,000, got {balance}"
        )


class TestIdempotency:
    """Tests for idempotency key behavior."""

    def test_same_key_returns_same_response(self, merchant_with_balance):
        """Calling twice with the same key returns identical response."""
        merchant = merchant_with_balance
        key = str(uuid.uuid4())

        payout1, created1 = request_payout(
            merchant_id=merchant.id,
            amount_paise=3_00_000,  # INR 3,000
            bank_account_id="acct_123",
            idempotency_key=key,
        )
        assert created1 is True

        payout2, created2 = request_payout(
            merchant_id=merchant.id,
            amount_paise=3_00_000,
            bank_account_id="acct_123",
            idempotency_key=key,
        )
        assert created2 is False
        assert payout1.id == payout2.id
        assert payout1.status == payout2.status
        assert payout1.amount_paise == payout2.amount_paise

    def test_different_merchants_same_key_allowed(self, db):
        """Same idempotency key is scoped per merchant."""
        m1 = Merchant.objects.create(name="M1", email="m1@test.com")
        m2 = Merchant.objects.create(name="M2", email="m2@test.com")

        Transaction.objects.create(
            merchant=m1, amount_paise=100_000, type=Transaction.Type.CREDIT,
        )
        Transaction.objects.create(
            merchant=m2, amount_paise=100_000, type=Transaction.Type.CREDIT,
        )

        key = str(uuid.uuid4())

        payout1, c1 = request_payout(
            merchant_id=m1.id, amount_paise=10_000,
            bank_account_id="a1", idempotency_key=key,
        )
        payout2, c2 = request_payout(
            merchant_id=m2.id, amount_paise=10_000,
            bank_account_id="a2", idempotency_key=key,
        )

        assert c1 is True
        assert c2 is True
        assert payout1.id != payout2.id

    def test_key_expiry(self, merchant_with_balance):
        """Idempotency keys older than 24 hours should not block."""
        from django.utils import timezone
        from datetime import timedelta

        merchant = merchant_with_balance
        key = uuid.uuid4()

        IdempotencyKey.objects.create(
            key=key,
            merchant=merchant,
            response_payload={"test": True},
            created_at=timezone.now() - timedelta(hours=25),
        )

        payout, created = request_payout(
            merchant_id=merchant.id,
            amount_paise=1_00_000,
            bank_account_id="acct_new",
            idempotency_key=str(key),
        )
        assert created is True, "Expired key should allow new payout"


class TestStateMachine:
    """Tests for the payout state machine."""

    def test_illegal_transition_rejected(self, merchant_with_balance):
        """FAILED → COMPLETED must be rejected."""
        from django.core.exceptions import ValidationError

        merchant = merchant_with_balance
        key = str(uuid.uuid4())

        payout, _ = request_payout(
            merchant_id=merchant.id,
            amount_paise=1_00_000,
            bank_account_id="acct_test",
            idempotency_key=key,
        )

        # Must transition through PROCESSING before FAILED
        payout.transition_to(Payout.Status.PROCESSING)
        payout.transition_to(Payout.Status.FAILED)
        payout.refresh_from_db()
        assert payout.status == Payout.Status.FAILED

        # Try illegal transition FAILED → COMPLETED
        payout.status = Payout.Status.COMPLETED
        with pytest.raises(ValidationError) as exc_info:
            payout.save()

        assert "Illegal state transition" in str(exc_info.value)

    def test_forward_transitions_allowed(self, merchant_with_balance):
        """Valid transitions PENDING → PROCESSING → COMPLETED work."""
        merchant = merchant_with_balance
        key = str(uuid.uuid4())

        payout, _ = request_payout(
            merchant_id=merchant.id,
            amount_paise=1_00_000,
            bank_account_id="acct_test",
            idempotency_key=key,
        )

        success = payout.transition_to(Payout.Status.PROCESSING)
        assert success is True
        payout.refresh_from_db()
        assert payout.status == Payout.Status.PROCESSING

        success = payout.transition_to(Payout.Status.COMPLETED)
        assert success is True

    def test_completed_to_failed_blocked(self, merchant_with_balance):
        """COMPLETED → FAILED must return False from transition_to."""
        merchant = merchant_with_balance
        key = str(uuid.uuid4())

        payout, _ = request_payout(
            merchant_id=merchant.id,
            amount_paise=1_00_000,
            bank_account_id="acct_test",
            idempotency_key=key,
        )
        payout.transition_to(Payout.Status.PROCESSING)
        payout.transition_to(Payout.Status.COMPLETED)
        payout.refresh_from_db()

        success = payout.transition_to(Payout.Status.FAILED)
        assert success is False


class TestLedgerIntegrity:
    """Verify the fundamental ledger invariant."""

    def test_balance_equals_sum_of_transactions(self, merchant_with_balance):
        """SUM(amount_paise) across all transactions = displayed balance."""
        merchant = merchant_with_balance
        balance = get_merchant_balance(merchant.id)

        from django.db.models import Sum
        agg = Transaction.objects.filter(merchant=merchant).aggregate(
            total=Sum("amount_paise"),
        )

        assert agg["total"] == balance, (
            f"Invariant violated: SUM={agg['total']}, balance={balance}"
        )

    def test_payout_and_refund_maintain_invariant(self, merchant_with_balance):
        """
        Full lifecycle: create payout → fail it → verify ledger.
        After refund, balance should be fully restored.
        """
        merchant = merchant_with_balance
        initial_balance = get_merchant_balance(merchant.id)

        key = str(uuid.uuid4())
        payout, created = request_payout(
            merchant_id=merchant.id,
            amount_paise=2_00_000,  # INR 2,000
            bank_account_id="acct_test",
            idempotency_key=key,
        )

        balance_after_hold = get_merchant_balance(merchant.id)
        assert balance_after_hold == initial_balance - 2_00_000

        from payout.services import _fail_payout
        from django.db import transaction as db_transaction

        payout.refresh_from_db()
        payout.transition_to(Payout.Status.PROCESSING)

        with db_transaction.atomic():
            p = Payout.objects.select_for_update().get(pk=payout.id)
            _fail_payout(p)

        balance_after_refund = get_merchant_balance(merchant.id)
        assert balance_after_refund == initial_balance, (
            f"Balance not restored: initial={initial_balance}, "
            f"after_refund={balance_after_refund}"
        )

        from django.db.models import Sum
        agg = Transaction.objects.filter(merchant=merchant).aggregate(
            total=Sum("amount_paise"),
        )
        assert agg["total"] == balance_after_refund
