from datetime import date, datetime
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from apps.accounts.models import SocietyMembership
from apps.accounts.services import require_society_permission
from apps.audit.models import AuditEvent
from apps.audit.services import record_audit_event
from apps.members.models import (
    Member,
    MemberConfiguration,
    MemberBankAccount,
)


def _require_member_configuration(society):
    """
    Return the member identification configuration for a society.
    """
    try:
        return MemberConfiguration.objects.get(society=society)
    except MemberConfiguration.DoesNotExist:
        raise ValidationError(
            "Member identification must be configured before registration."
        )


def _validate_linked_user(user, society):
    """
    Validate an optional system account linked to a cooperative member.
    """
    if user is None:
        return

    User = get_user_model()

    if not isinstance(user, User) or user.pk is None:
        raise ValidationError(
            "A valid system user account must be supplied."
        )

    linked_user = User.objects.filter(
        pk=user.pk,
        is_active=True,
    ).first()

    if linked_user is None:
        raise ValidationError(
            "The linked system account does not exist or is inactive."
        )

    membership = SocietyMembership.objects.filter(
        user=linked_user,
        society=society,
        status=SocietyMembership.Status.ACTIVE,
        role__is_active=True,
    ).exists()

    if not membership:
        raise ValidationError(
            "The linked account must have active access to this cooperative."
        )

    return linked_user


@transaction.atomic
def configure_member_identification(
    actor,
    society,
    identifier_label,
    identifier_required,
):
    """
    Create or update a society's member identification settings.
    """
    require_society_permission(
        actor,
        society,
        "members.update",
    )

    if not isinstance(identifier_label, str) or not identifier_label.strip():
        raise ValidationError(
            "The member identification label cannot be empty."
        )

    if not isinstance(identifier_required, bool):
        raise ValidationError(
            "identifier_required must be either True or False."
        )

    locked_society = type(society).objects.select_for_update().get(
        pk=society.pk
    )

    if identifier_required and Member.objects.filter(
        society=locked_society,
        identifier_value="",
    ).exists():
        raise ValidationError(
            "Identification cannot be made compulsory while existing "
            "members have no identification value. Correct those records first."
        )

    configuration = (
        MemberConfiguration.objects.select_for_update()
        .filter(society=locked_society)
        .first()
    )

    if configuration is None:
        configuration = MemberConfiguration(
            society=locked_society,
            identifier_label=identifier_label.strip(),
            identifier_required=identifier_required,
        )
        configuration.full_clean()
        configuration.save()

        event_type = "MEMBER_CONFIGURATION_CREATED"
        old_values = None

    else:
        old_values = {
            "identifier_label": configuration.identifier_label,
            "identifier_required": configuration.identifier_required,
        }

        new_label = identifier_label.strip()

        if (
            configuration.identifier_label == new_label
            and configuration.identifier_required == identifier_required
        ):
            return configuration

        configuration.identifier_label = new_label
        configuration.identifier_required = identifier_required

        configuration.full_clean()
        configuration.save(
            update_fields=[
                "identifier_label",
                "identifier_required",
                "updated_at",
            ]
        )

        event_type = "MEMBER_CONFIGURATION_UPDATED"

    record_audit_event(
        event_type=event_type,
        source=AuditEvent.EventSource.USER,
        society=locked_society,
        actor=actor,
        object_type="MemberConfiguration",
        object_id=configuration.pk,
        details={
            "old_values": old_values,
            "new_values": {
                "identifier_label": configuration.identifier_label,
                "identifier_required": configuration.identifier_required,
            },
        },
    )

    return configuration


@transaction.atomic
def register_member(
    actor,
    society,
    first_name,
    last_name,
    date_joined,
    identifier_value="",
    middle_name="",
    phone="",
    email="",
    address="",
    linked_user=None,
):
    """
    Register a cooperative member.
    """
    require_society_permission(
        actor,
        society,
        "members.create",
    )

    locked_society = type(society).objects.select_for_update().get(
        pk=society.pk
    )

    configuration = _require_member_configuration(locked_society)

    if not isinstance(date_joined, date) or isinstance(date_joined, datetime):
        raise ValidationError({
            "date_joined": "A valid date is required."
        })

    identifier_value = (
        identifier_value.strip()
        if isinstance(identifier_value, str)
        else identifier_value
    )

    if configuration.identifier_required and not identifier_value:
        raise ValidationError({
            "identifier_value": (
                f"{configuration.identifier_label} is required."
            )
        })

    if linked_user is not None:
        linked_user = _validate_linked_user(linked_user, locked_society)

    member = Member(
        society=locked_society,
        identifier_value=identifier_value or "",
        user=linked_user,
        first_name=first_name.strip() if isinstance(first_name, str) else first_name,
        middle_name=middle_name.strip() if isinstance(middle_name, str) else middle_name,
        last_name=last_name.strip() if isinstance(last_name, str) else last_name,
        phone=phone.strip() if isinstance(phone, str) else phone,
        email=email.strip() if isinstance(email, str) else email,
        address=address.strip() if isinstance(address, str) else address,
        date_joined=date_joined,
        registered_by=actor,
    )

    member.full_clean()
    member.save()

    record_audit_event(
        event_type="MEMBER_REGISTERED",
        source=AuditEvent.EventSource.USER,
        society=locked_society,
        actor=actor,
        object_type="Member",
        object_id=member.pk,
        details={
            "full_name": member.full_name,
            "identifier_label": configuration.identifier_label,
            "identifier_value": member.identifier_value,
            "date_joined": member.date_joined.isoformat(),
            "linked_user_id": str(member.user_id) if member.user_id else None,
        },
    )

    return member


