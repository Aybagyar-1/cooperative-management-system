from datetime import date
from decimal import Decimal

from django.core.exceptions import ValidationError, PermissionDenied
from django.test import TestCase
from django.contrib.auth import get_user_model

from apps.tenancy.models import Society
from apps.accounts.models import (
    SocietyPermission,
    SocietyRole,
    SocietyMembership,
)
from apps.audit.models import AuditEvent
from apps.accounting.services import (
    create_account,
    update_account,
    deactivate_account,
    activate_account,
    create_draft_journal,
    add_journal_line,
    update_journal_line,
    delete_journal_line,
    post_journal_entry,
)
from apps.accounting.models import (
    AccountingConfiguration,
    Account,
    AccountingPeriod,
    JournalEntry,
    JournalLine,
    AccountMapping,
)


User = get_user_model()


class AccountingModelTests(TestCase):

    def setUp(self):
        self.society = Society.objects.create(
            name="Test Cooperative",
            registration_number="ACC-TEST-001",
            status=Society.Status.ACTIVE,
        )

        self.other_society = Society.objects.create(
            name="Other Cooperative",
            registration_number="ACC-TEST-002",
            status=Society.Status.ACTIVE,
        )

    def create_account(self, society, code, name):
        return Account.objects.create(
            society=society,
            code=code,
            name=name,
            account_type=Account.AccountType.ASSET,
            normal_balance=Account.NormalBalance.DEBIT,
        )

    def test_accounting_configuration_defaults(self):
        config = AccountingConfiguration(
            society=self.society
        )
        config.full_clean()

        self.assertEqual(config.base_currency, "NGN")
        self.assertEqual(config.financial_year_start_month, 1)

    def test_currency_is_normalized_to_uppercase(self):
        config = AccountingConfiguration(
            society=self.society,
            base_currency="usd",
        )
        config.full_clean()

        self.assertEqual(config.base_currency, "USD")

    def test_invalid_currency_is_rejected(self):
        config = AccountingConfiguration(
            society=self.society,
            base_currency="US",
        )

        with self.assertRaises(ValidationError):
            config.full_clean()

    def test_invalid_financial_year_start_month_is_rejected(self):
        config = AccountingConfiguration(
            society=self.society,
            financial_year_start_month=13,
        )

        with self.assertRaises(ValidationError):
            config.full_clean()

    def test_account_parent_must_belong_to_same_society(self):
        parent = self.create_account(
            self.other_society,
            "1000",
            "Other Society Assets",
        )

        child = Account(
            society=self.society,
            parent=parent,
            code="1100",
            name="Cash",
            account_type=Account.AccountType.ASSET,
            normal_balance=Account.NormalBalance.DEBIT,
        )

        with self.assertRaises(ValidationError):
            child.full_clean()

    def test_account_cannot_be_its_own_parent(self):
        account = self.create_account(
            self.society,
            "1000",
            "Assets",
        )

        account.parent = account

        with self.assertRaises(ValidationError):
            account.full_clean()

    def test_duplicate_account_code_is_rejected_within_society(self):
        self.create_account(
            self.society,
            "1000",
            "Cash",
        )

        duplicate = Account(
            society=self.society,
            code="1000",
            name="Another Cash Account",
            account_type=Account.AccountType.ASSET,
            normal_balance=Account.NormalBalance.DEBIT,
        )

        with self.assertRaises(ValidationError):
            duplicate.full_clean()

    def test_same_account_code_is_allowed_in_another_society(self):
        self.create_account(
            self.society,
            "1000",
            "Cash",
        )

        other_account = self.create_account(
            self.other_society,
            "1000",
            "Cash",
        )

        self.assertEqual(other_account.code, "1000")

    def test_accounting_period_rejects_invalid_date_range(self):
        period = AccountingPeriod(
            society=self.society,
            fiscal_year=2026,
            period_number=1,
            name="January 2026",
            start_date=date(2026, 1, 31),
            end_date=date(2026, 1, 1),
        )

        with self.assertRaises(ValidationError):
            period.full_clean()

    def test_accounting_period_rejects_overlapping_period(self):
        AccountingPeriod.objects.create(
            society=self.society,
            fiscal_year=2026,
            period_number=1,
            name="January 2026",
            start_date=date(2026, 1, 1),
            end_date=date(2026, 1, 31),
        )

        overlapping = AccountingPeriod(
            society=self.society,
            fiscal_year=2026,
            period_number=2,
            name="Overlapping Period",
            start_date=date(2026, 1, 20),
            end_date=date(2026, 2, 19),
        )

        with self.assertRaises(ValidationError):
            overlapping.full_clean()

    def test_periods_may_overlap_between_different_societies(self):
        AccountingPeriod.objects.create(
            society=self.society,
            fiscal_year=2026,
            period_number=1,
            name="January 2026",
            start_date=date(2026, 1, 1),
            end_date=date(2026, 1, 31),
        )

        other_period = AccountingPeriod(
            society=self.other_society,
            fiscal_year=2026,
            period_number=1,
            name="January 2026",
            start_date=date(2026, 1, 1),
            end_date=date(2026, 1, 31),
        )

        other_period.full_clean()
        self.assertEqual(other_period.society, self.other_society)


