from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from datetime import date, datetime

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from apps.accounts.services import require_society_permission
from apps.audit.models import AuditEvent
from apps.audit.services import record_audit_event
from apps.accounting.models import (
    Account,
    AccountMapping,
    AccountingConfiguration,
    AccountingPeriod,
    JournalEntry,
    JournalLine,
)

def validate_report_date(value, field_name):
    """
    Validate that a report date is a Python date, not a datetime.
    """

    if isinstance(value, datetime) or not isinstance(value, date):
        raise ValidationError(
            f"{field_name} must be a valid date."
        )
@transaction.atomic
def create_account(
    user,
    society,
    code,
    name,
    account_type,
    normal_balance,
    parent=None,
    description="",
):
    """
    Create an active ledger account for an authorized cooperative user.
    """

    require_society_permission(
        user,
        society,
        "accounting.manage_accounts",
    )

    if parent is not None:
        if not isinstance(parent, Account) or not parent.pk:
            raise ValidationError(
                "A valid saved parent account must be provided."
            )

        try:
            parent = Account.objects.select_for_update().get(
                pk=parent.pk,
                society=society,
            )
        except Account.DoesNotExist:
            raise ValidationError(
                "Parent account must belong to this society."
            )

        if not parent.is_active:
            raise ValidationError(
                "An inactive account cannot be used as a parent."
            )

    account = Account(
        society=society,
        parent=parent,
        code=code,
        name=name,
        account_type=account_type,
        normal_balance=normal_balance,
        description=description,
        is_active=True,
        is_system=False,
    )

    account.full_clean()
    account.save()

    record_audit_event(
        event_type="ACCOUNT_CREATED",
        source=AuditEvent.EventSource.USER,
        object_type="Account",
        object_id=account.pk,
        society=society,
        actor=user,
        details={
            "code": account.code,
            "name": account.name,
            "account_type": account.account_type,
            "normal_balance": account.normal_balance,
            "parent_id": str(account.parent_id) if account.parent_id else None,
        },
    )

    return account


@transaction.atomic
def update_account(user, society, account, **changes):
    """
    Update an existing ledger account without altering its society identity
    or compromising posted accounting history.
    """

    require_society_permission(
        user,
        society,
        "accounting.manage_accounts",
    )

    allowed_fields = {
        "code",
        "name",
        "account_type",
        "normal_balance",
        "description",
        "parent",
    }

    if not changes:
        raise ValidationError("At least one account field must be supplied.")

    invalid_fields = set(changes) - allowed_fields
    if invalid_fields:
        raise ValidationError({
            "fields": (
                "Unsupported account fields: "
                + ", ".join(sorted(invalid_fields))
            )
        })

    if not isinstance(account, Account) or not account.pk:
        raise ValidationError("A valid saved account must be supplied.")

    try:
        account = Account.objects.select_for_update().get(
            pk=account.pk,
            society=society,
        )
    except Account.DoesNotExist:
        raise ValidationError(
            "Account does not belong to this society."
        )

    old_values = {
        "code": account.code,
        "name": account.name,
        "account_type": account.account_type,
        "normal_balance": account.normal_balance,
        "description": account.description,
        "parent_id": str(account.parent_id) if account.parent_id else None,
    }

    classification_fields = {
        "code",
        "account_type",
        "normal_balance",
    }

    classification_changed = any(
        field in changes and changes[field] != getattr(account, field)
        for field in classification_fields
    )

    if classification_changed:
        has_posted_history = account.journal_lines.filter(
            journal__status__in=[
                JournalEntry.Status.POSTED,
                JournalEntry.Status.REVERSED,
            ]
        ).exists()

        if has_posted_history:
            raise ValidationError(
                "Account code, type and normal balance cannot be changed "
                "after the account has been used in a posted or reversed journal."
            )

    if "parent" in changes:
        proposed_parent = changes["parent"]

        if proposed_parent is None:
            account.parent = None
        else:
            if not isinstance(proposed_parent, Account) or not proposed_parent.pk:
                raise ValidationError("A valid saved parent account is required.")

            try:
                parent = Account.objects.select_for_update().get(
                    pk=proposed_parent.pk,
                    society=society,
                )
            except Account.DoesNotExist:
                raise ValidationError(
                    "Parent account must belong to this society."
                )

            if not parent.is_active:
                raise ValidationError(
                    "An inactive account cannot be used as a parent."
                )

            visited = set()
            current = parent

            while current is not None:
                if current.pk == account.pk:
                    raise ValidationError(
                        "This parent assignment would create a circular hierarchy."
                    )

                if current.pk in visited:
                    raise ValidationError(
                        "The existing account hierarchy contains a cycle."
                    )

                visited.add(current.pk)

                if current.parent_id is None:
                    break

                current = Account.objects.select_for_update().get(
                    pk=current.parent_id,
                    society=society,
                )

            account.parent = parent

    for field, value in changes.items():
        if field != "parent":
            setattr(account, field, value)

    account.full_clean()
    account.save()

    new_values = {
        "code": account.code,
        "name": account.name,
        "account_type": account.account_type,
        "normal_balance": account.normal_balance,
        "description": account.description,
        "parent_id": str(account.parent_id) if account.parent_id else None,
    }

    record_audit_event(
        event_type="ACCOUNT_UPDATED",
        source=AuditEvent.EventSource.USER,
        object_type="Account",
        object_id=account.pk,
        society=society,
        actor=user,
        details={
            "before": old_values,
            "after": new_values,
        },
    )

    return account


@transaction.atomic
def deactivate_account(user, society, account):
    """
    Deactivate an account without compromising posted accounting history
    or the active account hierarchy.
    """

    require_society_permission(
        user,
        society,
        "accounting.manage_accounts",
    )

    if not isinstance(account, Account) or not account.pk:
        raise ValidationError("A valid saved account must be supplied.")

    try:
        account = Account.objects.select_for_update().get(
            pk=account.pk,
            society=society,
        )
    except Account.DoesNotExist:
        raise ValidationError(
            "Account does not belong to this society."
        )

    if account.is_system:
        raise ValidationError(
            "System accounts cannot be deactivated."
        )

    if not account.is_active:
        raise ValidationError("This account is already inactive.")

    has_posted_history = account.journal_lines.filter(
        journal__status__in=[
            JournalEntry.Status.POSTED,
            JournalEntry.Status.REVERSED,
        ]
    ).exists()

    if has_posted_history:
        raise ValidationError(
            "An account used in a posted or reversed journal "
            "cannot be deactivated."
        )

    active_children = Account.objects.select_for_update().filter(
        parent=account,
        is_active=True,
    )

    if active_children.exists():
        raise ValidationError(
            "An account with active child accounts cannot be deactivated."
        )

    account.is_active = False
    account.save(update_fields=["is_active", "updated_at"])

    record_audit_event(
        event_type="ACCOUNT_DEACTIVATED",
        source=AuditEvent.EventSource.USER,
        object_type="Account",
        object_id=account.pk,
        society=society,
        actor=user,
        details={
            "code": account.code,
            "name": account.name,
            "before": {"is_active": True},
            "after": {"is_active": False},
        },
    )

    return account


