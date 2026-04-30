# Explainer — Playto Payout Engine

## 1. The Ledger

**Balance calculation query:**

```sql
SELECT SUM(amount_paise)
FROM transactions
WHERE merchant_id = ?;
```

In Django ORM (`payout/services.py:62-66`):
```python
Transaction.objects
    .filter(merchant_id=merchant_id)
    .aggregate(balance=Sum("amount_paise"))
```

**Why this model?**

Credits are stored as positive integers (money in). Debits are stored as negative integers (money held). A single `SUM(amount_paise)` across all rows for a merchant gives the correct balance without conditional aggregation.

This is an append-only ledger. No row is ever modified after creation. There is no `balance` column on the Merchant table. The balance is always computed from the ledger at query time using database aggregation. This eliminates the classic bug where a cached balance drifts from the ground truth — the ledger *is* the ground truth.

The `PROTECT` foreign key on transactions ensures no merchant can be deleted while ledger entries exist. The `PROTECT` FK from transactions to payouts ensures the audit trail is never orphaned.

I chose BigIntegerField over DecimalField because paise are integers. Integer arithmetic is exact. DecimalField in Python can still have rounding issues at scale, and database-level SUM on a BigIntegerField is a simple, optimised operation that any PostgreSQL query planner handles correctly.

---

## 2. The Lock

**The code that prevents overdraw** (`payout/services.py:118-122`):

```python
with transaction.atomic():
    merchant = (
        Merchant.objects
        .select_for_update()
        .get(pk=merchant_id)
    )
```

**Database primitive: `SELECT ... FOR UPDATE` (row-level exclusive lock)**

Here's exactly what happens when two concurrent requests arrive for the same merchant:

1. Both requests open a transaction and attempt `SELECT ... FOR UPDATE` on the same merchant row.
2. PostgreSQL grants the lock to the first transaction. The second transaction **blocks** at the `SELECT` statement itself — it doesn't proceed to the balance check.
3. Transaction 1 computes the balance (`SUM`), verifies sufficient funds, creates the Payout and debit Transaction, and commits. The lock is released.
4. Transaction 2 is now unblocked. It re-reads the merchant row. When it computes the balance via `SUM`, it sees the debit from Transaction 1 (because Transaction 1 committed and its write is now visible). If insufficient funds remain, it raises `InsufficientBalanceError` and rolls back.

The key insight: `select_for_update()` makes the check-then-deduct sequence serializable. Without it, two requests could simultaneously read the same balance (say 100 INR), both decide there are enough funds, and both create payouts — overdrawing the account. This is the **check-then-act** race condition that kills payment systems.

There's also a secondary defence: a `UniqueConstraint` on `(merchant, idempotency_key)` in the Payout model (`payout/models.py:107-110`). If somehow two payouts with the same idempotency key both pass the application-level check, the database constraint rejects the duplicate at the storage layer.

The idempotency check is done twice — once outside the lock (fast path, avoids unnecessary contention) and once inside (correctness, catches the race where another request created the same key between the first check and lock acquisition). See `payout/services.py:106-124`.

---

## 3. The Idempotency

**How the system knows it has seen a key before** (`payout/models.py:159-172`):

```python
@classmethod
def get_valid_key(cls, merchant_id, key):
    cutoff = timezone.now() - settings.IDEMPOTENCY_KEY_TTL  # 24 hours
    return cls.objects.filter(
        merchant_id=merchant_id,
        key=key,
        created_at__gte=cutoff,
    ).first()
```

Every successful payout request creates a row in the `idempotency_keys` table with the UUID, merchant ID, and the full JSON response body. Keys are scoped per merchant (two merchants can use the same key without collision) via a `UniqueConstraint` on `(merchant, key)`.

**What happens if the first request is in flight when the second arrives?**

This is the hard case. The flow in `payout/services.py:86-140`:

1. **Request 2** checks the `idempotency_keys` table — the first request hasn't committed yet, so the key is not found.
2. **Request 2** enters the `transaction.atomic()` block and attempts `select_for_update()` on the merchant row.
3. **Request 1** holds the merchant lock (it got there first). Request 2 blocks.
4. **Request 1** commits — Payout created, debit Transaction created, IdempotencyKey row written.
5. **Request 2** acquires the lock and immediately **re-checks** for an existing payout with the same idempotency key (`services.py:115-119`):

