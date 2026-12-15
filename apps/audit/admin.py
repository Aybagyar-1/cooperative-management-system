from django.contrib import admin

from apps.audit.models import AuditEvent


@admin.register(AuditEvent)
class AuditEventAdmin(admin.ModelAdmin):

    list_display = (
        "event_type",
        "source",
        "society",
        "actor",
        "object_type",
        "object_id",
        "created_at",
    )

    list_filter = (
        "source",
        "event_type",
        "created_at",
    )

    search_fields = (
        "event_type",
        "object_type",
        "object_id",
        "society__name",
        "actor__username",
    )

    readonly_fields = (
        "society",
        "actor",
        "event_type",
        "source",
        "object_type",
        "object_id",
        "details",
        "created_at",
    )

    ordering = ("-created_at",)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