@transaction.atomic
def update_member(actor, society, member, **changes):
    """
    Update a cooperative member's details.

    Member status changes must use the dedicated status service.
    """
    require_society_permission(
        actor,
        society,
        "members.update",
    )

    allowed_fields = {
        "identifier_value",
        "first_name",
        "middle_name",
        "last_name",
        "phone",
        "email",
        "address",
        "date_joined",
        "linked_user",
    }

    if not changes:
        raise ValidationError("No member changes were supplied.")

    invalid_fields = set(changes) - allowed_fields

    if invalid_fields:
        raise ValidationError({
            "fields": (
                "These fields cannot be updated through this service: "
                + ", ".join(sorted(invalid_fields))
            )
        })

    locked_society = type(society).objects.select_for_update().get(
        pk=society.pk
    )

    locked_member = (
        Member.objects.select_for_update()
        .filter(
            pk=member.pk,
            society=locked_society,
        )
        .first()
    )

    if locked_member is None:
        raise ValidationError(
            "The member does not exist in this cooperative."
        )

    configuration = _require_member_configuration(locked_society)

    old_values = {}
    new_values = {}

    for field, value in changes.items():
        model_field = "user" if field == "linked_user" else field

        if field == "linked_user":
            value = _validate_linked_user(value, locked_society)

        if field == "identifier_value":
            if isinstance(value, str):
                value = value.strip()

            if configuration.identifier_required and not value:
                raise ValidationError({
                    "identifier_value": (
                        f"{configuration.identifier_label} is required."
                    )
                })

        if field in {
            "first_name",
            "middle_name",
            "last_name",
            "phone",
            "email",
            "address",
        }:
            if not isinstance(value, str):
                raise ValidationError({
                    field: "This field must contain text."
                })
            value = value.strip()

        if field == "date_joined":
            if not isinstance(value, date) or isinstance(value, datetime):
                raise ValidationError({
                    "date_joined": "A valid date is required."
                })

        previous_value = getattr(locked_member, model_field)

        if model_field == "user":
            previous_value = (
                str(previous_value.pk) if previous_value else None
            )
            new_value = str(value.pk) if value else None
        elif hasattr(previous_value, "isoformat"):
            previous_value = previous_value.isoformat()
            new_value = value.isoformat() if value else None
        else:
            new_value = value

        if previous_value != new_value:
            old_values[field] = previous_value
            new_values[field] = new_value

        setattr(locked_member, model_field, value)

    if not new_values:
        return locked_member

    locked_member.full_clean()
    locked_member.save()

    record_audit_event(
        event_type="MEMBER_UPDATED",
        source=AuditEvent.EventSource.USER,
        society=locked_society,
        actor=actor,
        object_type="Member",
        object_id=locked_member.pk,
        details={
            "old_values": old_values,
            "new_values": new_values,
        },
    )

    return locked_member


@transaction.atomic
def change_member_status(actor, society, member, new_status, reason):
    """
    Change a cooperative member's status with mandatory justification.
    """
    require_society_permission(
        actor,
        society,
        "members.manage_status",
    )

    if not isinstance(reason, str) or not reason.strip():
        raise ValidationError({
            "reason": "A reason is required for every status change."
        })

    valid_statuses = Member.Status.values

    if new_status not in valid_statuses:
        raise ValidationError({
            "status": "Select a valid member status."
        })

    locked_society = type(society).objects.select_for_update().get(
        pk=society.pk
    )

    locked_member = (
        Member.objects.select_for_update()
        .filter(
            pk=member.pk,
            society=locked_society,
        )
        .first()
    )

    if locked_member is None:
        raise ValidationError(
            "The member does not exist in this cooperative."
        )

    old_status = locked_member.status

    if old_status == new_status:
        return locked_member

    locked_member.status = new_status
    locked_member.full_clean()
    locked_member.save(update_fields=["status", "updated_at"])

    record_audit_event(
        event_type="MEMBER_STATUS_CHANGED",
        source=AuditEvent.EventSource.USER,
        society=locked_society,
        actor=actor,
        object_type="Member",
        object_id=locked_member.pk,
        details={
            "old_status": old_status,
            "new_status": new_status,
            "reason": reason.strip(),
        },
    )

    return locked_member


