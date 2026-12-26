
import csv
import hashlib
import io
import re
from datetime import datetime
from zoneinfo import ZoneInfo
from decimal import Decimal, InvalidOperation

from django.core.exceptions import ValidationError, PermissionDenied
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.audit.models import AuditEvent
from apps.audit.services import record_audit_event

from apps.accounts.services import require_society_permission
from apps.banking.models import (
    BankAccount,
    BeneficiaryAccount,
    PaymentBatch,
    PaymentInstruction,
    PaymentAuthorization,
    BankTransaction,
    BankTransactionStatusHistory,
    PaymentReconciliation,
    BankStatementImport,
    BankStatementLine,
)

def validate_payment_instruction(user, society, instruction):
    """
    Validate a payment instruction before authorization.
    This function does not authorize or execute payment.
    """

    require_society_permission(
        user,
        society,
        "banking.prepare_payment",
    )

    if instruction.society_id != society.id:
        raise ValidationError(
            "Payment instruction does not belong to this society."
        )

    if instruction.batch.society_id != society.id:
        raise ValidationError(
            "Payment batch does not belong to this society."
        )

    if not instruction.batch.debit_account.is_active:
        raise ValidationError(
            "The society's debit bank account is inactive."
        )

    if not instruction.beneficiary.is_active:
        raise ValidationError(
            "The beneficiary account is inactive."
        )

    if instruction.amount <= 0:
        raise ValidationError(
            "Payment amount must be greater than zero."
        )

    if not instruction.narration.strip():
        raise ValidationError(
            "Payment narration must be entered manually."
        )

    instruction.full_clean()

    return True

@transaction.atomic
def prepare_payment_instruction(user, society, instruction):
    """
    Prepare a payment instruction.
    Preparation does not constitute bank authorization.
    """

    require_society_permission(
        user,
        society,
        "banking.prepare_payment",
    )

    instruction = (
        PaymentInstruction.objects
        .select_for_update()
        .select_related(
            "society",
            "batch",
            "batch__debit_account",
            "beneficiary",
        )
        .get(pk=instruction.pk)
    )

    if instruction.society_id != society.id:
        raise ValidationError(
            "Payment instruction belongs to another society."
        )

    if instruction.status != PaymentInstruction.Status.PENDING:
        raise ValidationError(
            "Only pending payment instructions can be prepared."
        )

    validate_payment_instruction(user, society, instruction)

    instruction.prepared_by = user
    instruction.status = PaymentInstruction.Status.PENDING_SECRETARY

    instruction.save(
        update_fields=[
            "prepared_by",
            "status",
            "updated_at",
        ]
    )

    record_audit_event(
        event_type="PAYMENT_PREPARED",
        source=AuditEvent.EventSource.USER,
        object_type="PaymentInstruction",
        object_id=instruction.pk,
        society=society,
        actor=user,
        details={
            "batch_reference": instruction.batch.batch_reference,
            "amount": str(instruction.amount),
            "currency": "NGN",
            "status": instruction.status,
        },
    )

    return instruction
@transaction.atomic
def authorize_payment_by_secretary(user, society, instruction_id, remarks=""):
    """
    First-stage payment authorization by the Secretary.
    This does not release funds to the bank.
    """

    require_society_permission(
        user,
        society,
        "banking.authorize_secretary",
    )

    instruction = (
        PaymentInstruction.objects
        .select_for_update(of=("self",))
        .select_related(
            "society",
            "batch",
            "batch__debit_account",
            "beneficiary",
            "prepared_by",
        )
        .get(pk=instruction_id, society=society)
    )

    if instruction.status != PaymentInstruction.Status.PENDING_SECRETARY:
        raise ValidationError(
            "This payment is not awaiting Secretary authorization."
        )

    if not instruction.prepared_by_id:
        raise ValidationError(
            "The payment has no recorded preparer."
        )

    if instruction.prepared_by_id == user.id:
        raise PermissionDenied(
            "The payment preparer cannot authorize their own payment."
        )

    if not instruction.batch.debit_account.is_active:
        raise ValidationError(
            "The debit bank account is inactive."
        )

    if not instruction.beneficiary.is_active:
        raise ValidationError(
            "The beneficiary account is inactive."
        )

    instruction.full_clean()

    fingerprint = instruction.details_fingerprint()

    # Retrieve the latest Secretary decision for this payment.
    previous_decision = (
        PaymentAuthorization.objects
        .filter(
            payment_instruction=instruction,
            authorization_stage=(
                PaymentAuthorization.AuthorizationStage.SECRETARY
            ),
        )
        .order_by("-recorded_at", "-pk")
        .first()
    )

    # Do not allow duplicate authorization of the same active approval.
    if (
        previous_decision
        and previous_decision.decision
        == PaymentAuthorization.Decision.AUTHORIZED
        and previous_decision.details_fingerprint == fingerprint
    ):
        raise ValidationError(
            "This payment has already received Secretary authorization."
        )

    authorization = PaymentAuthorization(
        society=society,
        batch=instruction.batch,
        payment_instruction=instruction,
        authorization_stage=(
            PaymentAuthorization.AuthorizationStage.SECRETARY
        ),
        decision=PaymentAuthorization.Decision.AUTHORIZED,
        authorized_by=user,
        details_fingerprint=fingerprint,
        remarks=remarks,
    )

    authorization.full_clean()
    authorization.save()

    instruction.status = PaymentInstruction.Status.PENDING_PRESIDENT
    instruction.save(update_fields=["status", "updated_at"])

    record_audit_event(
        event_type="PAYMENT_SECRETARY_AUTHORIZED",
        source=AuditEvent.EventSource.USER,
        object_type="PaymentInstruction",
        object_id=instruction.pk,
        society=society,
        actor=user,
        details={
            "authorization_id": str(authorization.pk),
            "amount": str(instruction.amount),
            "currency": "NGN",
            "status": instruction.status,
        },
    )

    return authorization

