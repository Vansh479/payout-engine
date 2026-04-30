"""
Core financial models for the Playto Payout Engine.

The ledger is append-only. Every credit (customer payment) and debit
(payout hold) is a row in the Transaction table. Balance is always
computed via database-level SUM aggregation — never cached, never
computed in Python.

BigIntegerField is used for all monetary amounts (stored in paise).
No FloatField, no DecimalField. Integer arithmetic is exact.
"""
from django.db import models, transaction, IntegrityError
from django.core.exceptions import ValidationError
from django.utils import timezone
from datetime import timedelta


class Transaction(models.Model):
    """
    Append-only ledger entry.

    CREDIT = money entering the system (customer paid).
    DEBIT  = money held for payout (funds reserved).

    Balance for a merchant at any point is:
        SUM(amount_paise) WHERE merchant_id = ? AND type = CREDIT
      - SUM(ABS(amount_paise)) WHERE merchant_id = ? AND type = DEBIT

    Since debits are stored as negative integers, a simple SUM over
    the merchant gives the correct balance directly.
    """

    class Type(models.TextChoices):
        CREDIT = "credit", "Credit"  # positive amount, funds added
        DEBIT = "debit", "Debit"     # negative amount, funds held

    merchant = models.ForeignKey(
        "accounts.Merchant",
        on_delete=models.PROTECT,  # never cascade-delete ledger entries
        related_name="transactions",
        db_index=True,
    )
    amount_paise = models.BigIntegerField(
        help_text="Amount in paise. Positive for credits, negative for debits."
    )
    type = models.CharField(max_length=10, choices=Type.choices, db_index=True)
    description = models.CharField(max_length=500, blank=True, default="")
    # Optional FK to the payout that caused this debit/refund
    payout = models.ForeignKey(
        "Payout",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="transactions",
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        db_table = "transactions"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["merchant", "type", "created_at"]),
            models.Index(fields=["merchant", "created_at"]),
        ]

    def __str__(self):
        return f"Transaction({self.id}, {self.merchant_id}, {self.type}, {self.amount_paise})"


class Payout(models.Model):
    """
    A payout request from a merchant to their bank account.

    State machine:
        PENDING    → PROCESSING → COMPLETED
        PENDING    → PROCESSING → FAILED
        PROCESSING → FAILED (retry exhausted or bank rejection)

    Illegal transitions (validated in clean()):
        COMPLETED → anything
        FAILED    → COMPLETED
        Any backward transition
    """

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        PROCESSING = "processing", "Processing"
        COMPLETED = "completed", "Completed"
        FAILED = "failed", "Failed"

    # Valid transitions
    ALLOWED_TRANSITIONS = {
        Status.PENDING: [Status.PROCESSING],
        Status.PROCESSING: [Status.COMPLETED, Status.FAILED],
        Status.COMPLETED: [],   # terminal
        Status.FAILED: [],      # terminal
    }

    merchant = models.ForeignKey(
        "accounts.Merchant",
        on_delete=models.PROTECT,
        related_name="payouts",
    )
    amount_paise = models.BigIntegerField(
        help_text="Payout amount in paise. Must be positive."
    )
    bank_account_id = models.CharField(max_length=100)
    status = models.CharField(
        max_length=15,
        choices=Status.choices,
        default=Status.PENDING,
        db_index=True,
    )
    idempotency_key = models.UUIDField(
        help_text="The Idempotency-Key from the request header.",
        db_index=True,
    )
    retry_count = models.PositiveSmallIntegerField(default=0)
    last_error = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "payouts"
        ordering = ["-created_at"]
        constraints = [
            # One payout per idempotency key per merchant
            models.UniqueConstraint(
                fields=["merchant", "idempotency_key"],
                name="unique_payout_per_merchant_idempotency",
            )
        ]

    def __str__(self):
        return f"Payout({self.id}, merchant={self.merchant_id}, {self.status}, {self.amount_paise})"

    def clean(self):
        """
        Validate state transitions on save.

        When creating a new Payout, status starts at PENDING — no
        transition check needed. On updates, we verify the new status
        is a valid transition from the current database state.
        """
        if self.pk is None:
            return  # new object, no transition to validate

        try:
            db_state = Payout.objects.only("status").get(pk=self.pk)
        except Payout.DoesNotExist:
            return

        old_status = db_state.status
        new_status = self.status

        if old_status == new_status:
            return  # not a transition

        allowed = self.ALLOWED_TRANSITIONS.get(old_status, [])
        if new_status not in allowed:
            raise ValidationError(
                f"Illegal state transition: {old_status} → {new_status}. "
                f"Allowed transitions from {old_status}: {allowed or 'none (terminal state)'}"
            )

    def save(self, *args, **kwargs):
        self.full_clean()
        super().save(*args, **kwargs)

    def transition_to(self, new_status: str, save: bool = True):
        """
        Atomically attempt a state transition.

        Uses select_for_update to ensure no concurrent transition races.
        Returns True if the transition succeeded, False otherwise.
        """
        if new_status not in dict(self.Status.choices):
            raise ValidationError(f"Invalid status: {new_status}")

        with transaction.atomic():
            # Lock the row and re-read current status
            current = (
                Payout.objects
                .select_for_update()
                .only("status")
                .get(pk=self.pk)
            )

            allowed = self.ALLOWED_TRANSITIONS.get(current.status, [])
            if new_status not in allowed:
                return False

            # update_fields ensures only status changes — safe for concurrent use
            Payout.objects.filter(pk=self.pk).update(
                status=new_status,
                updated_at=timezone.now(),
            )
            self.status = new_status
            return True


class IdempotencyKey(models.Model):
    """
    Stores idempotency keys to guarantee exactly-once semantics.

    Keys are scoped per merchant. A second request with the same key
    returns the cached response_payload exactly as the first did.

    Keys expire after IDEMPOTENCY_KEY_TTL (24 hours). Clean up expired
    keys periodically via the management command.
    """

    key = models.UUIDField(db_index=True)
    merchant = models.ForeignKey(
        "accounts.Merchant",
        on_delete=models.CASCADE,
        related_name="idempotency_keys",
    )
    response_payload = models.JSONField()
    status_code = models.PositiveSmallIntegerField(default=200)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        db_table = "idempotency_keys"
        constraints = [
            models.UniqueConstraint(
                fields=["merchant", "key"],
                name="unique_idempotency_per_merchant",
            )
        ]

    @classmethod
    def get_valid_key(cls, merchant_id: int, key: str):
        """
        Return a valid (non-expired) idempotency record, or None.

        The expiry check is performed in Python using the TTL from
        Django settings so we don't rely on a cleanup job being current.
        """
        from django.conf import settings

        cutoff = timezone.now() - settings.IDEMPOTENCY_KEY_TTL
        try:
            record = cls.objects.get(
                merchant_id=merchant_id,
                key=key,
                created_at__gte=cutoff,
            )
            return record
        except cls.DoesNotExist:
            return None

    def __str__(self):
        return f"IdempotencyKey(merchant={self.merchant_id}, key={self.key})"