def get_member(actor, society, member_id):
    """
    Retrieve one member belonging to the selected cooperative.
    """
    require_society_permission(
        actor,
        society,
        "members.view",
    )

    member = (
        Member.objects
        .filter(
            pk=member_id,
            society=society,
        )
        .select_related("user", "registered_by")
        .first()
    )

    if member is None:
        raise ValidationError(
            "The member does not exist in this cooperative."
        )

    return member


def list_members(actor, society, status=None, search=None):
    """
    List members belonging to the selected cooperative.

    Optional filters:
    - status: a valid Member.Status value.
    - search: name, identification number, phone or email.
    """
    require_society_permission(
        actor,
        society,
        "members.view",
    )

    queryset = Member.objects.filter(society=society)

    if status:
        if status not in Member.Status.values:
            raise ValidationError({
                "status": "Select a valid member status."
            })

        queryset = queryset.filter(status=status)

    if search is not None:
        if not isinstance(search, str):
            raise ValidationError({
                "search": "Search text must be a string."
            })

        search = search.strip()

        if search:
            queryset = queryset.filter(
                Q(identifier_value__icontains=search)
                | Q(first_name__icontains=search)
                | Q(middle_name__icontains=search)
                | Q(last_name__icontains=search)
                | Q(phone__icontains=search)
                | Q(email__icontains=search)
            )

    return queryset.select_related(
        "user",
        "registered_by",
    )
@transaction.atomic
def register_member_bank_account(
    actor,
    society,
    member,
    bank_name,
    bank_code,
    account_number,
    account_name,
):
    """
    Register a member's bank account for cooperative payments.
    New accounts require independent verification.
    """
    require_society_permission(
        actor,
        society,
        "members.manage_bank_accounts",
    )

    locked_society = type(society).objects.select_for_update().get(
        pk=society.pk,
    )

    locked_member = Member.objects.select_for_update().get(
        pk=member.pk,
        society=locked_society,
    )

    if locked_member.status != Member.Status.ACTIVE:
        raise ValidationError(
            "Only active cooperative members can register bank accounts."
        )

    values = {
        "bank_name": bank_name,
        "bank_code": bank_code,
        "account_number": account_number,
        "account_name": account_name,
    }

    for field, value in values.items():
        if not isinstance(value, str) or not value.strip():
            raise ValidationError({
                field: "This field is required."
            })

    bank_account = MemberBankAccount(
        society=locked_society,
        member=locked_member,
        bank_name=bank_name.strip(),
        bank_code=bank_code.strip(),
        account_number=account_number.strip(),
        account_name=account_name.strip(),
        verification_status=(
            MemberBankAccount.VerificationStatus.PENDING
        ),
        created_by=actor,
    )

    bank_account.full_clean()
    bank_account.save()

    record_audit_event(
        event_type="MEMBER_BANK_ACCOUNT_REGISTERED",
        source=AuditEvent.EventSource.USER,
        object_type="MemberBankAccount",
        object_id=str(bank_account.pk),
        society=locked_society,
        actor=actor,
        details={
            "member_id": str(locked_member.pk),
            "bank_name": bank_account.bank_name,
            "bank_code": bank_account.bank_code,
            "account_number": (
            "*" * max(len(bank_account.account_number) - 4, 0)
            + bank_account.account_number[-4:]
            ),
            "verification_status": bank_account.verification_status,
        },
    )

    return bank_account
def get_member_bank_account(actor, society, bank_account_id):
    """
    Retrieve one member bank account belonging to the selected cooperative.
    """
    require_society_permission(
        actor,
        society,
        "members.view_bank_accounts",
    )

    bank_account = (
        MemberBankAccount.objects
        .filter(
            pk=bank_account_id,
            society=society,
        )
        .select_related(
            "member",
            "created_by",
            "verified_by",
            "rejected_by",
        )
        .first()
    )

    if bank_account is None:
        raise ValidationError(
            "The bank account does not exist in this cooperative."
        )

    return bank_account