class JournalAndMappingTests(TestCase):

    def setUp(self):
        self.society = Society.objects.create(
            name="Journal Test Cooperative",
            registration_number="JRN-001",
            status=Society.Status.ACTIVE,
        )
        self.other_society = Society.objects.create(
            name="Other Journal Cooperative",
            registration_number="JRN-002",
            status=Society.Status.ACTIVE,
        )
        self.user = User.objects.create_user(
            username="journal_test_user",
            password="testpassword123",
        )
        self.period = AccountingPeriod.objects.create(
            society=self.society,
            fiscal_year=2026,
            period_number=1,
            name="January 2026",
            start_date=date(2026, 1, 1),
            end_date=date(2026, 1, 31),
        )
        self.account = Account.objects.create(
            society=self.society,
            code="1000",
            name="Cash",
            account_type=Account.AccountType.ASSET,
            normal_balance=Account.NormalBalance.DEBIT,
        )
        self.other_account = Account.objects.create(
            society=self.other_society,
            code="1000",
            name="Cash",
            account_type=Account.AccountType.ASSET,
            normal_balance=Account.NormalBalance.DEBIT,
        )

    def create_journal(self, **overrides):
        values = {
            "society": self.society,
            "period": self.period,
            "journal_number": "JV-001",
            "journal_date": date(2026, 1, 15),
            "currency": "NGN",
            "base_currency": "NGN",
            "exchange_rate_to_base": 1,
            "description": "Test journal entry",
            "created_by": self.user,
        }
        values.update(overrides)
        return JournalEntry(**values)

    def test_journal_currency_is_normalized(self):
        journal = self.create_journal(
            currency="usd",
            base_currency="ngn",
            exchange_rate_to_base="1500",
        )
        journal.full_clean()

        self.assertEqual(journal.currency, "USD")
        self.assertEqual(journal.base_currency, "NGN")

    def test_journal_rejects_period_from_another_society(self):
        journal = self.create_journal(
            period=AccountingPeriod.objects.create(
                society=self.other_society,
                fiscal_year=2026,
                period_number=1,
                name="January 2026",
                start_date=date(2026, 1, 1),
                end_date=date(2026, 1, 31),
            )
        )

        with self.assertRaises(ValidationError):
            journal.full_clean()

    def test_journal_date_must_fall_within_period(self):
        journal = self.create_journal(
            journal_date=date(2026, 2, 1),
        )

        with self.assertRaises(ValidationError):
            journal.full_clean()

    def test_same_currency_requires_exchange_rate_of_one(self):
        journal = self.create_journal(
            exchange_rate_to_base="1500",
        )

        with self.assertRaises(ValidationError):
            journal.full_clean()

    def test_journal_line_rejects_account_from_another_society(self):
        journal = self.create_journal()
        journal.full_clean()
        journal.save()

        line = JournalLine(
            journal=journal,
            account=self.other_account,
            debit_amount="100.00",
        )

        with self.assertRaises(ValidationError):
            line.full_clean()

    def test_posted_journal_rejects_new_lines(self):
        journal = self.create_journal(
            status=JournalEntry.Status.POSTED,
        )
        journal.save()

        line = JournalLine(
            journal=journal,
            account=self.account,
            debit_amount="100.00",
        )

        with self.assertRaises(ValidationError):
            line.full_clean()

    def test_account_mapping_rejects_foreign_society_account(self):
        mapping = AccountMapping(
            society=self.society,
            event_code="TEST_EVENT",
            debit_account=self.account,
            credit_account=self.other_account,
        )

        with self.assertRaises(ValidationError):
            mapping.full_clean()

    def test_account_mapping_rejects_same_debit_and_credit_account(self):
        mapping = AccountMapping(
            society=self.society,
            event_code="TEST_EVENT",
            debit_account=self.account,
            credit_account=self.account,
        )

        with self.assertRaises(ValidationError):
            mapping.full_clean()


class AccountServiceTestMixin:

    def setUp(self):
        self.society = Society.objects.create(
            name="Service Test Cooperative",
            registration_number="ACC-SVC-001",
            status=Society.Status.ACTIVE,
        )

        self.other_society = Society.objects.create(
            name="Other Service Cooperative",
            registration_number="ACC-SVC-002",
            status=Society.Status.ACTIVE,
        )

        self.user = User.objects.create_user(
            username="account_manager",
            password="testpassword123",
        )

        self.permission, _ = SocietyPermission.objects.get_or_create(
            code="accounting.manage_accounts",
            defaults={
                "name": "Manage Accounts",
                "category": "Accounting",
            },
        )

        self.role = SocietyRole.objects.create(
            society=self.society,
            name="Financial Secretary",
            code="financial-secretary",
        )
        self.role.permissions.add(self.permission)

        SocietyMembership.objects.create(
            user=self.user,
            society=self.society,
            role=self.role,
        )

    def create_account(self, society, code, name, active=True):
        return Account.objects.create(
            society=society,
            code=code,
            name=name,
            account_type=Account.AccountType.ASSET,
            normal_balance=Account.NormalBalance.DEBIT,
            is_active=active,
        )


