from django.contrib import admin
from payout.models import Transaction, Payout, IdempotencyKey


@admin.register(Transaction)
class TransactionAdmin(admin.ModelAdmin):
    list_display = ["id", "merchant_id", "type", "amount_paise", "payout_id", "created_at"]
    list_filter = ["type", "created_at"]
    search_fields = ["merchant__email", "description"]
    readonly_fields = ["id", "created_at"]


@admin.register(Payout)
class PayoutAdmin(admin.ModelAdmin):
    list_display = ["id", "merchant_id", "amount_paise", "status", "retry_count", "created_at"]
    list_filter = ["status", "created_at"]
    search_fields = ["merchant__email", "idempotency_key"]
    readonly_fields = ["id", "created_at", "updated_at"]


@admin.register(IdempotencyKey)
class IdempotencyKeyAdmin(admin.ModelAdmin):
    list_display = ["key", "merchant_id", "status_code", "created_at"]
    search_fields = ["key"]
    readonly_fields = ["created_at"]
