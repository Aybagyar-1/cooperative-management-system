from django.contrib import admin
from .models import Society


@admin.register(Society)
class SocietyAdmin(admin.ModelAdmin):
    list_display = (
        'name',
        'registration_number',
        'phone',
        'status',
        'created_at',
    )

    list_filter = ('status',)

    search_fields = (
        'name',
        'registration_number',
        'email',
    )

    readonly_fields = (
        'id',
        'created_at',
        'updated_at',
    )