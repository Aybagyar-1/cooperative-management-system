
import hashlib
import json
import uuid

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q


class BankAccount(models.Model):
    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False
    )

    society = models.ForeignKey(
        'tenancy.Society',
        on_delete=models.PROTECT,
        related_name='bank_accounts'
    )

    bank_name = models.CharField(max_length=100)
    account_name = models.CharField(max_length=150)
    account_number = models.CharField(max_length=34)

    currency = models.CharField(max_length=3, default='NGN')
    ledger_account = models.ForeignKey(
        'accounting.Account',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='bank_accounts'
    )
    is_default = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='created_cooperative_bank_accounts'
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['society__name', 'bank_name']
        constraints = [
            models.UniqueConstraint(
                fields=['society', 'bank_name', 'account_number'],
                name='unique_society_bank_account'
            ),
            models.UniqueConstraint(
                fields=['society'],
                condition=Q(is_default=True),
                name='unique_default_bank_account_per_society'
            )
        ]

    def clean(self):
        super().clean()

        if self.ledger_account_id:
            account = self.ledger_account

            if account.society_id != self.society_id:
                raise ValidationError({
                    'ledger_account': (
                        'The ledger account must belong to this society.'
                    )
                })

            if account.account_type != 'ASSET':
                raise ValidationError({
                    'ledger_account': (
                        'The bank ledger account must be an asset account.'
                    )
                })

            if not account.is_active:
                raise ValidationError({
                    'ledger_account': (
                        'The bank ledger account must be active.'
                    )
                })

    def __str__(self):
        return (
            f'{self.bank_name} - {self.account_name} '
            f'(...{self.account_number[-4:]})'
        )


class BeneficiaryAccount(models.Model):
    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False
    )

    society = models.ForeignKey(
        'tenancy.Society',
        on_delete=models.PROTECT,
        related_name='beneficiary_accounts'
    )

    beneficiary_name = models.CharField(max_length=150)
    bank_name = models.CharField(max_length=100)
    bank_code = models.CharField(max_length=20)
    account_number = models.CharField(max_length=34)

    is_active = models.BooleanField(default=True)

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='created_beneficiary_accounts'
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['beneficiary_name']
        constraints = [
            models.UniqueConstraint(
                fields=['society', 'bank_code', 'account_number'],
                name='unique_society_beneficiary_account'
            )
        ]

    def __str__(self):
        return (
            f'{self.beneficiary_name} - '
            f'{self.bank_name} (...{self.account_number[-4:]})'
        )


class PaymentBatch(models.Model):

    class PaymentMode(models.TextChoices):
        INDIVIDUAL = 'INDIVIDUAL', 'Individual Payment'
        BULK = 'BULK', 'Bulk Payment'

    class Status(models.TextChoices):
        DRAFT = 'DRAFT', 'Draft'
        READY_FOR_EXPORT = 'READY_FOR_EXPORT', 'Ready for Export'
        EXPORTED = 'EXPORTED', 'Exported'
        SUBMITTED_TO_BANK = 'SUBMITTED_TO_BANK', 'Submitted to Bank'
        PROCESSING = 'PROCESSING', 'Processing'
        COMPLETED = 'COMPLETED', 'Completed'
        PARTIALLY_COMPLETED = (
            'PARTIALLY_COMPLETED', 'Partially Completed'
        )
        FAILED = 'FAILED', 'Failed'
        CANCELLED = 'CANCELLED', 'Cancelled'

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False
    )

    society = models.ForeignKey(
        'tenancy.Society',
        on_delete=models.PROTECT,
        related_name='payment_batches'
    )

    debit_account = models.ForeignKey(
        BankAccount,
        on_delete=models.PROTECT,
        related_name='payment_batches'
    )

    batch_reference = models.CharField(max_length=50)

    payment_mode = models.CharField(
        max_length=20,
        choices=PaymentMode.choices
    )

    status = models.CharField(
        max_length=30,
        choices=Status.choices,
        default=Status.DRAFT
    )

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='created_payment_batches'
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']
        constraints = [
            models.UniqueConstraint(
                fields=['society', 'batch_reference'],
                name='unique_payment_batch_reference'
            )
        ]

    def clean(self):
        super().clean()

        if self.debit_account_id and self.society_id:
            if self.debit_account.society_id != self.society_id:
                raise ValidationError(
                    'The debit account must belong to this society.'
                )

    def __str__(self):
        return f'{self.batch_reference} - {self.society.name}'