class AccountManagementServiceTests(AccountServiceTestMixin, TestCase):

    def test_authorized_user_can_create_account(self):
        account = create_account(
            user=self.user,
            society=self.society,
            code="1000",
            name="Cash",
            account_type=Account.AccountType.ASSET,
            normal_balance=Account.NormalBalance.DEBIT,
        )

        self.assertEqual(account.society, self.society)
        self.assertEqual(account.code, "1000")
        self.assertTrue(account.is_active)
        self.assertFalse(account.is_system)

    def test_account_creation_records_audit_event(self):
        account = create_account(
            user=self.user,
            society=self.society,
            code="1100",
            name="Bank",
            account_type=Account.AccountType.ASSET,
            normal_balance=Account.NormalBalance.DEBIT,
        )

        event = AuditEvent.objects.get(
            event_type="ACCOUNT_CREATED",
            object_id=str(account.pk),
        )

        self.assertEqual(event.society, self.society)
        self.assertEqual(event.actor, self.user)
        self.assertEqual(event.source, AuditEvent.EventSource.USER)
        self.assertEqual(event.details["code"], "1100")

    def test_user_without_permission_cannot_create_account(self):
        unauthorized_user = User.objects.create_user(
            username="unauthorized",
            password="testpassword123",
        )

        with self.assertRaises(PermissionDenied):
            create_account(
                user=unauthorized_user,
                society=self.society,
                code="1200",
                name="Receivables",
                account_type=Account.AccountType.ASSET,
                normal_balance=Account.NormalBalance.DEBIT,
            )

        self.assertFalse(
            Account.objects.filter(
                society=self.society,
                code="1200",
            ).exists()
        )

    def test_foreign_society_parent_is_rejected(self):
        parent = self.create_account(
            self.other_society,
            "1000",
            "Foreign Assets",
        )

        with self.assertRaises(ValidationError):
            create_account(
                user=self.user,
                society=self.society,
                code="1100",
                name="Cash",
                account_type=Account.AccountType.ASSET,
                normal_balance=Account.NormalBalance.DEBIT,
                parent=parent,
            )

    def test_inactive_parent_is_rejected(self):
        parent = self.create_account(
            self.society,
            "1000",
            "Inactive Assets",
            active=False,
        )

        with self.assertRaises(ValidationError):
            create_account(
                user=self.user,
                society=self.society,
                code="1100",
                name="Cash",
                account_type=Account.AccountType.ASSET,
                normal_balance=Account.NormalBalance.DEBIT,
                parent=parent,
            )

    def test_duplicate_account_code_is_rejected(self):
        self.create_account(
            self.society,
            "1000",
            "Existing Cash",
        )

        with self.assertRaises(ValidationError):
            create_account(
                user=self.user,
                society=self.society,
                code="1000",
                name="Duplicate Cash",
                account_type=Account.AccountType.ASSET,
                normal_balance=Account.NormalBalance.DEBIT,
            )

        self.assertEqual(
            Account.objects.filter(
                society=self.society,
                code="1000",
            ).count(),
            1,
        )


class AccountUpdateServiceTests(AccountServiceTestMixin, TestCase):

    def test_authorized_user_can_update_account_name(self):
        account = self.create_account(
            self.society,
            "1000",
            "Cash",
        )

        updated = update_account(
            user=self.user,
            society=self.society,
            account=account,
            name="Cash and Cash Equivalents",
        )

        self.assertEqual(updated.name, "Cash and Cash Equivalents")

    def test_account_update_records_audit_event(self):
        account = self.create_account(
            self.society,
            "1000",
            "Cash",
        )

        update_account(
            user=self.user,
            society=self.society,
            account=account,
            name="Cash Account",
        )

        event = AuditEvent.objects.get(
            event_type="ACCOUNT_UPDATED",
            object_id=str(account.pk),
        )

        self.assertEqual(event.actor, self.user)
        self.assertEqual(event.society, self.society)
        self.assertEqual(event.details["before"]["name"], "Cash")
        self.assertEqual(event.details["after"]["name"], "Cash Account")

    def test_foreign_society_account_cannot_be_updated(self):
        account = self.create_account(
            self.other_society,
            "1000",
            "Foreign Cash",
        )

        with self.assertRaises(ValidationError):
            update_account(
                user=self.user,
                society=self.society,
                account=account,
                name="Unauthorized Change",
            )

        account.refresh_from_db()
        self.assertEqual(account.name, "Foreign Cash")

    def test_direct_circular_parent_assignment_is_rejected(self):
        account = self.create_account(
            self.society,
            "1000",
            "Cash",
        )

        with self.assertRaises(ValidationError):
            update_account(
                user=self.user,
                society=self.society,
                account=account,
                parent=account,
            )

    def test_indirect_circular_parent_assignment_is_rejected(self):
        parent = self.create_account(
            self.society,
            "1000",
            "Assets",
        )
        child = self.create_account(
            self.society,
            "1100",
            "Current Assets",
        )

        child.parent = parent
        child.save()

        with self.assertRaises(ValidationError):
            update_account(
                user=self.user,
                society=self.society,
                account=parent,
                parent=child,
            )

    def test_account_code_cannot_change_after_posted_journal_use(self):
        account = self.create_account(
            self.society,
            "1000",
            "Cash",
        )

        period = AccountingPeriod.objects.create(
            society=self.society,
            fiscal_year=2026,
            period_number=1,
            name="January 2026",
            start_date=date(2026, 1, 1),
            end_date=date(2026, 1, 31),
        )

        journal = JournalEntry.objects.create(
            society=self.society,
            period=period,
            journal_number="ACC-POSTED-001",
            journal_date=date(2026, 1, 15),
            currency="NGN",
            base_currency="NGN",
            exchange_rate_to_base=1,
            description="Posted test journal",
            status=JournalEntry.Status.POSTED,
            created_by=self.user,
        )

        JournalLine.objects.create(
            journal=journal,
            account=account,
            debit_amount="100.00",
            base_debit_amount="100.00",
        )

        with self.assertRaises(ValidationError):
            update_account(
                user=self.user,
                society=self.society,
                account=account,
                code="1010",
            )

        account.refresh_from_db()
        self.assertEqual(account.code, "1000")


