from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from decimal import Decimal, InvalidOperation
from datetime import date, datetime

from apps.accounts.services import require_society_permission
from apps.audit.models import AuditEvent
from apps.audit.services import record_audit_event
from apps.accounting.services import _post_savings_accounting_transaction
from apps.members.models import Member

from apps.savings.models import (
    SavingsAccount,
    SavingsConfiguration,
    SavingsProduct,
    SavingsTransaction,
)

@transaction.atomic
def configure_savings(
    actor,
    society,
    account_number_prefix="SAV",
    allow_multiple_accounts_per_product=True,
    require_deposit_verification=True,
):
    """
    Create or update cooperative-level Savings configuration.
    """
    require_society_permission(
        actor,
        society,
        "savings.manage_configuration",
    )

    if not isinstance(account_number_prefix, str):
        raise ValidationError({
            "account_number_prefix": "Prefix must be text."
        })

    if not isinstance(allow_multiple_accounts_per_product, bool):
        raise ValidationError({
            "allow_multiple_accounts_per_product": (
                "This setting must be true or false."
            )
        })

    if not isinstance(require_deposit_verification, bool):
        raise ValidationError({
            "require_deposit_verification": (
                "This setting must be true or false."
            )
        })

    locked_society = type(society).objects.select_for_update().get(
        pk=society.pk
    )
    if locked_society.status != type(society).Status.ACTIVE:
        raise ValidationError(
            "This cooperative is not active. Savings operations are restricted."
        )

    configuration = (
        SavingsConfiguration.objects.select_for_update()
        .filter(society=locked_society)
        .first()
    )

    created = configuration is None

    if created:
        configuration = SavingsConfiguration(
            society=locked_society,
        )

    new_prefix = account_number_prefix.strip().upper()

    old_values = {
        "account_number_prefix": configuration.account_number_prefix,
        "allow_multiple_accounts_per_product": (
            configuration.allow_multiple_accounts_per_product
        ),
        "require_deposit_verification": (
            configuration.require_deposit_verification
        ),
    }

    configuration.account_number_prefix = new_prefix
    configuration.allow_multiple_accounts_per_product = (
        allow_multiple_accounts_per_product
    )
    configuration.require_deposit_verification = (
        require_deposit_verification
    )

    configuration.full_clean()

    changes = {
        field: {
            "from": old_value,
            "to": getattr(configuration, field),
        }
        for field, old_value in old_values.items()
        if old_value != getattr(configuration, field)
    }

    if created or changes:
        configuration.save()

        record_audit_event(
            event_type=(
                "SAVINGS_CONFIGURATION_CREATED"
                if created
                else "SAVINGS_CONFIGURATION_UPDATED"
            ),
            source=AuditEvent.EventSource.USER,
            society=locked_society,
            actor=actor,
            object_type="SavingsConfiguration",
            object_id=configuration.pk,
            details={
                "changes": changes,
                "account_number_prefix": (
                    configuration.account_number_prefix
                ),
                "allow_multiple_accounts_per_product": (
                    configuration.allow_multiple_accounts_per_product
                ),
                "require_deposit_verification": (
                    configuration.require_deposit_verification
                ),
            },
        )

    return configuration