class PaymentInstruction(models.Model):

    class PaymentPurpose(models.TextChoices):
        LOAN_DISBURSEMENT = (
            'LOAN_DISBURSEMENT', 'Loan Disbursement'
        )
        SAVINGS_WITHDRAWAL = (
            'SAVINGS_WITHDRAWAL', 'Savings Withdrawal'
        )
        DIVIDEND = 'DIVIDEND', 'Dividend'
        WELFARE = 'WELFARE', 'Welfare'
        OTHER = 'OTHER', 'Other'

    class Status(models.TextChoices):
        PENDING = 'PENDING', 'Pending Preparation'
        PENDING_SECRETARY = (
            'PENDING_SECRETARY', 'Awaiting Secretary Authorization'
        )
        SECRETARY_AUTHORIZED = (
            'SECRETARY_AUTHORIZED', 'Secretary Authorized'
        )
        PENDING_PRESIDENT = (
            'PENDING_PRESIDENT', 'Awaiting President Authorization'
        )
        PRESIDENT_AUTHORIZED = (
            'PRESIDENT_AUTHORIZED', 'President Authorized'
        )
        SUBMITTED_TO_BANK = (
            'SUBMITTED_TO_BANK', 'Submitted to Bank'
        )
        BANK_PROCESSING = (
            'BANK_PROCESSING', 'Bank Processing'
        )
        SUCCESSFUL = 'SUCCESSFUL', 'Successful'
        FAILED = 'FAILED', 'Failed'
        RETURNED = 'RETURNED', 'Returned for Correction'
        CANCELLED = 'CANCELLED', 'Cancelled'

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False
    )

    society = models.ForeignKey(
        'tenancy.Society',
        on_delete=models.PROTECT,
        related_name='payment_instructions'
    )

    batch = models.ForeignKey(
        PaymentBatch,
        on_delete=models.PROTECT,
        related_name='payment_instructions'
    )

    beneficiary = models.ForeignKey(
        BeneficiaryAccount,
        on_delete=models.PROTECT,
        related_name='payment_instructions'
    )

    payment_purpose = models.CharField(
        max_length=30,
        choices=PaymentPurpose.choices,
        default=PaymentPurpose.OTHER
    )

    source_reference = models.CharField(
        max_length=100,
        blank=True,
        help_text='Reference to the originating loan, withdrawal or other request.'
    )

    debit_account_number = models.CharField(max_length=34)
    credit_account_number = models.CharField(max_length=34)
    credit_bank_code = models.CharField(max_length=20)
    beneficiary_name = models.CharField(max_length=150)

    narration = models.CharField(max_length=200)


    amount = models.DecimalField(
        max_digits=18,
        decimal_places=2
    )

    prepared_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='prepared_payment_instructions',
        help_text='User who prepared this individual payment.'
    )

    status = models.CharField(
        max_length=30,
        choices=Status.choices,
        default=Status.PENDING,
    )

    bank_reference = models.CharField(
        max_length=100,
        blank=True
    )

    failure_reason = models.TextField(blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']
        constraints = [
            models.CheckConstraint(
                condition=Q(amount__gt=0),
                name='payment_amount_must_be_positive'
            )
        ]

    def clean(self):
        super().clean()

        if self.batch_id and self.society_id:
            if self.batch.society_id != self.society_id:
                raise ValidationError(
                    'The payment batch must belong to this society.'
                )

            if self.batch.debit_account_id:
                if (
                    self.debit_account_number
                    != self.batch.debit_account.account_number
                ):
                    raise ValidationError(
                        'The debit account number must match the batch account.'
                    )

        if self.beneficiary_id and self.society_id:
            if self.beneficiary.society_id != self.society_id:
                raise ValidationError(
                    'The beneficiary must belong to this society.'
                )

            if (
                self.credit_account_number
                != self.beneficiary.account_number
            ):
                raise ValidationError(
                    'The credit account number must match the beneficiary.'
                )

            if self.credit_bank_code != self.beneficiary.bank_code:
                raise ValidationError(
                    'The bank code must match the beneficiary.'
                )

            if self.beneficiary_name != self.beneficiary.beneficiary_name:
                raise ValidationError(
                    'The beneficiary name must match the beneficiary record.'
                )

        if not self.narration.strip():
            raise ValidationError(
                {'narration': 'Payment narration is required.'}
            )

    def details_fingerprint(self):
        details = {
            'society_id': str(self.society_id),
            'batch_id': str(self.batch_id),
            'payment_purpose': self.payment_purpose,
            'source_reference': self.source_reference,
            'debit_account_number': self.debit_account_number,
            'credit_account_number': self.credit_account_number,
            'credit_bank_code': self.credit_bank_code,
            'beneficiary_name': self.beneficiary_name,
            'narration': self.narration,
            'amount': str(self.amount),
        }

        canonical_details = json.dumps(
            details,
            sort_keys=True,
            separators=(',', ':')
        )

        return hashlib.sha256(
            canonical_details.encode('utf-8')
        ).hexdigest()

    def __str__(self):
        return (
            f'{self.beneficiary_name} - '
            f'{self.amount} - {self.status}'
        )


class PaymentAuthorization(models.Model):

    class AuthorizationStage(models.TextChoices):
        SECRETARY = 'SECRETARY', 'Secretary - First Authorization'
        PRESIDENT = 'PRESIDENT', 'President - Final Authorization'

    class Decision(models.TextChoices):
        AUTHORIZED = 'AUTHORIZED', 'Authorized'
        REJECTED = 'REJECTED', 'Rejected'
        RETURNED = 'RETURNED', 'Returned for Correction'

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False
    )

    society = models.ForeignKey(
        'tenancy.Society',
        on_delete=models.PROTECT,
        related_name='payment_authorizations'
    )

    batch = models.ForeignKey(
        PaymentBatch,
        on_delete=models.PROTECT,
        related_name='authorizations'
    )

    payment_instruction = models.ForeignKey(
        PaymentInstruction,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='authorizations',
        help_text='Individual payment being authorized.'
    )

    authorization_stage = models.CharField(
        max_length=20,
        choices=AuthorizationStage.choices
    )

    decision = models.CharField(
        max_length=20,
        choices=Decision.choices
    )

    authorized_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='payment_authorizations'
    )

    details_fingerprint = models.CharField(
        max_length=64,
        blank=True,
        help_text='SHA-256 fingerprint of payment details at authorization time.'
    )

    authorization_reference = models.CharField(
        max_length=100,
        blank=True,
        help_text='Reference from FirstDirect, if available.'
    )

    remarks = models.TextField(
        blank=True,
        help_text='Reason for rejection, return or additional remarks.'
    )

    recorded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['recorded_at']
        indexes = [
            models.Index(
                fields=['society', 'batch'],
                name='bank_auth_soc_batch_idx'
            ),
            models.Index(
                fields=['authorization_stage', 'decision'],
                name='bank_auth_stage_dec_idx'
            ),
        ]


    def clean(self):
        super().clean()

        # Ensure the payment batch belongs to the same society.
        if self.batch_id and self.society_id:
            if self.batch.society_id != self.society_id:
                raise ValidationError(
                    'The authorization and payment batch '
                    'must belong to the same society.'
                )

        if self.payment_instruction_id:
            instruction = self.payment_instruction

            # Ensure the payment instruction belongs to this society.
            if instruction.society_id != self.society_id:
                raise ValidationError(
                    'The payment instruction must belong to this society.'
                )

            # Ensure the instruction belongs to this batch.
            if instruction.batch_id != self.batch_id:
                raise ValidationError(
                    'The payment instruction must belong to this batch.'
                )

            # Every successful authorization must have a fingerprint.
            if (
                self.decision == self.Decision.AUTHORIZED
                and not self.details_fingerprint
            ):
                raise ValidationError(
                    'An authorization must record the payment details fingerprint.'
                )

            # Validate the President's final authorization.
            if (
                self.authorization_stage
                == self.AuthorizationStage.PRESIDENT
                and self.decision == self.Decision.AUTHORIZED
            ):
                secretary_approval = (
                    PaymentAuthorization.objects
                    .filter(
                        payment_instruction=instruction,
                        authorization_stage=(
                            self.AuthorizationStage.SECRETARY
                        ),
                    )
                    .order_by('-recorded_at', '-pk')
                    .first()
                )

                if not secretary_approval:
                    raise ValidationError(
                        'Secretary authorization is required before '
                        'President authorization.'
                    )

                if (
                    secretary_approval.decision
                    != self.Decision.AUTHORIZED
                ):
                    raise ValidationError(
                        'The latest Secretary decision is not an authorization.'
                    )

                if (
                    secretary_approval.details_fingerprint
                    != self.details_fingerprint
                ):
                    raise ValidationError(
                        'Secretary authorization does not match '
                        'the current payment details.'
                    )

                if (
                    secretary_approval.authorized_by_id
                    == self.authorized_by_id
                ):
                    raise ValidationError(
                        'The Secretary and President authorizations '
                        'must be performed by different users.'
                    )

        # Rejections and returns must include a reason.
        if (
            self.decision in [
                self.Decision.REJECTED,
                self.Decision.RETURNED
            ]
            and not self.remarks.strip()
        ):
            raise ValidationError(
                'A reason is required when a payment is rejected or returned.'
            )

    def __str__(self):
        reference = (
            self.payment_instruction_id
            if self.payment_instruction_id
            else self.batch.batch_reference
        )

        return (
            f'{reference} - '
            f'{self.get_authorization_stage_display()} - '
            f'{self.decision}'
        )