```python
existing = Payout.objects.filter(
    merchant_id=merchant_id,
    idempotency_key=idem_key_uuid,
).first()
if existing:
    return existing, False
```

6. **Request 2** finds the Payout created by Request 1 and returns it with `created=False` and HTTP 200.

Without the double-check inside the lock, Request 2 would create a duplicate payout. The UniqueConstraint on `(merchant, idempotency_key)` is the last line of defence — it would raise an IntegrityError if both somehow passed the application-level checks, but the double-check pattern prevents it from ever reaching the database constraint.

---

## 4. The State Machine

**Where failed-to-completed is blocked** (`payout/models.py:81-87`):

```python
ALLOWED_TRANSITIONS = {
    Status.PENDING: [Status.PROCESSING],
    Status.PROCESSING: [Status.COMPLETED, Status.FAILED],
    Status.COMPLETED: [],   # terminal — no transitions allowed
    Status.FAILED: [],      # terminal — no transitions allowed
}
```

The check itself is in `transition_to()` (`payout/models.py:130-148`):

```python
def transition_to(self, new_status, save=True):
    with transaction.atomic():
        current = (
            Payout.objects
            .select_for_update()
            .only("status")
            .get(pk=self.pk)
        )
        allowed = self.ALLOWED_TRANSITIONS.get(current.status, [])
        if new_status not in allowed:
            return False
        Payout.objects.filter(pk=self.pk).update(
            status=new_status, updated_at=timezone.now()
        )
        return True
```

This is concurrency-safe because it re-reads the status under `select_for_update()` inside its own atomic block. Two workers trying to transition the same payout simultaneously will serialize — the second one sees the first one's committed state and finds the transition blocked.

The `clean()` method on the model (`payout/models.py:111-128`) provides a second layer of validation that runs on any `save()` call — it compares the new status against the old database state and raises a `ValidationError` if the transition is illegal. This catches bugs in direct model saves that bypass `transition_to()`.

---

## 5. The AI Audit

**What AI got wrong and what I fixed:**

**The bug:** I asked Claude to write the balance check inside the payout transaction. It initially wrote:

```python
# WRONG — AI-generated code
with transaction.atomic():
    merchant = Merchant.objects.select_for_update().get(pk=merchant_id)
    balance = merchant.balance  # non-existent field
    if balance >= amount_paise:
        ...
```

Two problems:
1. There is no `balance` field on the Merchant model — this would crash at runtime.
2. Even if there were, reading a cached `balance` field defeats the purpose of the append-only ledger. The balance must be derived from the ledger.

Then it "fixed" it to:

```python
# ALSO WRONG — reads balance without holding the lock context correctly
balance = Transaction.objects.filter(
    merchant_id=merchant_id
).aggregate(bal=Sum("amount_paise"))["bal"]

with transaction.atomic():
    merchant = Merchant.objects.select_for_update().get(pk=merchant_id)
    if balance >= amount_paise:
        ...
```

The problem here is **the balance is computed outside the atomic block**. Between the balance query and acquiring the lock, another transaction could commit a debit that reduces the available funds. It's the same check-then-act race condition, just moved to the balance computation instead of the deduction.

**What I replaced it with** (the correct version in `services.py:118-138`):

```python
with transaction.atomic():
    merchant = (
        Merchant.objects
        .select_for_update()
        .get(pk=merchant_id)
    )
    # Re-check idempotency inside the lock
    existing = Payout.objects.filter(...).first()
    if existing:
        return existing, False

    # Balance computed INSIDE the atomic block, AFTER acquiring the lock
    balance = get_merchant_balance(merchant_id)
    if balance < amount_paise:
        raise InsufficientBalanceError(...)
    # ... create payout and hold funds
```

The critical fix: the balance computation (`SUM` aggregation on the ledger) happens **after** `select_for_update` acquires the merchant lock, inside the same atomic block. The lock serializes access to the merchant's ledger entries, so the balance we read is the committed state at that moment, and no other transaction can change it until we commit.

This is a subtle bug that would pass manual testing most of the time but fail under production concurrency. A junior engineer reading the AI-generated code might think "we're in a transaction, it's fine" without realizing the balance was computed from a snapshot taken outside the lock.