@transaction.atomic
def create_savings_product(
    actor,
    society,
    code,
    name,
    product_type,
    contribution_frequency="MONTHLY",
    description="",
    minimum_opening_balance=Decimal("0.00"),
    minimum_contribution=Decimal("0.00"),
    maximum_contribution=None,
    minimum_balance=Decimal("0.00"),
    withdrawals_allowed=True,
    withdrawal_notice_days=0,
):
    """
    Create a savings product for a cooperative.
    """
    require_society_permission(
        actor,
        society,
        "savings.manage_products",
    )

    locked_society = type(society).objects.select_for_update().get(
        pk=society.pk
    )

    if not isinstance(code, str) or not isinstance(name, str):
        raise ValidationError(
            "Product code and name must be text."
        )

    if not isinstance(description, str):
        raise ValidationError({
            "description": "Description must be text."
        })

    if not isinstance(withdrawals_allowed, bool):
        raise ValidationError({
            "withdrawals_allowed": "This setting must be true or false."
        })

    if type(withdrawal_notice_days) is not int:
        raise ValidationError({
            "withdrawal_notice_days": (
                "Withdrawal notice days must be a whole number."
            )
        })

    decimal_fields = {
        "minimum_opening_balance": minimum_opening_balance,
        "minimum_contribution": minimum_contribution,
        "minimum_balance": minimum_balance,
    }

    if maximum_contribution is not None:
        decimal_fields["maximum_contribution"] = maximum_contribution

    validated_amounts = {}

    for field, value in decimal_fields.items():
        try:
            amount = Decimal(str(value))
        except (InvalidOperation, TypeError, ValueError):
            raise ValidationError({
                field: "Enter a valid monetary amount."
            })

        if not amount.is_finite():
            raise ValidationError({
                field: "Enter a finite monetary amount."
            })

        if amount.as_tuple().exponent < -2:
            raise ValidationError({
                field: "Amounts cannot have more than two decimal places."
            })

        validated_amounts[field] = amount

    product = SavingsProduct(
        society=locked_society,
        code=code.strip().upper(),
        name=name.strip(),
        product_type=product_type,
        contribution_frequency=contribution_frequency,
        description=description.strip(),
        minimum_opening_balance=validated_amounts[
            "minimum_opening_balance"
        ],
        minimum_contribution=validated_amounts[
            "minimum_contribution"
        ],
        maximum_contribution=validated_amounts.get(
            "maximum_contribution"
        ),
        minimum_balance=validated_amounts["minimum_balance"],
        withdrawals_allowed=withdrawals_allowed,
        withdrawal_notice_days=withdrawal_notice_days,
    )

    product.full_clean()
    product.save()

    record_audit_event(
        event_type="SAVINGS_PRODUCT_CREATED",
        source=AuditEvent.EventSource.USER,
        society=locked_society,
        actor=actor,
        object_type="SavingsProduct",
        object_id=product.pk,
        details={
            "code": product.code,
            "name": product.name,
            "product_type": product.product_type,
            "contribution_frequency": product.contribution_frequency,
        },
    )

    return product
@transaction.atomic
def update_savings_product(actor, society, product_id, updates):
    """
    Update permitted settings of an existing savings product.
    Product code and cooperative ownership are immutable.
    """
    require_society_permission(
        actor,
        society,
        "savings.manage_products",
    )

    if not isinstance(updates, dict) or not updates:
        raise ValidationError({
            "updates": "Provide at least one field to update."
        })

    editable_fields = {
        "name",
        "description",
        "product_type",
        "contribution_frequency",
        "minimum_opening_balance",
        "minimum_contribution",
        "maximum_contribution",
        "minimum_balance",
        "withdrawals_allowed",
        "withdrawal_notice_days",
        "is_active",
    }

    unknown_fields = set(updates) - editable_fields

    if unknown_fields:
        raise ValidationError({
            "updates": (
                "Unsupported fields: "
                + ", ".join(sorted(unknown_fields))
            )
        })

    product = (
        SavingsProduct.objects.select_for_update()
        .get(society=society, pk=product_id)
    )

    old_values = {
        field: getattr(product, field)
        for field in updates
    }

    for field, value in updates.items():
        if field in {"name", "description"}:
            if not isinstance(value, str):
                raise ValidationError({
                    field: "This field must be text."
                })

            value = value.strip()

        elif field in {
            "minimum_opening_balance",
            "minimum_contribution",
            "maximum_contribution",
            "minimum_balance",
        }:
            if value is None and field == "maximum_contribution":
                pass
            else:
                try:
                    value = Decimal(str(value))
                except (InvalidOperation, TypeError, ValueError):
                    raise ValidationError({
                        field: "Enter a valid monetary amount."
                    })

                if not value.is_finite():
                    raise ValidationError({
                        field: "Enter a finite monetary amount."
                    })

                if value.as_tuple().exponent < -2:
                    raise ValidationError({
                        field: (
                            "Amounts cannot have more than "
                            "two decimal places."
                        )
                    })

        elif field in {"withdrawals_allowed", "is_active"}:
            if not isinstance(value, bool):
                raise ValidationError({
                    field: "This setting must be true or false."
                })

        elif field == "withdrawal_notice_days":
            if type(value) is not int:
                raise ValidationError({
                    field: "Enter a whole number of days."
                })

        setattr(product, field, value)

    product.full_clean()


    changes = {}

    for field, old_value in old_values.items():
        new_value = getattr(product, field)

        if old_value != new_value:
            changes[field] = {
                "from": (
                    str(old_value)
                    if isinstance(old_value, Decimal)
                    else old_value
                ),
                "to": (
                    str(new_value)
                    if isinstance(new_value, Decimal)
                    else new_value
                ),
            }

    if changes:
        product.save(update_fields=[
            *changes.keys(),
            "updated_at",
        ])

        audit_changes = {
            field: {
                "from": (
                    str(values["from"])
                    if isinstance(values["from"], Decimal)
                    else values["from"]
                ),
                "to": (
                    str(values["to"])
                    if isinstance(values["to"], Decimal)
                    else values["to"]
                ),
            }
            for field, values in changes.items()
        }

        record_audit_event(
            event_type="SAVINGS_PRODUCT_UPDATED",
            source=AuditEvent.EventSource.USER,
            society=society,
            actor=actor,
            object_type="SavingsProduct",
            object_id=product.pk,
            details={"changes": audit_changes},
        )

    return product