class AccountDeactivationServiceTests(AccountServiceTestMixin, TestCase):

    def test_authorized_user_can_deactivate_account(self):
        account = self.create_account(self.society, "1000", "Cash")
        result = deactivate_account(self.user, self.society, account)
        account.refresh_from_db()
        self.assertFalse(account.is_active)
        self.assertEqual(result.pk, account.pk)

    def test_deactivation_records_audit_event(self):
        account = self.create_account(self.society, "1100", "Bank")
        deactivate_account(self.user, self.society, account)
        event = AuditEvent.objects.get(
            event_type="ACCOUNT_DEACTIVATED",
            object_id=str(account.pk),
        )
        self.assertEqual(event.society, self.society)
        self.assertEqual(event.actor, self.user)
        self.assertEqual(event.source, AuditEvent.EventSource.USER)
        self.assertTrue(event.details["before"]["is_active"])
        self.assertFalse(event.details["after"]["is_active"])

    def test_user_without_permission_cannot_deactivate_account(self):
        account = self.create_account(self.society, "1200", "Receivables")
        unauthorized_user = User.objects.create_user(
            username="unauthorized_account_user",
            password="testpassword123",
        )
        with self.assertRaises(PermissionDenied):
            deactivate_account(unauthorized_user, self.society, account)
        account.refresh_from_db()
        self.assertTrue(account.is_active)

    def test_foreign_society_account_cannot_be_deactivated(self):
        account = self.create_account(
            self.other_society, "1300", "Foreign Account"
        )
        with self.assertRaises(ValidationError):
            deactivate_account(self.user, self.society, account)
        account.refresh_from_db()
        self.assertTrue(account.is_active)

    def test_system_account_cannot_be_deactivated(self):
        account = self.create_account(self.society, "1400", "System Account")
        account.is_system = True
        account.save(update_fields=["is_system"])
        with self.assertRaises(ValidationError):
            deactivate_account(self.user, self.society, account)
        account.refresh_from_db()
        self.assertTrue(account.is_active)

    def test_account_used_in_posted_journal_cannot_be_deactivated(self):
        account = self.create_account(self.society, "1500", "Posted Cash")
        period = AccountingPeriod.objects.create(
            society=self.society,
            fiscal_year=2026,
            period_number=1,
            name="January 2026",
            start_date=date(2026, 1, 1),
            end_date=date(2026, 1, 31),
        )
        journal = JournalEntry.objects.create(
            society=self.society,
            period=period,
            journal_number="ACC-DEACT-POSTED-001",
            journal_date=date(2026, 1, 15),
            currency="NGN",
            base_currency="NGN",
            exchange_rate_to_base=1,
            description="Posted journal test",
            status=JournalEntry.Status.POSTED,
            created_by=self.user,
        )
        JournalLine.objects.create(
            journal=journal,
            account=account,
            debit_amount="100.00",
            base_debit_amount="100.00",
        )
        with self.assertRaises(ValidationError):
            deactivate_account(self.user, self.society, account)
        account.refresh_from_db()
        self.assertTrue(account.is_active)

    def test_account_with_active_children_cannot_be_deactivated(self):
        parent = self.create_account(self.society, "1600", "Assets")
        child = self.create_account(self.society, "1610", "Current Assets")
        child.parent = parent
        child.save(update_fields=["parent"])
        with self.assertRaises(ValidationError):
            deactivate_account(self.user, self.society, parent)
        parent.refresh_from_db()
        self.assertTrue(parent.is_active)

    def test_already_inactive_account_cannot_be_deactivated_again(self):
        account = self.create_account(
            self.society, "1700", "Inactive Account", active=False
        )
        with self.assertRaises(ValidationError):
            deactivate_account(self.user, self.society, account)
        account.refresh_from_db()
        self.assertFalse(account.is_active)


class AccountActivationServiceTests(AccountServiceTestMixin, TestCase):

    def test_authorized_user_can_activate_account(self):
        account = self.create_account(
            self.society, "1800", "Inactive Cash", active=False
        )
        result = activate_account(self.user, self.society, account)
        account.refresh_from_db()
        self.assertTrue(account.is_active)
        self.assertEqual(result.pk, account.pk)

    def test_activation_records_audit_event(self):
        account = self.create_account(
            self.society, "1810", "Inactive Bank", active=False
        )
        activate_account(self.user, self.society, account)
        event = AuditEvent.objects.get(
            event_type="ACCOUNT_ACTIVATED",
            object_id=str(account.pk),
        )
        self.assertEqual(event.society, self.society)
        self.assertEqual(event.actor, self.user)
        self.assertEqual(event.source, AuditEvent.EventSource.USER)
        self.assertFalse(event.details["before"]["is_active"])
        self.assertTrue(event.details["after"]["is_active"])

    def test_user_without_permission_cannot_activate_account(self):
        account = self.create_account(
            self.society, "1820", "Inactive Receivables", active=False
        )
        unauthorized_user = User.objects.create_user(
            username="unauthorized_activation_user",
            password="testpassword123",
        )
        with self.assertRaises(PermissionDenied):
            activate_account(unauthorized_user, self.society, account)
        account.refresh_from_db()
        self.assertFalse(account.is_active)

    def test_foreign_society_account_cannot_be_activated(self):
        account = self.create_account(
            self.other_society, "1830", "Foreign Inactive",
            active=False,
        )
        with self.assertRaises(ValidationError):
            activate_account(self.user, self.society, account)
        account.refresh_from_db()
        self.assertFalse(account.is_active)

    def test_account_with_inactive_parent_cannot_be_activated(self):
        parent = self.create_account(
            self.society, "1840", "Inactive Parent"
        )
        child = self.create_account(
            self.society, "1841", "Inactive Child", active=False
        )
        child.parent = parent
        child.save(update_fields=["parent"])

        parent.is_active = False
        parent.save(update_fields=["is_active"])

        with self.assertRaises(ValidationError):
            activate_account(self.user, self.society, child)

        child.refresh_from_db()
        self.assertFalse(child.is_active)

    def test_already_active_account_cannot_be_activated_again(self):
        account = self.create_account(
            self.society, "1850", "Active Cash"
        )
        with self.assertRaises(ValidationError):
            activate_account(self.user, self.society, account)
        account.refresh_from_db()
        self.assertTrue(account.is_active)


