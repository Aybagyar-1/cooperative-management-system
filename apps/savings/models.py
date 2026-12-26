import uuid
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import Q, F, Sum, Case, When, DecimalField


class SavingsConfiguration(models.Model):
    """Cooperative-level savings settings."""

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )

    society = models.OneToOneField(
        'tenancy.Society',
        on_delete=models.PROTECT,
        related_name='savings_configuration',
    )

    account_number_prefix = models.CharField(
        max_length=10,
        default='SAV',
    )

    allow_multiple_accounts_per_product = models.BooleanField(
        default=True,
    )
    require_deposit_verification = models.BooleanField(
        default=True,
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def clean(self):
        super().clean()

        self.account_number_prefix = self.account_number_prefix.strip().upper()

        if not self.account_number_prefix:
            raise ValidationError({
                'account_number_prefix': (
                    'Account number prefix cannot be blank.'
                )
            })

    def __str__(self):
        return f'{self.society.name} Savings Configuration'


class SavingsProduct(models.Model):
    """A savings scheme offered by a cooperative."""

    class ProductType(models.TextChoices):
        COMPULSORY = 'COMPULSORY', 'Compulsory'
        VOLUNTARY = 'VOLUNTARY', 'Voluntary'
        SPECIAL = 'SPECIAL', 'Special Purpose'

    class ContributionFrequency(models.TextChoices):
        WEEKLY = 'WEEKLY', 'Weekly'
        MONTHLY = 'MONTHLY', 'Monthly'
        QUARTERLY = 'QUARTERLY', 'Quarterly'
        ANNUALLY = 'ANNUALLY', 'Annually'
        ON_DEMAND = 'ON_DEMAND', 'On Demand'

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )

    society = models.ForeignKey(
        'tenancy.Society',
        on_delete=models.PROTECT,
        related_name='savings_products',
    )

    code = models.CharField(max_length=30)
    name = models.CharField(max_length=150)
    description = models.TextField(blank=True)

    product_type = models.CharField(
        max_length=20,
        choices=ProductType.choices,
    )

    contribution_frequency = models.CharField(
        max_length=20,
        choices=ContributionFrequency.choices,
        default=ContributionFrequency.MONTHLY,
    )

    minimum_opening_balance = models.DecimalField(
        max_digits=20,
        decimal_places=2,
        default=Decimal('0.00'),
        validators=[MinValueValidator(Decimal('0.00'))],
    )

    minimum_contribution = models.DecimalField(
        max_digits=20,
        decimal_places=2,
        default=Decimal('0.00'),
        validators=[MinValueValidator(Decimal('0.00'))],
    )

    maximum_contribution = models.DecimalField(
        max_digits=20,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(Decimal('0.01'))],
    )

    minimum_balance = models.DecimalField(
        max_digits=20,
        decimal_places=2,
        default=Decimal('0.00'),
        validators=[MinValueValidator(Decimal('0.00'))],
    )

    withdrawals_allowed = models.BooleanField(default=True)

    withdrawal_notice_days = models.PositiveSmallIntegerField(
        default=0,
    )

    is_active = models.BooleanField(default=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['society__name', 'name']

        constraints = [
           models.UniqueConstraint(
               fields=['society', 'code'],
               name='unique_savings_product_code',
           ),
           models.CheckConstraint(
               condition=Q(minimum_opening_balance__gte=0),
               name='savings_product_opening_balance_nonnegative',
           ),
           models.CheckConstraint(
               condition=Q(minimum_contribution__gte=0),
               name='savings_product_min_contribution_nonnegative',
           ),
           models.CheckConstraint(
               condition=Q(minimum_balance__gte=0),
               name='savings_product_min_balance_nonnegative',
           ),
           models.CheckConstraint(
                condition=(
                    Q(maximum_contribution__isnull=True)
                    | Q(
                        maximum_contribution__gte=F(
                            'minimum_contribution'
                        )
                    )
                ),
                name='savings_product_max_min_check',
            ),
        ]

        indexes = [
           models.Index(
               fields=['society', 'is_active'],
               name='savings_product_active_idx',
           ),
        ]

    def clean(self):
        super().clean()

        errors = {}

        self.code = self.code.strip().upper()
        self.name = self.name.strip()

        if not self.code:
            errors['code'] = 'Product code cannot be blank.'

        if not self.name:
            errors['name'] = 'Product name cannot be blank.'

        if (
           self.maximum_contribution is not None
           and self.maximum_contribution < self.minimum_contribution
        ):
           errors['maximum_contribution'] = (
               'Maximum contribution cannot be below minimum contribution.'
           )

        if errors:
           raise ValidationError(errors)

    def __str__(self):
        return f'{self.code} - {self.name} ({self.society.name})'


class SavingsAccount(models.Model):
    """A member's account under a particular savings product."""

    class Status(models.TextChoices):
        ACTIVE = 'ACTIVE', 'Active'
        FROZEN = 'FROZEN', 'Frozen'
        CLOSED = 'CLOSED', 'Closed'

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )

    society = models.ForeignKey(
        'tenancy.Society',
        on_delete=models.PROTECT,
        related_name='savings_accounts',
    )

    member = models.ForeignKey(
        'members.Member',
        on_delete=models.PROTECT,
        related_name='savings_accounts',
    )

    product = models.ForeignKey(
        SavingsProduct,
        on_delete=models.PROTECT,
        related_name='savings_accounts',
    )

    account_number = models.CharField(max_length=40)

    status = models.CharField(
        max_length=10,
        choices=Status.choices,
        default=Status.ACTIVE,
    )

    opened_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='opened_savings_accounts',
    )

    opened_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['society__name', 'account_number']

        constraints = [
           models.UniqueConstraint(
               fields=['society', 'account_number'],
               name='unique_savings_account_number',
           ),
        ]

        indexes = [
           models.Index(
               fields=['society', 'member'],
               name='savings_account_member_idx',
           ),
           models.Index(
               fields=['society', 'status'],
               name='savings_account_status_idx',
           ),
        ]

    def clean(self):
        super().clean()

        errors = {}

        self.account_number = self.account_number.strip().upper()

        if not self.account_number:
            errors['account_number'] = (
                'Savings account number cannot be blank.'
            )
        if self.member_id and self.society_id:
           if self.member.society_id != self.society_id:
               errors['member'] = (
                   'Member must belong to the same cooperative.'
               )

        if self.product_id and self.society_id:
           if self.product.society_id != self.society_id:
               errors['product'] = (
                   'Savings product must belong to the same cooperative.'
               )

        if errors:
           raise ValidationError(errors)

    @property
    def balance(self):
        """Calculate balance using posted transactions only."""

        result = self.transactions.filter(
           status=SavingsTransaction.Status.POSTED,
        ).aggregate(
           balance=Sum(
               Case(
                   When(
                       transaction_type=SavingsTransaction.TransactionType.DEPOSIT,
                       then=F('amount'),
                   ),
                   When(
                       transaction_type=SavingsTransaction.TransactionType.WITHDRAWAL,
                       then=-F('amount'),
                   ),
                   output_field=DecimalField(
                       max_digits=22,
                       decimal_places=2,
                   ),
               )
           )
        )

        return result['balance'] or Decimal('0.00')

    def __str__(self):
        return f'{self.account_number} - {self.member.full_name}'


