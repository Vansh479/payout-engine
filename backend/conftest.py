"""
Test configuration and shared fixtures.

Run with: pytest -v
"""
import pytest
from django.test import TestCase
from django.db import transaction, connection

from accounts.models import Merchant
from payout.models import Transaction


@pytest.fixture
def merchant(db):
    """Create a test merchant with no initial balance."""
    return Merchant.objects.create(
        name="Test Merchant",
        email="test@example.com",
        business_name="Test Corp",
    )


@pytest.fixture
def merchant_with_balance(db):
    """Create a test merchant with INR 10,000 balance (10,00,000 paise)."""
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