@transaction.atomic
def open_savings_account(actor, society, member_id, product_id):
    """
    Open a savings account for an active cooperative member.

    Account numbers are generated automatically.
    """

    require_society_permission(
        actor,
        society,
        "savings.manage_accounts",
    )

    locked_society = type(society).objects.select_for_update().get(
        pk=society.pk
    )
    if locked_society.status != type(society).Status.ACTIVE:
        raise ValidationError(
            "This cooperative is not active. Savings operations are restricted."
        )

    configuration = (
        SavingsConfiguration.objects.select_for_update()
        .filter(society=locked_society)
        .first()
    )

    if configuration is None:
        configuration = SavingsConfiguration(
            society=locked_society,
        )
        configuration.full_clean()
        configuration.save()
        record_audit_event(
            event_type="SAVINGS_CONFIGURATION_CREATED",
            source=AuditEvent.EventSource.USER,
            society=locked_society,
            actor=actor,
            object_type="SavingsConfiguration",
            object_id=configuration.pk,
            details={
                "account_number_prefix": configuration.account_number_prefix,
                "allow_multiple_accounts_per_product": (
                    configuration.allow_multiple_accounts_per_product
                ),
                "created_automatically": True,
            },
        )

    member = (
        Member.objects.select_for_update()
        .filter(
            pk=member_id,
            society=locked_society,
        )
        .first()
    )

    if member is None:
        raise ValidationError({
            "member_id": "The selected member does not exist in this cooperative."
        })

    if member.status != Member.Status.ACTIVE:
        raise ValidationError({
            "member_id": "Only active members can open savings accounts."
        })

    product = (
        SavingsProduct.objects.select_for_update()
        .filter(
            pk=product_id,
            society=locked_society,
        )
        .first()
    )

    if product is None:
        raise ValidationError({
            "product_id": "The selected savings product does not exist."
        })

    if not product.is_active:
        raise ValidationError({
            "product_id": "This savings product is inactive."
        })

    if not configuration.allow_multiple_accounts_per_product:
        existing_account = SavingsAccount.objects.filter(
            society=locked_society,
            member=member,
            product=product,
        ).exists()

        if existing_account:
            raise ValidationError({
                "product_id": (
                    "This member already has an account under this product."
                )
            })

    prefix = configuration.account_number_prefix

    existing_numbers = (
        SavingsAccount.objects.filter(
            society=locked_society,
            account_number__startswith=prefix,
        )
        .values_list("account_number", flat=True)
    )

    highest_number = 0

    for existing_number in existing_numbers:
        suffix = existing_number[len(prefix):]

        if len(suffix) == 8 and suffix.isdigit():
            highest_number = max(
                highest_number,
                int(suffix),
            )

    next_number = highest_number + 1

    if next_number > 99999999:
        raise ValidationError(
            "The savings account number sequence has been exhausted."
        )

    account_number = f"{prefix}{next_number:08d}"

    account = SavingsAccount(
        society=locked_society,
        member=member,
        product=product,
        account_number=account_number,
        status=SavingsAccount.Status.ACTIVE,
        opened_by=actor,
    )

    account.full_clean()
    account.save()

    record_audit_event(
        event_type="SAVINGS_ACCOUNT_OPENED",
        source=AuditEvent.EventSource.USER,
        society=locked_society,
        actor=actor,
        object_type="SavingsAccount",
        object_id=account.pk,
        details={
            "account_number": account.account_number,
            "member_id": str(member.pk),
            "member_identifier": member.identifier_value,
            "member_name": member.full_name,
            "product_id": str(product.pk),
            "product_code": product.code,
            "product_name": product.name,
        },
    )

    return account
