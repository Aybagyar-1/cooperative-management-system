from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models


class SocietyPermission(models.Model):
    code = models.SlugField(max_length=100, unique=True)
    name = models.CharField(max_length=150)
    description = models.TextField(blank=True)
    category = models.CharField(max_length=100)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['category', 'name']

    def __str__(self):
        return f'{self.name} ({self.code})'


class SocietyRole(models.Model):
    society = models.ForeignKey(
        'tenancy.Society',
        on_delete=models.PROTECT,
        related_name='roles'
    )
    name = models.CharField(max_length=100)
    code = models.SlugField(max_length=100)
    description = models.TextField(blank=True)
    permissions = models.ManyToManyField(
        SocietyPermission,
        blank=True,
        related_name='roles'
    )
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['society__name', 'name']
        constraints = [
            models.UniqueConstraint(
                fields=['society', 'code'],
                name='unique_role_code_per_society'
            )
        ]

    def __str__(self):
        return f'{self.name} - {self.society.name}'


class SocietyMembership(models.Model):

    class Status(models.TextChoices):
        ACTIVE = 'ACTIVE', 'Active'
        SUSPENDED = 'SUSPENDED', 'Suspended'
        INACTIVE = 'INACTIVE', 'Inactive'

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='society_memberships'
    )
    society = models.ForeignKey(
        'tenancy.Society',
        on_delete=models.PROTECT,
        related_name='user_memberships'
    )
    role = models.ForeignKey(
        SocietyRole,
        on_delete=models.PROTECT,
        related_name='memberships'
    )
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.ACTIVE
    )
    joined_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['society__name', 'user__username']
        constraints = [
            models.UniqueConstraint(
                fields=['user', 'society'],
                name='unique_user_society_membership'
            )
        ]

    def clean(self):
        super().clean()
        if self.role_id and self.society_id:
            if self.role.society_id != self.society_id:
                raise ValidationError(
                    'The selected role must belong to this society.'
                )

    def __str__(self):
        return (
            f'{self.user.username} - '
            f'{self.society.name} ({self.role.name})'
        )

class PlatformAdministrator(models.Model):
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='platform_administrator'
    )
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='granted_platform_administrators',
        null=True,
        blank=True
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['user__username']

    def __str__(self):
        return f'{self.user.username} (Platform Administrator)'
