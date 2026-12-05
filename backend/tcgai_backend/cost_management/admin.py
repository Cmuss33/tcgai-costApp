from django.conf import settings
from django.contrib import admin, messages

from .models import (
    Chat,
    CostMethodologyChange,
    PolicyIntent,
    ProductOutcomeSnapshot,
    StoreOwner,
    StorePlan,
)
from .month_utils import CONVERSATION_START_DATE


class ShopAttributionFilter(admin.SimpleListFilter):
    """Split chats into attributed vs unattributed ("Unknown").

    The plain "shop" values filter only lists known shop domains, giving
    no way to isolate the historical shop="" rows for bulk attribution.
    """

    title = "shop attribution"
    parameter_name = "shop_attribution"

    def lookups(self, request, model_admin):
        return (
            ("unknown", "Unknown (no shop set)"),
            ("known", "Attributed"),
        )

    def queryset(self, request, queryset):
        if self.value() == "unknown":
            return queryset.filter(shop="")
        if self.value() == "known":
            return queryset.exclude(shop="")
        return queryset


@admin.register(Chat)
class ChatAdmin(admin.ModelAdmin):
    list_display = (
        "chat_id",
        "shop",
        "likely_automated",
        "is_probe",
        "investigation_status",
        "flagged_by",
        "flagged_at",
        "github_issue_number",
        "evaluation_score",
        "timestamp",
    )
    list_editable = ("investigation_status", "likely_automated")
    list_filter = (
        ShopAttributionFilter,
        "likely_automated",
        "is_probe",
        "investigation_status",
        "model",
        "shop",
    )
    search_fields = ("chat_id", "flag_reason", "github_issue_url", "linear_issue_url")
    readonly_fields = ("chat_id", "timestamp")
    actions = ("attribute_to_production_shop",)

    @admin.action(description="Attribute selected chats to production shop")
    def attribute_to_production_shop(self, request, queryset):
        """Bulk-attribute historical shop="" ("Unknown") chats to the
        production shop. Only rows with an empty shop AND a timestamp on or
        after CONVERSATION_START_DATE (2026-06-01 -- earlier rows are
        pre-launch dev/test traffic) are touched; already-tagged rows are
        never overwritten. No-ops with an error message when
        PRODUCTION_SHOPS is not configured."""
        production_shops = list(getattr(settings, "PRODUCTION_SHOPS", []) or [])
        if not production_shops:
            self.message_user(
                request,
                "PRODUCTION_SHOPS is not configured -- no chats were updated. "
                "Set the PRODUCTION_SHOPS env var first.",
                level=messages.ERROR,
            )
            return
        updated = (
            queryset.filter(shop="", timestamp__gte=CONVERSATION_START_DATE)
            .update(shop=production_shops[0])
        )
        self.message_user(
            request,
            f"Attributed {updated} chat(s) to {production_shops[0]}.",
            level=messages.SUCCESS,
        )


@admin.register(StoreOwner)
class StoreOwnerAdmin(admin.ModelAdmin):
    list_display = ("user", "shop", "created_at")
    list_filter = ("shop",)
    search_fields = ("user__username", "shop")
    ordering = ("shop",)


@admin.register(ProductOutcomeSnapshot)
class ProductOutcomeSnapshotAdmin(admin.ModelAdmin):
    list_display = ("shop", "product", "as_of", "source", "recorded_at")
    list_filter = ("product", "shop")
    search_fields = ("shop", "source")
    ordering = ("shop", "product", "-as_of")


@admin.register(PolicyIntent)
class PolicyIntentAdmin(admin.ModelAdmin):
    list_display = ("id", "shop", "kind", "author", "status", "created_at", "resolved_at")
    list_filter = ("kind", "status", "shop")
    search_fields = ("shop", "change_note")
    ordering = ("-created_at",)


@admin.register(StorePlan)
class StorePlanAdmin(admin.ModelAdmin):
    list_display = ("shop", "plan_name", "price_cad", "cadence", "recorded_date")
    search_fields = ("shop", "plan_name", "source")
    ordering = ("shop",)


@admin.register(CostMethodologyChange)
class CostMethodologyChangeAdmin(admin.ModelAdmin):
    list_display = ("date", "category", "description")
    list_filter = ("category",)
    search_fields = ("description",)
    ordering = ("-date",)
