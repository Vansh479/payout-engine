"""
Payout service layer.

This is the most critical code in the system. Every money-moving
operation must be atomic, concurrency-safe, and idempotent.

We use database-level operations exclusively:
- SELECT ... FOR UPDATE to lock merchant rows during balance checks
- SELECT SUM(amount_paise) for balance calculation (not Python math)
- transaction.atomic() around every multi-step operation
- UniqueConstraint on (merchant, idempotency_key) as the last line
  of defense against duplicate payouts

The check-then-deduct race condition is prevented by holding a
row-level lock on the merchant from the moment we check the balance
until we commit the hold transaction.
"""
import logging
import uuid
from decimal import Decimal
from typing import Tuple, Optional

from django.db import transaction, models
from django.db.models import Sum
from django.conf import settings
from django.utils import timezone

from accounts.models import Merchant
from payout.models import Transaction, Payout, IdempotencyKey

logger = logging.getLogger(__name__)


class InsufficientBalanceError(Exception):
    """Raised when a merchant lacks funds for the requested payout."""

    def __init__(self, available_paise: int, requested_paise: int):
        self.available_paise = available_paise
        self.requested_paise = requested_paise
        super().__init__(
            f"Insufficient balance: available={available_paise} paise, "
            f"requested={requested_paise} paise"
        )


class InvalidStateTransitionError(Exception):
    """Raised when a state transition is illegal."""


def get_merchant_balance(merchant_id: int) -> int:
    """
    Calculate merchant balance from the ledger using database aggregation.

    Debits are stored as negative integers, so a single SUM over all
    transactions for the merchant yields the correct balance.

    SELECT SUM(amount_paise) FROM transactions WHERE merchant_id = ?;

    This is the single source of truth. No cached balance column exists.
    """
    result = (
        Transaction.objects
        .filter(merchant_id=merchant_id)
        .aggregate(balance=Sum("amount_paise"))
    )
    return result["balance"] or 0


def get_available_balance(merchant_id: int) -> int:
    """
    Available balance = total balance (all transactions).

    Since payouts are debited (held) at creation time, the available
    balance is simply the SUM of all transactions. Held funds are
    already reflected as negative debit entries.
    """
    return get_merchant_balance(merchant_id)


def get_held_balance(merchant_id: int) -> int:
    """
    Funds currently held for pending/processing payouts.

    This is the absolute sum of all debit transactions — these
    represent funds ring-fenced for payouts that haven't completed.
    """
    result = (
        Transaction.objects
        .filter(merchant_id=merchant_id, type=Transaction.Type.DEBIT)
        .aggregate(held=Sum("amount_paise"))
    )
    held = result["held"] or 0
    return abs(held)  # debits are negative, return positive


def request_payout(
    *,
    merchant_id: int,
    amount_paise: int,
    bank_account_id: str,
    idempotency_key: str,
) -> Tuple[Payout, bool]:
    """
    Create a payout request with full concurrency and idempotency guarantees.

    This is the core money-moving operation. It must:

    1. Check idempotency — if we've seen this key before, return the
       cached result. This check is done outside the transaction to
       avoid unnecessary lock contention.

    2. Acquire a row-level lock (SELECT FOR UPDATE) on the merchant
       row before checking the balance. This serializes concurrent
       payout requests for the same merchant and prevents the classic
       check-then-deduct race condition.

    3. Compute the balance via database SUM aggregation, not Python.

    4. If sufficient, create the Payout and a corresponding debit
       Transaction within a single atomic block.

    Args:
        merchant_id: The merchant requesting the payout.
        amount_paise: Payout amount in paise (integer).
        bank_account_id: Destination bank account identifier.
        idempotency_key: UUID string from the Idempotency-Key header.

    Returns:
        (Payout, created) — same semantics as get_or_create.

    Raises:
        InsufficientBalanceError: If the merchant lacks funds.
    """
    # --- Step 1: Fast-path idempotency check (outside transaction) ---
    try:
        idem_key_uuid = uuid.UUID(str(idempotency_key))
    except (ValueError, AttributeError):
        raise ValueError(f"Invalid idempotency key: {idempotency_key}")

    cached = IdempotencyKey.get_valid_key(merchant_id, idem_key_uuid)
    if cached is not None:
        payout = Payout.objects.filter(
            merchant_id=merchant_id,
            idempotency_key=idem_key_uuid,
        ).first()
        if payout:
            return payout, False

    # --- Step 2: Core atomic payout logic ---
    with transaction.atomic():
        # Lock the merchant row. This is the key primitive that prevents
        # concurrent overdraw. Any other transaction trying to lock this
        # same merchant row will block until we commit or rollback.
        try:
            merchant = (
                Merchant.objects
                .select_for_update()
                .get(pk=merchant_id)
            )
        except Merchant.DoesNotExist:
            raise ValueError(f"Merchant with id {merchant_id} not found")

        # Re-check idempotency inside the transaction. Another concurrent
        # request may have created the payout between our first check and
        # acquiring the lock.
        existing = Payout.objects.filter(
            merchant_id=merchant_id,
            idempotency_key=idem_key_uuid,
        ).first()
        if existing:
            return existing, False

        # Balance check via database aggregation.
        # Even though we use SUM() here instead of a cached field,
        # the merchant row lock ensures the snapshot we read is
        # consistent with any pending transaction commits.
        balance = get_merchant_balance(merchant_id)
        if balance < amount_paise:
            raise InsufficientBalanceError(
                available_paise=balance,
                requested_paise=amount_paise,
            )

        # All checks passed — create the payout and hold the funds.
        payout = Payout.objects.create(
            merchant=merchant,
            amount_paise=amount_paise,
            bank_account_id=bank_account_id,
            status=Payout.Status.PENDING,
            idempotency_key=idem_key_uuid,
        )

        # Hold funds by creating a debit transaction. This reduces
        # the merchant's available balance atomically with the payout
        # creation, so no other concurrent request sees stale balance.
        Transaction.objects.create(
            merchant=merchant,
            amount_paise=-amount_paise,  # negative = debit
            type=Transaction.Type.DEBIT,
            description=f"Hold for payout #{payout.id}",
            payout=payout,
        )

        # Cache the response for idempotency replay.
        response_data = {
            "id": payout.id,
            "merchant_id": payout.merchant_id,
            "amount_paise": payout.amount_paise,
            "bank_account_id": payout.bank_account_id,
            "status": payout.status,
            "idempotency_key": str(payout.idempotency_key),
            "created_at": payout.created_at.isoformat(),
        }

        try:
            IdempotencyKey.objects.create(
                key=idem_key_uuid,
                merchant=merchant,
                response_payload=response_data,
                status_code=201,
            )
        except Exception:
            # If we created the payout but idempotency record fails,
            # the UniqueConstraint on payouts still protects us.
            # This is a non-critical failure — the payout exists.
            logger.warning(
                "Failed to create idempotency record for payout %s, key %s",
                payout.id, idem_key_uuid,
            )

    return payout, True