@transaction.atomic
def record_savings_deposit(
    actor,
    society,
    savings_account_id,
    amount,
    transaction_date,
    reference="",
    narration="",
):
    """Record a deposit pending verification."""

    require_society_permission(
        actor,
        society,
        "savings.record",
    )

    locked_society = type(society).objects.select_for_update().get(
        pk=society.pk
    )

    if locked_society.status != type(society).Status.ACTIVE:
        raise ValidationError(
            "This cooperative is not active. Savings operations are restricted."
        )

    configuration = (
        SavingsConfiguration.objects.select_for_update()
        .filter(society=locked_society)
        .first()
    )

    if configuration is None:
        configuration = SavingsConfiguration(
            society=locked_society,
        )
        configuration.full_clean()
        configuration.save()
        record_audit_event(
            event_type="SAVINGS_CONFIGURATION_CREATED",
            source=AuditEvent.EventSource.USER,
            society=locked_society,
            actor=actor,
            object_type="SavingsConfiguration",
            object_id=configuration.pk,
            details={
                "account_number_prefix": configuration.account_number_prefix,
                "allow_multiple_accounts_per_product": (
                    configuration.allow_multiple_accounts_per_product
                ),
                "require_deposit_verification": (
                    configuration.require_deposit_verification
                ),
                "created_automatically": True,
            },
        )

    account = (
        SavingsAccount.objects.select_for_update()
        .select_related("product")
        .filter(
            pk=savings_account_id,
            society=locked_society,
        )
        .first()
    )

    if account is None:
        raise ValidationError({
            "savings_account_id": (
                "The selected savings account does not exist."
            )
        })

    if account.status != SavingsAccount.Status.ACTIVE:
        raise ValidationError({
            "savings_account_id": (
                "Deposits are only allowed on active savings accounts."
            )
        })

    try:
        validated_amount = Decimal(str(amount))
    except (InvalidOperation, TypeError, ValueError):
        raise ValidationError({
            "amount": "Enter a valid monetary amount."
        })

    if not validated_amount.is_finite() or validated_amount <= 0:
        raise ValidationError({
            "amount": "Deposit amount must be a finite positive amount."
        })

    if validated_amount.as_tuple().exponent < -2:
        raise ValidationError({
            "amount": "Amounts cannot have more than two decimal places."
        })

    if not isinstance(transaction_date, date) or isinstance(
        transaction_date, datetime
    ):
        raise ValidationError({
            "transaction_date": "Enter a valid transaction date."
        })

    if not isinstance(reference, str) or not isinstance(narration, str):
        raise ValidationError(
            "Reference and narration must be text."
        )

    deposit = SavingsTransaction(
        society=locked_society,
        savings_account=account,
        transaction_type=SavingsTransaction.TransactionType.DEPOSIT,
        amount=validated_amount,
        transaction_date=transaction_date,
        reference=reference.strip(),
        narration=narration.strip(),
        status=SavingsTransaction.Status.PENDING_VERIFICATION,
        recorded_by=actor,
    )

    deposit.full_clean()
    deposit.save()

    if not configuration.require_deposit_verification:
        journal = _post_savings_accounting_transaction(
            user=actor,
            society=locked_society,
            event_code="SAVINGS_DEPOSIT",
            transaction_id=deposit.pk,
            transaction_date=deposit.transaction_date,
            amount=deposit.amount,
            reference=deposit.reference,
            description="Savings deposit",
            deposit_mode="direct",
        )

        deposit.status = SavingsTransaction.Status.POSTED
        deposit.accounting_journal = journal
        deposit.posted_by = actor
        deposit.posted_at = timezone.now()
        deposit.full_clean()
        deposit.save(update_fields=[
            "status",
            "accounting_journal",
            "posted_by",
            "posted_at",
            "updated_at",
        ])

        audit_event_type = "SAVINGS_DEPOSIT_POSTED_DIRECTLY"
    else:
        audit_event_type = "SAVINGS_DEPOSIT_RECORDED"

    record_audit_event(
        event_type=audit_event_type,
        source=AuditEvent.EventSource.USER,
        society=locked_society,
        actor=actor,
        object_type="SavingsTransaction",
        object_id=deposit.pk,
        details={
            "transaction_type": deposit.transaction_type,
            "amount": str(deposit.amount),
            "account_number": account.account_number,
            "reference": deposit.reference,
            "status": deposit.status,
            "verification_required": (
                configuration.require_deposit_verification
            ),
            "accounting_journal_id": (
                str(deposit.accounting_journal_id)
                if deposit.accounting_journal_id
                else None
            ),
        },
    )

    return deposit


