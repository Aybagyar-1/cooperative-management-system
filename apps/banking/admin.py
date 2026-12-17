
from django.contrib import admin

from .models import (
    BankAccount,
    BeneficiaryAccount,
    PaymentBatch,
    PaymentInstruction,
    PaymentAuthorization,
    BankTransaction,
    PaymentReconciliation,
    BankStatementImport,
    BankStatementLine,
)


@admin.register(BankAccount)
class BankAccountAdmin(admin.ModelAdmin):
    list_display = (
        'bank_name',
        'account_name',
        'account_number',
        'society',
        'currency',
        'is_default',
        'is_active',
    )

    list_filter = (
        'society',
        'bank_name',
        'currency',
        'is_default',
        'is_active',
    )

    search_fields = (
        'bank_name',
        'account_name',
        'account_number',
        'society__name',
    )

    readonly_fields = (
        'id',
        'created_at',
        'updated_at',
    )


@admin.register(BeneficiaryAccount)
class BeneficiaryAccountAdmin(admin.ModelAdmin):
    list_display = (
        'beneficiary_name',
        'bank_name',
        'account_number',
        'society',
        'is_active',
    )

    list_filter = (
        'society',
        'bank_name',
        'is_active',
    )

    search_fields = (
        'beneficiary_name',
        'account_number',
        'bank_name',
        'society__name',
    )

    readonly_fields = (
        'id',
        'created_at',
        'updated_at',
    )


@admin.register(PaymentBatch)
class PaymentBatchAdmin(admin.ModelAdmin):
    list_display = (
        'batch_reference',
        'society',
        'payment_mode',
        'debit_account',
        'status',
        'created_by',
        'created_at',
    )

    list_filter = (
        'society',
        'payment_mode',
        'status',
        'created_at',
    )

    search_fields = (
        'batch_reference',
        'society__name',
    )

    readonly_fields = (
        'id',
        'created_at',
        'updated_at',
    )


@admin.register(PaymentInstruction)
class PaymentInstructionAdmin(admin.ModelAdmin):
    list_display = (
        'beneficiary_name',
        'amount',
        'payment_purpose',
        'society',
        'batch',
        'status',
        'bank_reference',
        'created_at',
    )

    list_filter = (
        'society',
        'payment_purpose',
        'status',
        'created_at',
    )

    search_fields = (
        'beneficiary_name',
        'credit_account_number',
        'bank_reference',
        'narration',
        'source_reference',
        'batch__batch_reference',
    )

    readonly_fields = (
        'id',
        'created_at',
        'updated_at',
    )

    list_select_related = (
        'society',
        'batch',
        'beneficiary',
    )


@admin.register(PaymentAuthorization)
class PaymentAuthorizationAdmin(admin.ModelAdmin):
    list_display = (
        'payment_instruction',
        'batch',
        'society',
        'authorization_stage',
        'decision',
        'authorized_by',
        'recorded_at',
    )

    list_filter = (
        'society',
        'authorization_stage',
        'decision',
        'recorded_at',
    )

    search_fields = (
        'batch__batch_reference',
        'payment_instruction__beneficiary_name',
        'payment_instruction__credit_account_number',
        'authorized_by__username',
        'authorization_reference',
        'remarks',
    )

    readonly_fields = (
        'id',
        'details_fingerprint',
        'recorded_at',
    )

    list_select_related = (
        'society',
        'batch',
        'payment_instruction',
        'authorized_by',
    )


@admin.register(BankTransaction)
class BankTransactionAdmin(admin.ModelAdmin):
    list_display = (
        'bank_reference',
        'society',
        'payment_instruction',
        'amount',
        'transaction_status',
        'transaction_date',
        'recorded_by',
    )

    list_filter = (
        'society',
        'transaction_status',
        'transaction_date',
    )

    search_fields = (
        'bank_reference',
        'payment_instruction__beneficiary_name',
        'payment_instruction__credit_account_number',
        'society__name',
    )

    readonly_fields = (
        'id',
        'recorded_at',
    )

    list_select_related = (
        'society',
        'payment_instruction',
        'recorded_by',
    )


@admin.register(PaymentReconciliation)
class PaymentReconciliationAdmin(admin.ModelAdmin):
    list_display = (
        'bank_transaction',
        'society',
        'statement_reference',
        'statement_amount',
        'reconciliation_status',
        'reconciled_by',
        'reconciled_at',
    )

    list_filter = (
        'society',
        'reconciliation_status',
        'statement_date',
    )

    search_fields = (
        'statement_reference',
        'bank_transaction__bank_reference',
        'society__name',
    )

    readonly_fields = (
        'id',
        'created_at',
        'updated_at',
    )

    list_select_related = (
        'society',
        'bank_transaction',
        'reconciled_by',
    )


    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(BankStatementImport)
class BankStatementImportAdmin(admin.ModelAdmin):
    list_display = (
        'original_file_name',
        'society',
        'bank_account',
        'period_start',
        'period_end',
        'import_status',
        'total_lines',
        'imported_lines',
        'rejected_lines',
        'uploaded_by',
        'created_at',
    )
    list_filter = ('society', 'import_status', 'period_start')
    search_fields = ('original_file_name', 'file_sha256', 'society__name')
    readonly_fields = tuple(field.name for field in BankStatementImport._meta.fields)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(BankStatementLine)
class BankStatementLineAdmin(admin.ModelAdmin):
    list_display = (
        'statement_import',
        'row_number',
        'transaction_reference',
        'transaction_date',
        'debit_amount',
        'credit_amount',
        'matching_status',
    )
    list_filter = ('matching_status', 'transaction_date')
    search_fields = (
        'transaction_reference',
        'narration',
        'statement_import__original_file_name',
    )
    readonly_fields = tuple(field.name for field in BankStatementLine._meta.fields)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