def process_payout(payout_id: int) -> str:
    """
    Attempt to settle a payout with the bank.

    Must be called from a background worker (Celery task).

    Simulates bank settlement:
        70% — SUCCESS (COMPLETED)
        20% — FAILURE (FAILED + refund)
        10% — HANG (stays PROCESSING, retried later)

    State transitions are protected by select_for_update, so
    concurrent workers cannot double-process a payout.
    """
    import random

    with transaction.atomic():
        payout = (
            Payout.objects
            .select_for_update()
            .get(pk=payout_id)
        )

        # Guard: only process payouts in PENDING or PROCESSING (retry)
        if payout.status not in (Payout.Status.PENDING, Payout.Status.PROCESSING):
            logger.info("Payout %s in state %s — skipping", payout_id, payout.status)
            return payout.status

        # Transition to PROCESSING if not already
        if payout.status == Payout.Status.PENDING:
            success = payout.transition_to(Payout.Status.PROCESSING)
            if not success:
                logger.error("Failed to transition payout %s to PROCESSING", payout_id)
                return payout.status

        # Simulate bank settlement
        rand = random.random()

        if rand < 0.70:
            # SUCCESS
            payout.transition_to(Payout.Status.COMPLETED)
            logger.info("Payout %s completed — funds settled", payout_id)
            return Payout.Status.COMPLETED

        elif rand < 0.90:
            # FAILURE — return held funds atomically
            _fail_payout(payout)
            logger.info("Payout %s failed — funds returned", payout_id)
            return Payout.Status.FAILED

        else:
            # HANG — stays in PROCESSING, will be retried by the
            # retry_stuck_payouts task
            payout.last_error = "Bank settlement timed out (simulated hang)"
            payout.save(update_fields=["last_error", "updated_at"])
            logger.info("Payout %s hung in PROCESSING", payout_id)
            return Payout.Status.PROCESSING


def _fail_payout(payout: Payout):
    """
    Fail a payout and return held funds.

    This MUST run inside an atomic block with the payout row locked.
    The status transition + refund transaction must be atomic so the
    ledger never shows funds both held AND completed.
    """
    success = payout.transition_to(Payout.Status.FAILED)
    if not success:
        raise InvalidStateTransitionError(
            f"Cannot transition payout {payout.id} from {payout.status} to FAILED"
        )

    # Return funds: create a matching credit transaction.
    Transaction.objects.create(
        merchant=payout.merchant,
        amount_paise=payout.amount_paise,  # positive = refund
        type=Transaction.Type.CREDIT,
        description=f"Refund for failed payout #{payout.id}",
        payout=payout,
    )


def retry_stuck_payouts():
    """
    Find payouts stuck in PROCESSING > 30s and retry them.

    Each stuck payout is processed individually with its own lock
    to avoid holding locks across the entire batch.

    Payouts that have exceeded max retries are failed.
    """
    cutoff = timezone.now() - timedelta(seconds=settings.PAYOUT_STUCK_THRESHOLD_SECONDS)
    max_retries = settings.PAYOUT_MAX_RETRIES

    stuck = (
        Payout.objects
        .filter(
            status=Payout.Status.PROCESSING,
            updated_at__lte=cutoff,
            retry_count__lt=max_retries,
        )
        .order_by("updated_at")
    )

    for payout in stuck:
        try:
            with transaction.atomic():
                # Re-fetch with lock
                p = Payout.objects.select_for_update().get(pk=payout.id)
                if p.status != Payout.Status.PROCESSING:
                    continue

                p.retry_count += 1
                p.save(update_fields=["retry_count", "updated_at"])

            # Process outside the lock to keep it short
            process_payout(p.id)

        except Exception as exc:
            logger.exception("Error retrying payout %s: %s", payout.id, exc)

    # Fail payouts that have exhausted retries
    exhausted = (
        Payout.objects
        .filter(
            status=Payout.Status.PROCESSING,
            updated_at__lte=cutoff,
            retry_count__gte=max_retries,
        )
    )

    for payout in exhausted:
        try:
            with transaction.atomic():
                p = Payout.objects.select_for_update().get(pk=payout.id)
                if p.status != Payout.Status.PROCESSING:
                    continue
                p.last_error = f"Exhausted {max_retries} retry attempts"
                _fail_payout(p)
        except Exception as exc:
            logger.exception("Error failing exhausted payout %s: %s", payout.id, exc)


# Expose as a bare function for Celery auto-discovery
from datetime import timedelta