@transaction.atomic
def verify_savings_deposit(actor, society, transaction_id):
    """Verify and post a Savings deposit to the accounting ledger."""

    require_society_permission(
        actor,
        society,
        "savings.verify",
    )

    locked_society = type(society).objects.select_for_update().get(
        pk=society.pk
    )

    if locked_society.status != type(society).Status.ACTIVE:
        raise ValidationError(
            "This cooperative is not active. Savings operations are restricted."
        )

    deposit = (
        SavingsTransaction.objects.select_for_update()
        .filter(
            pk=transaction_id,
            society=locked_society,
        )
        .first()
    )

    if deposit is None:
        raise ValidationError({
            "transaction_id": "The selected Savings transaction does not exist."
        })

    if deposit.transaction_type != SavingsTransaction.TransactionType.DEPOSIT:
        raise ValidationError(
            "Only Savings deposits can be verified using this service."
        )

    if deposit.status != SavingsTransaction.Status.PENDING_VERIFICATION:
        raise ValidationError(
            "Only deposits pending verification can be verified."
        )

    if deposit.accounting_journal_id is not None:
        raise ValidationError(
            "This deposit already has an accounting journal."
        )

    account = (
        SavingsAccount.objects.select_for_update()
        .filter(
            pk=deposit.savings_account_id,
            society=locked_society,
        )
        .first()
    )

    if account is None:
        raise ValidationError(
            "The Savings account associated with this deposit could not be found."
        )

    if account.status != SavingsAccount.Status.ACTIVE:
        raise ValidationError(
            "The associated Savings account is not active."
        )

    journal = _post_savings_accounting_transaction(
        user=actor,
        society=locked_society,
        event_code="SAVINGS_DEPOSIT",
        transaction_id=deposit.pk,
        transaction_date=deposit.transaction_date,
        amount=deposit.amount,
        reference=deposit.reference,
        description="Savings deposit",
        deposit_mode="verified",
    )

    now = timezone.now()

    deposit.status = SavingsTransaction.Status.POSTED
    deposit.accounting_journal = journal
    deposit.verified_by = actor
    deposit.verified_at = now
    deposit.posted_by = actor
    deposit.posted_at = now

    deposit.full_clean()
    deposit.save(update_fields=[
        "status",
        "accounting_journal",
        "verified_by",
        "verified_at",
        "posted_by",
        "posted_at",
        "updated_at",
    ])

    record_audit_event(
        event_type="SAVINGS_DEPOSIT_VERIFIED_AND_POSTED",
        source=AuditEvent.EventSource.USER,
        society=locked_society,
        actor=actor,
        object_type="SavingsTransaction",
        object_id=deposit.pk,
        details={
            "transaction_type": deposit.transaction_type,
            "amount": str(deposit.amount),
            "account_number": account.account_number,
            "reference": deposit.reference,
            "status": deposit.status,
            "verified_by": actor.pk,
            "accounting_journal_id": str(journal.pk),
        },
    )

    return deposit