@transaction.atomic
def return_payment_by_secretary(user, society, instruction_id, remarks=""):
    """
    Return a payment to the Treasurer for correction.
    A reason is mandatory.
    """

    require_society_permission(
        user,
        society,
        "banking.authorize_secretary",
    )

    if not remarks or not remarks.strip():
        raise ValidationError(
            "A reason is required when returning a payment."
        )

    instruction = (
        PaymentInstruction.objects
        .select_for_update(of=("self",))
        .select_related(
            "society",
            "batch",
            "batch__debit_account",
            "beneficiary",
            "prepared_by",
        )
        .get(pk=instruction_id, society=society)
    )

    if instruction.status != PaymentInstruction.Status.PENDING_SECRETARY:
        raise ValidationError(
            "Only payments awaiting Secretary authorization can be returned."
        )

    if not instruction.prepared_by_id:
        raise ValidationError(
            "The payment has no recorded preparer."
        )

    if instruction.prepared_by_id == user.id:
        raise PermissionDenied(
            "The payment preparer cannot return their own payment."
        )

    instruction.full_clean()

    authorization = PaymentAuthorization(
        society=society,
        batch=instruction.batch,
        payment_instruction=instruction,
        authorization_stage=(
            PaymentAuthorization.AuthorizationStage.SECRETARY
        ),
        decision=PaymentAuthorization.Decision.RETURNED,
        authorized_by=user,
        details_fingerprint=instruction.details_fingerprint(),
        remarks=remarks.strip(),
    )

    authorization.full_clean()
    authorization.save()

    instruction.status = PaymentInstruction.Status.RETURNED
    instruction.save(update_fields=["status", "updated_at"])

    record_audit_event(
        event_type="PAYMENT_RETURNED_BY_SECRETARY",
        source=AuditEvent.EventSource.USER,
        object_type="PaymentInstruction",
        object_id=instruction.pk,
        society=society,
        actor=user,
        details={
            "authorization_id": str(authorization.pk),
            "reason": remarks.strip(),
            "status": instruction.status,
        },
    )

    return authorization


@transaction.atomic
def resubmit_returned_payment_instruction(
    user,
    society,
    instruction_id,
    beneficiary_id,
    payment_purpose,
    source_reference,
    narration,
    amount,
):
    """
    Allow the Treasurer to correct and resubmit a returned payment.
    Previous authorization records are preserved.
    """

    require_society_permission(
        user,
        society,
        "banking.prepare_payment",
    )

    instruction = (
        PaymentInstruction.objects
        .select_for_update()
        .select_related(
            "society",
            "batch",
            "batch__debit_account",
        )
        .get(pk=instruction_id, society=society)
    )

    if instruction.status != PaymentInstruction.Status.RETURNED:
        raise ValidationError(
            "Only returned payments can be resubmitted."
        )

    beneficiary = (
        BeneficiaryAccount.objects
        .select_for_update()
        .get(
            pk=beneficiary_id,
            society=society,
            is_active=True,
        )
    )

    if not instruction.batch.debit_account.is_active:
        raise ValidationError(
            "The debit bank account is inactive."
        )

    # Update the corrected payment details.
    instruction.beneficiary = beneficiary
    instruction.payment_purpose = payment_purpose
    instruction.source_reference = source_reference or ""
    instruction.credit_account_number = beneficiary.account_number
    instruction.credit_bank_code = beneficiary.bank_code
    instruction.beneficiary_name = beneficiary.beneficiary_name
    instruction.narration = narration
    instruction.amount = amount

    # Record the Treasurer responsible for resubmission.
    instruction.prepared_by = user

    # Validate all corrected payment details.
    validate_payment_instruction(user, society, instruction)

    # Restart the authorization process.
    instruction.status = PaymentInstruction.Status.PENDING_SECRETARY

    instruction.save(
        update_fields=[
            "beneficiary",
            "payment_purpose",
            "source_reference",
            "credit_account_number",
            "credit_bank_code",
            "beneficiary_name",
            "narration",
            "amount",
            "prepared_by",
            "status",
            "updated_at",
        ]
    )

    record_audit_event(
        event_type="PAYMENT_RESUBMITTED_BY_TREASURER",
        source=AuditEvent.EventSource.USER,
        object_type="PaymentInstruction",
        object_id=instruction.pk,
        society=society,
        actor=user,
        details={
            "batch_reference": instruction.batch.batch_reference,
            "amount": str(instruction.amount),
            "currency": "NGN",
            "status": instruction.status,
        },
    )

    return instruction