class BankTransaction(models.Model):
    class TransactionSource(models.TextChoices):
        USER = 'USER', 'User'
        BANK_INTEGRATION = 'BANK_INTEGRATION', 'Bank Integration'
        SYSTEM = 'SYSTEM', 'System'
    class TransactionStatus(models.TextChoices):
        PENDING = 'PENDING', 'Pending'
        SUCCESSFUL = 'SUCCESSFUL', 'Successful'
        FAILED = 'FAILED', 'Failed'
        REVERSED = 'REVERSED', 'Reversed'

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False
    )

    society = models.ForeignKey(
        'tenancy.Society',
        on_delete=models.PROTECT,
        related_name='bank_transactions'
    )

    payment_instruction = models.ForeignKey(
        PaymentInstruction,
        on_delete=models.PROTECT,
        related_name='bank_transactions'
    )

    bank_reference = models.CharField(
        max_length=100
    )

    amount = models.DecimalField(
        max_digits=18,
        decimal_places=2
    )

    transaction_status = models.CharField(
        max_length=20,
        choices=TransactionStatus.choices,
        default=TransactionStatus.PENDING
    )

    transaction_date = models.DateTimeField(
        null=True,
        blank=True
    )

    failure_reason = models.TextField(blank=True)

    bank_response = models.JSONField(
        default=dict,
        blank=True
    )
    source = models.CharField(
        max_length=30,
        choices=TransactionSource.choices,
        default=TransactionSource.USER
    )

    external_event_id = models.CharField(
        max_length=150,
        null=True,
        blank=True
    )
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='recorded_bank_transactions'
    )

    recorded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-recorded_at']
        constraints = [
            models.UniqueConstraint(
                fields=['society', 'bank_reference'],
                name='unique_bank_reference_per_society'
            ),
            models.CheckConstraint(
                condition=Q(amount__gt=0),
                name='bank_transaction_amount_positive'
            ),
            models.CheckConstraint(
                condition=(
                    Q(source='USER', recorded_by__isnull=False)
                    | Q(
                        source__in=['BANK_INTEGRATION', 'SYSTEM'],
                        recorded_by__isnull=True
                    )
                ),
                name='bank_transaction_source_actor_consistency'
            ),
            models.CheckConstraint(
                condition=(
                    ~Q(source='BANK_INTEGRATION')
                    | (
                        Q(external_event_id__isnull=False)
                        & ~Q(external_event_id='')
                    )
                ),
                name='bank_integration_event_id_required'
            ),
            models.UniqueConstraint(
                fields=['external_event_id'],
                condition=Q(external_event_id__isnull=False),
                name='unique_bank_external_event_id'
            )
        ]

    def clean(self):
        super().clean()

        if self.payment_instruction_id and self.society_id:
            if self.payment_instruction.society_id != self.society_id:
                raise ValidationError(
                    'The bank transaction and payment instruction '
                    'must belong to the same society.'
                )

        if self.source == self.TransactionSource.USER:
            if not self.recorded_by_id:
                raise ValidationError({
                    'recorded_by': 'User-recorded transactions must identify the user.'
                })

        elif self.source in (
            self.TransactionSource.BANK_INTEGRATION,
            self.TransactionSource.SYSTEM,
        ):
            if self.recorded_by_id:
                raise ValidationError({
                    'recorded_by': 'Automated transactions must not identify a human recorder.'
                })

        if self.source == self.TransactionSource.BANK_INTEGRATION:
            if not self.external_event_id:
                raise ValidationError({
                    'external_event_id': 'Bank integration transactions must have an external event ID.'
                })

    def __str__(self):
        return (
            f'{self.bank_reference} - '
            f'{self.amount} - {self.transaction_status}'
        )


