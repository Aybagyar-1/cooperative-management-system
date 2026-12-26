from datetime import date, datetime
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase

from apps.accounts.models import (
    SocietyMembership,
    SocietyPermission,
    SocietyRole,
)
from apps.audit.models import AuditEvent
from apps.accounting.models import (
    Account,
    AccountingConfiguration,
    AccountingPeriod,
    AccountMapping,
)
from apps.members.services import (
    configure_member_identification,
    register_member,
)
from apps.savings.services import (
    configure_savings,
    create_savings_product,
    open_savings_account,
    record_savings_deposit,
    update_savings_product,
    verify_savings_deposit,
)
from apps.savings.models import (
    SavingsAccount,
    SavingsProduct,
    SavingsTransaction,
)
from apps.tenancy.models import Society


User = get_user_model()


class SavingsServiceTestMixin:

    def setUp(self):
        self.society = Society.objects.create(
            name="Savings Test Cooperative",
            registration_number="SAV-TEST-001",
            status=Society.Status.ACTIVE,
        )

        self.other_society = Society.objects.create(
            name="Other Savings Cooperative",
            registration_number="SAV-TEST-002",
            status=Society.Status.ACTIVE,
        )

        self.user = User.objects.create_user(
            username="savings_manager",
            password="testpassword123",
        )

        self.permissions = {}

        for code, name in [
            ("savings.manage_configuration", "Manage Savings Configuration"),
            ("savings.manage_products", "Manage Savings Products"),
            ("savings.manage_accounts", "Manage Savings Accounts"),
            ("members.update", "Update Members"),
            ("members.create", "Create Members"),
        ]:
            permission, _ = SocietyPermission.objects.get_or_create(
                code=code,
                defaults={
                    "name": name,
                    "category": "Savings",
                },
            )
            self.permissions[code] = permission

        self.role = SocietyRole.objects.create(
            society=self.society,
            name="Financial Secretary",
            code="savings-financial-secretary",
        )

        self.role.permissions.add(*self.permissions.values())

        SocietyMembership.objects.create(
            user=self.user,
            society=self.society,
            role=self.role,
        )
        self.other_role = SocietyRole.objects.create(
            society=self.other_society,
            name="Financial Secretary",
            code="other-savings-financial-secretary",
        )

        self.other_role.permissions.add(*self.permissions.values())

        SocietyMembership.objects.create(
            user=self.user,
            society=self.other_society,
            role=self.other_role,
        )

        configure_member_identification(
            self.user,
            self.society,
            "Staff ID Number",
            True,
        )

        configure_member_identification(
            self.user,
            self.other_society,
            "Staff ID Number",
            True,
        )

    def create_product(self, **overrides):
        data = {
            "actor": self.user,
            "society": self.society,
            "code": "VOL-001",
            "name": "Voluntary Savings",
            "product_type": SavingsProduct.ProductType.VOLUNTARY,
        }
        data.update(overrides)

        return create_savings_product(**data)

    def create_member(self, society=None, **overrides):
        society = society or self.society

        data = {
            "actor": self.user,
            "society": society,
            "first_name": "Test",
            "last_name": "Member",
            "date_joined": date(2026, 1, 1),
            "identifier_value": "STAFF-001",
        }
        data.update(overrides)

        return register_member(**data)


class SavingsProductCreationTests(SavingsServiceTestMixin, TestCase):

    def test_product_is_created_and_audited(self):
        product = self.create_product(
            code="  vol-001  ",
            name="  Voluntary Savings  ",
        )

        self.assertEqual(product.code, "VOL-001")
        self.assertEqual(product.name, "Voluntary Savings")
        self.assertEqual(product.society, self.society)
        self.assertEqual(product.product_type, "VOLUNTARY")
        self.assertEqual(product.contribution_frequency, "MONTHLY")

        event = AuditEvent.objects.get(
            society=self.society,
            event_type="SAVINGS_PRODUCT_CREATED",
            object_id=str(product.pk),
        )

        self.assertEqual(event.actor, self.user)
        self.assertEqual(event.details["code"], "VOL-001")

    def test_duplicate_product_code_is_rejected_within_same_society(self):
        self.create_product()

        with self.assertRaises(ValidationError):
            self.create_product(
                name="Another Voluntary Savings",
            )

    def test_same_product_code_is_allowed_in_another_society(self):
        self.create_product()

        other_product = self.create_product(
            society=self.other_society,
        )

        self.assertEqual(other_product.code, "VOL-001")
        self.assertEqual(other_product.society, self.other_society)

    def test_maximum_contribution_cannot_be_below_minimum(self):
        with self.assertRaises(ValidationError):
            self.create_product(
                minimum_contribution=Decimal("5000.00"),
                maximum_contribution=Decimal("3000.00"),
            )

    def test_amount_with_more_than_two_decimal_places_is_rejected(self):
        with self.assertRaises(ValidationError):
            self.create_product(
                minimum_contribution=Decimal("100.123"),
            )

    def test_invalid_product_type_is_rejected(self):
        with self.assertRaises(ValidationError):
            self.create_product(
                product_type="INVALID",
            )