@transaction.atomic
def authorize_payment_by_president(user, society, instruction_id, remarks=""):
    """
    Final bank authorization by the President.
    This records approval but does not execute the bank transfer.
    """

    require_society_permission(
        user,
        society,
        "banking.authorize_president",
    )

    instruction = (
        PaymentInstruction.objects
        .select_for_update(of=("self",))
        .select_related(
            "society",
            "batch",
            "batch__debit_account",
            "beneficiary",
            "prepared_by",
        )
        .get(pk=instruction_id, society=society)
    )

    if instruction.status != PaymentInstruction.Status.PENDING_PRESIDENT:
        raise ValidationError(
            "This payment is not awaiting President authorization."
        )

    if not instruction.prepared_by_id:
        raise ValidationError(
            "The payment has no recorded preparer."
        )

    if not instruction.batch.debit_account.is_active:
        raise ValidationError(
            "The debit bank account is inactive."
        )

    if not instruction.beneficiary.is_active:
        raise ValidationError(
            "The beneficiary account is inactive."
        )

    instruction.full_clean()

    fingerprint = instruction.details_fingerprint()

    # Get the latest Secretary decision.
    secretary_approval = (
        PaymentAuthorization.objects
        .filter(
            payment_instruction=instruction,
            authorization_stage=(
                PaymentAuthorization.AuthorizationStage.SECRETARY
            ),
        )
        .order_by("-recorded_at", "-pk")
        .first()
    )

    if not secretary_approval:
        raise ValidationError(
            "Secretary authorization is required before "
            "President authorization."
        )

    if (
        secretary_approval.decision
        != PaymentAuthorization.Decision.AUTHORIZED
    ):
        raise ValidationError(
            "The latest Secretary decision is not an authorization."
        )

    if secretary_approval.details_fingerprint != fingerprint:
        raise ValidationError(
            "Secretary authorization does not match "
            "the current payment details."
        )

    if secretary_approval.authorized_by_id == user.id:
        raise PermissionDenied(
            "The Secretary and President must be different users."
        )

    # Prevent duplicate President authorization.
    previous_president_approval = (
        PaymentAuthorization.objects
        .filter(
            payment_instruction=instruction,
            authorization_stage=(
                PaymentAuthorization.AuthorizationStage.PRESIDENT
            ),
            decision=PaymentAuthorization.Decision.AUTHORIZED,
            details_fingerprint=fingerprint,
        )
        .exists()
    )

    if previous_president_approval:
        raise ValidationError(
            "This payment has already received President authorization."
        )

    authorization = PaymentAuthorization(
        society=society,
        batch=instruction.batch,
        payment_instruction=instruction,
        authorization_stage=(
            PaymentAuthorization.AuthorizationStage.PRESIDENT
        ),
        decision=PaymentAuthorization.Decision.AUTHORIZED,
        authorized_by=user,
        details_fingerprint=fingerprint,
        remarks=remarks,
    )

    authorization.full_clean()
    authorization.save()

    instruction.status = PaymentInstruction.Status.PRESIDENT_AUTHORIZED
    instruction.save(update_fields=["status", "updated_at"])

    record_audit_event(
        event_type="PAYMENT_PRESIDENT_AUTHORIZED",
        source=AuditEvent.EventSource.USER,
        object_type="PaymentInstruction",
        object_id=instruction.pk,
        society=society,
        actor=user,
        details={
            "authorization_id": str(authorization.pk),
            "amount": str(instruction.amount),
            "currency": "NGN",
            "status": instruction.status,
        },
    )

    return authorization