class JournalServiceTestMixin:
    def setUp(self):
        self.society = Society.objects.create(
            name="Journal Test Cooperative",
            registration_number="JRN-TEST-001",
            status=Society.Status.ACTIVE,
        )

        self.other_society = Society.objects.create(
            name="Other Journal Cooperative",
            registration_number="JRN-TEST-002",
            status=Society.Status.ACTIVE,
        )

        self.user = User.objects.create_user(
            username="journal_manager",
            password="testpassword123",
        )

        permission, _ = SocietyPermission.objects.get_or_create(
            code="accounting.manage_journals",
            defaults={
                "name": "Manage Journal Entries",
                "category": "Accounting",
            },
        )

        self.role = SocietyRole.objects.create(
            society=self.society,
            name="Financial Secretary",
            code="journal-financial-secretary",
        )
        self.role.permissions.add(permission)

        SocietyMembership.objects.create(
            user=self.user,
            society=self.society,
            role=self.role,
        )

        self.configuration = AccountingConfiguration.objects.create(
            society=self.society,
            base_currency="NGN",
        )

        self.period = AccountingPeriod.objects.create(
            society=self.society,
            fiscal_year=2026,
            period_number=12,
            name="December 2026",
            start_date=date(2026, 12, 1),
            end_date=date(2026, 12, 31),
            status=AccountingPeriod.Status.OPEN,
        )

    def create_journal(self, **overrides):
        data = {
            "user": self.user,
            "society": self.society,
            "period": self.period,
            "journal_number": "JRN-2026-001",
            "journal_date": date(2026, 12, 18),
            "currency": "NGN",
            "description": "Test journal entry",
        }
        data.update(overrides)
        return create_draft_journal(**data)


class DraftJournalCreationTests(JournalServiceTestMixin, TestCase):

    def test_authorized_user_can_create_draft_journal(self):
        journal = self.create_journal()

        self.assertEqual(journal.society, self.society)
        self.assertEqual(journal.period, self.period)
        self.assertEqual(journal.currency, "NGN")
        self.assertEqual(journal.base_currency, "NGN")
        self.assertEqual(journal.exchange_rate_to_base, 1)
        self.assertEqual(journal.status, JournalEntry.Status.DRAFT)
        self.assertEqual(journal.created_by, self.user)

    def test_foreign_currency_journal_requires_explicit_rate(self):
        with self.assertRaises(ValidationError):
            self.create_journal(currency="USD")

    def test_foreign_currency_journal_accepts_explicit_rate(self):
        journal = self.create_journal(
            currency="USD",
            exchange_rate_to_base="1500.500000000000",
        )

        self.assertEqual(journal.currency, "USD")
        self.assertEqual(journal.base_currency, "NGN")
        self.assertEqual(
            journal.exchange_rate_to_base,
            Decimal("1500.500000000000"),
        )

    def test_non_positive_exchange_rate_is_rejected(self):
        for rate in ("0", "-1"):
            with self.subTest(rate=rate):
                with self.assertRaises(ValidationError):
                    self.create_journal(
                        journal_number=f"JRN-RATE-{rate}",
                        currency="USD",
                        exchange_rate_to_base=rate,
                    )

    def test_same_currency_requires_rate_of_one(self):
        with self.assertRaises(ValidationError):
            self.create_journal(exchange_rate_to_base="2")

    def test_user_without_permission_cannot_create_journal(self):
        unauthorized_user = User.objects.create_user(
            username="unauthorized_journal_user",
            password="testpassword123",
        )

        with self.assertRaises(PermissionDenied):
            self.create_journal(user=unauthorized_user)

    def test_foreign_society_period_is_rejected(self):
        foreign_period = AccountingPeriod.objects.create(
            society=self.other_society,
            fiscal_year=2026,
            period_number=12,
            name="Other December 2026",
            start_date=date(2026, 12, 1),
            end_date=date(2026, 12, 31),
        )

        with self.assertRaises(ValidationError):
            self.create_journal(period=foreign_period)

    def test_closed_period_rejects_journal_creation(self):
        self.period.status = AccountingPeriod.Status.CLOSED
        self.period.save(update_fields=["status"])

        with self.assertRaises(ValidationError):
            self.create_journal()

    def test_locked_period_rejects_journal_creation(self):
        self.period.status = AccountingPeriod.Status.LOCKED
        self.period.save(update_fields=["status"])

        with self.assertRaises(ValidationError):
            self.create_journal()

    def test_journal_date_outside_period_is_rejected(self):
        with self.assertRaises(ValidationError):
            self.create_journal(
                journal_date=date(2027, 1, 1),
            )

    def test_journal_creation_records_audit_event(self):
        journal = self.create_journal()

        event = AuditEvent.objects.get(
            event_type="JOURNAL_CREATED",
            object_id=str(journal.pk),
        )

        self.assertEqual(event.society, self.society)
        self.assertEqual(event.actor, self.user)
        self.assertEqual(event.source, AuditEvent.EventSource.USER)
        self.assertEqual(event.details["journal_number"], journal.journal_number)
        self.assertEqual(event.details["base_currency"], "NGN")


