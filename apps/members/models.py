import uuid

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q


class MemberConfiguration(models.Model):
    """
    Society-specific configuration for cooperative member registration.
    """

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )

    society = models.OneToOneField(
        'tenancy.Society',
        on_delete=models.PROTECT,
        related_name='member_configuration',
    )

    identifier_label = models.CharField(
        max_length=100,
        default='Membership Number',
    )

    identifier_required = models.BooleanField(default=False)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f'{self.society.name} Member Configuration'


class Member(models.Model):

    class Status(models.TextChoices):
        ACTIVE = 'ACTIVE', 'Active'
        INACTIVE = 'INACTIVE', 'Inactive'
        SUSPENDED = 'SUSPENDED', 'Suspended'
        WITHDRAWN = 'WITHDRAWN', 'Withdrawn'
        DECEASED = 'DECEASED', 'Deceased'

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )

    society = models.ForeignKey(
        'tenancy.Society',
        on_delete=models.PROTECT,
        related_name='cooperative_members',
    )

    identifier_value = models.CharField(
        max_length=100,
        blank=True,
    )

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='cooperative_member_records',
    )

    first_name = models.CharField(max_length=100)
    middle_name = models.CharField(max_length=100, blank=True)
    last_name = models.CharField(max_length=100)

    phone = models.CharField(max_length=20, blank=True)
    email = models.EmailField(blank=True)
    address = models.TextField(blank=True)

    date_joined = models.DateField()

    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.ACTIVE,
    )

    registered_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='registered_cooperative_members',
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['society__name', 'last_name', 'first_name']

        constraints = [
            models.UniqueConstraint(
                fields=['society', 'identifier_value'],
                condition=~Q(identifier_value=''),
                name='unique_member_identifier_per_society',
            ),
            models.UniqueConstraint(
                fields=['society', 'user'],
                condition=Q(user__isnull=False),
                name='unique_member_user_per_society',
            ),
        ]

        indexes = [
            models.Index(
                fields=['society', 'status'],
                name='member_society_status_idx',
            ),
            models.Index(
                fields=['society', 'last_name', 'first_name'],
                name='member_society_name_idx',
            ),
        ]

    def clean(self):
        super().clean()

        if self.identifier_value:
            self.identifier_value = self.identifier_value.strip()

        if not self.identifier_value:
            try:
                configuration = self.society.member_configuration
            except MemberConfiguration.DoesNotExist:
                configuration = None

            if configuration and configuration.identifier_required:
                raise ValidationError({
                    'identifier_value': (
                        f'{configuration.identifier_label} is required.'
                    )
                })

    @property
    def full_name(self):
        return ' '.join(
            part for part in (
                self.first_name,
                self.middle_name,
                self.last_name,
            ) if part
        )

    def __str__(self):
        return f'{self.full_name} - {self.society.name}'
class MemberBankAccount(models.Model):

    class VerificationStatus(models.TextChoices):
        PENDING = 'PENDING', 'Pending Verification'
        VERIFIED = 'VERIFIED', 'Verified'
        REJECTED = 'REJECTED', 'Rejected'

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )

    society = models.ForeignKey(
        'tenancy.Society',
        on_delete=models.PROTECT,
        related_name='member_bank_accounts',
    )

    member = models.ForeignKey(
        'members.Member',
        on_delete=models.PROTECT,
        related_name='bank_accounts',
    )

    bank_name = models.CharField(max_length=150)
    bank_code = models.CharField(max_length=20)
    account_number = models.CharField(max_length=20)
    account_name = models.CharField(max_length=200)

    verification_status = models.CharField(
        max_length=20,
        choices=VerificationStatus.choices,
        default=VerificationStatus.PENDING,
    )

    verified_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='verified_member_bank_accounts',
    )

    verified_at = models.DateTimeField(null=True, blank=True)
    verification_notes = models.TextField(blank=True)
    rejected_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='rejected_member_bank_accounts',
    )

    rejected_at = models.DateTimeField(null=True, blank=True)

    is_active = models.BooleanField(default=True)

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='registered_member_bank_accounts',
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['member__last_name', 'bank_name']

        constraints = [
            models.UniqueConstraint(
                fields=['society', 'bank_code', 'account_number'],
                name='unique_member_bank_account_per_society',
            ),
        ]

        indexes = [
            models.Index(
                fields=['society', 'member', 'is_active'],
                name='member_bank_active_idx',
            ),
            models.Index(
                fields=['society', 'verification_status'],
                name='member_bank_verify_idx',
            ),
        ]

    def clean(self):
        super().clean()

        if self.member_id and self.society_id:
            if self.member.society_id != self.society_id:
                raise ValidationError({
                    'member': (
                        'The selected member does not belong '
                        'to this cooperative.'
                    )
                })

        if self.verification_status == self.VerificationStatus.VERIFIED:
            if not self.verified_by_id or not self.verified_at:
                raise ValidationError(
                    'A verified account must have verification details.'
                )

            if self.rejected_by_id or self.rejected_at:
                raise ValidationError(
                    'A verified account cannot contain rejection details.'
                )

        elif self.verification_status == self.VerificationStatus.REJECTED:
            if not self.rejected_by_id or not self.rejected_at:
                raise ValidationError(
                    'A rejected account must have rejection details.'
                )

            if not self.verification_notes.strip():
                raise ValidationError(
                    'A rejection reason is required.'
                )

            if self.verified_by_id or self.verified_at:
                raise ValidationError(
                    'A rejected account cannot contain verification details.'
                )

        elif self.verification_status == self.VerificationStatus.PENDING:
            if (
                self.verified_by_id
                or self.verified_at
                or self.rejected_by_id
                or self.rejected_at
            ):
                raise ValidationError(
                    'A pending account cannot contain verification '
                    'or rejection details.'
                )

        else:
            raise ValidationError({
                'verification_status': 'Invalid verification status.'
            })
    def __str__(self):
        return (
            f'{self.member.full_name} - '
            f'{self.bank_name} ({self.account_number})'
        )