class SavingsProductUpdateTests(SavingsServiceTestMixin, TestCase):

    def setUp(self):
        super().setUp()
        self.product = self.create_product()

    def update_product(self, updates, **overrides):
        return update_savings_product(
            actor=self.user,
            society=overrides.get("society", self.society),
            product_id=self.product.pk,
            updates=updates,
        )

    def test_product_details_are_updated_and_audited(self):
        product = self.update_product({
            "name": "  Premium Savings  ",
            "description": "  Long-term savings product  ",
            "minimum_balance": Decimal("500.00"),
        })

        self.assertEqual(product.name, "Premium Savings")
        self.assertEqual(product.description, "Long-term savings product")
        self.assertEqual(product.minimum_balance, Decimal("500.00"))

        event = AuditEvent.objects.get(
            society=self.society,
            event_type="SAVINGS_PRODUCT_UPDATED",
            object_id=str(product.pk),
        )

        self.assertEqual(event.actor, self.user)
        self.assertEqual(
            event.details["changes"]["name"]["to"],
            "Premium Savings",
        )

    def test_product_code_cannot_be_updated(self):
        with self.assertRaises(ValidationError):
            self.update_product({"code": "NEW-CODE"})

    def test_society_ownership_cannot_be_updated(self):
        with self.assertRaises(ValidationError):
            self.update_product({"society": self.other_society})

    def test_empty_updates_are_rejected(self):
        with self.assertRaises(ValidationError):
            self.update_product({})

    def test_invalid_decimal_precision_is_rejected(self):
        with self.assertRaises(ValidationError):
            self.update_product({
                "minimum_balance": Decimal("100.123"),
            })

    def test_maximum_contribution_cannot_be_below_minimum(self):
        with self.assertRaises(ValidationError):
            self.update_product({
                "minimum_contribution": Decimal("5000.00"),
                "maximum_contribution": Decimal("3000.00"),
            })

    def test_unchanged_values_do_not_create_update_audit(self):
        self.update_product({"name": self.product.name})

        self.assertFalse(
            AuditEvent.objects.filter(
                society=self.society,
                event_type="SAVINGS_PRODUCT_UPDATED",
                object_id=str(self.product.pk),
            ).exists()
        )

    def test_product_from_another_society_cannot_be_updated(self):
        with self.assertRaises(SavingsProduct.DoesNotExist):
            self.update_product(
                {"name": "Unauthorised Update"},
                society=self.other_society,
            )

        self.product.refresh_from_db()
        self.assertEqual(self.product.name, "Voluntary Savings")
