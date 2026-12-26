import uuid

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator, MaxValueValidator, RegexValidator
from django.db import models
from django.db.models import Q, F


class UppercaseCurrencyField(models.CharField):
    def to_python(self, value):
        value = super().to_python(value)
        return value.upper() if value else value

    def get_prep_value(self, value):
        value = super().get_prep_value(value)
        return value.upper() if value else value


currency_validator = RegexValidator(
    regex=r'^[A-Z]{3}$',
    message='Currency must be a three-letter uppercase ISO currency code.'
)


class AccountingConfiguration(models.Model):
    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False
    )

    society = models.OneToOneField(
        'tenancy.Society',
        on_delete=models.PROTECT,
        related_name='accounting_configuration'
    )

    base_currency = UppercaseCurrencyField(
        max_length=3,
        default='NGN',
        validators=[currency_validator]
    )
    loans_receivable_account = models.ForeignKey(
        'accounting.Account',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='loan_receivable_configurations'
    )

    financial_year_start_month = models.PositiveSmallIntegerField(
        default=1,
        validators=[MinValueValidator(1), MaxValueValidator(12)]
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def clean(self):
        super().clean()

        if self.base_currency:
            self.base_currency = self.base_currency.upper()

        if self.loans_receivable_account_id:
            account = self.loans_receivable_account

            if account.society_id != self.society_id:
                raise ValidationError({
                    'loans_receivable_account': (
                        'The loans receivable account must belong '
                        'to this society.'
                    )
                })

            if account.account_type != 'ASSET':
                raise ValidationError({
                    'loans_receivable_account': (
                        'The loans receivable account must be '
                        'an asset account.'
                    )
                })

            if not account.is_active:
                raise ValidationError({
                    'loans_receivable_account': (
                        'The loans receivable account must be active.'
                    )
                })

    def __str__(self):
        return f'{self.society.name} Accounting Configuration'


class Account(models.Model):

    class AccountType(models.TextChoices):
        ASSET = 'ASSET', 'Asset'
        LIABILITY = 'LIABILITY', 'Liability'
        EQUITY = 'EQUITY', 'Equity'
        INCOME = 'INCOME', 'Income'
        EXPENSE = 'EXPENSE', 'Expense'

    class NormalBalance(models.TextChoices):
        DEBIT = 'DEBIT', 'Debit'
        CREDIT = 'CREDIT', 'Credit'

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False
    )

    society = models.ForeignKey(
        'tenancy.Society',
        on_delete=models.PROTECT,
        related_name='ledger_accounts'
    )

    parent = models.ForeignKey(
        'self',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='children'
    )

    code = models.CharField(max_length=30)
    name = models.CharField(max_length=150)

    account_type = models.CharField(
        max_length=20,
        choices=AccountType.choices
    )

    normal_balance = models.CharField(
        max_length=10,
        choices=NormalBalance.choices
    )

    description = models.TextField(blank=True)
    is_system = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['society__name', 'code']
        constraints = [
            models.UniqueConstraint(
                fields=['society', 'code'],
                name='unique_society_ledger_account_code'
            )
        ]

    def clean(self):
        super().clean()

        if self.parent_id:
            if self.parent.society_id != self.society_id:
                raise ValidationError(
                    {'parent': 'Parent account must belong to this society.'}
                )

            if self.parent_id == self.pk:
                raise ValidationError(
                    {'parent': 'An account cannot be its own parent.'}
                )

    def __str__(self):
        return f'{self.code} - {self.name}'