@transaction.atomic
def activate_account(user, society, account):
    """
    Reactivate an account while preserving society and hierarchy integrity.
    """

    require_society_permission(
        user,
        society,
        "accounting.manage_accounts",
    )

    if not isinstance(account, Account) or not account.pk:
        raise ValidationError("A valid saved account must be supplied.")

    try:
        account = Account.objects.select_for_update().get(
            pk=account.pk,
            society=society,
        )
    except Account.DoesNotExist:
        raise ValidationError(
            "Account does not belong to this society."
        )

    if account.is_active:
        raise ValidationError("This account is already active.")

    if account.parent_id:
        try:
            parent = Account.objects.select_for_update().get(
                pk=account.parent_id,
                society=society,
            )
        except Account.DoesNotExist:
            raise ValidationError(
                "The account's parent is not available in this society."
            )

        if not parent.is_active:
            raise ValidationError(
                "An account cannot be activated while its parent is inactive."
            )

    account.is_active = True
    account.save(update_fields=["is_active", "updated_at"])

    record_audit_event(
        event_type="ACCOUNT_ACTIVATED",
        source=AuditEvent.EventSource.USER,
        object_type="Account",
        object_id=account.pk,
        society=society,
        actor=user,
        details={
            "code": account.code,
            "name": account.name,
            "before": {"is_active": False},
            "after": {"is_active": True},
        },
    )

    return account


@transaction.atomic
def create_draft_journal(
    user,
    society,
    period,
    journal_number,
    journal_date,
    currency,
    description,
    exchange_rate_to_base=None,
    reference="",
):
    """
    Create a draft journal entry for an authorized cooperative user.
    """

    require_society_permission(
        user,
        society,
        "accounting.manage_journals",
    )

    if not isinstance(period, AccountingPeriod) or not period.pk:
        raise ValidationError(
            "A valid saved accounting period must be provided."
        )

    try:
        configuration = AccountingConfiguration.objects.select_for_update().get(
            society=society,
        )
    except AccountingConfiguration.DoesNotExist:
        raise ValidationError(
            "Accounting configuration must be created before journals."
        )

    try:
        period = AccountingPeriod.objects.select_for_update().get(
            pk=period.pk,
            society=society,
        )
    except AccountingPeriod.DoesNotExist:
        raise ValidationError(
            "Accounting period must belong to this society."
        )

    if period.status != AccountingPeriod.Status.OPEN:
        raise ValidationError(
            "Journals can only be created in an open accounting period."
        )

    currency = (currency or "").strip().upper()
    base_currency = configuration.base_currency.upper()

    if not currency:
        raise ValidationError("Transaction currency is required.")

    if exchange_rate_to_base is None:
        if currency != base_currency:
            raise ValidationError(
                "An explicit exchange rate is required for foreign currency."
            )
        exchange_rate = Decimal("1")
    else:
        try:
            exchange_rate = Decimal(str(exchange_rate_to_base))
        except (InvalidOperation, TypeError, ValueError):
            raise ValidationError("Exchange rate must be a valid number.")

    if not exchange_rate.is_finite() or exchange_rate <= 0:
        raise ValidationError("Exchange rate must be a finite positive number.")

    if currency == base_currency and exchange_rate != Decimal("1"):
        raise ValidationError(
            "Exchange rate must be 1 when transaction and base "
            "currencies are identical."
        )

    journal = JournalEntry(
        society=society,
        period=period,
        journal_number=journal_number,
        journal_date=journal_date,
        currency=currency,
        base_currency=base_currency,
        exchange_rate_to_base=exchange_rate,
        reference=reference,
        description=description,
        status=JournalEntry.Status.DRAFT,
        created_by=user,
    )

    journal.full_clean()
    journal.save()

    record_audit_event(
        event_type="JOURNAL_CREATED",
        source=AuditEvent.EventSource.USER,
        object_type="JournalEntry",
        object_id=journal.pk,
        society=society,
        actor=user,
        details={
            "journal_number": journal.journal_number,
            "journal_date": journal.journal_date.isoformat(),
            "currency": journal.currency,
            "base_currency": journal.base_currency,
            "exchange_rate_to_base": str(
                journal.exchange_rate_to_base
            ),
            "period_id": str(journal.period_id),
        },
    )

    return journal


@transaction.atomic
def add_journal_line(
    user,
    society,
    journal,
    account,
    debit_amount=0,
    credit_amount=0,
    description="",
):
    """Add a validated line to an authorized draft journal."""

    require_society_permission(
        user,
        society,
        "accounting.manage_journals",
    )

    if not isinstance(journal, JournalEntry) or not journal.pk:
        raise ValidationError("A valid saved journal must be provided.")

    if not isinstance(account, Account) or not account.pk:
        raise ValidationError("A valid saved ledger account must be provided.")

    try:
        journal = JournalEntry.objects.select_for_update().get(
            pk=journal.pk,
            society=society,
        )
    except JournalEntry.DoesNotExist:
        raise ValidationError("Journal must belong to this society.")

    if journal.status != JournalEntry.Status.DRAFT:
        raise ValidationError("Only draft journals can be modified.")

    try:
        period = AccountingPeriod.objects.select_for_update().get(
            pk=journal.period_id,
            society=society,
        )
    except AccountingPeriod.DoesNotExist:
        raise ValidationError("Journal accounting period was not found.")

    if period.status != AccountingPeriod.Status.OPEN:
        raise ValidationError("The journal accounting period is not open.")

    try:
        account = Account.objects.select_for_update().get(
            pk=account.pk,
            society=society,
        )
    except Account.DoesNotExist:
        raise ValidationError("Ledger account must belong to this society.")

    if not account.is_active:
        raise ValidationError("Inactive ledger accounts cannot be used.")

    try:
        debit = Decimal(str(debit_amount))
        credit = Decimal(str(credit_amount))
    except (InvalidOperation, TypeError, ValueError):
        raise ValidationError("Debit and credit amounts must be valid numbers.")

    if not debit.is_finite() or not credit.is_finite():
        raise ValidationError("Amounts must be finite numbers.")

    if debit < 0 or credit < 0:
        raise ValidationError("Amounts cannot be negative.")

    precision = Decimal("0.01")

    try:
        rounded_debit = debit.quantize(precision)
        rounded_credit = credit.quantize(precision)
    except InvalidOperation:
        raise ValidationError("Amounts exceed supported monetary precision.")

    if debit != rounded_debit or credit != rounded_credit:
        raise ValidationError("Amounts cannot have more than two decimal places.")

    if (rounded_debit > 0) == (rounded_credit > 0):
        raise ValidationError(
            "Enter exactly one positive debit or credit amount."
        )

    transaction_amount = (
        rounded_debit if rounded_debit > 0 else rounded_credit
    )

    try:
        base_amount = (
            transaction_amount * journal.exchange_rate_to_base
        ).quantize(precision, rounding=ROUND_HALF_UP)
    except InvalidOperation:
        raise ValidationError("Calculated base-currency amount is invalid.")

    line = JournalLine(
        journal=journal,
        account=account,
        description=description,
        debit_amount=rounded_debit,
        credit_amount=rounded_credit,
        base_debit_amount=(
            base_amount if rounded_debit > 0 else Decimal("0.00")
        ),
        base_credit_amount=(
            base_amount if rounded_credit > 0 else Decimal("0.00")
        ),
    )

    line.full_clean()
    line.save()

    record_audit_event(
        event_type="JOURNAL_LINE_CREATED",
        source=AuditEvent.EventSource.USER,
        object_type="JournalLine",
        object_id=line.pk,
        society=society,
        actor=user,
        details={
            "journal_id": str(journal.pk),
            "journal_number": journal.journal_number,
            "account_id": str(account.pk),
            "account_code": account.code,
            "debit_amount": str(line.debit_amount),
            "credit_amount": str(line.credit_amount),
            "base_debit_amount": str(line.base_debit_amount),
            "base_credit_amount": str(line.base_credit_amount),
            "currency": journal.currency,
            "base_currency": journal.base_currency,
        },
    )

    return line


