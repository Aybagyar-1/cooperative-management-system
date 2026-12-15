from django.contrib import admin
from .models import (
    SocietyPermission,
    SocietyRole,
    SocietyMembership,
)


@admin.register(SocietyPermission)
class SocietyPermissionAdmin(admin.ModelAdmin):
    list_display = ('code', 'name', 'category', 'is_active')
    list_filter = ('category', 'is_active')
    search_fields = ('code', 'name', 'description')


@admin.register(SocietyRole)
class SocietyRoleAdmin(admin.ModelAdmin):
    list_display = (
        'name',
        'society',
        'code',
        'is_active',
        'created_at',
    )
    list_filter = ('society', 'is_active')
    search_fields = ('name', 'code', 'society__name')
    filter_horizontal = ('permissions',)


@admin.register(SocietyMembership)
class SocietyMembershipAdmin(admin.ModelAdmin):
    list_display = (
        'user',
        'society',
        'role',
        'status',
        'joined_at',
    )
    list_filter = ('society', 'role', 'status')
    search_fields = (
        'user__username',
        'user__email',
        'society__name',
        'role__name',
    )
    readonly_fields = ('joined_at',)