class AccountingPeriod(models.Model):

    class Status(models.TextChoices):
        OPEN = 'OPEN', 'Open'
        CLOSED = 'CLOSED', 'Closed'
        LOCKED = 'LOCKED', 'Locked'

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False
    )

    society = models.ForeignKey(
        'tenancy.Society',
        on_delete=models.PROTECT,
        related_name='accounting_periods'
    )

    fiscal_year = models.PositiveIntegerField()

    period_number = models.PositiveSmallIntegerField(
        validators=[MinValueValidator(1), MaxValueValidator(12)]
    )

    name = models.CharField(max_length=100)

    start_date = models.DateField()
    end_date = models.DateField()

    status = models.CharField(
        max_length=10,
        choices=Status.choices,
        default=Status.OPEN
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-fiscal_year', 'period_number']
        constraints = [
            models.UniqueConstraint(
                fields=['society', 'fiscal_year', 'period_number'],
                name='unique_society_accounting_period'
            ),
            models.CheckConstraint(
                condition=Q(start_date__lte=F('end_date')),
                name='accounting_period_valid_date_range'
            )
        ]

    def clean(self):
        super().clean()

        errors = {}

        if self.start_date and self.end_date:
            if self.start_date > self.end_date:
                errors['end_date'] = 'End date cannot precede start date.'

        if (
            self.society_id
            and self.start_date
            and self.end_date
            and self.start_date <= self.end_date
        ):
            overlapping_periods = AccountingPeriod.objects.filter(
                society_id=self.society_id,
                start_date__lte=self.end_date,
                end_date__gte=self.start_date,
            )

            if self.pk:
                overlapping_periods = overlapping_periods.exclude(pk=self.pk)

            if overlapping_periods.exists():
                errors['start_date'] = (
                    'This period overlaps with another accounting period '
                    'belonging to the same society.'
                )

        if errors:
            raise ValidationError(errors)

    def __str__(self):
        return f'{self.name} - {self.fiscal_year}'


class JournalEntry(models.Model):

    class Status(models.TextChoices):
        DRAFT = 'DRAFT', 'Draft'
        POSTED = 'POSTED', 'Posted'
        REVERSED = 'REVERSED', 'Reversed'

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False
    )

    society = models.ForeignKey(
        'tenancy.Society',
        on_delete=models.PROTECT,
        related_name='journal_entries'
    )

    period = models.ForeignKey(
        AccountingPeriod,
        on_delete=models.PROTECT,
        related_name='journal_entries'
    )

    bank_transaction = models.OneToOneField(
        'banking.BankTransaction',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='accounting_journal'
    )
    reversal_of = models.OneToOneField(
        'self',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='reversal_entry'
    )

    reversal_reason = models.TextField(blank=True)
    journal_number = models.CharField(max_length=50)
    journal_date = models.DateField()

    currency = UppercaseCurrencyField(
        max_length=3,
        validators=[currency_validator]
    )

    base_currency = UppercaseCurrencyField(
        max_length=3,
        validators=[currency_validator]
    )

    exchange_rate_to_base = models.DecimalField(
        max_digits=24,
        decimal_places=12,
        default=1,
        validators=[MinValueValidator(0.000000000001)]
    )

    reference = models.CharField(max_length=100, blank=True)
    description = models.TextField()

    status = models.CharField(
        max_length=10,
        choices=Status.choices,
        default=Status.DRAFT
    )

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='created_accounting_journals'
    )

    posted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='posted_accounting_journals'
    )

    posted_at = models.DateTimeField(null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-journal_date', '-created_at']
        constraints = [
            models.UniqueConstraint(
                fields=['society', 'journal_number'],
                name='unique_society_journal_number'
            ),
            models.CheckConstraint(
                condition=Q(exchange_rate_to_base__gt=0),
                name='journal_exchange_rate_positive'
            )
        ]

    def clean(self):
        super().clean()

        errors = {}
        if self.reversal_of_id:
            if self.reversal_of_id == self.pk:
                errors['reversal_of'] = (
                    'A journal cannot reverse itself.'
                )
            else:
                original = self.reversal_of

                if original.society_id != self.society_id:
                    errors['reversal_of'] = (
                        'Original journal must belong to the same society.'
                    )

                if original.reversal_of_id:
                    errors['reversal_of'] = (
                        'A reversal journal cannot be reversed again.'
                    )

            if not self.reversal_reason.strip():
                errors['reversal_reason'] = (
                    'A reason is required for a journal reversal.'
                )

            if self.bank_transaction_id:
                errors['bank_transaction'] = (
                    'A reversal journal cannot be linked directly '
                    'to a bank transaction.'
                )

        elif self.reversal_reason.strip():
            errors['reversal_reason'] = (
                'A reversal reason requires an original journal.'
            )

        if self.period_id and self.society_id:
            if self.period.society_id != self.society_id:
                errors['period'] = (
                    'Accounting period must belong to this society.'
                )
            elif self.journal_date:
                if not (
                    self.period.start_date
                    <= self.journal_date
                    <= self.period.end_date
                ):
                    errors['journal_date'] = (
                        'Journal date must fall within its accounting period.'
                    )

        if self.bank_transaction_id and self.society_id:
            if self.bank_transaction.society_id != self.society_id:
                errors['bank_transaction'] = (
                    'Bank transaction must belong to this society.'
                )

        if self.currency and self.base_currency:
            if self.currency == self.base_currency:
                if self.exchange_rate_to_base != 1:
                    errors['exchange_rate_to_base'] = (
                        'Exchange rate must be 1 when transaction and '
                        'base currencies are identical.'
                    )

        if errors:
            raise ValidationError(errors)

    def __str__(self):
        return f'{self.journal_number} - {self.description[:50]}'


class JournalLine(models.Model):

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False
    )

    journal = models.ForeignKey(
        JournalEntry,
        on_delete=models.PROTECT,
        related_name='lines'
    )

    account = models.ForeignKey(
        Account,
        on_delete=models.PROTECT,
        related_name='journal_lines'
    )

    description = models.CharField(max_length=255, blank=True)

    debit_amount = models.DecimalField(
        max_digits=20,
        decimal_places=2,
        default=0
    )

    credit_amount = models.DecimalField(
        max_digits=20,
        decimal_places=2,
        default=0
    )

    base_debit_amount = models.DecimalField(
        max_digits=20,
        decimal_places=2,
        default=0
    )

    base_credit_amount = models.DecimalField(
        max_digits=20,
        decimal_places=2,
        default=0
    )

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['created_at']
        constraints = [
            models.CheckConstraint(
                condition=(
                    Q(debit_amount__gte=0)
                    & Q(credit_amount__gte=0)
                    & Q(base_debit_amount__gte=0)
                    & Q(base_credit_amount__gte=0)
                ),
                name='journal_line_amounts_nonnegative'
            ),
            models.CheckConstraint(
                condition=(
                    (
                        Q(debit_amount__gt=0)
                        & Q(credit_amount=0)
                        & Q(base_credit_amount=0)
                    )
                    |
                    (
                        Q(credit_amount__gt=0)
                        & Q(debit_amount=0)
                        & Q(base_debit_amount=0)
                    )
                ) & ~(
                    Q(base_debit_amount__gt=0)
                    & Q(base_credit_amount__gt=0)
                ),
                name='journal_line_one_positive_side'
            )
        ]

    def clean(self):
        super().clean()

        if self.journal_id and self.account_id:
            if self.journal.society_id != self.account.society_id:
                raise ValidationError(
                    {'account': 'Ledger account must belong to the journal society.'}
                )

        if self.journal_id and self.journal.status != JournalEntry.Status.DRAFT:
            raise ValidationError(
                'Lines cannot be changed after a journal has been posted.'
            )

    def __str__(self):
        return f'{self.account.code} - {self.journal.journal_number}'