@transaction.atomic
def submit_payment_to_bank(user, society, instruction_id, remarks=""):
    """
    Record manual submission of a President-authorized
    payment through the bank's approved channel.

    This function does not execute a bank transfer.
    """

    require_society_permission(
        user,
        society,
        "banking.submit_payment",
    )

    instruction = (
        PaymentInstruction.objects
        .select_for_update(of=("self",))
        .select_related(
            "society",
            "batch",
            "batch__debit_account",
            "beneficiary",
            "prepared_by",
        )
        .get(pk=instruction_id, society=society)
    )

    if instruction.status != PaymentInstruction.Status.PRESIDENT_AUTHORIZED:
        raise ValidationError(
            "Only President-authorized payments can be submitted."
        )

    if not instruction.batch.debit_account.is_active:
        raise ValidationError("The debit bank account is inactive.")

    if not instruction.beneficiary.is_active:
        raise ValidationError("The beneficiary account is inactive.")

    instruction.full_clean()

    fingerprint = instruction.details_fingerprint()

    secretary_approval = (
        PaymentAuthorization.objects
        .filter(
            payment_instruction=instruction,
            authorization_stage=(
                PaymentAuthorization.AuthorizationStage.SECRETARY
            ),
        )
        .order_by("-recorded_at", "-pk")
        .first()
    )

    president_approval = (
        PaymentAuthorization.objects
        .filter(
            payment_instruction=instruction,
            authorization_stage=(
                PaymentAuthorization.AuthorizationStage.PRESIDENT
            ),
        )
        .order_by("-recorded_at", "-pk")
        .first()
    )

    if not secretary_approval or not president_approval:
        raise ValidationError(
            "Both Secretary and President authorizations are required."
        )

    if (
        secretary_approval.decision
        != PaymentAuthorization.Decision.AUTHORIZED
        or president_approval.decision
        != PaymentAuthorization.Decision.AUTHORIZED
    ):
        raise ValidationError(
            "The latest approvals must both be authorizations."
        )

    if (
        secretary_approval.details_fingerprint != fingerprint
        or president_approval.details_fingerprint != fingerprint
    ):
        raise ValidationError(
            "The payment details do not match the approved details."
        )

    if (
        secretary_approval.authorized_by_id
        == president_approval.authorized_by_id
    ):
        raise PermissionDenied(
            "The Secretary and President must be different users."
        )

    if user.id in (
        secretary_approval.authorized_by_id,
        president_approval.authorized_by_id,
    ):
        raise PermissionDenied(
            "The approving officers cannot submit this payment."
        )

    instruction.status = PaymentInstruction.Status.SUBMITTED_TO_BANK
    instruction.save(update_fields=["status", "updated_at"])

    record_audit_event(
        event_type="PAYMENT_SUBMITTED_TO_BANK",
        source=AuditEvent.EventSource.USER,
        object_type="PaymentInstruction",
        object_id=instruction.pk,
        society=society,
        actor=user,
        details={
            "batch_reference": instruction.batch.batch_reference,
            "amount": str(instruction.amount),
            "currency": "NGN",
            "status": instruction.status,
            "remarks": remarks,
        },
    )

    return instruction
@transaction.atomic
def record_manual_bank_transaction(
    user,
    society,
    instruction_id,
    bank_reference,
    amount,
    transaction_status,
    transaction_date=None,
    failure_reason="",
):
    """
    Record a bank transaction manually using bank-confirmed information.
    """

    require_society_permission(
        user,
        society,
        "banking.record_bank_outcome",
    )

    instruction = (
        PaymentInstruction.objects
        .select_for_update()
        .select_related("society")
        .get(
            pk=instruction_id,
            society=society,
        )
    )

    if instruction.status not in (
        PaymentInstruction.Status.SUBMITTED_TO_BANK,
        PaymentInstruction.Status.BANK_PROCESSING,
    ):
        raise ValidationError(
            "Only payments submitted to the bank can be recorded."
        )

    if not bank_reference or not bank_reference.strip():
        raise ValidationError("A bank reference is required.")

    bank_reference = bank_reference.strip()

    if amount != instruction.amount:
        raise ValidationError(
            "The bank transaction amount must match the payment amount."
        )

    if transaction_status not in (
        BankTransaction.TransactionStatus.PENDING,
        BankTransaction.TransactionStatus.SUCCESSFUL,
        BankTransaction.TransactionStatus.FAILED,
    ):
        raise ValidationError(
            "Invalid transaction status for manual recording."
        )

    if (
        transaction_status == BankTransaction.TransactionStatus.FAILED
        and not failure_reason.strip()
    ):
        raise ValidationError(
            "A failure reason is required for failed transactions."
        )

    if BankTransaction.objects.filter(
        payment_instruction=instruction
    ).exists():
        raise ValidationError(
            "A bank transaction has already been recorded for this payment."
        )

    bank_transaction = BankTransaction(
        society=society,
        payment_instruction=instruction,
        bank_reference=bank_reference,
        amount=amount,
        transaction_status=transaction_status,
        transaction_date=transaction_date,
        failure_reason=failure_reason.strip(),
        source=BankTransaction.TransactionSource.USER,
        recorded_by=user,
    )

    bank_transaction.full_clean()
    bank_transaction.save()
    status_history = BankTransactionStatusHistory(
        society=society,
        bank_transaction=bank_transaction,
        previous_status="",
        new_status=transaction_status,
        source=BankTransactionStatusHistory.TransactionSource.USER,
        recorded_by=user,
        reason=(
            failure_reason.strip()
            if transaction_status == BankTransaction.TransactionStatus.FAILED
            else "Initial bank transaction status recorded manually."
        ),
    )

    status_history.full_clean()
    status_history.save()
    if transaction_status == BankTransaction.TransactionStatus.PENDING:
        instruction.status = PaymentInstruction.Status.BANK_PROCESSING
    elif transaction_status == BankTransaction.TransactionStatus.SUCCESSFUL:
        instruction.status = PaymentInstruction.Status.SUCCESSFUL
    else:
        instruction.status = PaymentInstruction.Status.FAILED

    instruction.bank_reference = bank_reference
    instruction.failure_reason = failure_reason.strip()
    instruction.save(
        update_fields=[
            "status",
            "bank_reference",
            "failure_reason",
            "updated_at",
        ]
    )

    record_audit_event(
        event_type="BANK_TRANSACTION_RECORDED_MANUALLY",
        source=AuditEvent.EventSource.USER,
        object_type="BankTransaction",
        object_id=bank_transaction.pk,
        society=society,
        actor=user,
        details={
            "payment_instruction_id": str(instruction.pk),
            "bank_reference": bank_reference,
            "amount": str(amount),
            "currency": "NGN",
            "transaction_status": transaction_status,
        },
    )

    if (
        transaction_status == BankTransaction.TransactionStatus.SUCCESSFUL
        and instruction.payment_purpose
        == PaymentInstruction.PaymentPurpose.LOAN_DISBURSEMENT
    ):
        from apps.accounting.services import (
            _post_loan_disbursement_accounting_transaction,
        )

        _post_loan_disbursement_accounting_transaction(
            user,
            society,
            bank_transaction,
        )

    return bank_transaction