class BankTransactionStatusHistory(models.Model):
    class TransactionSource(models.TextChoices):
        USER = 'USER', 'User'
        BANK_INTEGRATION = 'BANK_INTEGRATION', 'Bank Integration'
        SYSTEM = 'SYSTEM', 'System'

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )

    society = models.ForeignKey(
        'tenancy.Society',
        on_delete=models.PROTECT,
        related_name='bank_transaction_status_history',
    )

    bank_transaction = models.ForeignKey(
        'banking.BankTransaction',
        on_delete=models.PROTECT,
        related_name='status_history',
    )

    previous_status = models.CharField(
        max_length=20,
        choices=BankTransaction.TransactionStatus.choices,
        blank=True,
        default='',
    )

    new_status = models.CharField(
        max_length=20,
        choices=BankTransaction.TransactionStatus.choices,
    )

    source = models.CharField(
        max_length=30,
        choices=TransactionSource.choices,
    )

    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='bank_transaction_status_changes',
    )

    reason = models.TextField(blank=True)

    recorded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['recorded_at']
        indexes = [
            models.Index(
                fields=['bank_transaction', 'recorded_at'],
                name='bank_txn_status_hist_idx',
            ),
            models.Index(
                fields=['society', 'recorded_at'],
                name='bank_txn_society_hist_idx',
            ),
        ]

    def clean(self):
        super().clean()

        if self.bank_transaction_id and self.society_id:
            if self.bank_transaction.society_id != self.society_id:
                raise ValidationError(
                    "The status history and bank transaction "
                    "must belong to the same society."
                )

        if (
            self.source == self.TransactionSource.USER
            and not self.recorded_by_id
        ):
            raise ValidationError(
                "User-generated status changes must identify the actor."
            )

        if (
            self.source in (
                self.TransactionSource.BANK_INTEGRATION,
                self.TransactionSource.SYSTEM,
            )
            and self.recorded_by_id
        ):
            raise ValidationError(
                "Automated status changes must not identify a human actor."
            )

    def save(self, *args, **kwargs):
        if self.pk and type(self).objects.filter(pk=self.pk).exists():
            raise ValidationError(
                "Transaction status history records cannot be modified."
            )
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError(
            "Transaction status history records cannot be deleted."
        )