class JournalLineCreationTests(JournalServiceTestMixin, TestCase):

    def create_ledger_account(self, society=None, code="1000"):
        return Account.objects.create(
            society=society or self.society,
            code=code,
            name=f"Test Account {code}",
            account_type=Account.AccountType.ASSET,
            normal_balance=Account.NormalBalance.DEBIT,
        )

    def add_line(self, journal, account, **overrides):
        data = {
            "user": self.user,
            "society": self.society,
            "journal": journal,
            "account": account,
            "debit_amount": "0",
            "credit_amount": "0",
        }
        data.update(overrides)
        return add_journal_line(**data)

    def test_authorized_user_can_add_debit_line(self):
        journal = self.create_journal()
        account = self.create_ledger_account()

        line = self.add_line(
            journal, account, debit_amount="1000.00"
        )

        self.assertEqual(line.debit_amount, Decimal("1000.00"))
        self.assertEqual(line.credit_amount, Decimal("0.00"))
        self.assertEqual(line.base_debit_amount, Decimal("1000.00"))
        self.assertEqual(line.base_credit_amount, Decimal("0.00"))

    def test_authorized_user_can_add_credit_line(self):
        journal = self.create_journal()
        account = self.create_ledger_account(code="2000")

        line = self.add_line(
            journal, account, credit_amount="500.00"
        )

        self.assertEqual(line.debit_amount, Decimal("0.00"))
        self.assertEqual(line.credit_amount, Decimal("500.00"))
        self.assertEqual(line.base_credit_amount, Decimal("500.00"))

    def test_foreign_currency_base_amount_is_calculated(self):
        journal = self.create_journal(
            currency="USD",
            exchange_rate_to_base="1500.50",
        )
        account = self.create_ledger_account()

        line = self.add_line(
            journal, account, debit_amount="10.00"
        )

        self.assertEqual(line.base_debit_amount, Decimal("15005.00"))

    def test_base_currency_conversion_uses_half_up_rounding(self):
        journal = self.create_journal(
            currency="USD",
            exchange_rate_to_base="1500.555",
        )
        account = self.create_ledger_account()

        line = self.add_line(
            journal, account, debit_amount="1.00"
        )

        self.assertEqual(line.base_debit_amount, Decimal("1500.56"))

    def test_both_debit_and_credit_are_rejected(self):
        journal = self.create_journal()
        account = self.create_ledger_account()

        with self.assertRaises(ValidationError):
            self.add_line(
                journal,
                account,
                debit_amount="100",
                credit_amount="100",
            )

    def test_zero_debit_and_credit_are_rejected(self):
        journal = self.create_journal()
        account = self.create_ledger_account()

        with self.assertRaises(ValidationError):
            self.add_line(journal, account)

    def test_negative_amount_is_rejected(self):
        journal = self.create_journal()
        account = self.create_ledger_account()

        with self.assertRaises(ValidationError):
            self.add_line(
                journal, account, debit_amount="-100.00"
            )

    def test_amount_with_more_than_two_decimal_places_is_rejected(self):
        journal = self.create_journal()
        account = self.create_ledger_account()

        with self.assertRaises(ValidationError):
            self.add_line(
                journal, account, debit_amount="100.001"
            )

    def test_non_finite_amount_is_rejected(self):
        journal = self.create_journal()
        account = self.create_ledger_account()

        with self.assertRaises(ValidationError):
            self.add_line(
                journal, account, debit_amount="NaN"
            )

    def test_inactive_account_is_rejected(self):
        journal = self.create_journal()
        account = self.create_ledger_account()
        account.is_active = False
        account.save(update_fields=["is_active"])

        with self.assertRaises(ValidationError):
            self.add_line(
                journal, account, debit_amount="100.00"
            )

    def test_account_from_another_society_is_rejected(self):
        journal = self.create_journal()
        account = self.create_ledger_account(
            society=self.other_society
        )

        with self.assertRaises(ValidationError):
            self.add_line(
                journal, account, debit_amount="100.00"
            )

    def test_closed_period_rejects_new_line(self):
        journal = self.create_journal()
        account = self.create_ledger_account()
        self.period.status = AccountingPeriod.Status.CLOSED
        self.period.save(update_fields=["status"])

        with self.assertRaises(ValidationError):
            self.add_line(
                journal, account, debit_amount="100.00"
            )

    def test_posted_journal_rejects_new_line(self):
        journal = self.create_journal()
        account = self.create_ledger_account()
        journal.status = JournalEntry.Status.POSTED
        journal.save(update_fields=["status"])

        with self.assertRaises(ValidationError):
            self.add_line(
                journal, account, debit_amount="100.00"
            )

    def test_unauthorized_user_cannot_add_journal_line(self):
        journal = self.create_journal()
        account = self.create_ledger_account()
        other_user = User.objects.create_user(
            username="unauthorized_journal_user",
            password="testpassword123",
        )

        with self.assertRaises(PermissionDenied):
            self.add_line(
                journal,
                account,
                user=other_user,
                debit_amount="100.00",
            )

    def test_adding_journal_line_records_audit_event(self):
        journal = self.create_journal()
        account = self.create_ledger_account()

        line = self.add_line(
            journal, account, debit_amount="750.00"
        )

        event = AuditEvent.objects.get(
            event_type="JOURNAL_LINE_CREATED",
            object_id=line.pk,
        )

        self.assertEqual(event.society, self.society)
        self.assertEqual(event.actor, self.user)
        self.assertEqual(event.source, AuditEvent.EventSource.USER)
        self.assertEqual(
            event.details["journal_number"],
            journal.journal_number,
        )
        self.assertEqual(
            event.details["debit_amount"],
            "750.00",
        )

    def update_line(self, line, account, **overrides):
        data = {
            "user": self.user,
            "society": self.society,
            "line": line,
            "account": account,
            "debit_amount": "0",
            "credit_amount": "0",
        }
        data.update(overrides)
        return update_journal_line(**data)

    def test_authorized_user_can_update_debit_line(self):
        journal = self.create_journal()
        account = self.create_ledger_account()
        line = self.add_line(
            journal, account, debit_amount="100.00"
        )

        updated = self.update_line(
            line, account, debit_amount="250.00"
        )

        self.assertEqual(updated.debit_amount, Decimal("250.00"))
        self.assertEqual(updated.base_debit_amount, Decimal("250.00"))

    def test_authorized_user_can_update_credit_line(self):
        journal = self.create_journal()
        account = self.create_ledger_account()
        line = self.add_line(
            journal, account, credit_amount="100.00"
        )

        updated = self.update_line(
            line, account, credit_amount="350.00"
        )

        self.assertEqual(updated.credit_amount, Decimal("350.00"))
        self.assertEqual(updated.base_credit_amount, Decimal("350.00"))

    def test_update_recalculates_foreign_currency_base_amount(self):
        journal = self.create_journal(
            currency="USD",
            exchange_rate_to_base="1500.50",
        )
        account = self.create_ledger_account()
        line = self.add_line(
            journal, account, debit_amount="1.00"
        )

        updated = self.update_line(
            line, account, debit_amount="10.00"
        )

        self.assertEqual(updated.base_debit_amount, Decimal("15005.00"))

    def test_updating_journal_line_records_audit_event(self):
        journal = self.create_journal()
        account = self.create_ledger_account()
        line = self.add_line(
            journal, account, debit_amount="100.00"
        )

        updated = self.update_line(
            line, account, debit_amount="200.00"
        )

        event = AuditEvent.objects.get(
            event_type="JOURNAL_LINE_UPDATED",
            object_id=updated.pk,
        )

        self.assertEqual(event.actor, self.user)
        self.assertEqual(event.society, self.society)
        self.assertEqual(
            event.details["old_values"]["debit_amount"],
            "100.00",
        )
        self.assertEqual(
            event.details["new_values"]["debit_amount"],
            "200.00",
        )

    def test_update_rejects_both_debit_and_credit(self):
        journal = self.create_journal()
        account = self.create_ledger_account()
        line = self.add_line(
            journal, account, debit_amount="100.00"
        )

        with self.assertRaises(ValidationError):
            self.update_line(
                line,
                account,
                debit_amount="200.00",
                credit_amount="200.00",
            )

    def test_update_rejects_zero_amounts(self):
        journal = self.create_journal()
        account = self.create_ledger_account()
        line = self.add_line(
            journal, account, debit_amount="100.00"
        )

        with self.assertRaises(ValidationError):
            self.update_line(line, account)

    def test_update_rejects_negative_amount(self):
        journal = self.create_journal()
        account = self.create_ledger_account()
        line = self.add_line(
            journal, account, debit_amount="100.00"
        )

        with self.assertRaises(ValidationError):
            self.update_line(
                line, account, debit_amount="-50.00"
            )

    def test_update_rejects_inactive_account(self):
        journal = self.create_journal()
        account = self.create_ledger_account()
        line = self.add_line(
            journal, account, debit_amount="100.00"
        )
        account.is_active = False
        account.save(update_fields=["is_active"])

        with self.assertRaises(ValidationError):
            self.update_line(
                line, account, debit_amount="200.00"
            )

    def test_update_rejects_account_from_another_society(self):
        journal = self.create_journal()
        account = self.create_ledger_account()
        other_account = self.create_ledger_account(
            society=self.other_society,
            code="3000",
        )
        line = self.add_line(
            journal, account, debit_amount="100.00"
        )

        with self.assertRaises(ValidationError):
            self.update_line(
                line, other_account, debit_amount="200.00"
            )

    def test_update_rejects_closed_period(self):
        journal = self.create_journal()
        account = self.create_ledger_account()
        line = self.add_line(
            journal, account, debit_amount="100.00"
        )
        self.period.status = AccountingPeriod.Status.CLOSED
        self.period.save(update_fields=["status"])

        with self.assertRaises(ValidationError):
            self.update_line(
                line, account, debit_amount="200.00"
            )

    def test_update_rejects_posted_journal(self):
        journal = self.create_journal()
        account = self.create_ledger_account()
        line = self.add_line(
            journal, account, debit_amount="100.00"
        )
        journal.status = JournalEntry.Status.POSTED
        journal.save(update_fields=["status"])

        with self.assertRaises(ValidationError):
            self.update_line(
                line, account, debit_amount="200.00"
            )

    def test_unauthorized_user_cannot_update_journal_line(self):
        journal = self.create_journal()
        account = self.create_ledger_account()
        line = self.add_line(
            journal, account, debit_amount="100.00"
        )
        other_user = User.objects.create_user(
            username="unauthorized_update_user",
            password="testpassword123",
        )

        with self.assertRaises(PermissionDenied):
            self.update_line(
                line,
                account,
                user=other_user,
                debit_amount="200.00",
            )

    def test_authorized_user_can_delete_draft_journal_line(self):
        journal = self.create_journal()
        account = self.create_ledger_account()
        line = self.add_line(
            journal, account, debit_amount="100.00"
        )

        line_id = line.pk
        result = delete_journal_line(
            self.user, self.society, line
        )

        self.assertEqual(result, line_id)
        self.assertFalse(
            JournalLine.objects.filter(pk=line_id).exists()
        )

    def test_deleting_journal_line_records_audit_event(self):
        journal = self.create_journal()
        account = self.create_ledger_account()
        line = self.add_line(
            journal,
            account,
            debit_amount="150.00",
            description="Test deletion",
        )

        line_id = line.pk
        delete_journal_line(self.user, self.society, line)

        event = AuditEvent.objects.get(
            event_type="JOURNAL_LINE_DELETED",
            object_id=str(line_id),
        )

        self.assertEqual(
            event.details["deleted_values"]["debit_amount"],
            "150.00",
        )
        self.assertEqual(
            event.details["journal_number"],
            journal.journal_number,
        )

    def test_closed_period_rejects_journal_line_deletion(self):
        journal = self.create_journal()
        account = self.create_ledger_account()
        line = self.add_line(
            journal, account, debit_amount="100.00"
        )

        self.period.status = AccountingPeriod.Status.CLOSED
        self.period.save(update_fields=["status"])

        with self.assertRaises(ValidationError):
            delete_journal_line(self.user, self.society, line)

        self.assertTrue(
            JournalLine.objects.filter(pk=line.pk).exists()
        )

    def test_posted_journal_rejects_journal_line_deletion(self):
        journal = self.create_journal()
        account = self.create_ledger_account()
        line = self.add_line(
            journal, account, debit_amount="100.00"
        )

        journal.status = JournalEntry.Status.POSTED
        journal.save(update_fields=["status"])

        with self.assertRaises(ValidationError):
            delete_journal_line(self.user, self.society, line)

        self.assertTrue(
            JournalLine.objects.filter(pk=line.pk).exists()
        )

    def test_unauthorized_user_cannot_delete_journal_line(self):
        journal = self.create_journal()
        account = self.create_ledger_account()
        line = self.add_line(
            journal, account, debit_amount="100.00"
        )
        other_user = User.objects.create_user(
            username="unauthorized_delete_user",
            password="testpassword123",
        )

        with self.assertRaises(PermissionDenied):
            delete_journal_line(
                other_user, self.society, line
            )

        self.assertTrue(
            JournalLine.objects.filter(pk=line.pk).exists()
        )

    def test_line_from_another_society_cannot_be_deleted(self):
        journal = self.create_journal()
        account = self.create_ledger_account()
        line = self.add_line(
            journal, account, debit_amount="100.00"
        )

        other_role = SocietyRole.objects.create(
            society=self.other_society,
            name="Journal Manager",
            code="other-journal-manager",
        )
        permission = SocietyPermission.objects.get(
            code="accounting.manage_journals"
        )
        other_role.permissions.add(permission)
        SocietyMembership.objects.create(
            user=self.user,
            society=self.other_society,
            role=other_role,
        )

        with self.assertRaises(ValidationError):
            delete_journal_line(
                self.user, self.other_society, line
            )

        self.assertTrue(
            JournalLine.objects.filter(pk=line.pk).exists()
        )

    def test_unsaved_journal_line_cannot_be_deleted(self):
        line = JournalLine()

        with self.assertRaises(ValidationError):
            delete_journal_line(
                self.user, self.society, line
            )


