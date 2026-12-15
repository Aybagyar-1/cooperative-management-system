
from django.core.exceptions import ValidationError, PermissionDenied
from django.db import transaction
from django.utils import timezone

from apps.audit.models import AuditEvent
from apps.audit.services import record_audit_event

from apps.accounts.models import SocietyMembership
from apps.banking.models import (
    BankAccount,
    BeneficiaryAccount,
    PaymentBatch,
    PaymentInstruction,
    PaymentAuthorization,
    BankTransaction,
    BankTransactionStatusHistory,
    PaymentReconciliation,
)

def require_society_permission(user, society, permission_code):
    """
    Confirm that the user has an active membership
    and the required permission in the selected society.
    """

    if not user.is_authenticated:
        raise PermissionDenied("Authentication is required.")

    membership = (
        SocietyMembership.objects
        .select_related("role", "society")
        .prefetch_related("role__permissions")
        .filter(
            user=user,
            society=society,
            status=SocietyMembership.Status.ACTIVE,
            role__is_active=True,
        )
        .first()
    )

    if membership is None:
        raise PermissionDenied(
            "You do not have an active membership in this society."
        )

    has_permission = membership.role.permissions.filter(
        code=permission_code,
        is_active=True,
    ).exists()

    if not has_permission:
        raise PermissionDenied(
            f"You do not have permission: {permission_code}"
        )

    return membership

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
        "banking.record_transaction",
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
        "banking.record_transaction",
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

    return bank_transaction