class AccountMapping(models.Model):

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False
    )

    society = models.ForeignKey(
        'tenancy.Society',
        on_delete=models.PROTECT,
        related_name='account_mappings'
    )

    event_code = models.CharField(max_length=60)

    debit_account = models.ForeignKey(
        Account,
        on_delete=models.PROTECT,
        related_name='debit_mappings'
    )

    credit_account = models.ForeignKey(
        Account,
        on_delete=models.PROTECT,
        related_name='credit_mappings'
    )

    description = models.CharField(max_length=255, blank=True)
    is_active = models.BooleanField(default=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['event_code']
        constraints = [
            models.UniqueConstraint(
                fields=['society', 'event_code'],
                name='unique_society_account_mapping'
            )
        ]

    def clean(self):
        super().clean()

        errors = {}

        if self.debit_account_id and self.society_id:
            if self.debit_account.society_id != self.society_id:
                errors['debit_account'] = (
                    'Debit account must belong to this society.'
                )

        if self.credit_account_id and self.society_id:
            if self.credit_account.society_id != self.society_id:
                errors['credit_account'] = (
                    'Credit account must belong to this society.'
                )

        if (
            self.debit_account_id
            and self.credit_account_id
            and self.debit_account_id == self.credit_account_id
        ):
            errors['credit_account'] = (
                'Debit and credit accounts must be different.'
            )

        if errors:
            raise ValidationError(errors)

    def __str__(self):
        return f'{self.event_code} - {self.society.name}'
