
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
        max_length=100,
        unique=True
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
        related_name='reconciliation'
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
        indexes = [
            models.Index(
                fields=['society', 'reconciliation_status'],
                name='bank_recon_soc_status_idx'
            )
        ]

    def clean(self):
        super().clean()

        if self.bank_transaction_id and self.society_id:
            if self.bank_transaction.society_id != self.society_id:
                raise ValidationError(
                    'The reconciliation and bank transaction '
                    'must belong to the same society.'
                )

            if (
                self.reconciliation_status
                == self.ReconciliationStatus.MATCHED
            ):
                if self.statement_amount is None:
                    raise ValidationError(
                        'A statement amount is required for a matched transaction.'
                    )

                if self.statement_amount != self.bank_transaction.amount:
                    raise ValidationError(
                        'The statement amount must equal the bank transaction amount.'
                    )

    def __str__(self):
        return (
            f'{self.bank_transaction.bank_reference} - '
            f'{self.reconciliation_status}'
        )