@transaction.atomic
def update_journal_line(
    user,
    society,
    line,
    account,
    debit_amount,
    credit_amount,
    description="",
):
    """Update a validated line in an authorized draft journal."""

    require_society_permission(
        user,
        society,
        "accounting.manage_journals",
    )

    if not isinstance(line, JournalLine) or not line.pk:
        raise ValidationError("A valid saved journal line must be provided.")

    if not isinstance(account, Account) or not account.pk:
        raise ValidationError("A valid saved ledger account must be provided.")

    try:
        journal = JournalEntry.objects.select_for_update().get(
            pk=line.journal_id,
            society=society,
        )
    except JournalEntry.DoesNotExist:
        raise ValidationError("Journal must belong to this society.")

    if journal.status != JournalEntry.Status.DRAFT:
        raise ValidationError("Only draft journals can be modified.")

    try:
        period = AccountingPeriod.objects.select_for_update().get(
            pk=journal.period_id,
            society=society,
        )
    except AccountingPeriod.DoesNotExist:
        raise ValidationError("Journal accounting period was not found.")

    if period.status != AccountingPeriod.Status.OPEN:
        raise ValidationError("The journal accounting period is not open.")

    try:
        line = JournalLine.objects.select_for_update().get(
            pk=line.pk,
            journal=journal,
        )
    except JournalLine.DoesNotExist:
        raise ValidationError("Journal line was not found.")

    try:
        account = Account.objects.select_for_update().get(
            pk=account.pk,
            society=society,
        )
    except Account.DoesNotExist:
        raise ValidationError("Ledger account must belong to this society.")

    if not account.is_active:
        raise ValidationError("Inactive ledger accounts cannot be used.")

    try:
        debit = Decimal(str(debit_amount))
        credit = Decimal(str(credit_amount))
    except (InvalidOperation, TypeError, ValueError):
        raise ValidationError("Debit and credit amounts must be valid numbers.")

    if not debit.is_finite() or not credit.is_finite():
        raise ValidationError("Amounts must be finite numbers.")

    if debit < 0 or credit < 0:
        raise ValidationError("Amounts cannot be negative.")

    precision = Decimal("0.01")

    try:
        rounded_debit = debit.quantize(precision)
        rounded_credit = credit.quantize(precision)
    except InvalidOperation:
        raise ValidationError("Amounts exceed supported monetary precision.")

    if debit != rounded_debit or credit != rounded_credit:
        raise ValidationError("Amounts cannot have more than two decimal places.")

    if (rounded_debit > 0) == (rounded_credit > 0):
        raise ValidationError(
            "Enter exactly one positive debit or credit amount."
        )

    transaction_amount = (
        rounded_debit if rounded_debit > 0 else rounded_credit
    )

    try:
        base_amount = (
            transaction_amount * journal.exchange_rate_to_base
        ).quantize(precision, rounding=ROUND_HALF_UP)
    except InvalidOperation:
        raise ValidationError("Calculated base-currency amount is invalid.")

    old_values = {
        "account_id": str(line.account_id),
        "debit_amount": str(line.debit_amount),
        "credit_amount": str(line.credit_amount),
        "description": line.description,
    }

    line.account = account
    line.debit_amount = rounded_debit
    line.credit_amount = rounded_credit
    line.base_debit_amount = (
        base_amount if rounded_debit > 0 else Decimal("0.00")
    )
    line.base_credit_amount = (
        base_amount if rounded_credit > 0 else Decimal("0.00")
    )
    line.description = description

    line.full_clean()
    line.save()

    record_audit_event(
        event_type="JOURNAL_LINE_UPDATED",
        source=AuditEvent.EventSource.USER,
        object_type="JournalLine",
        object_id=line.pk,
        society=society,
        actor=user,
        details={
            "journal_id": str(journal.pk),
            "journal_number": journal.journal_number,
            "old_values": old_values,
            "new_values": {
                "account_id": str(line.account_id),
                "debit_amount": str(line.debit_amount),
                "credit_amount": str(line.credit_amount),
                "base_debit_amount": str(line.base_debit_amount),
                "base_credit_amount": str(line.base_credit_amount),
                "description": line.description,
            },
        },
    )

    return line


@transaction.atomic
def delete_journal_line(user, society, line):
    """Delete a line from an authorized draft journal."""

    require_society_permission(
        user,
        society,
        "accounting.manage_journals",
    )

    if not isinstance(line, JournalLine) or not line.pk:
        raise ValidationError("A valid saved journal line must be provided.")

    try:
        journal = JournalEntry.objects.select_for_update().get(
            pk=line.journal_id,
            society=society,
        )
    except JournalEntry.DoesNotExist:
        raise ValidationError("Journal must belong to this society.")

    if journal.status != JournalEntry.Status.DRAFT:
        raise ValidationError("Only draft journals can be modified.")

    try:
        period = AccountingPeriod.objects.select_for_update().get(
            pk=journal.period_id,
            society=society,
        )
    except AccountingPeriod.DoesNotExist:
        raise ValidationError("Journal accounting period was not found.")

    if period.status != AccountingPeriod.Status.OPEN:
        raise ValidationError("The journal accounting period is not open.")

    try:
        line = JournalLine.objects.select_for_update().get(
            pk=line.pk,
            journal=journal,
        )
    except JournalLine.DoesNotExist:
        raise ValidationError("Journal line was not found.")

    deleted_values = {
        "account_id": str(line.account_id),
        "account_code": line.account.code,
        "debit_amount": str(line.debit_amount),
        "credit_amount": str(line.credit_amount),
        "base_debit_amount": str(line.base_debit_amount),
        "base_credit_amount": str(line.base_credit_amount),
        "description": line.description,
    }

    line_id = line.pk
    line.delete()

    record_audit_event(
        event_type="JOURNAL_LINE_DELETED",
        source=AuditEvent.EventSource.USER,
        object_type="JournalLine",
        object_id=line_id,
        society=society,
        actor=user,
        details={
            "journal_id": str(journal.pk),
            "journal_number": journal.journal_number,
            "deleted_values": deleted_values,
        },
    )

    return line_id