@transaction.atomic
def update_manual_bank_transaction_status(
    user,
    society,
    bank_transaction_id,
    new_status,
    failure_reason="",
    transaction_date=None,
):
    """
    Update a pending bank transaction using bank-confirmed information.
    """

    require_society_permission(
        user,
        society,
        "banking.record_bank_outcome",
    )

    instruction_id = (
        BankTransaction.objects
        .filter(
            pk=bank_transaction_id,
            society=society,
        )
        .values_list("payment_instruction_id", flat=True)
        .get()
    )

    instruction = (
        PaymentInstruction.objects
        .select_for_update(of=("self",))
        .get(
            pk=instruction_id,
            society=society,
        )
    )

    bank_transaction = (
        BankTransaction.objects
        .select_for_update(of=("self",))
        .get(
            pk=bank_transaction_id,
            society=society,
            payment_instruction=instruction,
        )
    )

    if bank_transaction.source != BankTransaction.TransactionSource.USER:
        raise ValidationError(
            "This service only updates manually recorded bank transactions."
        )

    if (
        bank_transaction.transaction_status
        != BankTransaction.TransactionStatus.PENDING
    ):
        raise ValidationError(
            "Only pending bank transactions can be updated."
        )

    if new_status not in (
        BankTransaction.TransactionStatus.SUCCESSFUL,
        BankTransaction.TransactionStatus.FAILED,
    ):
        raise ValidationError(
            "Only SUCCESSFUL or FAILED status updates are permitted."
        )


    failure_reason = (failure_reason or "").strip()

    if (
        new_status == BankTransaction.TransactionStatus.FAILED
        and not failure_reason
    ):
        raise ValidationError(
            "A failure reason is required for failed transactions."
        )
    if bank_transaction.amount != instruction.amount:
        raise ValidationError(
            "The bank transaction amount no longer matches the payment amount."
        )

    if instruction.status != PaymentInstruction.Status.BANK_PROCESSING:
        raise ValidationError(
            "The payment instruction must be in bank processing status."
        )

    previous_status = bank_transaction.transaction_status

    bank_transaction.transaction_status = new_status

    if transaction_date is not None:
        bank_transaction.transaction_date = transaction_date

    bank_transaction.failure_reason = (
        failure_reason
        if new_status == BankTransaction.TransactionStatus.FAILED
        else ""
    )

    bank_transaction.full_clean()
    bank_transaction.save(
        update_fields=[
            "transaction_status",
            "transaction_date",
            "failure_reason",
        ]
    )

    status_history = BankTransactionStatusHistory(
        society=society,
        bank_transaction=bank_transaction,
        previous_status=previous_status,
        new_status=new_status,
        source=BankTransactionStatusHistory.TransactionSource.USER,
        recorded_by=user,
        reason=(
            failure_reason
            if new_status == BankTransaction.TransactionStatus.FAILED
            else "Bank transaction confirmed successful manually."
        ),
    )

    status_history.full_clean()
    status_history.save()

    instruction.status = (
        PaymentInstruction.Status.SUCCESSFUL
        if new_status == BankTransaction.TransactionStatus.SUCCESSFUL
        else PaymentInstruction.Status.FAILED
    )
    instruction.failure_reason = failure_reason
    instruction.save(
        update_fields=["status", "failure_reason", "updated_at"]
    )

    record_audit_event(
        event_type="BANK_TRANSACTION_STATUS_UPDATED_MANUALLY",
        source=AuditEvent.EventSource.USER,
        object_type="BankTransaction",
        object_id=bank_transaction.pk,
        society=society,
        actor=user,
        details={
            "payment_instruction_id": str(instruction.pk),
            "bank_reference": bank_transaction.bank_reference,
            "amount": str(bank_transaction.amount),
            "currency": "NGN",
            "previous_status": previous_status,
            "new_status": new_status,
        },
    )

    if (
        new_status == BankTransaction.TransactionStatus.SUCCESSFUL
        and instruction.payment_purpose
        == PaymentInstruction.PaymentPurpose.LOAN_DISBURSEMENT
    ):
        from apps.accounting.services import (
            _post_loan_disbursement_accounting_transaction,
        )

        _post_loan_disbursement_accounting_transaction(
            user,
            society,
            bank_transaction,
        )

    return bank_transaction


BANK_STATEMENT_MAX_FILE_SIZE = 10 * 1024 * 1024

BANK_STATEMENT_CSV_HEADERS = [
    "transaction_date",
    "transaction_reference",
    "debit_amount",
    "credit_amount",
    "narration",
]