class BankStatementImport(models.Model):

    class ImportStatus(models.TextChoices):
        PROCESSING = 'PROCESSING', 'Processing'
        COMPLETED = 'COMPLETED', 'Completed'
        FAILED = 'FAILED', 'Failed'

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False
    )

    society = models.ForeignKey(
        'tenancy.Society',
        on_delete=models.PROTECT,
        related_name='bank_statement_imports'
    )

    bank_account = models.ForeignKey(
        BankAccount,
        on_delete=models.PROTECT,
        related_name='statement_imports'
    )

    original_file_name = models.CharField(max_length=255)
    file_sha256 = models.CharField(max_length=64)

    period_start = models.DateField()
    period_end = models.DateField()

    import_status = models.CharField(
        max_length=20,
        choices=ImportStatus.choices,
        default=ImportStatus.PROCESSING
    )

    total_lines = models.PositiveIntegerField(default=0)
    imported_lines = models.PositiveIntegerField(default=0)
    rejected_lines = models.PositiveIntegerField(default=0)

    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='uploaded_bank_statements'
    )

    created_at = models.DateTimeField(auto_now_add=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']
        constraints = [
            models.UniqueConstraint(
                fields=['bank_account', 'file_sha256'],
                condition=Q(import_status__in=['PROCESSING', 'COMPLETED']),
                name='unique_bank_statement_file_hash'
            ),
            models.CheckConstraint(
                condition=Q(period_end__gte=models.F('period_start')),
                name='bank_statement_valid_period'
            ),
            models.CheckConstraint(
                condition=Q(imported_lines__lte=models.F('total_lines')),
                name='bank_statement_imported_lines_lte_total'
            ),
        ]
        indexes = [
            models.Index(
                fields=['society', 'import_status'],
                name='bank_stmt_soc_status_idx'
            )
        ]

    def clean(self):
        super().clean()

        if self.bank_account_id and self.society_id:
            if self.bank_account.society_id != self.society_id:
                raise ValidationError(
                    'The statement bank account must belong to this society.'
                )

        if self.period_start and self.period_end:
            if self.period_end < self.period_start:
                raise ValidationError(
                    'The statement period end cannot precede its start.'
                )

        if self.file_sha256:
            if len(self.file_sha256) != 64:
                raise ValidationError(
                    'The statement file hash must be a SHA-256 hexadecimal digest.'
                )
            try:
                int(self.file_sha256, 16)
            except ValueError:
                raise ValidationError(
                    'The statement file hash must contain hexadecimal characters only.'
                )

    def __str__(self):
        return (
            f'{self.bank_account.bank_name} - '
            f'{self.original_file_name} ({self.import_status})'
        )


class BankStatementLine(models.Model):

    class MatchingStatus(models.TextChoices):
        UNMATCHED = 'UNMATCHED', 'Unmatched'
        MATCHED = 'MATCHED', 'Matched'
        DISCREPANCY = 'DISCREPANCY', 'Discrepancy Found'

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False
    )

    statement_import = models.ForeignKey(
        BankStatementImport,
        on_delete=models.PROTECT,
        related_name='statement_lines'
    )

    row_number = models.PositiveIntegerField()

    transaction_reference = models.CharField(
        max_length=150,
        blank=True
    )

    transaction_date = models.DateField()

    debit_amount = models.DecimalField(
        max_digits=18,
        decimal_places=2,
        null=True,
        blank=True
    )

    credit_amount = models.DecimalField(
        max_digits=18,
        decimal_places=2,
        null=True,
        blank=True
    )

    narration = models.TextField(blank=True)

    raw_data = models.JSONField(default=dict, blank=True)

    matching_status = models.CharField(
        max_length=20,
        choices=MatchingStatus.choices,
        default=MatchingStatus.UNMATCHED
    )

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['row_number']
        constraints = [
            models.UniqueConstraint(
                fields=['statement_import', 'row_number'],
                name='unique_bank_statement_row'
            ),
            models.CheckConstraint(
                condition=(
                    Q(
                        debit_amount__isnull=False,
                        credit_amount__isnull=True,
                        debit_amount__gt=0
                    )
                    | Q(
                        debit_amount__isnull=True,
                        credit_amount__isnull=False,
                        credit_amount__gt=0
                    )
                ),
                name='bank_statement_line_one_positive_direction'
            )
        ]
        indexes = [
            models.Index(
                fields=['statement_import', 'matching_status'],
                name='bank_stmt_line_match_idx'
            )
        ]

    def clean(self):
        super().clean()

        if self.statement_import_id and self.transaction_date:
            statement = self.statement_import
            if (
                statement.period_start
                and statement.period_end
                and not (
                    statement.period_start
                    <= self.transaction_date
                    <= statement.period_end
                )
            ):
                raise ValidationError(
                    'The statement line date must fall within the import period.'
                )

    @property
    def amount(self):
        return self.debit_amount if self.debit_amount is not None else self.credit_amount

    @property
    def direction(self):
        return 'DEBIT' if self.debit_amount is not None else 'CREDIT'

    def __str__(self):
        return (
            f'{self.statement_import.original_file_name} - '
            f'Row {self.row_number} ({self.matching_status})'
        )