class JournalPostingTests(JournalServiceTestMixin, TestCase):

    def setUp(self):
        super().setUp()

        permission, _ = SocietyPermission.objects.get_or_create(
            code="accounting.post_journal",
            defaults={
                "name": "Post Journal Entries",
                "category": "Accounting",
            },
        )

        self.post_user = User.objects.create_user(
            username="journal_poster",
            password="testpassword123",
        )

        self.post_role = SocietyRole.objects.create(
            society=self.society,
            name="Journal Poster",
            code="journal-poster",
        )
        self.post_role.permissions.add(permission)

        SocietyMembership.objects.create(
            user=self.post_user,
            society=self.society,
            role=self.post_role,
        )

    def create_ledger_account(self, code):
        return Account.objects.create(
            society=self.society,
            code=code,
            name=f"Test Account {code}",
            account_type=Account.AccountType.ASSET,
            normal_balance=Account.NormalBalance.DEBIT,
        )

    def add_line(self, journal, account, **overrides):
        data = {
            "user": self.user,
            "society": self.society,
            "journal": journal,
            "account": account,
            "debit_amount": "0",
            "credit_amount": "0",
        }
        data.update(overrides)
        return add_journal_line(**data)

    def create_balanced_journal(self):
        journal = self.create_journal()

        debit_account = self.create_ledger_account("7100")
        credit_account = self.create_ledger_account("7200")

        self.add_line(
            journal,
            debit_account,
            debit_amount="1000.00",
        )
        self.add_line(
            journal,
            credit_account,
            credit_amount="1000.00",
        )

        return journal

    def test_authorized_user_can_post_balanced_journal(self):
        journal = self.create_balanced_journal()

        result = post_journal_entry(
            self.post_user, self.society, journal
        )

        journal.refresh_from_db()

        self.assertEqual(journal.status, "POSTED")
        self.assertEqual(journal.posted_by, self.post_user)
        self.assertIsNotNone(journal.posted_at)
        self.assertEqual(result.pk, journal.pk)

    def test_posting_creates_audit_event(self):
        journal = self.create_balanced_journal()

        post_journal_entry(
            self.post_user, self.society, journal
        )

        event = AuditEvent.objects.get(
            event_type="JOURNAL_POSTED",
            object_id=str(journal.pk),
        )

        self.assertEqual(event.actor, self.post_user)
        self.assertEqual(event.society, self.society)
        self.assertEqual(
            event.source, AuditEvent.EventSource.USER
        )
        self.assertEqual(event.details["line_count"], 2)

    def test_unbalanced_journal_cannot_be_posted(self):
        journal = self.create_journal()

        debit_account = self.create_ledger_account("7101")
        credit_account = self.create_ledger_account("7201")

        self.add_line(
            journal, debit_account, debit_amount="1000.00"
        )
        self.add_line(
            journal, credit_account, credit_amount="900.00"
        )

        with self.assertRaises(ValidationError):
            post_journal_entry(
                self.post_user, self.society, journal
            )

        journal.refresh_from_db()
        self.assertEqual(journal.status, "DRAFT")

    def test_journal_with_one_line_cannot_be_posted(self):
        journal = self.create_journal()
        account = self.create_ledger_account("7102")

        self.add_line(
            journal, account, debit_amount="1000.00"
        )

        with self.assertRaises(ValidationError):
            post_journal_entry(
                self.post_user, self.society, journal
            )

        journal.refresh_from_db()
        self.assertEqual(journal.status, "DRAFT")

    def test_user_without_post_permission_cannot_post(self):
        journal = self.create_balanced_journal()

        with self.assertRaises(PermissionDenied):
            post_journal_entry(
                self.user, self.society, journal
            )

        journal.refresh_from_db()
        self.assertEqual(journal.status, "DRAFT")

    def test_journal_in_closed_period_cannot_be_posted(self):
        journal = self.create_balanced_journal()

        journal.period.status = "CLOSED"
        journal.period.save(update_fields=["status"])

        with self.assertRaises(ValidationError):
            post_journal_entry(
                self.post_user, self.society, journal
            )

        journal.refresh_from_db()
        self.assertEqual(journal.status, "DRAFT")