def _read_bank_statement_file(uploaded_file):
    """Read the uploaded file and return its bytes, hash and safe filename."""

    if hasattr(uploaded_file, "seek"):
        uploaded_file.seek(0)

    file_size = getattr(uploaded_file, "size", None)

    if file_size is not None and file_size > BANK_STATEMENT_MAX_FILE_SIZE:
        raise ValidationError("The CSV file cannot exceed 10 MB.")

    file_content = uploaded_file.read(BANK_STATEMENT_MAX_FILE_SIZE + 1)

    if not isinstance(file_content, bytes):
        raise ValidationError("The uploaded statement must be a binary file.")

    if len(file_content) > BANK_STATEMENT_MAX_FILE_SIZE:
        raise ValidationError("The CSV file cannot exceed 10 MB.")

    file_hash = hashlib.sha256(file_content).hexdigest()

    original_file_name = getattr(uploaded_file, "name", "statement.csv")
    original_file_name = (
        str(original_file_name).replace("\\", "/").split("/")[-1]
    )
    original_file_name = original_file_name[:255] or "statement.csv"

    return file_content, file_hash, original_file_name


def _parse_bank_statement_csv(file_content, period_start, period_end):
    """Validate CSV bytes and return normalized statement rows."""

    if not file_content:
        raise ValidationError("The uploaded CSV file is empty.")

    try:
        text_content = file_content.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValidationError("The CSV file must use UTF-8 encoding.")

    try:
        reader = csv.DictReader(io.StringIO(text_content, newline=""))

        if reader.fieldnames != BANK_STATEMENT_CSV_HEADERS:
            raise ValidationError(
                "Invalid CSV headers. Expected exactly: "
                + ", ".join(BANK_STATEMENT_CSV_HEADERS)
            )

        parsed_rows = []

        for row_number, row in enumerate(reader, start=2):
            if None in row or any(value is None for value in row.values()):
                raise ValidationError(
                    f"CSV row {row_number} has missing or extra columns."
                )

            raw_data = {
                key: (value or "").strip()
                for key, value in row.items()
            }

            if not any(raw_data.values()):
                continue

            date_text = raw_data["transaction_date"]

            try:
                transaction_date = datetime.strptime(
                    date_text, "%Y-%m-%d"
                ).date()
            except ValueError:
                raise ValidationError(
                    f"CSV row {row_number} has an invalid date. "
                    "Use YYYY-MM-DD."
                )

            if transaction_date.isoformat() != date_text:
                raise ValidationError(
                    f"CSV row {row_number} has an invalid date. "
                    "Use YYYY-MM-DD."
                )

            if not period_start <= transaction_date <= period_end:
                raise ValidationError(
                    f"CSV row {row_number} has a date outside "
                    "the statement period."
                )

            reference = raw_data["transaction_reference"]

            if len(reference) > 150:
                raise ValidationError(
                    f"CSV row {row_number} transaction reference "
                    "cannot exceed 150 characters."
                )

            debit_text = raw_data["debit_amount"]
            credit_text = raw_data["credit_amount"]

            if bool(debit_text) == bool(credit_text):
                raise ValidationError(
                    f"CSV row {row_number} must contain exactly one "
                    "of debit_amount or credit_amount."
                )

            amount_text = debit_text or credit_text

            if not re.fullmatch(r"\d{1,16}\.\d{2}", amount_text):
                raise ValidationError(
                    f"CSV row {row_number} has an invalid amount. "
                    "Use a positive amount with exactly two decimal places."
                )

            try:
                amount = Decimal(amount_text)
            except InvalidOperation:
                raise ValidationError(
                    f"CSV row {row_number} has an invalid amount."
                )

            if amount <= 0:
                raise ValidationError(
                    f"CSV row {row_number} amount must be greater than zero."
                )

            parsed_rows.append({
                "row_number": row_number,
                "transaction_reference": reference,
                "transaction_date": transaction_date,
                "debit_amount": amount if debit_text else None,
                "credit_amount": amount if credit_text else None,
                "narration": raw_data["narration"],
                "raw_data": raw_data,
            })

        if not parsed_rows:
            raise ValidationError(
                "The CSV file contains no valid transaction rows."
            )

        return parsed_rows

    except csv.Error as exc:
        raise ValidationError(
            f"Unable to parse the CSV file: {exc}"
        ) from exc


def _fail_bank_statement_import(
    statement_import,
    user,
    society,
    reason,
    rejected_lines=0,
):
    """Mark an import as failed after rolling back its line transaction."""

    with transaction.atomic():
        statement_import.import_status = (
            BankStatementImport.ImportStatus.FAILED
        )
        statement_import.rejected_lines = rejected_lines
        statement_import.completed_at = timezone.now()

        statement_import.save(
            update_fields=[
                "import_status",
                "rejected_lines",
                "completed_at",
            ]
        )

        record_audit_event(
            event_type="BANK_STATEMENT_IMPORT_REJECTED",
            source=AuditEvent.EventSource.USER,
            object_type="BankStatementImport",
            object_id=str(statement_import.pk),
            society=society,
            actor=user,
            details={
                "reason": reason[:500],
                "file_sha256": statement_import.file_sha256,
                "rejected_lines": rejected_lines,
            },
        )


