from django.urls import path
from payout.views import (
    PayoutRequestView,
    PayoutListView,
    BalanceView,
    TransactionListView,
    MerchantListView,
)

urlpatterns = [
    path("payouts", PayoutRequestView.as_view(), name="payout-create"),
    path("payouts/list", PayoutListView.as_view(), name="payout-list"),
    path("balance", BalanceView.as_view(), name="balance"),
    path("transactions", TransactionListView.as_view(), name="transactions"),
    path("merchants", MerchantListView.as_view(), name="merchants"),
]