def _validate_journal_entry_for_posting(society, journal):
    """
    Lock and validate a draft journal before posting.

    This internal validator does not check user permissions, change the
    journal status, or create audit events. Its callers must enforce
    their own authorisation and perform the posting atomically.
    """

    if not isinstance(journal, JournalEntry) or not journal.pk:
        raise ValidationError(
            "A valid saved journal entry must be provided."
        )

    try:
        journal = JournalEntry.objects.select_for_update().get(
            pk=journal.pk,
            society=society,
        )
    except JournalEntry.DoesNotExist:
        raise ValidationError(
            "Journal entry must belong to this society."
        )

    if journal.status != JournalEntry.Status.DRAFT:
        raise ValidationError(
            "Only draft journal entries can be posted."
        )

    period = AccountingPeriod.objects.select_for_update().get(
        pk=journal.period_id,
        society=society,
    )

    if period.status != AccountingPeriod.Status.OPEN:
        raise ValidationError(
            "The accounting period must be open to post a journal."
        )

    lines = list(
        JournalLine.objects.select_for_update()
        .filter(journal=journal)
        .order_by("pk")
    )

    if len(lines) < 2:
        raise ValidationError(
            "A journal entry must contain at least two lines."
        )

    account_ids = sorted({line.account_id for line in lines})

    accounts = {
        account.pk: account
        for account in Account.objects.select_for_update()
        .filter(society=society, pk__in=account_ids)
        .order_by("pk")
    }

    if len(accounts) != len(account_ids):
        raise ValidationError(
            "One or more journal accounts do not belong to this society."
        )

    for line in lines:
        account = accounts[line.account_id]

        if not account.is_active:
            raise ValidationError(
                f"Account {account.code} is inactive."
            )

    if (
        not journal.exchange_rate_to_base.is_finite()
        or journal.exchange_rate_to_base <= 0
    ):
        raise ValidationError(
            "Journal exchange rate must be finite and positive."
        )

    total_debits = Decimal("0.00")
    total_credits = Decimal("0.00")
    total_base_debits = Decimal("0.00")
    total_base_credits = Decimal("0.00")

    for line in lines:
        values = (
            line.debit_amount,
            line.credit_amount,
            line.base_debit_amount,
            line.base_credit_amount,
        )

        if not all(value.is_finite() for value in values):
            raise ValidationError(
                "Journal line amounts must be finite numbers."
            )

        if any(value < 0 for value in values):
            raise ValidationError(
                "Journal line amounts cannot be negative."
            )

        if (line.debit_amount > 0) == (line.credit_amount > 0):
            raise ValidationError(
                "Each journal line must contain either a debit or a credit."
            )

        expected_base_debit = (
            line.debit_amount * journal.exchange_rate_to_base
        ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

        expected_base_credit = (
            line.credit_amount * journal.exchange_rate_to_base
        ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

        if (
            line.base_debit_amount != expected_base_debit
            or line.base_credit_amount != expected_base_credit
        ):
            raise ValidationError(
                "Journal line base-currency values are inconsistent."
            )

        total_debits += line.debit_amount
        total_credits += line.credit_amount
        total_base_debits += line.base_debit_amount
        total_base_credits += line.base_credit_amount

    if total_debits != total_credits:
        raise ValidationError(
            "Journal entry is not balanced in transaction currency."
        )

    if total_base_debits != total_base_credits:
        raise ValidationError(
            "Journal entry is not balanced in base currency."
        )

    totals = {
        "total_debits": total_debits,
        "total_credits": total_credits,
        "total_base_debits": total_base_debits,
        "total_base_credits": total_base_credits,
    }

    return journal, lines, totals


@transaction.atomic
def post_journal_entry(user, society, journal):
    """
    Validate and post a balanced draft journal entry atomically.
    """

    require_society_permission(
        user,
        society,
        "accounting.post_journal",
    )

    journal, lines, totals = _validate_journal_entry_for_posting(
        society,
        journal,
    )

    journal.status = JournalEntry.Status.POSTED
    journal.posted_by = user
    journal.posted_at = timezone.now()
    journal.full_clean()
    journal.save(
        update_fields=[
            "status",
            "posted_by",
            "posted_at",
            "updated_at",
        ]
    )

    record_audit_event(
        event_type="JOURNAL_POSTED",
        source=AuditEvent.EventSource.USER,
        object_type="JournalEntry",
        object_id=str(journal.pk),
        society=society,
        actor=user,
        details={
            "journal_number": journal.journal_number,
            "journal_date": journal.journal_date.isoformat(),
            "currency": journal.currency,
            "base_currency": journal.base_currency,
            "exchange_rate_to_base": str(
                journal.exchange_rate_to_base
            ),
            "total_debits": str(totals["total_debits"]),
            "total_credits": str(totals["total_credits"]),
            "total_base_debits": str(totals["total_base_debits"]),
            "total_base_credits": str(totals["total_base_credits"]),
            "line_count": len(lines),
            "posted_at": journal.posted_at.isoformat(),
        },
    )

    return journal


@transaction.atomic
def reverse_journal_entry(
    user,
    society,
    journal,
    reversal_period,
    reversal_date,
    reversal_journal_number,
    reason,
):
    """
    Reverse a posted journal by creating and posting an opposite journal.
    The original journal and its lines remain unchanged, except for status.
    """

    require_society_permission(
        user,
        society,
        "accounting.reverse_journal",
    )

    if not isinstance(journal, JournalEntry) or not journal.pk:
        raise ValidationError(
            "A valid saved journal entry must be provided."
        )

    if (
        not isinstance(reversal_period, AccountingPeriod)
        or not reversal_period.pk
    ):
        raise ValidationError(
            "A valid saved reversal accounting period must be provided."
        )

    reason = (reason or "").strip()
    if not reason:
        raise ValidationError(
            "A reason is required to reverse a journal."
        )

    # Lock the original journal.
    try:
        original = JournalEntry.objects.select_for_update().get(
            pk=journal.pk,
            society=society,
        )
    except JournalEntry.DoesNotExist:
        raise ValidationError(
            "The original journal must belong to this society."
        )

    if original.reversal_of_id:
        raise ValidationError(
            "A reversal journal cannot itself be reversed."
        )

    if original.status != JournalEntry.Status.POSTED:
        raise ValidationError(
            "Only posted journals can be reversed."
        )

    if hasattr(original, "reversal_entry"):
        raise ValidationError(
            "This journal has already been reversed."
        )

    # Lock and validate the reversal accounting period.
    try:
        period = AccountingPeriod.objects.select_for_update().get(
            pk=reversal_period.pk,
            society=society,
        )
    except AccountingPeriod.DoesNotExist:
        raise ValidationError(
            "The reversal period must belong to this society."
        )

    if period.status != AccountingPeriod.Status.OPEN:
        raise ValidationError(
            "A reversal can only be recorded in an open accounting period."
        )

    # Lock the original journal lines.
    lines = list(
        JournalLine.objects.select_for_update()
        .filter(journal=original)
        .select_related("account")
        .order_by("pk")
    )

    if len(lines) < 2:
        raise ValidationError(
            "The original journal must contain at least two lines."
        )

    # Confirm the original posted journal remains balanced.
    total_debits = sum(
        (line.debit_amount for line in lines),
        Decimal("0.00"),
    )
    total_credits = sum(
        (line.credit_amount for line in lines),
        Decimal("0.00"),
    )
    total_base_debits = sum(
        (line.base_debit_amount for line in lines),
        Decimal("0.00"),
    )
    total_base_credits = sum(
        (line.base_credit_amount for line in lines),
        Decimal("0.00"),
    )

    if total_debits != total_credits:
        raise ValidationError(
            "The original journal is not balanced in transaction currency."
        )

    if total_base_debits != total_base_credits:
        raise ValidationError(
            "The original journal is not balanced in base currency."
        )

    # Create the reversal journal using the original currency snapshot.
    reversal = JournalEntry(
        society=society,
        period=period,
        journal_number=reversal_journal_number,
        journal_date=reversal_date,
        currency=original.currency,
        base_currency=original.base_currency,
        exchange_rate_to_base=original.exchange_rate_to_base,
        reference=original.journal_number,
        description=(
            f"Reversal of {original.journal_number}: {reason}"
        ),
        status=JournalEntry.Status.DRAFT,
        created_by=user,
        reversal_of=original,
        reversal_reason=reason,
    )

    reversal.full_clean()
    reversal.save()

    # Copy each original line with debit and credit sides exchanged.
    for original_line in lines:
        reversal_line = JournalLine(
            journal=reversal,
            account=original_line.account,
            description=original_line.description,
            debit_amount=original_line.credit_amount,
            credit_amount=original_line.debit_amount,
            base_debit_amount=original_line.base_credit_amount,
            base_credit_amount=original_line.base_debit_amount,
        )

        reversal_line.full_clean()
        reversal_line.save()

    # Post the reversal journal.
    reversal.status = JournalEntry.Status.POSTED
    reversal.posted_by = user
    reversal.posted_at = timezone.now()

    reversal.full_clean()
    reversal.save(
        update_fields=[
            "status",
            "posted_by",
            "posted_at",
            "updated_at",
        ]
    )

    # Mark the original journal as reversed.
    original.status = JournalEntry.Status.REVERSED
    original.save(
        update_fields=[
            "status",
            "updated_at",
        ]
    )

    # Record the reversal creation audit event.
    record_audit_event(
        event_type="JOURNAL_REVERSAL_CREATED",
        source=AuditEvent.EventSource.USER,
        object_type="JournalEntry",
        object_id=str(reversal.pk),
        society=society,
        actor=user,
        details={
            "reversal_journal_number": reversal.journal_number,
            "original_journal_id": str(original.pk),
            "original_journal_number": original.journal_number,
            "reversal_date": reversal.journal_date.isoformat(),
            "reversal_period_id": str(period.pk),
            "reason": reason,
            "line_count": len(lines),
        },
    )

    # Record the original journal status change.
    record_audit_event(
        event_type="JOURNAL_REVERSED",
        source=AuditEvent.EventSource.USER,
        object_type="JournalEntry",
        object_id=str(original.pk),
        society=society,
        actor=user,
        details={
            "original_journal_number": original.journal_number,
            "reversal_journal_id": str(reversal.pk),
            "reversal_journal_number": reversal.journal_number,
            "reason": reason,
        },
    )

    return reversal


def get_general_ledger(
    user,
    society,
    account,
    start_date=None,
    end_date=None,
):
    """Return a read-only, base-currency ledger for one account."""

    require_society_permission(
        user,
        society,
        "accounting.view",
    )
    if start_date is not None:
        validate_report_date(start_date, "Ledger start date")

    if end_date is not None:
        validate_report_date(end_date, "Ledger end date")
    if not isinstance(account, Account) or not account.pk:
        raise ValidationError("A valid saved ledger account is required.")

    try:
        account = Account.objects.get(
            pk=account.pk,
            society=society,
        )
    except Account.DoesNotExist:
        raise ValidationError(
            "Ledger account must belong to this cooperative."
        )

    if start_date and end_date and start_date > end_date:
        raise ValidationError(
            "The ledger start date cannot be later than its end date."
        )

    try:
        configuration = AccountingConfiguration.objects.get(
            society=society,
        )
    except AccountingConfiguration.DoesNotExist:
        raise ValidationError(
            "Accounting configuration must exist before viewing the ledger."
        )

    base_currency = configuration.base_currency

    # Validate currencies only for posted entries affecting this account.
    has_different_base_currency = JournalEntry.objects.filter(
        lines__account=account,
        society=society,
        status__in=[
            JournalEntry.Status.POSTED,
            JournalEntry.Status.REVERSED,
        ],
    ).exclude(base_currency=base_currency).exists()

    if has_different_base_currency:
        raise ValidationError(
            "Posted journals use a different base currency from the current "
            "accounting configuration. Resolve the currency change before "
            "generating this ledger."
        )

    lines = (
        JournalLine.objects
        .filter(
            account=account,
            journal__society=society,
            journal__status__in=[
                JournalEntry.Status.POSTED,
                JournalEntry.Status.REVERSED,
            ],
        )
        .select_related("journal")
        .order_by(
            "journal__journal_date",
            "journal__created_at",
            "created_at",
            "pk",
        )
    )

    opening_debits = Decimal("0.00")
    opening_credits = Decimal("0.00")
    period_debits = Decimal("0.00")
    period_credits = Decimal("0.00")
    entries = []

    for line in lines:
        journal = line.journal
        debit = line.base_debit_amount
        credit = line.base_credit_amount

        if start_date and journal.journal_date < start_date:
            opening_debits += debit
            opening_credits += credit
            continue

        if end_date and journal.journal_date > end_date:
            continue

        period_debits += debit
        period_credits += credit

        entries.append({
            "journal_id": str(journal.pk),
            "journal_number": journal.journal_number,
            "journal_date": journal.journal_date,
            "reference": journal.reference,
            "description": journal.description,
            "line_description": line.description,
            "status": journal.status,
            "is_reversal": journal.reversal_of_id is not None,
            "reversal_of_id": (
                str(journal.reversal_of_id)
                if journal.reversal_of_id else None
            ),
            "debit": debit,
            "credit": credit,
        })

    if account.normal_balance == Account.NormalBalance.DEBIT:
        opening_balance = opening_debits - opening_credits
        running_balance = opening_balance
    else:
        opening_balance = opening_credits - opening_debits
        running_balance = opening_balance

    for entry in entries:
        if account.normal_balance == Account.NormalBalance.DEBIT:
            running_balance += entry["debit"] - entry["credit"]
        else:
            running_balance += entry["credit"] - entry["debit"]

        entry["running_balance"] = running_balance

    return {
        "society_id": str(society.pk),
        "account_id": str(account.pk),
        "account_code": account.code,
        "account_name": account.name,
        "account_type": account.account_type,
        "normal_balance": account.normal_balance,
        "base_currency": base_currency,
        "start_date": start_date,
        "end_date": end_date,
        "opening_balance": opening_balance,
        "total_debits": period_debits,
        "total_credits": period_credits,
        "closing_balance": running_balance,
        "entries": entries,
    }


def get_trial_balance(
    user,
    society,
    as_of_date=None,
):
    """
    Return a read-only, base-currency trial balance as at a given date.

    All cooperative ledger accounts are included, including accounts
    with zero balances and inactive accounts with historical balances.
    """

    require_society_permission(
        user,
        society,
        "accounting.view",
    )

    if as_of_date is None:
        as_of_date = timezone.localdate()

    validate_report_date(as_of_date, "Trial balance date")
    try:
        configuration = AccountingConfiguration.objects.get(
            society=society,
        )
    except AccountingConfiguration.DoesNotExist:
        raise ValidationError(
            "Accounting configuration must exist before generating "
            "the trial balance."
        )

    base_currency = configuration.base_currency

    posted_statuses = [
        JournalEntry.Status.POSTED,
        JournalEntry.Status.REVERSED,
    ]

    journals = JournalEntry.objects.filter(
        society=society,
        status__in=posted_statuses,
        journal_date__lte=as_of_date,
    )

    if journals.exclude(base_currency=base_currency).exists():
        raise ValidationError(
            "Posted journals use a different base currency from the "
            "current accounting configuration. Resolve the currency "
            "change before generating this trial balance."
        )

    account_totals = (
        JournalLine.objects
        .filter(journal__in=journals)
        .values("account_id")
        .annotate(
            total_debits=Sum("base_debit_amount"),
            total_credits=Sum("base_credit_amount"),
        )
    )

    totals_by_account = {
        item["account_id"]: item
        for item in account_totals
    }

    accounts = Account.objects.filter(
        society=society,
    ).order_by("code")

    account_rows = []
    grand_total_debits = Decimal("0.00")
    grand_total_credits = Decimal("0.00")

    for account in accounts:
        totals = totals_by_account.get(account.pk, {})

        debits = totals.get("total_debits") or Decimal("0.00")
        credits = totals.get("total_credits") or Decimal("0.00")

        net_balance = debits - credits

        debit_balance = max(net_balance, Decimal("0.00"))
        credit_balance = max(-net_balance, Decimal("0.00"))

        grand_total_debits += debit_balance
        grand_total_credits += credit_balance

        account_rows.append({
            "account_id": str(account.pk),
            "account_code": account.code,
            "account_name": account.name,
            "account_type": account.account_type,
            "normal_balance": account.normal_balance,
            "is_active": account.is_active,
            "total_debits": debits,
            "total_credits": credits,
            "debit_balance": debit_balance,
            "credit_balance": credit_balance,
        })

    difference = grand_total_debits - grand_total_credits

    return {
        "society_id": str(society.pk),
        "as_of_date": as_of_date,
        "base_currency": base_currency,
        "accounts": account_rows,
        "total_debits": grand_total_debits,
        "total_credits": grand_total_credits,
        "difference": difference,
        "is_balanced": difference == Decimal("0.00"),
    }
def get_income_statement(
    user,
    society,
    start_date,
    end_date,
):
    """
    Return a read-only income statement for a selected reporting period.

    Income balances are calculated as credits minus debits.
    Expense balances are calculated as debits minus credits.
    """

    require_society_permission(
        user,
        society,
        "accounting.view",
    )
    validate_report_date(start_date, "Reporting start date")
    validate_report_date(end_date, "Reporting end date")
    if start_date > end_date:
        raise ValidationError(
            "The reporting start date cannot be after the end date."
        )

    try:
        configuration = AccountingConfiguration.objects.get(
            society=society,
        )
    except AccountingConfiguration.DoesNotExist:
        raise ValidationError(
            "Accounting configuration must exist before generating "
            "the income statement."
        )

    base_currency = configuration.base_currency

    posted_statuses = [
        JournalEntry.Status.POSTED,
        JournalEntry.Status.REVERSED,
    ]

    journals = JournalEntry.objects.filter(
        society=society,
        status__in=posted_statuses,
        journal_date__gte=start_date,
        journal_date__lte=end_date,
    )

    if journals.exclude(base_currency=base_currency).exists():
        raise ValidationError(
            "Posted journals use a different base currency from the "
            "current accounting configuration. Resolve the currency "
            "change before generating this income statement."
        )

    account_totals = (
        JournalLine.objects
        .filter(
            journal__in=journals,
            account__account_type__in=[
                Account.AccountType.INCOME,
                Account.AccountType.EXPENSE,
            ],
        )
        .values("account_id")
        .annotate(
            total_debits=Sum("base_debit_amount"),
            total_credits=Sum("base_credit_amount"),
        )
    )

    totals_by_account = {
        item["account_id"]: item
        for item in account_totals
    }

    accounts = Account.objects.filter(
        society=society,
        account_type__in=[
            Account.AccountType.INCOME,
            Account.AccountType.EXPENSE,
        ],
    ).order_by("account_type", "code")

    income_rows = []
    expense_rows = []

    total_income = Decimal("0.00")
    total_expenses = Decimal("0.00")

    for account in accounts:
        totals = totals_by_account.get(account.pk, {})

        debits = totals.get("total_debits") or Decimal("0.00")
        credits = totals.get("total_credits") or Decimal("0.00")

        if account.account_type == Account.AccountType.INCOME:
            balance = credits - debits
            total_income += balance

            income_rows.append({
                "account_id": str(account.pk),
                "account_code": account.code,
                "account_name": account.name,
                "is_active": account.is_active,
                "total_debits": debits,
                "total_credits": credits,
                "balance": balance,
            })

        elif account.account_type == Account.AccountType.EXPENSE:
            balance = debits - credits
            total_expenses += balance

            expense_rows.append({
                "account_id": str(account.pk),
                "account_code": account.code,
                "account_name": account.name,
                "is_active": account.is_active,
                "total_debits": debits,
                "total_credits": credits,
                "balance": balance,
            })

    net_surplus_or_deficit = total_income - total_expenses

    return {
        "society_id": str(society.pk),
        "start_date": start_date,
        "end_date": end_date,
        "base_currency": base_currency,
        "income_accounts": income_rows,
        "expense_accounts": expense_rows,
        "total_income": total_income,
        "total_expenses": total_expenses,
        "net_surplus_or_deficit": net_surplus_or_deficit,
        "is_surplus": net_surplus_or_deficit >= Decimal("0.00"),
    }
@transaction.atomic
def _post_savings_accounting_transaction(
    user,
    society,
    event_code,
    transaction_id,
    transaction_date,
    amount,
    reference="",
    description="",
    deposit_mode="verified",
):
    """
    Create and post a balanced accounting journal for a verified
    Savings deposit or an approved Savings withdrawal.

    This is an internal service. It must only be called by the
    Savings workflow.
    """
    from uuid import UUID

    allowed_events = {
        "SAVINGS_DEPOSIT": {
            "debit_type": Account.AccountType.ASSET,
            "credit_type": Account.AccountType.LIABILITY,
            "description": "Savings deposit",
        },
        "SAVINGS_WITHDRAWAL": {
            "debit_type": Account.AccountType.LIABILITY,
            "credit_type": Account.AccountType.ASSET,
            "description": "Savings withdrawal",
        },
    }

    event = allowed_events.get(event_code)
    if event is None:
        raise ValidationError(
            "Unsupported Savings accounting event."
        )

    if event_code == "SAVINGS_DEPOSIT":
        if deposit_mode == "verified":
            required_permission = "savings.verify"
        elif deposit_mode == "direct":
            required_permission = "savings.record"
        else:
            raise ValidationError(
                "Invalid Savings deposit posting mode."
            )
    else:
        if deposit_mode != "verified":
            raise ValidationError(
                "Direct posting mode is only valid for Savings deposits."
            )
        required_permission = "savings.approve_withdrawal"

    require_society_permission(
        user,
        society,
        required_permission,
    )

    if event_code == "SAVINGS_DEPOSIT" and deposit_mode == "direct":
        from apps.savings.models import SavingsConfiguration

        savings_configuration = (
            SavingsConfiguration.objects
            .select_for_update()
            .filter(society=society)
            .first()
        )

        if (
            savings_configuration is None
            or savings_configuration.require_deposit_verification
        ):
            raise ValidationError(
                "Direct Savings deposit posting is not enabled for this cooperative."
            )

    try:
        transaction_uuid = UUID(str(transaction_id))
    except (ValueError, TypeError, AttributeError):
        raise ValidationError(
            "A valid Savings transaction ID is required."
        )

    if (
        not isinstance(transaction_date, date)
        or isinstance(transaction_date, datetime)
    ):
        raise ValidationError(
            "Transaction date must be a valid date."
        )

    try:
        amount = Decimal(str(amount))
    except (InvalidOperation, TypeError, ValueError):
        raise ValidationError(
            "Transaction amount must be a valid decimal."
        )

    if not amount.is_finite() or amount <= 0:
        raise ValidationError(
            "Transaction amount must be greater than zero."
        )

    if amount.adjusted() > 17:
        raise ValidationError(
            "Transaction amount exceeds the supported accounting limit."
        )

    try:
        normalized_amount = amount.quantize(Decimal("0.01"))
    except InvalidOperation:
        raise ValidationError(
            "Transaction amount exceeds the supported accounting precision."
        )

    if amount != normalized_amount:
        raise ValidationError(
            "Transaction amount cannot have more than two decimal places."
        )

    amount = normalized_amount

    if reference and len(reference) > 100:
        raise ValidationError(
            "Reference cannot exceed 100 characters."
        )

    if description and len(description) > 255:
        raise ValidationError(
            "Description cannot exceed 255 characters."
        )

    journal_number = f"SAV-{transaction_uuid}"

    configuration = (
        AccountingConfiguration.objects
        .select_for_update()
        .filter(society=society)
        .first()
    )

    if configuration is None:
        raise ValidationError(
            "Accounting configuration is required before posting Savings transactions."
        )

    if JournalEntry.objects.filter(
        society=society,
        journal_number=journal_number,
    ).exists():
        raise ValidationError(
            "An accounting journal already exists for this Savings transaction."
        )

    mapping = (
        AccountMapping.objects
        .select_for_update()
        .filter(
            society=society,
            event_code=event_code,
            is_active=True,
        )
        .first()
    )

    if mapping is None:
        raise ValidationError(
            f"No active account mapping exists for {event_code}."
        )

    account_ids = sorted([
        mapping.debit_account_id,
        mapping.credit_account_id,
    ])

    locked_accounts = {
        account.pk: account
        for account in Account.objects.select_for_update()
        .filter(
            society=society,
            pk__in=account_ids,
        )
        .order_by("pk")
    }

    debit_account = locked_accounts.get(
        mapping.debit_account_id
    )
    credit_account = locked_accounts.get(
        mapping.credit_account_id
    )

    if debit_account is None or credit_account is None:
        raise ValidationError(
            "Mapped accounting accounts must belong to this cooperative."
        )

    if not debit_account.is_active or not credit_account.is_active:
        raise ValidationError(
            "Both mapped accounting accounts must be active."
        )

    if debit_account.account_type != event["debit_type"]:
        raise ValidationError(
            "The mapped debit account has an incorrect account type."
        )

    if credit_account.account_type != event["credit_type"]:
        raise ValidationError(
            "The mapped credit account has an incorrect account type."
        )

    periods = list(
        AccountingPeriod.objects
        .select_for_update()
        .filter(
            society=society,
            start_date__lte=transaction_date,
            end_date__gte=transaction_date,
            status=AccountingPeriod.Status.OPEN,
        )[:2]
    )

    if len(periods) != 1:
        raise ValidationError(
            "Exactly one open accounting period must cover the Savings transaction date."
        )

    period = periods[0]

    currency = configuration.base_currency

    journal = JournalEntry(
        society=society,
        period=period,
        journal_number=journal_number,
        journal_date=transaction_date,
        currency=currency,
        base_currency=currency,
        exchange_rate_to_base=Decimal("1"),
        reference=reference or str(transaction_uuid),
        description=(
            description.strip()
            if description
            else event["description"]
        ),
        status=JournalEntry.Status.DRAFT,
        created_by=user,
    )

    journal.full_clean()
    journal.save()

    record_audit_event(
        event_type="JOURNAL_CREATED",
        source=AuditEvent.EventSource.USER,
        object_type="JournalEntry",
        object_id=journal.pk,
        society=society,
        actor=user,
        details={
            "journal_number": journal_number,
            "source": "SAVINGS",
            "event_code": event_code,
            "savings_transaction_id": str(transaction_uuid),
        },
    )

    journal_lines = [
        {
            "account": debit_account,
            "debit_amount": amount,
            "credit_amount": Decimal("0.00"),
        },
        {
            "account": credit_account,
            "debit_amount": Decimal("0.00"),
            "credit_amount": amount,
        },
    ]

    for line_data in journal_lines:
        line = JournalLine(
            journal=journal,
            account=line_data["account"],
            description=event["description"],
            debit_amount=line_data["debit_amount"],
            credit_amount=line_data["credit_amount"],
            base_debit_amount=line_data["debit_amount"],
            base_credit_amount=line_data["credit_amount"],
        )

        line.full_clean()
        line.save()

        record_audit_event(
            event_type="JOURNAL_LINE_CREATED",
            source=AuditEvent.EventSource.USER,
            object_type="JournalLine",
            object_id=line.pk,
            society=society,
            actor=user,
            details={
                "journal_id": str(journal.pk),
                "account_id": str(line.account_id),
                "source": "SAVINGS",
                "event_code": event_code,
            },
        )

    journal, _validated_lines, _validated_totals = (
        _validate_journal_entry_for_posting(society, journal)
    )

    journal.status = JournalEntry.Status.POSTED
    journal.posted_by = user
    journal.posted_at = timezone.now()

    journal.full_clean()
    journal.save(
        update_fields=[
            "status",
            "posted_by",
            "posted_at",
            "updated_at",
        ]
    )

    record_audit_event(
        event_type="JOURNAL_POSTED",
        source=AuditEvent.EventSource.USER,
        object_type="JournalEntry",
        object_id=journal.pk,
        society=society,
        actor=user,
        details={
            "journal_number": journal_number,
            "source": "SAVINGS",
            "event_code": event_code,
            "amount": str(amount),
            "currency": currency,
        },
    )

    return journal


@transaction.atomic
def _post_loan_disbursement_accounting_transaction(
    user,
    society,
    bank_transaction,
):
    """
    Internally create and post the accounting journal for a successful
    bank-confirmed loan disbursement.

    This helper must only be invoked by the Banking outcome workflow.
    The Banking service enforces the user's banking permission.
    """

    from zoneinfo import ZoneInfo

    from apps.banking.models import (
        BankAccount,
        BankTransaction,
        PaymentInstruction,
    )

    if bank_transaction.society_id != society.pk:
        raise ValidationError(
            "The bank transaction does not belong to this cooperative."
        )

    if (
        bank_transaction.transaction_status
        != BankTransaction.TransactionStatus.SUCCESSFUL
    ):
        raise ValidationError(
            "Only successful bank transactions can be posted."
        )

    if bank_transaction.source != BankTransaction.TransactionSource.USER:
        raise ValidationError(
            "Only manually confirmed bank transactions are supported."
        )

    if bank_transaction.recorded_by_id != user.pk:
        raise ValidationError(
            "The bank transaction recorder must match the posting user."
        )

    instruction = (
        PaymentInstruction.objects
        .select_related("batch", "society")
        .get(
            pk=bank_transaction.payment_instruction_id,
            society=society,
        )
    )

    if (
        instruction.payment_purpose
        != PaymentInstruction.PaymentPurpose.LOAN_DISBURSEMENT
    ):
        raise ValidationError(
            "This accounting workflow only supports loan disbursements."
        )

    if instruction.status != PaymentInstruction.Status.SUCCESSFUL:
        raise ValidationError(
            "The loan payment instruction must be successful."
        )

    if instruction.amount != bank_transaction.amount:
        raise ValidationError(
            "The bank transaction amount must match the loan disbursement."
        )

    if bank_transaction.transaction_date is None:
        raise ValidationError(
            "A bank-confirmed transaction date is required "
            "for loan disbursement accounting."
        )

    if not timezone.is_aware(bank_transaction.transaction_date):
        raise ValidationError(
            "The bank transaction date must include timezone information."
        )

    transaction_date = timezone.localtime(
        bank_transaction.transaction_date,
        ZoneInfo("Africa/Lagos"),
    ).date()

    amount = bank_transaction.amount

    if amount <= 0 or amount.as_tuple().exponent < -2:
        raise ValidationError(
            "The loan disbursement amount must be positive "
            "and cannot exceed two decimal places."
        )

    configuration = (
        AccountingConfiguration.objects
        .select_for_update()
        .filter(society=society)
        .first()
    )

    if configuration is None:
        raise ValidationError(
            "Accounting configuration is required before posting "
            "loan disbursements."
        )

    if configuration.loans_receivable_account_id is None:
        raise ValidationError(
            "A loans receivable account must be configured "
            "before posting loan disbursements."
        )

    bank_account = (
        BankAccount.objects
        .select_for_update(of=("self",))
        .select_related("ledger_account")
        .filter(
            pk=instruction.batch.debit_account_id,
            society=society,
        )
        .first()
    )

    if bank_account is None or not bank_account.is_active:
        raise ValidationError(
            "The source bank account must exist and be active."
        )

    if bank_account.ledger_account_id is None:
        raise ValidationError(
            "The source bank account must be linked to an accounting "
            "ledger account."
        )

    currency = configuration.base_currency

    if bank_account.currency.upper() != currency:
        raise ValidationError(
            "The source bank account currency must match the "
            "cooperative's accounting base currency."
        )

    account_ids = sorted([
        configuration.loans_receivable_account_id,
        bank_account.ledger_account_id,
    ])

    locked_accounts = {
        account.pk: account
        for account in Account.objects
        .select_for_update()
        .filter(
            society=society,
            pk__in=account_ids,
        )
        .order_by("pk")
    }

    loans_receivable_account = locked_accounts.get(
        configuration.loans_receivable_account_id
    )
    bank_ledger_account = locked_accounts.get(
        bank_account.ledger_account_id
    )

    if loans_receivable_account is None or bank_ledger_account is None:
        raise ValidationError(
            "Both accounting accounts must belong to this cooperative."
        )

    if (
        not loans_receivable_account.is_active
        or not bank_ledger_account.is_active
    ):
        raise ValidationError(
            "Both accounting accounts must be active."
        )

    if (
        loans_receivable_account.account_type
        != Account.AccountType.ASSET
        or bank_ledger_account.account_type
        != Account.AccountType.ASSET
    ):
        raise ValidationError(
            "Loans receivable and bank ledger accounts must both "
            "be asset accounts."
        )

    if loans_receivable_account.pk == bank_ledger_account.pk:
        raise ValidationError(
            "Loans receivable and bank ledger accounts must be different."
        )

    journal_number = f"BNK-{bank_transaction.pk}"

    if JournalEntry.objects.filter(
        society=society,
        journal_number=journal_number,
    ).exists():
        raise ValidationError(
            "An accounting journal already exists for this "
            "loan disbursement."
        )

    if JournalEntry.objects.filter(
        bank_transaction=bank_transaction,
    ).exists():
        raise ValidationError(
            "This bank transaction already has an accounting journal."
        )

    periods = list(
        AccountingPeriod.objects
        .select_for_update()
        .filter(
            society=society,
            start_date__lte=transaction_date,
            end_date__gte=transaction_date,
            status=AccountingPeriod.Status.OPEN,
        )[:2]
    )

    if len(periods) != 1:
        raise ValidationError(
            "Exactly one open accounting period must cover "
            "the loan disbursement date."
        )

    period = periods[0]

    reference = (
        bank_transaction.bank_reference
        or instruction.source_reference
    )

    description = (
        f"Loan disbursement - {instruction.source_reference or instruction.pk}"
    )

    journal = JournalEntry(
        society=society,
        period=period,
        bank_transaction=bank_transaction,
        journal_number=journal_number,
        journal_date=transaction_date,
        currency=currency,
        base_currency=currency,
        exchange_rate_to_base=Decimal("1"),
        reference=reference[:100],
        description=description,
        status=JournalEntry.Status.DRAFT,
        created_by=user,
    )

    journal.full_clean()
    journal.save()

    record_audit_event(
        event_type="JOURNAL_CREATED",
        source=AuditEvent.EventSource.USER,
        object_type="JournalEntry",
        object_id=journal.pk,
        society=society,
        actor=user,
        details={
            "journal_number": journal_number,
            "source": "BANKING",
            "event_code": "LOAN_DISBURSEMENT",
            "bank_transaction_id": str(bank_transaction.pk),
            "payment_instruction_id": str(instruction.pk),
        },
    )

    journal_lines = [
        {
            "account": loans_receivable_account,
            "debit_amount": amount,
            "credit_amount": Decimal("0.00"),
        },
        {
            "account": bank_ledger_account,
            "debit_amount": Decimal("0.00"),
            "credit_amount": amount,
        },
    ]

    for line_data in journal_lines:
        line = JournalLine(
            journal=journal,
            account=line_data["account"],
            description="Loan disbursement",
            debit_amount=line_data["debit_amount"],
            credit_amount=line_data["credit_amount"],
            base_debit_amount=line_data["debit_amount"],
            base_credit_amount=line_data["credit_amount"],
        )

        line.full_clean()
        line.save()

        record_audit_event(
            event_type="JOURNAL_LINE_CREATED",
            source=AuditEvent.EventSource.USER,
            object_type="JournalLine",
            object_id=line.pk,
            society=society,
            actor=user,
            details={
                "journal_id": str(journal.pk),
                "account_id": str(line.account_id),
                "source": "BANKING",
                "event_code": "LOAN_DISBURSEMENT",
            },
        )

    journal, _validated_lines, _validated_totals = (
        _validate_journal_entry_for_posting(
            society,
            journal,
        )
    )

    journal.status = JournalEntry.Status.POSTED
    journal.posted_by = user
    journal.posted_at = timezone.now()

    journal.full_clean()
    journal.save(
        update_fields=[
            "status",
            "posted_by",
            "posted_at",
            "updated_at",
        ]
    )

    record_audit_event(
        event_type="JOURNAL_POSTED",
        source=AuditEvent.EventSource.USER,
        object_type="JournalEntry",
        object_id=journal.pk,
        society=society,
        actor=user,
        details={
            "journal_number": journal_number,
            "source": "BANKING",
            "event_code": "LOAN_DISBURSEMENT",
            "bank_transaction_id": str(bank_transaction.pk),
            "amount": str(amount),
            "currency": currency,
        },
    )

    return journal