def import_bank_statement(
    user,
    society,
    bank_account,
    uploaded_file,
    period_start,
    period_end,
):
    """
    Import a validated CSV bank statement.

    Statement imports are read-only financial evidence. This service
    never creates or modifies BankTransaction records or payment statuses.
    """

    require_society_permission(
        user,
        society,
        "banking.reconcile",
    )

    if bank_account.society_id != society.id:
        raise ValidationError(
            "The bank account does not belong to this society."
        )

    try:
        bank_account = BankAccount.objects.get(pk=bank_account.pk)
    except BankAccount.DoesNotExist:
        raise ValidationError("The selected bank account does not exist.")

    if bank_account.society_id != society.id:
        raise ValidationError(
            "The bank account does not belong to this society."
        )

    if not bank_account.is_active:
        raise ValidationError(
            "An inactive bank account cannot receive statement imports."
        )

    if period_end < period_start:
        raise ValidationError(
            "The statement period end cannot precede its start."
        )

    try:
        file_content, file_hash, file_name = _read_bank_statement_file(
            uploaded_file
        )
    except ValidationError as exc:
        record_audit_event(
            event_type="BANK_STATEMENT_IMPORT_REJECTED",
            source=AuditEvent.EventSource.USER,
            object_type="BankAccount",
            object_id=str(bank_account.pk),
            society=society,
            actor=user,
            details={
                "reason": str(exc)[:500],
                "period_start": period_start.isoformat(),
                "period_end": period_end.isoformat(),
            },
        )
        raise

    duplicate_exists = BankStatementImport.objects.filter(
        bank_account=bank_account,
        file_sha256=file_hash,
        import_status__in=[
            BankStatementImport.ImportStatus.PROCESSING,
            BankStatementImport.ImportStatus.COMPLETED,
        ],
    ).exists()

    if duplicate_exists:
        record_audit_event(
            event_type="BANK_STATEMENT_IMPORT_REJECTED",
            source=AuditEvent.EventSource.USER,
            object_type="BankAccount",
            object_id=str(bank_account.pk),
            society=society,
            actor=user,
            details={
                "reason": "Duplicate statement file",
                "file_sha256": file_hash,
                "file_name": file_name,
            },
        )
        raise ValidationError(
            "This statement file has already been imported "
            "or is being processed."
        )

    statement_import = BankStatementImport(
        society=society,
        bank_account=bank_account,
        original_file_name=file_name,
        file_sha256=file_hash,
        period_start=period_start,
        period_end=period_end,
        import_status=BankStatementImport.ImportStatus.PROCESSING,
        total_lines=0,
        imported_lines=0,
        rejected_lines=0,
        uploaded_by=user,
    )

    try:
        with transaction.atomic():
            statement_import.full_clean()
            statement_import.save()
    except IntegrityError as exc:
        record_audit_event(
            event_type="BANK_STATEMENT_IMPORT_REJECTED",
            source=AuditEvent.EventSource.USER,
            object_type="BankAccount",
            object_id=str(bank_account.pk),
            society=society,
            actor=user,
            details={
                "reason": "Duplicate import detected during creation",
                "file_sha256": file_hash,
            },
        )
        raise ValidationError(
            "This statement file has already been imported "
            "or is being processed."
        ) from exc

    try:
        parsed_rows = _parse_bank_statement_csv(
            file_content,
            period_start,
            period_end,
        )

        with transaction.atomic():
            statement_import.total_lines = len(parsed_rows)
            statement_import.save(update_fields=["total_lines"])

            statement_lines = []

            for row in parsed_rows:
                line = BankStatementLine(
                    statement_import=statement_import,
                    **row,
                )
                line.full_clean()
                statement_lines.append(line)

            BankStatementLine.objects.bulk_create(
                statement_lines,
                batch_size=500,
            )

            statement_import.import_status = (
                BankStatementImport.ImportStatus.COMPLETED
            )
            statement_import.imported_lines = len(statement_lines)
            statement_import.completed_at = timezone.now()

            statement_import.save(
                update_fields=[
                    "import_status",
                    "imported_lines",
                    "completed_at",
                ]
            )

            record_audit_event(
                event_type="BANK_STATEMENT_IMPORTED",
                source=AuditEvent.EventSource.USER,
                object_type="BankStatementImport",
                object_id=str(statement_import.pk),
                society=society,
                actor=user,
                details={
                    "bank_account_id": str(bank_account.pk),
                    "file_name": file_name,
                    "file_sha256": file_hash,
                    "period_start": period_start.isoformat(),
                    "period_end": period_end.isoformat(),
                    "total_lines": len(statement_lines),
                    "imported_lines": len(statement_lines),
                },
            )

    except Exception as exc:
        rejected_lines = (
            len(parsed_rows)
            if "parsed_rows" in locals()
            else 0
        )

        _fail_bank_statement_import(
            statement_import,
            user,
            society,
            reason=(
                "CSV validation failed"
                if isinstance(exc, ValidationError)
                else "Statement import processing failed"
            ),
            rejected_lines=rejected_lines,
        )

        if isinstance(exc, ValidationError):
            raise

        raise ValidationError(
            "The statement import failed. No statement lines were retained."
        ) from exc

    return statement_import