class PaymentReconciliation(models.Model):

    class ReconciliationStatus(models.TextChoices):
        PENDING = 'PENDING', 'Pending Reconciliation'
        MATCHED = 'MATCHED', 'Matched'
        DISCREPANCY = 'DISCREPANCY', 'Discrepancy Found'
        UNMATCHED = 'UNMATCHED', 'Unmatched'

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False
    )

    society = models.ForeignKey(
        'tenancy.Society',
        on_delete=models.PROTECT,
        related_name='payment_reconciliations'
    )

    bank_transaction = models.OneToOneField(
        BankTransaction,
        on_delete=models.PROTECT,
        related_name='reconciliation',
        null=True,
        blank=True
    )

    statement_line = models.OneToOneField(
        BankStatementLine,
        on_delete=models.PROTECT,
        related_name='reconciliation',
        null=True,
        blank=True
    )

    statement_reference = models.CharField(
        max_length=100,
        blank=True
    )

    statement_amount = models.DecimalField(
        max_digits=18,
        decimal_places=2,
        null=True,
        blank=True
    )

    statement_date = models.DateField(
        null=True,
        blank=True
    )

    reconciliation_status = models.CharField(
        max_length=20,
        choices=ReconciliationStatus.choices,
        default=ReconciliationStatus.PENDING
    )

    notes = models.TextField(blank=True)

    reconciled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='payment_reconciliations'
    )

    reconciled_at = models.DateTimeField(
        null=True,
        blank=True
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']
        constraints = [
            models.CheckConstraint(
                condition=(
                    Q(bank_transaction__isnull=False)
                    | Q(statement_line__isnull=False)
                ),
                name='bank_recon_at_least_one_side'
            ),
            models.CheckConstraint(
                condition=(
                    ~Q(reconciliation_status='MATCHED')
                    | (
                        Q(bank_transaction__isnull=False)
                        & Q(statement_line__isnull=False)
                    )
                ),
                name='bank_recon_matched_requires_both_sides'
            ),
        ]
        indexes = [
            models.Index(
                fields=['society', 'reconciliation_status'],
                name='bank_recon_soc_status_idx'
            )
        ]

    def clean(self):
        super().clean()

        if (
            self.bank_transaction_id
            and self.bank_transaction.society_id != self.society_id
        ):
            raise ValidationError(
                'The reconciliation and bank transaction '
                'must belong to the same society.'
            )

        if self.statement_line_id:
            statement = self.statement_line.statement_import

            if statement.society_id != self.society_id:
                raise ValidationError(
                    'The reconciliation and statement line '
                    'must belong to the same society.'
                )

            if self.statement_reference and (
                self.statement_reference
                != self.statement_line.transaction_reference
            ):
                raise ValidationError(
                    'The statement reference does not match the statement line.'
                )

            if self.statement_date and (
                self.statement_date
                != self.statement_line.transaction_date
            ):
                raise ValidationError(
                    'The statement date does not match the statement line.'
                )

            if self.statement_amount is not None and (
                self.statement_amount != self.statement_line.amount
            ):
                raise ValidationError(
                    'The statement amount does not match the statement line.'
                )

        if (
            self.reconciliation_status
            == self.ReconciliationStatus.MATCHED
        ):
            if not self.bank_transaction_id or not self.statement_line_id:
                raise ValidationError(
                    'A matched reconciliation requires both a bank transaction '
                    'and a statement line.'
                )

            if self.statement_line.debit_amount is None:
                raise ValidationError(
                    'An outgoing payment can only match a bank statement debit.'
                )

            if (
                self.statement_line.debit_amount
                != self.bank_transaction.amount
            ):
                raise ValidationError(
                    'The statement debit amount must equal the bank transaction amount.'
                )

            transaction_account_id = (
                self.bank_transaction.payment_instruction
                .batch.debit_account_id
            )

            if (
                self.statement_line.statement_import.bank_account_id
                != transaction_account_id
            ):
                raise ValidationError(
                    'The statement line and bank transaction must use the same bank account.'
                )

            if self.statement_amount is not None and (
                self.statement_amount != self.bank_transaction.amount
            ):
                raise ValidationError(
                    'The statement amount must equal the bank transaction amount.'
                )

    def __str__(self):
        reference = (
            self.bank_transaction.bank_reference
            if self.bank_transaction_id
            else (
                self.statement_line.transaction_reference
                if self.statement_line_id
                else str(self.id)
            )
        )
        return f'{reference} - {self.reconciliation_status}'
