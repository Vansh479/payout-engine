"""
Merchant model.

Every merchant has a balance derived from their ledger entries.
We never store a mutable balance field — the balance is always computed
from the sum of all credit and debit transactions. This is the single
source of truth pattern required for financial systems.
"""
from django.db import models


class Merchant(models.Model):
    """
    A merchant who receives international payments via Playto.

    Balance is never stored as a field — it is always derived
    from the ledger (Transaction table) at query time. This prevents
    the classic bug where a cached balance drifts from reality.
    """

    name = models.CharField(max_length=255)
    email = models.EmailField(unique=True, db_index=True)
    business_name = models.CharField(max_length=255, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "merchants"
        ordering = ["-created_at"]

    def __str__(self):
        return f"Merchant({self.id}, {self.email})"
