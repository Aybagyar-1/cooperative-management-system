from django.contrib import admin

from apps.accounts.services import is_platform_administrator
from .models import Member, MemberConfiguration


class PlatformAdminReadOnlyMixin:
    """
    Restrict access to active Django staff users who are also
    explicitly registered as active platform administrators.

    This admin interface is for inspection only. Member operations
    must go through the audited service layer.
    """

    def is_authorized_platform_admin(self, request):
        user = request.user

        return (
            user.is_authenticated
            and user.is_active
            and user.is_staff
            and is_platform_administrator(user)
        )

    def has_module_permission(self, request):
        return self.is_authorized_platform_admin(request)

    def has_view_permission(self, request, obj=None):
        return self.is_authorized_platform_admin(request)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def get_queryset(self, request):
        queryset = super().get_queryset(request)

        if not self.is_authorized_platform_admin(request):
            return queryset.none()

        return queryset


@admin.register(Member)
class MemberAdmin(PlatformAdminReadOnlyMixin, admin.ModelAdmin):
    list_display = (
        'full_name',
        'society',
        'identifier_value',
        'status',
        'date_joined',
        'user',
    )

    list_filter = (
        'society',
        'status',
        'date_joined',
    )

    search_fields = (
        'identifier_value',
        'first_name',
        'middle_name',
        'last_name',
        'phone',
        'email',
        'society__name',
    )

    list_select_related = (
        'society',
        'user',
        'registered_by',
    )

    ordering = (
        'society__name',
        'last_name',
        'first_name',
    )

    date_hierarchy = 'date_joined'
    actions = None


@admin.register(MemberConfiguration)
class MemberConfigurationAdmin(
    PlatformAdminReadOnlyMixin,
    admin.ModelAdmin,
):
    list_display = (
        'society',
        'identifier_label',
        'identifier_required',
        'updated_at',
    )

    list_filter = (
        'identifier_required',
    )

    search_fields = (
        'society__name',
        'identifier_label',
    )

    list_select_related = ('society',)
    ordering = ('society__name',)
    actions = None