class SavingsConfigurationTests(SavingsServiceTestMixin, TestCase):

    def configure(self, **overrides):
        data = {
            "actor": self.user,
            "society": self.society,
            "account_number_prefix": "SAV",
            "allow_multiple_accounts_per_product": True,
            "require_deposit_verification": True,
        }
        data.update(overrides)

        return configure_savings(**data)

    def test_configuration_is_created_and_audited(self):
        configuration = self.configure(
            account_number_prefix="  sav  ",
        )

        self.assertEqual(configuration.account_number_prefix, "SAV")
        self.assertTrue(
            configuration.allow_multiple_accounts_per_product
        )
        self.assertTrue(configuration.require_deposit_verification)

        event = AuditEvent.objects.get(
            society=self.society,
            event_type="SAVINGS_CONFIGURATION_CREATED",
            object_id=str(configuration.pk),
        )

        self.assertEqual(event.actor, self.user)

    def test_configuration_updates_are_audited(self):
        configuration = self.configure()

        updated = self.configure(
            account_number_prefix="NEW",
            allow_multiple_accounts_per_product=False,
            require_deposit_verification=False,
        )

        self.assertEqual(updated.pk, configuration.pk)
        self.assertEqual(updated.account_number_prefix, "NEW")
        self.assertFalse(
            updated.allow_multiple_accounts_per_product
        )
        self.assertFalse(updated.require_deposit_verification)

        event = AuditEvent.objects.get(
            society=self.society,
            event_type="SAVINGS_CONFIGURATION_UPDATED",
            object_id=str(configuration.pk),
        )
        self.assertEqual(
            event.details["changes"]["require_deposit_verification"],
            {"from": True, "to": False},
        )
        self.assertFalse(event.details["require_deposit_verification"])

    def test_unchanged_configuration_does_not_create_update_audit(self):
        self.configure()

        self.configure()

        self.assertFalse(
            AuditEvent.objects.filter(
                society=self.society,
                event_type="SAVINGS_CONFIGURATION_UPDATED",
            ).exists()
        )

    def test_blank_prefix_is_rejected(self):
        with self.assertRaises(ValidationError):
            self.configure(account_number_prefix="   ")

    def test_non_string_prefix_is_rejected(self):
        with self.assertRaises(ValidationError):
            self.configure(account_number_prefix=123)

    def test_invalid_multiple_accounts_setting_is_rejected(self):
        with self.assertRaises(ValidationError):
            self.configure(
                allow_multiple_accounts_per_product="yes",
            )

    def test_invalid_deposit_verification_setting_is_rejected(self):
        with self.assertRaises(ValidationError):
            self.configure(require_deposit_verification="yes")

    def test_configuration_is_separate_for_each_society(self):
        first = self.configure(account_number_prefix="FIRST")

        second = self.configure(
            society=self.other_society,
            account_number_prefix="SECOND",
        )

        self.assertNotEqual(first.pk, second.pk)
        self.assertEqual(first.account_number_prefix, "FIRST")
        self.assertEqual(second.account_number_prefix, "SECOND")

    def test_user_without_configuration_permission_is_denied(self):
        self.role.permissions.remove(
            self.permissions["savings.manage_configuration"]
        )

        with self.assertRaises(PermissionDenied):
            self.configure()
class SavingsAccountingTestMixin(SavingsServiceTestMixin):

    def setUp(self):
        super().setUp()

        for code, name in [
            ("savings.record", "Record Savings"),
            ("savings.verify", "Verify Savings"),
            ("savings.approve_withdrawal", "Approve Savings Withdrawals"),
        ]:
            permission, _ = SocietyPermission.objects.get_or_create(
                code=code,
                defaults={
                    "name": name,
                    "category": "Savings",
                },
            )
            self.permissions[code] = permission
            self.role.permissions.add(permission)

        self.accounting_configuration = (
            AccountingConfiguration.objects.create(
                society=self.society,
            )
        )

        self.asset_account = Account.objects.create(
            society=self.society,
            code="1000",
            name="Savings Cash",
            account_type=Account.AccountType.ASSET,
            normal_balance=Account.NormalBalance.DEBIT,
        )

        self.liability_account = Account.objects.create(
            society=self.society,
            code="2000",
            name="Members Savings Liability",
            account_type=Account.AccountType.LIABILITY,
            normal_balance=Account.NormalBalance.CREDIT,
        )

        self.accounting_period = AccountingPeriod.objects.create(
            society=self.society,
            fiscal_year=2026,
            period_number=1,
            name="January 2026",
            start_date=date(2026, 1, 1),
            end_date=date(2026, 1, 31),
            status=AccountingPeriod.Status.OPEN,
        )

        self.deposit_mapping = AccountMapping(
            society=self.society,
            event_code="SAVINGS_DEPOSIT",
            debit_account=self.asset_account,
            credit_account=self.liability_account,
            description="Savings deposit mapping",
        )
        self.deposit_mapping.full_clean()
        self.deposit_mapping.save()

        self.withdrawal_mapping = AccountMapping(
            society=self.society,
            event_code="SAVINGS_WITHDRAWAL",
            debit_account=self.liability_account,
            credit_account=self.asset_account,
            description="Savings withdrawal mapping",
        )
        self.withdrawal_mapping.full_clean()
        self.withdrawal_mapping.save()
    def create_savings_account(self):
        member = self.create_member()

        product = self.create_product(
            minimum_contribution=Decimal("500.00"),
            maximum_contribution=Decimal("5000.00"),
        )

        account = open_savings_account(
            actor=self.user,
            society=self.society,
            member_id=member.pk,
            product_id=product.pk,
        )

        return account