def list_member_bank_accounts(
    actor,
    society,
    member_id=None,
    verification_status=None,
    is_active=None,
):
    """
    List member bank accounts belonging to the selected cooperative.

    Optional filters:
    - member_id
    - verification_status
    - is_active
    """
    require_society_permission(
        actor,
        society,
        "members.view_bank_accounts",
    )

    queryset = MemberBankAccount.objects.filter(
        society=society,
    )

    if member_id is not None:
        queryset = queryset.filter(member_id=member_id)

    if verification_status is not None:
        if verification_status not in MemberBankAccount.VerificationStatus.values:
            raise ValidationError({
                "verification_status": "Select a valid verification status."
            })

        queryset = queryset.filter(
            verification_status=verification_status,
        )

    if is_active is not None:
        if not isinstance(is_active, bool):
            raise ValidationError({
                "is_active": "This filter must be true or false."
            })

        queryset = queryset.filter(is_active=is_active)

    return queryset.select_related(
        "member",
        "created_by",
        "verified_by",
        "rejected_by",
    )
@transaction.atomic
def verify_member_bank_account(
    actor,
    society,
    bank_account_id,
    verification_notes="",
):
    """
    Independently verify a pending member bank account.
    """
    require_society_permission(
        actor,
        society,
        "members.verify_bank_accounts",
    )

    bank_account = (
        MemberBankAccount.objects
        .select_for_update()
        .filter(
            pk=bank_account_id,
            society=society,
        )
        .first()
    )

    if bank_account is None:
        raise ValidationError(
            "The bank account does not exist in this cooperative."
        )

    if not bank_account.is_active:
        raise ValidationError(
            "An inactive bank account cannot be verified."
        )

    if bank_account.verification_status != (
        MemberBankAccount.VerificationStatus.PENDING
    ):
        raise ValidationError(
            "Only pending bank accounts can be verified."
        )

    if bank_account.created_by_id == actor.pk:
        raise ValidationError(
            "You cannot verify a bank account you registered."
        )

    if not isinstance(verification_notes, str):
        raise ValidationError({
            "verification_notes": "Notes must be text."
        })

    bank_account.verification_status = (
        MemberBankAccount.VerificationStatus.VERIFIED
    )
    bank_account.verified_by = actor
    bank_account.verified_at = timezone.now()
    bank_account.verification_notes = verification_notes.strip()
    bank_account.rejected_by = None
    bank_account.rejected_at = None

    bank_account.full_clean()
    bank_account.save()

    record_audit_event(
        event_type="MEMBER_BANK_ACCOUNT_VERIFIED",
        source=AuditEvent.EventSource.USER,
        object_type="MemberBankAccount",
        object_id=str(bank_account.pk),
        society=society,
        actor=actor,
        details={
            "member_id": str(bank_account.member_id),
            "bank_name": bank_account.bank_name,
            "account_number": (
                "*" * max(len(bank_account.account_number) - 4, 0)
                + bank_account.account_number[-4:]
            ),
            "verified_by": str(actor.pk),
            "verification_notes": bank_account.verification_notes,
        },
    )

    return bank_account


@transaction.atomic
def reject_member_bank_account(
    actor,
    society,
    bank_account_id,
    rejection_reason,
):
    """
    Reject a pending member bank account with a recorded reason.
    """
    require_society_permission(
        actor,
        society,
        "members.verify_bank_accounts",
    )

    bank_account = (
        MemberBankAccount.objects
        .select_for_update()
        .filter(
            pk=bank_account_id,
            society=society,
        )
        .first()
    )

    if bank_account is None:
        raise ValidationError(
            "The bank account does not exist in this cooperative."
        )

    if not bank_account.is_active:
        raise ValidationError(
            "An inactive bank account cannot be rejected."
        )

    if bank_account.verification_status != (
        MemberBankAccount.VerificationStatus.PENDING
    ):
        raise ValidationError(
            "Only pending bank accounts can be rejected."
        )

    if bank_account.created_by_id == actor.pk:
        raise ValidationError(
            "You cannot reject a bank account you registered."
        )

    if (
        not isinstance(rejection_reason, str)
        or not rejection_reason.strip()
    ):
        raise ValidationError(
            "A rejection reason is required."
        )

    bank_account.verification_status = (
        MemberBankAccount.VerificationStatus.REJECTED
    )
    bank_account.rejected_by = actor
    bank_account.rejected_at = timezone.now()
    bank_account.verification_notes = rejection_reason.strip()
    bank_account.verified_by = None
    bank_account.verified_at = None

    bank_account.full_clean()
    bank_account.save()

    record_audit_event(
        event_type="MEMBER_BANK_ACCOUNT_REJECTED",
        source=AuditEvent.EventSource.USER,
        object_type="MemberBankAccount",
        object_id=str(bank_account.pk),
        society=society,
        actor=actor,
        details={
            "member_id": str(bank_account.member_id),
            "bank_name": bank_account.bank_name,
            "account_number": (
                "*" * max(len(bank_account.account_number) - 4, 0)
                + bank_account.account_number[-4:]
            ),
            "rejected_by": str(actor.pk),
            "rejection_reason": bank_account.verification_notes,
        },
    )

    return bank_account