class SavingsTransaction(models.Model):
    """Deposit or withdrawal request and its processing history."""

    class TransactionType(models.TextChoices):
        DEPOSIT = 'DEPOSIT', 'Deposit'
        WITHDRAWAL = 'WITHDRAWAL', 'Withdrawal'

    class Status(models.TextChoices):
        PENDING_VERIFICATION = (
           'PENDING_VERIFICATION',
           'Pending Verification',
        )
        PENDING_APPROVAL = (
           'PENDING_APPROVAL',
           'Pending Approval',
        )
        POSTED = 'POSTED', 'Posted'
        REJECTED = 'REJECTED', 'Rejected'
        CANCELLED = 'CANCELLED', 'Cancelled'

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )

    society = models.ForeignKey(
        'tenancy.Society',
        on_delete=models.PROTECT,
        related_name='savings_transactions',
    )

    savings_account = models.ForeignKey(
        SavingsAccount,
        on_delete=models.PROTECT,
        related_name='transactions',
    )
    accounting_journal = models.OneToOneField(
        'accounting.JournalEntry',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='savings_transaction',
    )

    transaction_type = models.CharField(
        max_length=12,
        choices=TransactionType.choices,
    )

    amount = models.DecimalField(
        max_digits=20,
        decimal_places=2,
        validators=[MinValueValidator(Decimal('0.01'))],
    )

    transaction_date = models.DateField()

    reference = models.CharField(
        max_length=100,
        blank=True,
    )

    narration = models.TextField(blank=True)

    status = models.CharField(
        max_length=25,
        choices=Status.choices,
        default=Status.PENDING_VERIFICATION,
    )

    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='recorded_savings_transactions',
    )

    verified_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='verified_savings_transactions',
    )

    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='approved_savings_transactions',
    )

    posted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='posted_savings_transactions',
    )

    rejection_reason = models.TextField(blank=True)

    verified_at = models.DateTimeField(null=True, blank=True)
    approved_at = models.DateTimeField(null=True, blank=True)
    posted_at = models.DateTimeField(null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-transaction_date', '-created_at']

        constraints = [
           models.CheckConstraint(
               condition=Q(amount__gt=0),
               name='savings_transaction_amount_positive',
           ),
        models.CheckConstraint(
           condition=(
               Q(status='POSTED', accounting_journal__isnull=False)
               | (
                   ~Q(status='POSTED')
                   & Q(accounting_journal__isnull=True)
               )
           ),
           name='savings_tx_posted_journal_consistency',
        ),
           models.UniqueConstraint(
               fields=['society', 'reference'],
               condition=~Q(reference=''),
               name='unique_savings_transaction_reference',
           ),
        ]

        indexes = [
           models.Index(
               fields=['society', 'status'],
               name='savings_tx_status_idx',
           ),
           models.Index(
               fields=['savings_account', 'transaction_date'],
               name='savings_tx_account_date_idx',
           ),
           models.Index(
               fields=['society', 'transaction_date'],
               name='savings_tx_date_idx',
           ),
        ]

    def clean(self):
        super().clean()

        if self.savings_account_id and self.society_id:
            if self.savings_account.society_id != self.society_id:
                raise ValidationError({
                    'savings_account': (
                        'Savings account must belong to the same cooperative.'
                    )
                })

        if self.accounting_journal_id and self.society_id:
            if self.accounting_journal.society_id != self.society_id:
                raise ValidationError({
                    'accounting_journal': (
                        'Accounting journal must belong to the same cooperative.'
                    )
                })

        if self.status == self.Status.POSTED:
            if not self.accounting_journal_id:
                raise ValidationError({
                    'accounting_journal': (
                        'A posted savings transaction must have an accounting journal.'
                    )
                })

            if self.accounting_journal.status != 'POSTED':
                raise ValidationError({
                    'accounting_journal': (
                        'The accounting journal must be posted before '
                        'the savings transaction can be posted.'
                    )
                })

        if self.reference:
            self.reference = self.reference.strip()

    def __str__(self):
        return (
            f'{self.transaction_type} - {self.amount} - '
            f'{self.savings_account.account_number}'
        )
