"""
Seed command to populate merchants with credit history.

Run: python manage.py seed_data

Creates 3 merchants with simulated customer payment history:
  1. Priya Sharma — INR 500,000 in credits
  2. Arjun Patel — INR 300,000 in credits
  3. Zara Khan — INR 150,000 in credits

Each merchant gets 5-8 credit transactions spread over the past 30 days
to simulate real customer payments arriving over time.
"""
import random
from datetime import timedelta

from django.core.management.base import BaseCommand
from django.db import models
from django.utils import timezone
from django.db import transaction

from accounts.models import Merchant
from payout.models import Transaction, Payout, IdempotencyKey


class Command(BaseCommand):
    help = "Seed the database with merchants and credit history."

    def handle(self, *args, **options):
        self.stdout.write("Seeding database...")

        # Clear existing data (order matters due to FKs)
        IdempotencyKey.objects.all().delete()
        Transaction.objects.all().delete()
        Payout.objects.all().delete()
        Merchant.objects.all().delete()

        merchants = self._create_merchants()
        self._create_credit_history(merchants)

        self.stdout.write(self.style.SUCCESS(
            "✓ Seeded 3 merchants with credit history.\n"
            "  Run the server and visit /api/v1/merchants to verify."
        ))

    def _create_merchants(self):
        data = [
            {
                "name": "Priya Sharma",
                "email": "priya@designstudio.in",
                "business_name": "PixelCraft Design Studio",
                "credits": [
                    (250000, 25),  # INR 2,500 — 25 days ago
                    (180000, 18),
                    (320000, 14),
                    (95000, 10),
                    (67000, 7),
                    (410000, 3),
                    (150000, 1),
                ],
            },
            {
                "name": "Arjun Patel",
                "email": "arjun@devshop.io",
                "business_name": "DevShop Consulting",
                "credits": [
                    (120000, 30),
                    (200000, 22),
                    (450000, 15),
                    (80000, 8),
                    (150000, 4),
                ],
            },
            {
                "name": "Zara Khan",
                "email": "zara@writecraft.co",
                "business_name": "WriteCraft Content Agency",
                "credits": [
                    (75000, 28),
                    (50000, 20),
                    (120000, 13),
                    (35000, 9),
                    (90000, 5),
                    (110000, 2),
                    (45000, 1),
                    (20000, 0),
                ],
            },
        ]

        merchants = []
        for d in data:
            m = Merchant.objects.create(
                name=d["name"],
                email=d["email"],
                business_name=d["business_name"],
            )
            merchants.append((m, d["credits"]))
            self.stdout.write(f"  Created merchant: {m.name} ({m.email})")

        return merchants

    def _create_credit_history(self, merchants):
        now = timezone.now()

        for merchant, credits in merchants:
            with transaction.atomic():
                for amount_paise, days_ago in credits:
                    created_at = now - timedelta(days=days_ago)
                    # Add some randomness to the timestamp for realism
                    created_at = created_at - timedelta(
                        hours=random.randint(0, 23),
                        minutes=random.randint(0, 59),
                    )

                    txn = Transaction(
                        merchant=merchant,
                        amount_paise=amount_paise,
                        type=Transaction.Type.CREDIT,
                        description=f"Customer payment: INR {amount_paise / 100:,.2f}",
                        created_at=created_at,
                    )
                    txn.save()

                total_credits = Transaction.objects.filter(
                    merchant=merchant,
                    type=Transaction.Type.CREDIT,
                ).aggregate(total=models.Sum("amount_paise"))["total"] or 0

                self.stdout.write(
                    f"  {merchant.name}: {len(credits)} credits totalling "
                    f"INR {total_credits / 100:,.2f}"
                )