class SavingsAccountingFixtureTests(
    SavingsAccountingTestMixin,
    TestCase,
):

    def test_accounting_fixture_is_created(self):
        self.assertEqual(
            self.accounting_configuration.base_currency,
            "NGN",
        )
        self.assertEqual(
            self.accounting_period.status,
            AccountingPeriod.Status.OPEN,
        )
        self.assertEqual(
            self.deposit_mapping.debit_account,
            self.asset_account,
        )
        self.assertEqual(
            self.withdrawal_mapping.debit_account,
            self.liability_account,
        )
class SavingsDepositRecordingTests(
    SavingsAccountingTestMixin,
    TestCase,
):

    def test_deposit_is_recorded_pending_verification(self):
        account = self.create_savings_account()

        deposit = record_savings_deposit(
            actor=self.user,
            society=self.society,
            savings_account_id=account.pk,
            amount=Decimal("100.00"),
            transaction_date=date(2026, 1, 15),
            reference="DEP-TEST-001",
            narration="Initial savings deposit",
        )

        self.assertEqual(
            deposit.transaction_type,
            SavingsTransaction.TransactionType.DEPOSIT,
        )
        self.assertEqual(
            deposit.status,
            SavingsTransaction.Status.PENDING_VERIFICATION,
        )
        self.assertEqual(deposit.amount, Decimal("100.00"))
        self.assertIsNone(deposit.accounting_journal)
        self.assertEqual(account.balance, Decimal("0.00"))

        self.assertTrue(
            AuditEvent.objects.filter(
                society=self.society,
                event_type="SAVINGS_DEPOSIT_RECORDED",
                object_id=str(deposit.pk),
                actor=self.user,
            ).exists()
        )
    def test_zero_deposit_amount_is_rejected(self):
        account = self.create_savings_account()

        with self.assertRaises(ValidationError):
            record_savings_deposit(
                actor=self.user,
                society=self.society,
                savings_account_id=account.pk,
                amount=Decimal("0.00"),
                transaction_date=date(2026, 1, 15),
            )

    def test_negative_deposit_amount_is_rejected(self):
        account = self.create_savings_account()

        with self.assertRaises(ValidationError):
            record_savings_deposit(
                actor=self.user,
                society=self.society,
                savings_account_id=account.pk,
                amount=Decimal("-100.00"),
                transaction_date=date(2026, 1, 15),
            )

    def test_amount_with_more_than_two_decimal_places_is_rejected(self):
        account = self.create_savings_account()

        with self.assertRaises(ValidationError):
            record_savings_deposit(
                actor=self.user,
                society=self.society,
                savings_account_id=account.pk,
                amount=Decimal("100.123"),
                transaction_date=date(2026, 1, 15),
            )
    def test_invalid_text_deposit_amount_is_rejected(self):
        account = self.create_savings_account()

        with self.assertRaises(ValidationError):
            record_savings_deposit(
                actor=self.user,
                society=self.society,
                savings_account_id=account.pk,
                amount="invalid",
                transaction_date=date(2026, 1, 15),
            )

    def test_nan_deposit_amount_is_rejected(self):
        account = self.create_savings_account()

        with self.assertRaises(ValidationError):
            record_savings_deposit(
                actor=self.user,
                society=self.society,
                savings_account_id=account.pk,
                amount="NaN",
                transaction_date=date(2026, 1, 15),
            )

    def test_infinite_deposit_amount_is_rejected(self):
        account = self.create_savings_account()

        with self.assertRaises(ValidationError):
            record_savings_deposit(
                actor=self.user,
                society=self.society,
                savings_account_id=account.pk,
                amount="Infinity",
                transaction_date=date(2026, 1, 15),
            )
    def test_deposit_to_frozen_account_is_rejected(self):
        account = self.create_savings_account()
        account.status = SavingsAccount.Status.FROZEN
        account.save(update_fields=["status"])

        with self.assertRaises(ValidationError):
            record_savings_deposit(
                actor=self.user,
                society=self.society,
                savings_account_id=account.pk,
                amount=Decimal("100.00"),
                transaction_date=date(2026, 1, 15),
            )

    def test_deposit_to_closed_account_is_rejected(self):
        account = self.create_savings_account()
        account.status = SavingsAccount.Status.CLOSED
        account.save(update_fields=["status"])

        with self.assertRaises(ValidationError):
            record_savings_deposit(
                actor=self.user,
                society=self.society,
                savings_account_id=account.pk,
                amount=Decimal("100.00"),
                transaction_date=date(2026, 1, 15),
            )
    def test_deposit_to_another_society_account_is_rejected(self):
        member = self.create_member(
            society=self.other_society,
            identifier_value="STAFF-OTHER-001",
        )

        product = self.create_product(
            society=self.other_society,
            code="VOL-OTHER-001",
        )

        account = open_savings_account(
            actor=self.user,
            society=self.other_society,
            member_id=member.pk,
            product_id=product.pk,
        )

        with self.assertRaises(ValidationError):
            record_savings_deposit(
                actor=self.user,
                society=self.society,
                savings_account_id=account.pk,
                amount=Decimal("100.00"),
                transaction_date=date(2026, 1, 15),
            )
    def test_deposit_when_society_is_pending_is_rejected(self):
        account = self.create_savings_account()

        self.society.status = Society.Status.PENDING
        self.society.save(update_fields=["status"])

        with self.assertRaises(PermissionDenied):
            record_savings_deposit(
                actor=self.user,
                society=self.society,
                savings_account_id=account.pk,
                amount=Decimal("100.00"),
                transaction_date=date(2026, 1, 15),
            )

    def test_deposit_when_society_is_suspended_is_rejected(self):
        account = self.create_savings_account()

        self.society.status = Society.Status.SUSPENDED
        self.society.save(update_fields=["status"])

        with self.assertRaises(PermissionDenied):
            record_savings_deposit(
                actor=self.user,
                society=self.society,
                savings_account_id=account.pk,
                amount=Decimal("100.00"),
                transaction_date=date(2026, 1, 15),
            )
    def test_deposit_to_nonexistent_account_is_rejected(self):
        import uuid

        with self.assertRaises(ValidationError):
            record_savings_deposit(
                actor=self.user,
                society=self.society,
                savings_account_id=uuid.uuid4(),
                amount=Decimal("100.00"),
                transaction_date=date(2026, 1, 15),
            )
    def test_deposit_with_string_transaction_date_is_rejected(self):
        account = self.create_savings_account()

        with self.assertRaises(ValidationError):
            record_savings_deposit(
                actor=self.user,
                society=self.society,
                savings_account_id=account.pk,
                amount=Decimal("100.00"),
                transaction_date="2026-01-15",
            )

    def test_deposit_with_datetime_transaction_date_is_rejected(self):
        account = self.create_savings_account()

        with self.assertRaises(ValidationError):
            record_savings_deposit(
                actor=self.user,
                society=self.society,
                savings_account_id=account.pk,
                amount=Decimal("100.00"),
                transaction_date=datetime(2026, 1, 15, 10, 30),
            )
    def test_numeric_deposit_reference_is_rejected(self):
        account = self.create_savings_account()

        with self.assertRaises(ValidationError):
            record_savings_deposit(
                actor=self.user,
                society=self.society,
                savings_account_id=account.pk,
                amount=Decimal("100.00"),
                transaction_date=date(2026, 1, 15),
                reference=12345,
            )

    def test_numeric_deposit_narration_is_rejected(self):
        account = self.create_savings_account()

        with self.assertRaises(ValidationError):
            record_savings_deposit(
                actor=self.user,
                society=self.society,
                savings_account_id=account.pk,
                amount=Decimal("100.00"),
                transaction_date=date(2026, 1, 15),
                narration=12345,
            )

    def test_deposit_reference_and_narration_are_trimmed(self):
        account = self.create_savings_account()

        deposit = record_savings_deposit(
            actor=self.user,
            society=self.society,
            savings_account_id=account.pk,
            amount=Decimal("100.00"),
            transaction_date=date(2026, 1, 15),
            reference="  DEP-TRIM-001  ",
            narration="  Monthly savings  ",
        )

        self.assertEqual(deposit.reference, "DEP-TRIM-001")
        self.assertEqual(deposit.narration, "Monthly savings")


