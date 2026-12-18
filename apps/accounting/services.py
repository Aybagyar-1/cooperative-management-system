from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from apps.accounts.services import require_society_permission
from apps.audit.models import AuditEvent
from apps.audit.services import record_audit_event
from apps.accounting.models import Account, AccountingConfiguration, AccountingPeriod, JournalEntry, JournalLine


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
            "total_debits": str(total_debits),
            "total_credits": str(total_credits),
            "total_base_debits": str(total_base_debits),
            "total_base_credits": str(total_base_credits),
            "line_count": len(lines),
            "posted_at": journal.posted_at.isoformat(),
        },
    )

    return journal
