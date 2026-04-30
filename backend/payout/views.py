"""
API views for the payout engine.

POST /api/v1/payouts — Request a payout (requires Idempotency-Key header)
GET  /api/v1/payouts — List payouts for a merchant
GET  /api/v1/balance — Get merchant balance and ledger summary
GET  /api/v1/transactions — List transactions for a merchant
"""
import logging

from rest_framework import status
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework.exceptions import ValidationError

from payout.models import Payout, Transaction
from payout.serializers import (
    PayoutRequestSerializer,
    PayoutSerializer,
    TransactionSerializer,
    BalanceSerializer,
    MerchantSerializer,
)
from payout.services import (
    request_payout,
    get_available_balance,
    get_held_balance,
    get_merchant_balance,
    InsufficientBalanceError,
)

logger = logging.getLogger(__name__)

# The demo system uses a fixed merchant. In production, this comes from auth.
DEMO_MERCHANT_ID = 1


def _get_merchant_id(request) -> int:
    """Resolve merchant from request. Hardcoded for the demo challenge."""
    header = request.headers.get("X-Merchant-ID") or request.GET.get("merchant_id")
    if header:
        try:
            return int(header)
        except (ValueError, TypeError):
            raise ValidationError("Invalid merchant ID")
    return DEMO_MERCHANT_ID


class PayoutRequestView(APIView):
    """
    POST /api/v1/payouts

    Create a payout request. Requires the Idempotency-Key header.

    Headers:
        Idempotency-Key: UUID string
        X-Merchant-ID: Merchant ID (optional, defaults to 1 for demo)

    Body:
        {"amount_paise": 100000, "bank_account_id": "acct_12345"}

    Idempotency: calling this endpoint twice with the same key returns
    the same response (HTTP 201 + same JSON body). No duplicate payout
    is created.
    """

    def post(self, request):
        serializer = PayoutRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        merchant_id = _get_merchant_id(request)
        amount_paise = serializer.validated_data["amount_paise"]
        bank_account_id = serializer.validated_data["bank_account_id"]

        idempotency_key = request.headers.get("Idempotency-Key")
        if not idempotency_key:
            return Response(
                {"error": "Idempotency-Key header is required"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            payout, created = request_payout(
                merchant_id=merchant_id,
                amount_paise=amount_paise,
                bank_account_id=bank_account_id,
                idempotency_key=idempotency_key,
            )
        except InsufficientBalanceError as e:
            return Response(
                {
                    "error": "Insufficient balance",
                    "available_paise": e.available_paise,
                    "requested_paise": e.requested_paise,
                },
                status=status.HTTP_422_UNPROCESSABLE_ENTITY,
            )
        except ValueError as e:
            return Response(
                {"error": str(e)},
                status=status.HTTP_400_BAD_REQUEST,
            )

        response_serializer = PayoutSerializer(payout)
        http_status = status.HTTP_201_CREATED if created else status.HTTP_200_OK
        return Response(response_serializer.data, status=http_status)


class PayoutListView(APIView):
    """GET /api/v1/payouts — List payouts for a merchant."""

    def get(self, request):
        merchant_id = _get_merchant_id(request)
        payouts = (
            Payout.objects
            .filter(merchant_id=merchant_id)
            .order_by("-created_at")[:50]
        )
        serializer = PayoutSerializer(payouts, many=True)
        return Response(serializer.data)


class BalanceView(APIView):
    """
    GET /api/v1/balance — Get merchant balance summary.

    All figures derived from the ledger via database aggregation.
    """

    def get(self, request):
        merchant_id = _get_merchant_id(request)

        available = get_available_balance(merchant_id)
        held = get_held_balance(merchant_id)

        from django.db.models import Sum, Q
        aggregates = Transaction.objects.filter(merchant_id=merchant_id).aggregate(
            total_credits=Sum("amount_paise", filter=Q(type=Transaction.Type.CREDIT)),
            total_debits=Sum("amount_paise", filter=Q(type=Transaction.Type.DEBIT)),
        )

        data = {
            "merchant_id": merchant_id,
            "available_balance_paise": available,
            "held_balance_paise": held,
            "total_credits_paise": aggregates["total_credits"] or 0,
            "total_debits_paise": abs(aggregates["total_debits"] or 0),
        }
        return Response(data)


class TransactionListView(APIView):
    """GET /api/v1/transactions — List ledger entries for a merchant."""

    def get(self, request):
        merchant_id = _get_merchant_id(request)
        txn_type = request.GET.get("type")
        limit = min(int(request.GET.get("limit", 50)), 200)

        qs = Transaction.objects.filter(merchant_id=merchant_id).order_by("-created_at")
        if txn_type in ("credit", "debit"):
            qs = qs.filter(type=txn_type)

        serializer = TransactionSerializer(qs[:limit], many=True)
        return Response(serializer.data)


class MerchantListView(APIView):
    """GET /api/v1/merchants — List all merchants with balances."""

    def get(self, request):
        from accounts.models import Merchant
        merchants = Merchant.objects.all().order_by("id")
        data = []
        for m in merchants:
            available = get_available_balance(m.id)
            held = get_held_balance(m.id)
            data.append({
                "id": m.id,
                "name": m.name,
                "email": m.email,
                "business_name": m.business_name,
                "available_balance_paise": available,
                "held_balance_paise": held,
                "created_at": m.created_at.isoformat(),
            })
        return Response(data)