class SavingsDepositPostingTests(
    SavingsAccountingTestMixin,
    TestCase,
):

    def test_direct_deposit_posts_without_verifier_permission(self):
        account = self.create_savings_account()

        configure_savings(
            actor=self.user,
            society=self.society,
            require_deposit_verification=False,
        )

        self.role.permissions.remove(
            self.permissions["savings.verify"]
        )

        deposit = record_savings_deposit(
            actor=self.user,
            society=self.society,
            savings_account_id=account.pk,
            amount=Decimal("1000.00"),
            transaction_date=date(2026, 1, 15),
            reference="REMIT-001",
            narration="January salary deduction remittance",
        )

        self.assertEqual(
            deposit.status,
            SavingsTransaction.Status.POSTED,
        )
        self.assertIsNotNone(deposit.accounting_journal)
        self.assertEqual(deposit.accounting_journal.status, "POSTED")
        self.assertEqual(deposit.posted_by, self.user)
        self.assertIsNotNone(deposit.posted_at)
        self.assertIsNone(deposit.verified_by)
        self.assertIsNone(deposit.verified_at)
        self.assertEqual(account.balance, Decimal("1000.00"))
        self.assertEqual(deposit.reference, "REMIT-001")
        self.assertEqual(
            deposit.narration,
            "January salary deduction remittance",
        )

        self.assertTrue(
            AuditEvent.objects.filter(
                society=self.society,
                event_type="SAVINGS_DEPOSIT_POSTED_DIRECTLY",
                object_id=str(deposit.pk),
                actor=self.user,
            ).exists()
        )

    def test_pending_deposit_can_be_verified_and_posted(self):
        account = self.create_savings_account()

        deposit = record_savings_deposit(
            actor=self.user,
            society=self.society,
            savings_account_id=account.pk,
            amount=Decimal("750.00"),
            transaction_date=date(2026, 1, 15),
            reference="DEP-VERIFY-001",
            narration="Member savings deposit",
        )

        self.assertEqual(
            deposit.status,
            SavingsTransaction.Status.PENDING_VERIFICATION,
        )
        self.assertIsNone(deposit.accounting_journal)
        self.assertEqual(account.balance, Decimal("0.00"))

        verified = verify_savings_deposit(
            actor=self.user,
            society=self.society,
            transaction_id=deposit.pk,
        )

        self.assertEqual(
            verified.status,
            SavingsTransaction.Status.POSTED,
        )
        self.assertIsNotNone(verified.accounting_journal)
        self.assertEqual(verified.accounting_journal.status, "POSTED")
        self.assertEqual(verified.verified_by, self.user)
        self.assertIsNotNone(verified.verified_at)
        self.assertEqual(verified.posted_by, self.user)
        self.assertIsNotNone(verified.posted_at)
        self.assertEqual(account.balance, Decimal("750.00"))

        self.assertTrue(
            AuditEvent.objects.filter(
                society=self.society,
                event_type="SAVINGS_DEPOSIT_VERIFIED_AND_POSTED",
                object_id=str(deposit.pk),
                actor=self.user,
            ).exists()
        )

    def test_already_posted_deposit_cannot_be_verified_again(self):
        account = self.create_savings_account()

        deposit = record_savings_deposit(
            actor=self.user,
            society=self.society,
            savings_account_id=account.pk,
            amount=Decimal("500.00"),
            transaction_date=date(2026, 1, 15),
        )

        verify_savings_deposit(
            actor=self.user,
            society=self.society,
            transaction_id=deposit.pk,
        )

        with self.assertRaises(ValidationError):
            verify_savings_deposit(
                actor=self.user,
                society=self.society,
                transaction_id=deposit.pk,
            )

        self.assertEqual(account.balance, Decimal("500.00"))