def reconcile_bank_statement_line(
    user,
    society,
    statement_line_id,
):
    """
    Reconcile one imported bank statement line against a bank transaction.

    This service records reconciliation evidence only. It never modifies
    BankTransaction, PaymentInstruction, or BankStatementLine records.
    """

    require_society_permission(
        user,
        society,
        "banking.reconcile",
    )

    with transaction.atomic():
        statement_line = (
            BankStatementLine.objects
            .select_for_update()
            .select_related("statement_import")
            .get(
                pk=statement_line_id,
                statement_import__society=society,
                statement_import__import_status=(
                    BankStatementImport.ImportStatus.COMPLETED
                ),
            )
        )

        if PaymentReconciliation.objects.filter(
            statement_line=statement_line
        ).exists():
            raise ValidationError(
                "This statement line has already been reconciled."
            )

        transaction_record = None
        mismatch_reasons = []

        # Credits are not outgoing payments and remain unmatched.
        if statement_line.credit_amount is not None:
            status = PaymentReconciliation.ReconciliationStatus.UNMATCHED
            notes = (
                "Credit entry excluded from outgoing payment reconciliation."
            )

        elif not statement_line.transaction_reference:
            status = PaymentReconciliation.ReconciliationStatus.UNMATCHED
            notes = "Statement line has no bank transaction reference."

        else:
            transaction_record = (
                BankTransaction.objects
                .select_for_update()
                .select_related(
                    "payment_instruction__batch__debit_account"
                )
                .filter(
                    society=society,
                    bank_reference=statement_line.transaction_reference,
                )
                .first()
            )

            if transaction_record is None:
                status = (
                    PaymentReconciliation.ReconciliationStatus.UNMATCHED
                )
                notes = (
                    "No bank transaction with this reference was found "
                    "within this cooperative."
                )

            else:
                transaction_account_id = (
                    transaction_record.payment_instruction
                    .batch.debit_account_id
                )

                statement_account_id = (
                    statement_line.statement_import.bank_account_id
                )

                if statement_account_id != transaction_account_id:
                    mismatch_reasons.append("BANK_ACCOUNT_MISMATCH")
                    transaction_record = None
                    status = (
                        PaymentReconciliation.ReconciliationStatus.UNMATCHED
                    )
                    notes = (
                        "BANK_ACCOUNT_MISMATCH: A transaction with this "
                        "reference exists in this cooperative, but its "
                        "originating bank account differs from the statement "
                        "account. The transaction was not linked and remains "
                        "available for reconciliation."
                    )

                else:
                    if PaymentReconciliation.objects.filter(
                        bank_transaction=transaction_record
                    ).exists():
                        raise ValidationError(
                            "This bank transaction has already been reconciled."
                        )

                    if (
                        statement_line.debit_amount
                        != transaction_record.amount
                    ):
                        mismatch_reasons.append("AMOUNT_MISMATCH")

                    if transaction_record.transaction_date is None:
                        mismatch_reasons.append("TRANSACTION_DATE_MISSING")
                    else:
                        transaction_calendar_date = timezone.localtime(
                            transaction_record.transaction_date,
                            ZoneInfo("Africa/Lagos"),
                        ).date()

                        if (
                            statement_line.transaction_date
                            != transaction_calendar_date
                        ):
                            mismatch_reasons.append("DATE_MISMATCH")

                    if mismatch_reasons:
                        status = (
                            PaymentReconciliation
                            .ReconciliationStatus.DISCREPANCY
                        )
                        notes = (
                            "Reconciliation discrepancy: "
                            + ", ".join(mismatch_reasons)
                        )
                    else:
                        status = (
                            PaymentReconciliation.ReconciliationStatus.MATCHED
                        )
                        notes = (
                            "Bank reference, debit amount, originating account "
                            "and Africa/Lagos transaction date match."
                        )

        reconciliation = PaymentReconciliation(
            society=society,
            bank_transaction=transaction_record,
            statement_line=statement_line,
            statement_reference=statement_line.transaction_reference,
            statement_amount=statement_line.amount,
            statement_date=statement_line.transaction_date,
            reconciliation_status=status,
            notes=notes,
            reconciled_by=user,
            reconciled_at=timezone.now(),
        )

        reconciliation.full_clean()
        reconciliation.save()

        if status == PaymentReconciliation.ReconciliationStatus.MATCHED:
            event_type = "BANK_STATEMENT_LINE_MATCHED"
        elif status == PaymentReconciliation.ReconciliationStatus.DISCREPANCY:
            event_type = "BANK_RECONCILIATION_DISCREPANCY"
        else:
            event_type = "BANK_STATEMENT_LINE_UNMATCHED"

        record_audit_event(
            event_type=event_type,
            source=AuditEvent.EventSource.USER,
            object_type="PaymentReconciliation",
            object_id=str(reconciliation.pk),
            society=society,
            actor=user,
            details={
                "statement_line_id": str(statement_line.pk),
                "bank_transaction_id": (
                    str(transaction_record.pk)
                    if transaction_record
                    else None
                ),
                "statement_reference": (
                    statement_line.transaction_reference
                ),
                "reconciliation_status": status,
                "mismatch_reasons": mismatch_reasons,
            },
        )

    return reconciliation
