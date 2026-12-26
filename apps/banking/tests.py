
from decimal import Decimal
from datetime import date, datetime
from zoneinfo import ZoneInfo

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, IntegrityError, connection, transaction as db_transaction
from django.test import TestCase
from django.utils import timezone
from django.core.files.uploadedfile import SimpleUploadedFile
from apps.audit.models import AuditEvent
from apps.accounting.models import (
    Account,
    AccountingConfiguration,
    AccountingPeriod,
    JournalEntry,
    JournalLine,
)
from apps.tenancy.models import Society

from apps.accounts.models import (
    SocietyPermission,
    SocietyRole,
    SocietyMembership,
)
from apps.banking.models import (
    BankAccount,
    BeneficiaryAccount,
    PaymentBatch,
    PaymentInstruction,
    PaymentAuthorization,
    BankTransaction,
    BankTransactionStatusHistory,
    BankStatementImport,
    BankStatementLine,
    PaymentReconciliation,
)
from apps.banking.services import (
    prepare_payment_instruction,
    authorize_payment_by_secretary,
    authorize_payment_by_president,
    return_payment_by_secretary,
    resubmit_returned_payment_instruction,
    submit_payment_to_bank,
    record_manual_bank_transaction,
    update_manual_bank_transaction_status,
    import_bank_statement,
    reconcile_bank_statement_line,
)


User = get_user_model()


class PaymentWorkflowTests(TestCase):


    def test_secretary_can_authorize_prepared_payment(self):
        prepare_payment_instruction(
            self.treasurer,
            self.society,
            self.instruction,
        )
        audit_event = AuditEvent.objects.get(
            event_type="PAYMENT_PREPARED",
            object_id=str(self.instruction.pk),
        )

        self.assertEqual(
            audit_event.actor,
            self.treasurer,
        )

        self.assertEqual(
            audit_event.society,
            self.society,
        )

        self.assertEqual(
            audit_event.source,
            AuditEvent.EventSource.USER,
        )

        authorization = authorize_payment_by_secretary(
            self.secretary,
            self.society,
            self.instruction.id,
        )

        self.instruction.refresh_from_db()

        self.assertEqual(
            self.instruction.status,
            PaymentInstruction.Status.PENDING_PRESIDENT,
        )

        self.assertEqual(
            authorization.authorization_stage,
            PaymentAuthorization.AuthorizationStage.SECRETARY,
        )

        self.assertEqual(
            authorization.decision,
            PaymentAuthorization.Decision.AUTHORIZED,
        )

        self.assertEqual(
            authorization.authorized_by,
            self.secretary,
        )
        secretary_event = AuditEvent.objects.get(
            event_type="PAYMENT_SECRETARY_AUTHORIZED",
            object_id=str(self.instruction.pk),
        )

        self.assertEqual(
            secretary_event.actor,
            self.secretary,
        )

        self.assertEqual(
            secretary_event.details["authorization_id"],
            str(authorization.pk),
        )


    def setUp(self):
        # Create an isolated cooperative for testing.
        self.society = Society.objects.create(
            name="Test Cooperative Society",
            registration_number="TEST-CS-001",
            status=Society.Status.ACTIVE,
        )

        # Create the four cooperative officers.
        self.treasurer = User.objects.create_user(
            username="test_treasurer",
            password="testpassword123",
        )

        self.secretary = User.objects.create_user(
            username="test_secretary",
            password="testpassword123",
        )

        self.president = User.objects.create_user(
            username="test_president",
            password="testpassword123",
        )

        self.second_treasurer = User.objects.create_user(
            username="test_treasurer_two",
            password="testpassword123",
        )

        # Create the required permissions.
        permission_codes = [
            "banking.prepare_payment",
            "banking.authorize_secretary",
            "banking.authorize_president",
            "banking.submit_payment",
            "banking.record_bank_outcome",
        ]

        self.permissions = {}

        for code in permission_codes:
            permission, _ = SocietyPermission.objects.get_or_create(
                code=code,
                defaults={
                    "name": code.replace(".", " ").title(),
                    "category": "Banking",
                },
            )
            self.permissions[code] = permission

        # Create society-specific roles.
        self.treasurer_role = self.create_role(
            "Treasurer",
            "treasurer",
            [
                "banking.prepare_payment",
                "banking.submit_payment",
                "banking.record_bank_outcome",
            ],
        )

        self.secretary_role = self.create_role(
            "Secretary",
            "secretary",
            ["banking.authorize_secretary"],
        )

        self.president_role = self.create_role(
            "President",
            "president",
            ["banking.authorize_president"],
        )

        self.second_treasurer_role = self.create_role(
            "Second Treasurer",
            "second-treasurer",
            ["banking.prepare_payment"],
        )

        # Create active society memberships.
        SocietyMembership.objects.create(
            user=self.treasurer,
            society=self.society,
            role=self.treasurer_role,
        )

        SocietyMembership.objects.create(
            user=self.secretary,
            society=self.society,
            role=self.secretary_role,
        )

        SocietyMembership.objects.create(
            user=self.president,
            society=self.society,
            role=self.president_role,
        )

        SocietyMembership.objects.create(
            user=self.second_treasurer,
            society=self.society,
            role=self.second_treasurer_role,
        )

        # Create the cooperative's debit bank account.
        self.bank_account = BankAccount.objects.create(
            society=self.society,
            bank_name="FirstBank",
            account_name="Test Cooperative Society",
            account_number="1234567890",
            is_default=True,
            created_by=self.treasurer,
        )

        # Create a beneficiary.
        self.beneficiary = BeneficiaryAccount.objects.create(
            society=self.society,
            beneficiary_name="Test Beneficiary",
            bank_name="Access Bank",
            bank_code="044",
            account_number="0987654321",
            created_by=self.treasurer,
        )

        # Create a payment batch.
        self.batch = PaymentBatch.objects.create(
            society=self.society,
            debit_account=self.bank_account,
            batch_reference="TEST-BATCH-001",
            payment_mode=PaymentBatch.PaymentMode.INDIVIDUAL,
            created_by=self.treasurer,
        )

        # Create an individual payment instruction.
        self.instruction = PaymentInstruction.objects.create(
            society=self.society,
            batch=self.batch,
            beneficiary=self.beneficiary,
            payment_purpose=(
                PaymentInstruction.PaymentPurpose.OTHER
            ),
            source_reference="TEST-PAYMENT-001",
            debit_account_number=self.bank_account.account_number,
            credit_account_number=self.beneficiary.account_number,
            credit_bank_code=self.beneficiary.bank_code,
            beneficiary_name=self.beneficiary.beneficiary_name,
            narration="Test loan disbursement",
            amount=Decimal("25000.00"),
        )

    def create_role(self, name, code, permission_codes):
        role = SocietyRole.objects.create(
            society=self.society,
            name=name,
            code=code,
        )

        role.permissions.set([
            self.permissions[permission_code]
            for permission_code in permission_codes
        ])

        return role

    def test_treasurer_can_prepare_payment(self):
        prepared = prepare_payment_instruction(
            self.treasurer,
            self.society,
            self.instruction,
        )
        self.assertEqual(
            prepared.status,
            PaymentInstruction.Status.PENDING_SECRETARY,
        )

        self.assertEqual(
            prepared.prepared_by,
            self.treasurer,
        )


    def test_president_can_authorize_after_secretary(self):
        prepare_payment_instruction(
            self.treasurer,
            self.society,
            self.instruction,
        )

        authorize_payment_by_secretary(
            self.secretary,
            self.society,
            self.instruction.id,
        )

        authorization = authorize_payment_by_president(
            self.president,
            self.society,
            self.instruction.id,
        )

        self.instruction.refresh_from_db()

        self.assertEqual(
            self.instruction.status,
            PaymentInstruction.Status.PRESIDENT_AUTHORIZED,
        )

        self.assertEqual(
            authorization.authorization_stage,
            PaymentAuthorization.AuthorizationStage.PRESIDENT,
        )

        self.assertEqual(
            authorization.decision,
            PaymentAuthorization.Decision.AUTHORIZED,
        )

        president_event = AuditEvent.objects.get(
            event_type="PAYMENT_PRESIDENT_AUTHORIZED",
            object_id=str(self.instruction.pk),
        )

        self.assertEqual(president_event.actor, self.president)
        self.assertEqual(president_event.society, self.society)
        self.assertEqual(
            president_event.details["authorization_id"],
            str(authorization.pk),
        )

    def test_treasurer_cannot_authorize_own_payment_as_secretary(self):
        prepare_payment_instruction(
            self.treasurer,
            self.society,
            self.instruction,
        )
        self.treasurer_role.permissions.add(self.permissions["banking.authorize_secretary"])

        with self.assertRaises(PermissionDenied):
            authorize_payment_by_secretary(
                self.treasurer,
                self.society,
                self.instruction.id,
            )

        self.instruction.refresh_from_db()

        self.assertEqual(
            self.instruction.status,
            PaymentInstruction.Status.PENDING_SECRETARY,
        )
    def test_secretary_can_return_payment_with_reason(self):
        prepare_payment_instruction(
            self.treasurer,
            self.society,
            self.instruction,
        )

        # A return without a reason must be rejected.
        with self.assertRaises(ValidationError):
            return_payment_by_secretary(
                self.secretary,
                self.society,
                self.instruction.id,
            )

        # A return with a reason should succeed.
        authorization = return_payment_by_secretary(
            self.secretary,
            self.society,
            self.instruction.id,
            remarks="Incorrect beneficiary details.",
        )

        self.instruction.refresh_from_db()

        self.assertEqual(
            self.instruction.status,
            PaymentInstruction.Status.RETURNED,
        )

        self.assertEqual(
            authorization.decision,
            PaymentAuthorization.Decision.RETURNED,
        )

        self.assertEqual(
            authorization.remarks,
            "Incorrect beneficiary details.",
        )
        return_event = AuditEvent.objects.get(
            event_type="PAYMENT_RETURNED_BY_SECRETARY",
            object_id=str(self.instruction.pk),
        )

        self.assertEqual(return_event.actor, self.secretary)
        self.assertEqual(return_event.society, self.society)
        self.assertEqual(
            return_event.details["authorization_id"],
            str(authorization.pk),
        )
        self.assertEqual(
            return_event.details["reason"],
            "Incorrect beneficiary details.",
        )
    def test_treasurer_can_resubmit_returned_payment(self):
        prepare_payment_instruction(
            self.treasurer,
            self.society,
            self.instruction,
        )

        return_payment_by_secretary(
            self.secretary,
            self.society,
            self.instruction.id,
            remarks="Incorrect payment narration.",
        )

        resubmitted = resubmit_returned_payment_instruction(
            self.treasurer,
            self.society,
            self.instruction.id,
            self.beneficiary.id,
            PaymentInstruction.PaymentPurpose.LOAN_DISBURSEMENT,
            "TEST-LOAN-001",
            "Corrected loan disbursement",
            Decimal("30000.00"),
        )

        self.assertEqual(
            resubmitted.status,
            PaymentInstruction.Status.PENDING_SECRETARY,
        )

        self.assertEqual(
            resubmitted.narration,
            "Corrected loan disbursement",
        )

        self.assertEqual(
            resubmitted.amount,
            Decimal("30000.00"),
        )

        self.assertEqual(
            resubmitted.prepared_by,
            self.treasurer,
        )
        resubmission_event = AuditEvent.objects.get(
            event_type="PAYMENT_RESUBMITTED_BY_TREASURER",
            object_id=str(self.instruction.pk),
        )
        self.assertEqual(resubmission_event.actor, self.treasurer),
        self.assertEqual(resubmission_event.society, self.society),
        self.assertEqual(
            resubmission_event.details["amount"],
            "30000.00",
        )
        self.assertEqual(
            resubmission_event.details["status"],
            PaymentInstruction.Status.PENDING_SECRETARY,
        )

        self.assertEqual(
            PaymentAuthorization.objects.filter(
                payment_instruction=self.instruction,
                decision=PaymentAuthorization.Decision.RETURNED,
            ).count(),
            1,
        )



    def test_corrected_payment_completes_authorization_cycle(self):
        # Treasurer prepares the original payment.
        prepare_payment_instruction(
            self.treasurer,
            self.society,
            self.instruction,
        )

        # Secretary returns it for correction.
        return_payment_by_secretary(
            self.secretary,
            self.society,
            self.instruction.id,
            remarks="Incorrect payment narration.",
        )

        # Treasurer corrects and resubmits it.
        resubmit_returned_payment_instruction(
            self.treasurer,
            self.society,
            self.instruction.id,
            self.beneficiary.id,
            PaymentInstruction.PaymentPurpose.LOAN_DISBURSEMENT,
            "TEST-LOAN-001",
            "Corrected loan disbursement",
            Decimal("30000.00"),
        )

        # Secretary authorizes the corrected payment.
        secretary_authorization = authorize_payment_by_secretary(
            self.secretary,
            self.society,
            self.instruction.id,
        )

        # President gives final authorization.
        president_authorization = authorize_payment_by_president(
            self.president,
            self.society,
            self.instruction.id,
        )

        self.instruction.refresh_from_db()

        self.assertEqual(
            self.instruction.status,
            PaymentInstruction.Status.PRESIDENT_AUTHORIZED,
        )

        self.assertEqual(
            secretary_authorization.decision,
            PaymentAuthorization.Decision.AUTHORIZED,
        )

        self.assertEqual(
            president_authorization.decision,
            PaymentAuthorization.Decision.AUTHORIZED,
        )

        self.assertEqual(
            PaymentAuthorization.objects.filter(
                payment_instruction=self.instruction,
                decision=PaymentAuthorization.Decision.RETURNED,
            ).count(),
            1,
        )

        self.assertEqual(
            PaymentAuthorization.objects.filter(
                payment_instruction=self.instruction,
                decision=PaymentAuthorization.Decision.AUTHORIZED,
            ).count(),
            2,
        )
    def test_president_cannot_authorize_before_secretary(self):
        prepare_payment_instruction(
            self.treasurer,
            self.society,
            self.instruction,
        )

        with self.assertRaises(ValidationError):
            authorize_payment_by_president(
                self.president,
                self.society,
                self.instruction.id,
            )

        self.instruction.refresh_from_db()

        self.assertEqual(
            self.instruction.status,
            PaymentInstruction.Status.PENDING_SECRETARY,
        )
    def test_secretary_cannot_authorize_as_president(self):
        prepare_payment_instruction(
            self.treasurer,
            self.society,
            self.instruction,
        )

        authorize_payment_by_secretary(
            self.secretary,
            self.society,
            self.instruction.id,
        )

        self.president_role.permissions.add(
            self.permissions["banking.authorize_secretary"]
        )

        with self.assertRaises(PermissionDenied):
            authorize_payment_by_president(
                self.secretary,
                self.society,
                self.instruction.id,
            )

        self.instruction.refresh_from_db()

        self.assertEqual(
            self.instruction.status,
            PaymentInstruction.Status.PENDING_PRESIDENT,
        )


    def test_treasurer_from_another_society_cannot_prepare_payment(self):
        # Create a second cooperative.
        another_society = Society.objects.create(
            name="Another Cooperative Society",
            registration_number="TEST-CS-002",
            status=Society.Status.ACTIVE,
        )

        # Create a Treasurer role in the second cooperative.
        another_role = SocietyRole.objects.create(
            society=another_society,
            name="Treasurer",
            code="treasurer",
        )

        another_role.permissions.add(
            self.permissions["banking.prepare_payment"]
        )

        # Create a user who belongs only to the second cooperative.
        another_treasurer = User.objects.create_user(
            username="another_treasurer",
            password="testpassword123",
        )

        SocietyMembership.objects.create(
            user=another_treasurer,
            society=another_society,
            role=another_role,
        )

        # Attempt to prepare the first cooperative's payment.
        with self.assertRaises(PermissionDenied):
            prepare_payment_instruction(
                another_treasurer,
                self.society,
                self.instruction,
            )

        self.instruction.refresh_from_db()

        self.assertEqual(
            self.instruction.status,
            PaymentInstruction.Status.PENDING,
        )
    def test_secretary_from_another_society_cannot_authorize_payment(self):
        # Prepare a payment in the first cooperative.
        prepare_payment_instruction(
            self.treasurer,
            self.society,
            self.instruction,
        )

        # Create a second cooperative.
        another_society = Society.objects.create(
            name="Another Cooperative Society",
            registration_number="TEST-CS-003",
            status=Society.Status.ACTIVE,
        )

        # Create a Secretary role with authorization permission.
        another_role = SocietyRole.objects.create(
            society=another_society,
            name="Secretary",
            code="secretary",
        )

        another_role.permissions.add(
            self.permissions["banking.authorize_secretary"]
        )

        # Create a Secretary belonging only to the second cooperative.
        another_secretary = User.objects.create_user(
            username="another_secretary",
            password="testpassword123",
        )

        SocietyMembership.objects.create(
            user=another_secretary,
            society=another_society,
            role=another_role,
        )

        # Attempt to authorize the first cooperative's payment.
        with self.assertRaises(PermissionDenied):
            authorize_payment_by_secretary(
                another_secretary,
                self.society,
                self.instruction.id,
            )

        self.instruction.refresh_from_db()

        self.assertEqual(
            self.instruction.status,
            PaymentInstruction.Status.PENDING_SECRETARY,
        )
    def test_president_from_another_society_cannot_authorize_payment(self):
        # Prepare and obtain Secretary authorization in the first society.
        prepare_payment_instruction(
            self.treasurer,
            self.society,
            self.instruction,
        )

        authorize_payment_by_secretary(
            self.secretary,
            self.society,
            self.instruction.id,
        )

        # Create a second cooperative.
        another_society = Society.objects.create(
            name="Third Cooperative Society",
            registration_number="TEST-CS-004",
            status=Society.Status.ACTIVE,
        )

        # Create a President role in the second cooperative.
        another_role = SocietyRole.objects.create(
            society=another_society,
            name="President",
            code="president",
        )

        another_role.permissions.add(
            self.permissions["banking.authorize_president"]
        )

        # Create a President belonging only to the second cooperative.
        another_president = User.objects.create_user(
            username="another_president",
            password="testpassword123",
        )

        SocietyMembership.objects.create(
            user=another_president,
            society=another_society,
            role=another_role,
        )

        # Attempt final authorization of the first society's payment.
        with self.assertRaises(PermissionDenied):
            authorize_payment_by_president(
                another_president,
                self.society,
                self.instruction.id,
            )

        self.instruction.refresh_from_db()

        self.assertEqual(
            self.instruction.status,
            PaymentInstruction.Status.PENDING_PRESIDENT,
        )

    def test_user_transaction_requires_recorder(self):
        transaction = BankTransaction(
            society=self.society,
            payment_instruction=self.instruction,
            bank_reference="TEST-USER-001",
            amount=Decimal("25000.00"),
            source=BankTransaction.TransactionSource.USER,
        )

        with self.assertRaises(ValidationError):
            transaction.full_clean()

    def test_automated_transaction_rejects_human_recorder(self):
        transaction = BankTransaction(
            society=self.society,
            payment_instruction=self.instruction,
            bank_reference="TEST-SYSTEM-001",
            amount=Decimal("25000.00"),
            source=BankTransaction.TransactionSource.SYSTEM,
            recorded_by=self.treasurer,
        )

        with self.assertRaises(ValidationError):
            transaction.full_clean()

    def test_bank_integration_transaction_requires_event_id(self):
        transaction = BankTransaction(
            society=self.society,
            payment_instruction=self.instruction,
            bank_reference="TEST-BANK-001",
            amount=Decimal("25000.00"),
            source=BankTransaction.TransactionSource.BANK_INTEGRATION,
        )

        with self.assertRaises(ValidationError):
            transaction.full_clean()

    def test_valid_user_transaction_is_accepted(self):
        transaction = BankTransaction(
            society=self.society,
            payment_instruction=self.instruction,
            bank_reference="TEST-USER-002",
            amount=Decimal("25000.00"),
            source=BankTransaction.TransactionSource.USER,
            recorded_by=self.treasurer,
        )

        transaction.full_clean()
        transaction.save()

        self.assertEqual(transaction.recorded_by, self.treasurer)

    def test_valid_automated_transactions_are_accepted(self):
        integration_transaction = BankTransaction(
            society=self.society,
            payment_instruction=self.instruction,
            bank_reference="TEST-BANK-002",
            amount=Decimal("25000.00"),
            source=BankTransaction.TransactionSource.BANK_INTEGRATION,
            external_event_id="TEST-EVENT-001",
        )

        system_transaction = BankTransaction(
            society=self.society,
            payment_instruction=self.instruction,
            bank_reference="TEST-SYSTEM-002",
            amount=Decimal("25000.00"),
            source=BankTransaction.TransactionSource.SYSTEM,
        )

        integration_transaction.full_clean()
        integration_transaction.save()

        system_transaction.full_clean()
        system_transaction.save()

        self.assertIsNone(integration_transaction.recorded_by)
        self.assertIsNone(system_transaction.recorded_by)

    def test_database_rejects_user_transaction_without_recorder(self):
        bank_transaction = BankTransaction(
            society=self.society,
            payment_instruction=self.instruction,
            bank_reference="TEST-DB-USER-001",
            amount=Decimal("25000.00"),
            source=BankTransaction.TransactionSource.USER,
        )

        with self.assertRaises(IntegrityError):
            with db_transaction.atomic():
                bank_transaction.save()

    def test_database_rejects_automated_transaction_with_recorder(self):
        bank_transaction = BankTransaction(
            society=self.society,
            payment_instruction=self.instruction,
            bank_reference="TEST-DB-SYSTEM-001",
            amount=Decimal("25000.00"),
            source=BankTransaction.TransactionSource.SYSTEM,
            recorded_by=self.treasurer,
        )

        with self.assertRaises(IntegrityError):
            with db_transaction.atomic():
                bank_transaction.save()

    def test_database_rejects_bank_integration_without_event_id(self):
        bank_transaction = BankTransaction(
            society=self.society,
            payment_instruction=self.instruction,
            bank_reference="TEST-DB-BANK-001",
            amount=Decimal("25000.00"),
            source=BankTransaction.TransactionSource.BANK_INTEGRATION,
        )

        with self.assertRaises(IntegrityError):
            with db_transaction.atomic():
                bank_transaction.save()

    def test_database_rejects_duplicate_external_event_id(self):
        first_transaction = BankTransaction(
            society=self.society,
            payment_instruction=self.instruction,
            bank_reference="TEST-DB-DUP-001",
            amount=Decimal("25000.00"),
            source=BankTransaction.TransactionSource.BANK_INTEGRATION,
            external_event_id="DUPLICATE-EVENT-001",
        )
        first_transaction.save()

        second_transaction = BankTransaction(
            society=self.society,
            payment_instruction=self.instruction,
            bank_reference="TEST-DB-DUP-002",
            amount=Decimal("25000.00"),
            source=BankTransaction.TransactionSource.BANK_INTEGRATION,
            external_event_id="DUPLICATE-EVENT-001",
        )

        with self.assertRaises(IntegrityError):
            with db_transaction.atomic():
                second_transaction.save()
    def test_treasurer_can_submit_fully_authorized_payment(self):
        prepare_payment_instruction(
            self.treasurer,
            self.society,
            self.instruction,
        )

        authorize_payment_by_secretary(
            self.secretary,
            self.society,
            self.instruction.id,
        )

        authorize_payment_by_president(
            self.president,
            self.society,
            self.instruction.id,
        )

        result = submit_payment_to_bank(
            self.treasurer,
            self.society,
            self.instruction.id,
            remarks="Submitted through approved bank channel.",
        )

        self.instruction.refresh_from_db()

        self.assertEqual(
            self.instruction.status,
            PaymentInstruction.Status.SUBMITTED_TO_BANK,
        )

        self.assertEqual(result.id, self.instruction.id)

        self.assertTrue(
            AuditEvent.objects.filter(
                event_type="PAYMENT_SUBMITTED_TO_BANK",
                object_id=str(self.instruction.id),
                actor=self.treasurer,
            ).exists()
        )

    def test_secretary_cannot_submit_payment_they_authorized(self):
        prepare_payment_instruction(
            self.treasurer,
            self.society,
            self.instruction,
        )

        authorize_payment_by_secretary(
            self.secretary,
            self.society,
            self.instruction.id,
        )

        authorize_payment_by_president(
            self.president,
            self.society,
            self.instruction.id,
        )

        with self.assertRaises(PermissionDenied):
            submit_payment_to_bank(
                self.secretary,
                self.society,
                self.instruction.id,
            )

    def test_president_cannot_submit_payment_they_authorized(self):
        prepare_payment_instruction(
            self.treasurer,
            self.society,
            self.instruction,
        )

        authorize_payment_by_secretary(
            self.secretary,
            self.society,
            self.instruction.id,
        )

        authorize_payment_by_president(
            self.president,
            self.society,
            self.instruction.id,
        )

        with self.assertRaises(PermissionDenied):
            submit_payment_to_bank(
                self.president,
                self.society,
                self.instruction.id,
            )

    def test_payment_without_authorizations_cannot_be_submitted(self):
        prepare_payment_instruction(
            self.treasurer,
            self.society,
            self.instruction,
        )

        with self.assertRaises(ValidationError):
            submit_payment_to_bank(
                self.treasurer,
                self.society,
                self.instruction.id,
            )

        self.instruction.refresh_from_db()

        self.assertEqual(
            self.instruction.status,
            PaymentInstruction.Status.PENDING_SECRETARY,
        )
    def test_treasurer_can_record_successful_bank_transaction(self):
        prepare_payment_instruction(
            self.treasurer,
            self.society,
            self.instruction,
        )

        authorize_payment_by_secretary(
            self.secretary,
            self.society,
            self.instruction.id,
        )

        authorize_payment_by_president(
            self.president,
            self.society,
            self.instruction.id,
        )

        submit_payment_to_bank(
            self.treasurer,
            self.society,
            self.instruction.id,
        )

        bank_transaction = record_manual_bank_transaction(
            user=self.treasurer,
            society=self.society,
            instruction_id=self.instruction.id,
            bank_reference="TEST-MANUAL-001",
            amount=Decimal("25000.00"),
            transaction_status=BankTransaction.TransactionStatus.SUCCESSFUL,
        )

        self.instruction.refresh_from_db()

        self.assertEqual(
            bank_transaction.transaction_status,
            BankTransaction.TransactionStatus.SUCCESSFUL,
        )
        self.assertEqual(
            bank_transaction.source,
            BankTransaction.TransactionSource.USER,
        )
        self.assertEqual(bank_transaction.recorded_by, self.treasurer)
        self.assertEqual(
            self.instruction.status,
            PaymentInstruction.Status.SUCCESSFUL,
        )
        self.assertEqual(
            self.instruction.bank_reference,
            "TEST-MANUAL-001",
        )
        history = BankTransactionStatusHistory.objects.get(
            bank_transaction=bank_transaction
        )

        self.assertEqual(history.society, self.society)
        self.assertEqual(history.previous_status, "")
        self.assertEqual(
            history.new_status,
            BankTransaction.TransactionStatus.SUCCESSFUL,
        )
        self.assertEqual(
            history.source,
            BankTransactionStatusHistory.TransactionSource.USER,
        )
        self.assertEqual(history.recorded_by, self.treasurer)
        self.assertIn("Initial bank transaction status", history.reason)
        history.reason = "Attempted modification."

        with self.assertRaises(ValidationError):
            history.save()

        with self.assertRaises(ValidationError):
            history.delete()
        self.assertTrue(
            AuditEvent.objects.filter(
                event_type="BANK_TRANSACTION_RECORDED_MANUALLY",
                object_id=str(bank_transaction.pk),
                actor=self.treasurer,
            ).exists()
        )
    def test_manual_transaction_rejects_amount_mismatch(self):
        prepare_payment_instruction(
            self.treasurer,
            self.society,
            self.instruction,
        )

        authorize_payment_by_secretary(
            self.secretary,
            self.society,
            self.instruction.id,
        )

        authorize_payment_by_president(
            self.president,
            self.society,
            self.instruction.id,
        )

        submit_payment_to_bank(
            self.treasurer,
            self.society,
            self.instruction.id,
        )

        with self.assertRaises(ValidationError):
            record_manual_bank_transaction(
                user=self.treasurer,
                society=self.society,
                instruction_id=self.instruction.id,
                bank_reference="TEST-MISMATCH-001",
                amount=Decimal("20000.00"),
                transaction_status=BankTransaction.TransactionStatus.SUCCESSFUL,
            )

        self.instruction.refresh_from_db()

        self.assertEqual(
            self.instruction.status,
            PaymentInstruction.Status.SUBMITTED_TO_BANK,
        )

        self.assertFalse(
            BankTransaction.objects.filter(
                bank_reference="TEST-MISMATCH-001"
            ).exists()
        )
    def test_user_without_record_permission_cannot_record_transaction(self):
        with self.assertRaises(PermissionDenied):
            record_manual_bank_transaction(
                user=self.second_treasurer,
                society=self.society,
                instruction_id=self.instruction.id,
                bank_reference="TEST-UNAUTHORIZED-001",
                amount=Decimal("25000.00"),
                transaction_status=BankTransaction.TransactionStatus.SUCCESSFUL,
            )

        self.assertFalse(
            BankTransaction.objects.filter(
                bank_reference="TEST-UNAUTHORIZED-001"
            ).exists()
        )
    def test_cannot_record_transaction_before_bank_submission(self):
        with self.assertRaises(ValidationError):
            record_manual_bank_transaction(
                user=self.treasurer,
                society=self.society,
                instruction_id=self.instruction.id,
                bank_reference="TEST-NOT-SUBMITTED-001",
                amount=Decimal("25000.00"),
                transaction_status=BankTransaction.TransactionStatus.SUCCESSFUL,
            )

        self.assertFalse(
            BankTransaction.objects.filter(
                bank_reference="TEST-NOT-SUBMITTED-001"
            ).exists()
        )
    def test_failed_transaction_requires_failure_reason(self):
        prepare_payment_instruction(
            self.treasurer,
            self.society,
            self.instruction,
        )

        authorize_payment_by_secretary(
            self.secretary,
            self.society,
            self.instruction.id,
        )

        authorize_payment_by_president(
            self.president,
            self.society,
            self.instruction.id,
        )

        submit_payment_to_bank(
            self.treasurer,
            self.society,
            self.instruction.id,
        )

        with self.assertRaises(ValidationError):
            record_manual_bank_transaction(
                user=self.treasurer,
                society=self.society,
                instruction_id=self.instruction.id,
                bank_reference="TEST-FAILED-001",
                amount=Decimal("25000.00"),
                transaction_status=BankTransaction.TransactionStatus.FAILED,
            )

        self.assertFalse(
            BankTransaction.objects.filter(
                bank_reference="TEST-FAILED-001"
            ).exists()
        )
        bank_transaction = record_manual_bank_transaction(
            user=self.treasurer,
            society=self.society,
            instruction_id=self.instruction.id,
            bank_reference="TEST-FAILED-002",
            amount=Decimal("25000.00"),
            transaction_status=BankTransaction.TransactionStatus.FAILED,
            failure_reason="Beneficiary account rejected the transfer.",
        )

        history = BankTransactionStatusHistory.objects.get(
            bank_transaction=bank_transaction
        )

        self.assertEqual(
            history.new_status,
            BankTransaction.TransactionStatus.FAILED,
        )
        self.assertEqual(
            history.reason,
            "Beneficiary account rejected the transfer.",
        )
        self.assertEqual(history.recorded_by, self.treasurer)
    def test_duplicate_bank_transaction_is_rejected(self):
        prepare_payment_instruction(
            self.treasurer,
            self.society,
            self.instruction,
        )

        authorize_payment_by_secretary(
            self.secretary,
            self.society,
            self.instruction.id,
        )

        authorize_payment_by_president(
            self.president,
            self.society,
            self.instruction.id,
        )

        submit_payment_to_bank(
            self.treasurer,
            self.society,
            self.instruction.id,
        )

        record_manual_bank_transaction(
            user=self.treasurer,
            society=self.society,
            instruction_id=self.instruction.id,
            bank_reference="TEST-DUPLICATE-001",
            amount=Decimal("25000.00"),
            transaction_status=BankTransaction.TransactionStatus.SUCCESSFUL,
        )

        with self.assertRaises(ValidationError):
            record_manual_bank_transaction(
                user=self.treasurer,
                society=self.society,
                instruction_id=self.instruction.id,
                bank_reference="TEST-DUPLICATE-002",
                amount=Decimal("25000.00"),
                transaction_status=BankTransaction.TransactionStatus.SUCCESSFUL,
            )

        self.assertEqual(
            BankTransaction.objects.filter(
                payment_instruction=self.instruction
            ).count(),
            1,
        )
    def test_pending_bank_transaction_can_be_updated_to_successful(self):
        prepare_payment_instruction(
            self.treasurer,
            self.society,
            self.instruction,
        )

        authorize_payment_by_secretary(
            self.secretary,
            self.society,
            self.instruction.id,
        )

        authorize_payment_by_president(
            self.president,
            self.society,
            self.instruction.id,
        )

        submit_payment_to_bank(
            self.treasurer,
            self.society,
            self.instruction.id,
        )

        bank_transaction = record_manual_bank_transaction(
            user=self.treasurer,
            society=self.society,
            instruction_id=self.instruction.id,
            bank_reference="TEST-PENDING-001",
            amount=Decimal("25000.00"),
            transaction_status=BankTransaction.TransactionStatus.PENDING,
        )

        updated_transaction = update_manual_bank_transaction_status(
            user=self.treasurer,
            society=self.society,
            bank_transaction_id=bank_transaction.id,
            new_status=BankTransaction.TransactionStatus.SUCCESSFUL,
        )

        updated_transaction.refresh_from_db()
        self.instruction.refresh_from_db()

        self.assertEqual(
            updated_transaction.transaction_status,
            BankTransaction.TransactionStatus.SUCCESSFUL,
        )
        self.assertEqual(
            self.instruction.status,
            PaymentInstruction.Status.SUCCESSFUL,
        )

        history = BankTransactionStatusHistory.objects.filter(
            bank_transaction=bank_transaction
        ).order_by("recorded_at", "pk")

        self.assertEqual(history.count(), 2)

        initial_history = history.first()
        update_history = history.last()

        self.assertEqual(initial_history.previous_status, "")
        self.assertEqual(
            initial_history.new_status,
            BankTransaction.TransactionStatus.PENDING,
        )
        self.assertEqual(
            update_history.previous_status,
            BankTransaction.TransactionStatus.PENDING,
        )
        self.assertEqual(
            update_history.new_status,
            BankTransaction.TransactionStatus.SUCCESSFUL,
        )
        self.assertEqual(update_history.recorded_by, self.treasurer)

        self.assertTrue(
            AuditEvent.objects.filter(
                event_type="BANK_TRANSACTION_STATUS_UPDATED_MANUALLY",
                object_id=str(bank_transaction.id),
                actor=self.treasurer,
            ).exists()
        )
    def test_pending_bank_transaction_can_be_updated_to_failed(self):
        prepare_payment_instruction(
            self.treasurer,
            self.society,
            self.instruction,
        )

        authorize_payment_by_secretary(
            self.secretary,
            self.society,
            self.instruction.id,
        )

        authorize_payment_by_president(
            self.president,
            self.society,
            self.instruction.id,
        )

        submit_payment_to_bank(
            self.treasurer,
            self.society,
            self.instruction.id,
        )

        bank_transaction = record_manual_bank_transaction(
            user=self.treasurer,
            society=self.society,
            instruction_id=self.instruction.id,
            bank_reference="TEST-PENDING-FAILED-001",
            amount=Decimal("25000.00"),
            transaction_status=BankTransaction.TransactionStatus.PENDING,
        )

        with self.assertRaises(ValidationError):
            update_manual_bank_transaction_status(
                user=self.treasurer,
                society=self.society,
                bank_transaction_id=bank_transaction.id,
                new_status=BankTransaction.TransactionStatus.FAILED,
            )

        bank_transaction.refresh_from_db()

        self.assertEqual(
            bank_transaction.transaction_status,
            BankTransaction.TransactionStatus.PENDING,
        )

        updated_transaction = update_manual_bank_transaction_status(
            user=self.treasurer,
            society=self.society,
            bank_transaction_id=bank_transaction.id,
            new_status=BankTransaction.TransactionStatus.FAILED,
            failure_reason="Beneficiary account rejected the transfer.",
        )

        updated_transaction.refresh_from_db()
        self.instruction.refresh_from_db()

        self.assertEqual(
            updated_transaction.transaction_status,
            BankTransaction.TransactionStatus.FAILED,
        )
        self.assertEqual(
            updated_transaction.failure_reason,
            "Beneficiary account rejected the transfer.",
        )
        self.assertEqual(
            self.instruction.status,
            PaymentInstruction.Status.FAILED,
        )
        self.assertEqual(
            self.instruction.failure_reason,
            "Beneficiary account rejected the transfer.",
        )

        history = BankTransactionStatusHistory.objects.filter(
            bank_transaction=bank_transaction
        ).order_by("recorded_at", "pk")

        self.assertEqual(history.count(), 2)
        self.assertEqual(
            history.last().previous_status,
            BankTransaction.TransactionStatus.PENDING,
        )
        self.assertEqual(
            history.last().new_status,
            BankTransaction.TransactionStatus.FAILED,
        )
        self.assertEqual(
            history.last().reason,
            "Beneficiary account rejected the transfer.",
        )
    def test_user_without_record_permission_cannot_update_bank_transaction(self):
        prepare_payment_instruction(
            self.treasurer,
            self.society,
            self.instruction,
        )

        authorize_payment_by_secretary(
            self.secretary,
            self.society,
            self.instruction.id,
        )

        authorize_payment_by_president(
            self.president,
            self.society,
            self.instruction.id,
        )

        submit_payment_to_bank(
            self.treasurer,
            self.society,
            self.instruction.id,
        )

        bank_transaction = record_manual_bank_transaction(
            user=self.treasurer,
            society=self.society,
            instruction_id=self.instruction.id,
            bank_reference="TEST-UNAUTHORIZED-UPDATE-001",
            amount=Decimal("25000.00"),
            transaction_status=BankTransaction.TransactionStatus.PENDING,
        )

        with self.assertRaises(PermissionDenied):
            update_manual_bank_transaction_status(
                user=self.second_treasurer,
                society=self.society,
                bank_transaction_id=bank_transaction.id,
                new_status=BankTransaction.TransactionStatus.SUCCESSFUL,
            )

        bank_transaction.refresh_from_db()

        self.assertEqual(
            bank_transaction.transaction_status,
            BankTransaction.TransactionStatus.PENDING,
        )

        self.assertEqual(
            BankTransactionStatusHistory.objects.filter(
                bank_transaction=bank_transaction
            ).count(),
            1,
        )
    def test_completed_bank_transaction_cannot_be_updated_again(self):
        prepare_payment_instruction(
            self.treasurer,
            self.society,
            self.instruction,
        )

        authorize_payment_by_secretary(
            self.secretary,
            self.society,
            self.instruction.id,
        )

        authorize_payment_by_president(
            self.president,
            self.society,
            self.instruction.id,
        )

        submit_payment_to_bank(
            self.treasurer,
            self.society,
            self.instruction.id,
        )

        bank_transaction = record_manual_bank_transaction(
            user=self.treasurer,
            society=self.society,
            instruction_id=self.instruction.id,
            bank_reference="TEST-COMPLETED-001",
            amount=Decimal("25000.00"),
            transaction_status=BankTransaction.TransactionStatus.SUCCESSFUL,
        )

        with self.assertRaises(ValidationError):
            update_manual_bank_transaction_status(
                user=self.treasurer,
                society=self.society,
                bank_transaction_id=bank_transaction.id,
                new_status=BankTransaction.TransactionStatus.FAILED,
                failure_reason="Attempted invalid status change.",
            )

        bank_transaction.refresh_from_db()

        self.assertEqual(
            bank_transaction.transaction_status,
            BankTransaction.TransactionStatus.SUCCESSFUL,
        )

        self.assertEqual(
            BankTransactionStatusHistory.objects.filter(
                bank_transaction=bank_transaction
            ).count(),
            1,
        )
    def test_pending_bank_transaction_cannot_be_marked_reversed_directly(self):
        prepare_payment_instruction(
            self.treasurer,
            self.society,
            self.instruction,
        )

        authorize_payment_by_secretary(
            self.secretary,
            self.society,
            self.instruction.id,
        )

        authorize_payment_by_president(
            self.president,
            self.society,
            self.instruction.id,
        )

        submit_payment_to_bank(
            self.treasurer,
            self.society,
            self.instruction.id,
        )

        bank_transaction = record_manual_bank_transaction(
            user=self.treasurer,
            society=self.society,
            instruction_id=self.instruction.id,
            bank_reference="TEST-REVERSED-001",
            amount=Decimal("25000.00"),
            transaction_status=BankTransaction.TransactionStatus.PENDING,
        )

        with self.assertRaises(ValidationError):
            update_manual_bank_transaction_status(
                user=self.treasurer,
                society=self.society,
                bank_transaction_id=bank_transaction.id,
                new_status=BankTransaction.TransactionStatus.REVERSED,
            )

        bank_transaction.refresh_from_db()

        self.assertEqual(
            bank_transaction.transaction_status,
            BankTransaction.TransactionStatus.PENDING,
        )

        self.assertEqual(
            BankTransactionStatusHistory.objects.filter(
                bank_transaction=bank_transaction
            ).count(),
            1,
        )
    def test_pending_transaction_rejects_amount_mismatch(self):
        prepare_payment_instruction(
            self.treasurer,
            self.society,
            self.instruction,
        )
        authorize_payment_by_secretary(
            self.secretary,
            self.society,
            self.instruction.id,
        )
        authorize_payment_by_president(
            self.president,
            self.society,
            self.instruction.id,
        )
        submit_payment_to_bank(
            self.treasurer,
            self.society,
            self.instruction.id,
        )

        bank_transaction = record_manual_bank_transaction(
            user=self.treasurer,
            society=self.society,
            instruction_id=self.instruction.id,
            bank_reference="TEST-AMOUNT-MISMATCH-001",
            amount=Decimal("25000.00"),
            transaction_status=BankTransaction.TransactionStatus.PENDING,
        )

        BankTransaction.objects.filter(
            pk=bank_transaction.pk
        ).update(amount=Decimal("25001.00"))

        with self.assertRaises(ValidationError):
            update_manual_bank_transaction_status(
                user=self.treasurer,
                society=self.society,
                bank_transaction_id=bank_transaction.id,
                new_status=BankTransaction.TransactionStatus.SUCCESSFUL,
            )

        bank_transaction.refresh_from_db()
        self.instruction.refresh_from_db()

        self.assertEqual(
            bank_transaction.transaction_status,
            BankTransaction.TransactionStatus.PENDING,
        )
        self.assertEqual(
            self.instruction.status,
            PaymentInstruction.Status.BANK_PROCESSING,
        )
        self.assertEqual(
            BankTransactionStatusHistory.objects.filter(
                bank_transaction=bank_transaction
            ).count(),
            1,
        )
    def test_user_cannot_update_transaction_for_another_society(self):
        other_society = Society.objects.create(
            name="Another Cooperative Society",
            registration_number="TEST-CS-002",
            status=Society.Status.ACTIVE,
        )

        with self.assertRaises(PermissionDenied):
            update_manual_bank_transaction_status(
                user=self.treasurer,
                society=other_society,
                bank_transaction_id="00000000-0000-0000-0000-000000000001",
                new_status=BankTransaction.TransactionStatus.SUCCESSFUL,
            )
    def test_member_of_another_society_cannot_update_foreign_transaction(self):
        # Create a real pending transaction in the first society.
        prepare_payment_instruction(
            self.treasurer,
            self.society,
            self.instruction,
        )
        authorize_payment_by_secretary(
            self.secretary,
            self.society,
            self.instruction.id,
        )
        authorize_payment_by_president(
            self.president,
            self.society,
            self.instruction.id,
        )
        submit_payment_to_bank(
            self.treasurer,
            self.society,
            self.instruction.id,
        )

        bank_transaction = record_manual_bank_transaction(
            user=self.treasurer,
            society=self.society,
            instruction_id=self.instruction.id,
            bank_reference="TEST-CROSS-SOCIETY-001",
            amount=Decimal("25000.00"),
            transaction_status=BankTransaction.TransactionStatus.PENDING,
        )

        # Create a second cooperative.
        other_society = Society.objects.create(
            name="Second Cooperative Society",
            registration_number="TEST-CS-003",
            status=Society.Status.ACTIVE,
        )

        # Give the Treasurer permission in the second cooperative too.
        other_role = SocietyRole.objects.create(
            society=other_society,
            name="Treasurer",
            code="other-treasurer",
        )
        other_role.permissions.set([
            self.permissions["banking.record_bank_outcome"],
        ])

        SocietyMembership.objects.create(
            user=self.treasurer,
            society=other_society,
            role=other_role,
        )

        # The transaction belongs to the first society, not the second.
        with self.assertRaises(BankTransaction.DoesNotExist):
            update_manual_bank_transaction_status(
                user=self.treasurer,
                society=other_society,
                bank_transaction_id=bank_transaction.id,
                new_status=BankTransaction.TransactionStatus.SUCCESSFUL,
            )


    def test_bank_transaction_status_history_cannot_be_modified(self):
        history = BankTransactionStatusHistory.objects.create(
            society=self.society,
            bank_transaction=BankTransaction.objects.create(
                society=self.society,
                payment_instruction=self.instruction,
                bank_reference="TEST-HISTORY-MODIFY-001",
                amount=Decimal("25000.00"),
                transaction_status=BankTransaction.TransactionStatus.PENDING,
                source=BankTransaction.TransactionSource.USER,
                recorded_by=self.treasurer,
            ),
            previous_status="",
            new_status=BankTransaction.TransactionStatus.PENDING,
            source=BankTransactionStatusHistory.TransactionSource.USER,
            recorded_by=self.treasurer,
            reason="Initial transaction status.",
        )

        history.reason = "Attempted alteration."

        with self.assertRaises(ValidationError):
            history.save()

    def test_bank_transaction_status_history_cannot_be_deleted(self):
        bank_transaction = BankTransaction.objects.create(
            society=self.society,
            payment_instruction=self.instruction,
            bank_reference="TEST-HISTORY-DELETE-001",
            amount=Decimal("25000.00"),
            transaction_status=BankTransaction.TransactionStatus.PENDING,
            source=BankTransaction.TransactionSource.USER,
            recorded_by=self.treasurer,
        )

        history = BankTransactionStatusHistory.objects.create(
            society=self.society,
            bank_transaction=bank_transaction,
            previous_status="",
            new_status=BankTransaction.TransactionStatus.PENDING,
            source=BankTransactionStatusHistory.TransactionSource.USER,
            recorded_by=self.treasurer,
            reason="Initial transaction status.",
        )

        with self.assertRaises(ValidationError):
            history.delete()

        self.assertTrue(
            BankTransactionStatusHistory.objects.filter(
                pk=history.pk
            ).exists()
        )

    def test_database_trigger_blocks_bulk_history_update(self):
        bank_transaction = BankTransaction.objects.create(
            society=self.society,
            payment_instruction=self.instruction,
            bank_reference="TEST-HISTORY-BULK-UPDATE-001",
            amount=Decimal("25000.00"),
            transaction_status=BankTransaction.TransactionStatus.PENDING,
            source=BankTransaction.TransactionSource.USER,
            recorded_by=self.treasurer,
        )

        history = BankTransactionStatusHistory.objects.create(
            society=self.society,
            bank_transaction=bank_transaction,
            previous_status="",
            new_status=BankTransaction.TransactionStatus.PENDING,
            source=BankTransactionStatusHistory.TransactionSource.USER,
            recorded_by=self.treasurer,
            reason="Initial transaction status.",
        )

        with self.assertRaises(DatabaseError):
            with db_transaction.atomic():
                BankTransactionStatusHistory.objects.filter(
                    pk=history.pk
                ).update(reason="Bulk alteration attempt.")

        history.refresh_from_db()
        self.assertEqual(history.reason, "Initial transaction status.")

    def test_database_trigger_blocks_bulk_history_delete(self):
        bank_transaction = BankTransaction.objects.create(
            society=self.society,
            payment_instruction=self.instruction,
            bank_reference="TEST-HISTORY-BULK-DELETE-001",
            amount=Decimal("25000.00"),
            transaction_status=BankTransaction.TransactionStatus.PENDING,
            source=BankTransaction.TransactionSource.USER,
            recorded_by=self.treasurer,
        )

        history = BankTransactionStatusHistory.objects.create(
            society=self.society,
            bank_transaction=bank_transaction,
            previous_status="",
            new_status=BankTransaction.TransactionStatus.PENDING,
            source=BankTransactionStatusHistory.TransactionSource.USER,
            recorded_by=self.treasurer,
            reason="Initial transaction status.",
        )

        with self.assertRaises(DatabaseError):
            with db_transaction.atomic():
                BankTransactionStatusHistory.objects.filter(
                    pk=history.pk
                ).delete()

        self.assertTrue(
            BankTransactionStatusHistory.objects.filter(
                pk=history.pk
            ).exists()
        )

    def test_database_trigger_blocks_history_truncate(self):
        bank_transaction = BankTransaction.objects.create(
            society=self.society,
            payment_instruction=self.instruction,
            bank_reference="TEST-HISTORY-TRUNCATE-001",
            amount=Decimal("25000.00"),
            transaction_status=BankTransaction.TransactionStatus.PENDING,
            source=BankTransaction.TransactionSource.USER,
            recorded_by=self.treasurer,
        )

        history = BankTransactionStatusHistory.objects.create(
            society=self.society,
            bank_transaction=bank_transaction,
            previous_status="",
            new_status=BankTransaction.TransactionStatus.PENDING,
            source=BankTransactionStatusHistory.TransactionSource.USER,
            recorded_by=self.treasurer,
            reason="Initial transaction status.",
        )

        with self.assertRaises(DatabaseError):
            with db_transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute(
                        "TRUNCATE TABLE banking_banktransactionstatushistory"
                    )

        self.assertTrue(
            BankTransactionStatusHistory.objects.filter(
                pk=history.pk
            ).exists()
        )


    def configure_loan_disbursement_accounting(self):
        self.instruction.payment_purpose = (
            PaymentInstruction.PaymentPurpose.LOAN_DISBURSEMENT
        )
        self.instruction.save(update_fields=["payment_purpose"])

        self.loans_receivable_account = Account.objects.create(
            society=self.society,
            code="1200",
            name="Loans Receivable",
            account_type=Account.AccountType.ASSET,
            normal_balance=Account.NormalBalance.DEBIT,
        )

        self.bank_ledger_account = Account.objects.create(
            society=self.society,
            code="1100",
            name="Bank Account",
            account_type=Account.AccountType.ASSET,
            normal_balance=Account.NormalBalance.DEBIT,
        )

        self.bank_account.ledger_account = self.bank_ledger_account
        self.bank_account.save(update_fields=["ledger_account"])

        self.accounting_configuration = AccountingConfiguration.objects.create(
            society=self.society,
            base_currency="NGN",
            loans_receivable_account=self.loans_receivable_account,
        )

        self.accounting_period = AccountingPeriod.objects.create(
            society=self.society,
            fiscal_year=2026,
            period_number=12,
            name="December 2026",
            start_date=date(2026, 12, 1),
            end_date=date(2026, 12, 31),
            status=AccountingPeriod.Status.OPEN,
        )

    def prepare_loan_payment_for_bank(self):
        prepare_payment_instruction(
            self.treasurer,
            self.society,
            self.instruction,
        )
        authorize_payment_by_secretary(
            self.secretary,
            self.society,
            self.instruction.id,
        )
        authorize_payment_by_president(
            self.president,
            self.society,
            self.instruction.id,
        )
        submit_payment_to_bank(
            self.treasurer,
            self.society,
            self.instruction.id,
        )

    def test_loan_disbursement_success_posts_balanced_journal(self):
        self.configure_loan_disbursement_accounting()
        self.prepare_loan_payment_for_bank()

        bank_date = datetime(
            2026, 12, 25, 10, 30,
            tzinfo=ZoneInfo("Africa/Lagos"),
        )

        bank_transaction = record_manual_bank_transaction(
            user=self.treasurer,
            society=self.society,
            instruction_id=self.instruction.id,
            bank_reference="LOAN-ACCOUNTING-001",
            amount=Decimal("25000.00"),
            transaction_status=BankTransaction.TransactionStatus.SUCCESSFUL,
            transaction_date=bank_date,
        )

        journal = JournalEntry.objects.get(
            bank_transaction=bank_transaction,
        )

        self.assertEqual(journal.status, JournalEntry.Status.POSTED)
        self.assertEqual(journal.created_by, self.treasurer)
        self.assertEqual(journal.posted_by, self.treasurer)
        self.assertEqual(journal.journal_date, date(2026, 12, 25))
        self.assertEqual(journal.period, self.accounting_period)
        self.assertEqual(journal.currency, "NGN")
        self.assertEqual(
            journal.journal_number,
            f"BNK-{bank_transaction.pk}",
        )

        lines = list(journal.lines.order_by("created_at", "pk"))
        self.assertEqual(len(lines), 2)

        debit_line = next(
            line for line in lines
            if line.debit_amount > 0
        )
        credit_line = next(
            line for line in lines
            if line.credit_amount > 0
        )

        self.assertEqual(
            debit_line.account,
            self.loans_receivable_account,
        )
        self.assertEqual(debit_line.debit_amount, Decimal("25000.00"))
        self.assertEqual(debit_line.base_debit_amount, Decimal("25000.00"))

        self.assertEqual(
            credit_line.account,
            self.bank_ledger_account,
        )
        self.assertEqual(credit_line.credit_amount, Decimal("25000.00"))
        self.assertEqual(credit_line.base_credit_amount, Decimal("25000.00"))

        self.assertEqual(
            sum((line.debit_amount for line in lines), Decimal("0.00")),
            sum((line.credit_amount for line in lines), Decimal("0.00")),
        )

        self.assertTrue(
            AuditEvent.objects.filter(
                event_type="JOURNAL_POSTED",
                object_id=str(journal.pk),
                actor=self.treasurer,
                details__event_code="LOAN_DISBURSEMENT",
            ).exists()
        )

    def test_pending_loan_disbursement_does_not_post_journal(self):
        self.instruction.payment_purpose = (
            PaymentInstruction.PaymentPurpose.LOAN_DISBURSEMENT
        )
        self.instruction.save(update_fields=["payment_purpose"])
        self.prepare_loan_payment_for_bank()

        bank_transaction = record_manual_bank_transaction(
            user=self.treasurer,
            society=self.society,
            instruction_id=self.instruction.id,
            bank_reference="LOAN-PENDING-001",
            amount=Decimal("25000.00"),
            transaction_status=BankTransaction.TransactionStatus.PENDING,
        )

        self.assertFalse(
            JournalEntry.objects.filter(
                bank_transaction=bank_transaction,
            ).exists()
        )

    def test_pending_loan_disbursement_posts_when_later_confirmed(self):
        self.configure_loan_disbursement_accounting()
        self.prepare_loan_payment_for_bank()

        bank_transaction = record_manual_bank_transaction(
            user=self.treasurer,
            society=self.society,
            instruction_id=self.instruction.id,
            bank_reference="LOAN-PENDING-002",
            amount=Decimal("25000.00"),
            transaction_status=BankTransaction.TransactionStatus.PENDING,
        )

        self.assertFalse(
            JournalEntry.objects.filter(
                bank_transaction=bank_transaction,
            ).exists()
        )

        bank_date = datetime(
            2026, 12, 25, 11, 0,
            tzinfo=ZoneInfo("Africa/Lagos"),
        )

        updated_transaction = update_manual_bank_transaction_status(
            user=self.treasurer,
            society=self.society,
            bank_transaction_id=bank_transaction.pk,
            new_status=BankTransaction.TransactionStatus.SUCCESSFUL,
            transaction_date=bank_date,
        )

        journal = JournalEntry.objects.get(
            bank_transaction=updated_transaction,
        )
        self.assertEqual(journal.status, JournalEntry.Status.POSTED)
        self.assertEqual(journal.journal_date, date(2026, 12, 25))

    def test_failed_loan_disbursement_does_not_post_journal(self):
        self.instruction.payment_purpose = (
            PaymentInstruction.PaymentPurpose.LOAN_DISBURSEMENT
        )
        self.instruction.save(update_fields=["payment_purpose"])
        self.prepare_loan_payment_for_bank()

        bank_transaction = record_manual_bank_transaction(
            user=self.treasurer,
            society=self.society,
            instruction_id=self.instruction.id,
            bank_reference="LOAN-FAILED-001",
            amount=Decimal("25000.00"),
            transaction_status=BankTransaction.TransactionStatus.FAILED,
            failure_reason="Bank rejected the transfer.",
        )

        self.assertFalse(
            JournalEntry.objects.filter(
                bank_transaction=bank_transaction,
            ).exists()
        )

    def test_missing_bank_transaction_date_rolls_back_successful_outcome(self):
        self.configure_loan_disbursement_accounting()
        self.prepare_loan_payment_for_bank()

        with self.assertRaises(ValidationError):
            record_manual_bank_transaction(
                user=self.treasurer,
                society=self.society,
                instruction_id=self.instruction.id,
                bank_reference="LOAN-NO-DATE-001",
                amount=Decimal("25000.00"),
                transaction_status=BankTransaction.TransactionStatus.SUCCESSFUL,
            )

        self.instruction.refresh_from_db()

        self.assertEqual(
            self.instruction.status,
            PaymentInstruction.Status.SUBMITTED_TO_BANK,
        )
        self.assertFalse(
            BankTransaction.objects.filter(
                bank_reference="LOAN-NO-DATE-001",
            ).exists()
        )
        self.assertFalse(
            AuditEvent.objects.filter(
                event_type="BANK_TRANSACTION_RECORDED_MANUALLY",
                details__bank_reference="LOAN-NO-DATE-001",
            ).exists()
        )


class BankStatementImportTests(TestCase):

    def setUp(self):
        self.society = Society.objects.create(
            name="Statement Test Cooperative",
            registration_number="STATEMENT-TEST-001",
            status=Society.Status.ACTIVE,
        )

        self.financial_secretary = User.objects.create_user(
            username="statement_financial_secretary",
            password="testpassword123",
        )

        self.permission = SocietyPermission.objects.get(
            code="banking.reconcile",
            is_active=True,
        )

        self.role = SocietyRole.objects.create(
            society=self.society,
            name="Financial Secretary",
            code="financial-secretary",
            is_active=True,
        )
        self.role.permissions.add(self.permission)

        SocietyMembership.objects.create(
            user=self.financial_secretary,
            society=self.society,
            role=self.role,
            status=SocietyMembership.Status.ACTIVE,
        )

        self.bank_account = BankAccount.objects.create(
            society=self.society,
            bank_name="FirstBank",
            account_name="Statement Test Cooperative",
            account_number="1112223334",
            is_default=True,
            is_active=True,
            created_by=self.financial_secretary,
        )

        self.valid_csv = (
            b"transaction_date,transaction_reference,debit_amount,"
            b"credit_amount,narration\n"
            b"2026-12-01,BANK-REF-001,25000.00,,Loan disbursement\n"
            b"2026-12-02,BANK-REF-002,,5000.00,Savings deposit\n"
        )

    def make_upload(self, content=None, name="statement.csv"):
        return SimpleUploadedFile(
            name,
            content if content is not None else self.valid_csv,
            content_type="text/csv",
        )

    def import_statement(self, uploaded_file=None):
        return import_bank_statement(
            user=self.financial_secretary,
            society=self.society,
            bank_account=self.bank_account,
            uploaded_file=uploaded_file or self.make_upload(),
            period_start=date(2026, 12, 1),
            period_end=date(2026, 12, 31),
        )

    def test_successful_statement_import(self):
        statement_import = self.import_statement()

        self.assertEqual(
            statement_import.import_status,
            BankStatementImport.ImportStatus.COMPLETED,
        )
        self.assertEqual(statement_import.total_lines, 2)
        self.assertEqual(statement_import.imported_lines, 2)
        self.assertEqual(statement_import.rejected_lines, 0)

        lines = BankStatementLine.objects.filter(
            statement_import=statement_import
        ).order_by("row_number")

        self.assertEqual(lines.count(), 2)

        debit_line = lines[0]
        self.assertEqual(debit_line.transaction_reference, "BANK-REF-001")
        self.assertEqual(debit_line.debit_amount, Decimal("25000.00"))
        self.assertIsNone(debit_line.credit_amount)
        self.assertEqual(debit_line.direction, "DEBIT")

        credit_line = lines[1]
        self.assertEqual(credit_line.transaction_reference, "BANK-REF-002")
        self.assertEqual(credit_line.credit_amount, Decimal("5000.00"))
        self.assertIsNone(credit_line.debit_amount)
        self.assertEqual(credit_line.direction, "CREDIT")

    def test_successful_import_records_audit_event(self):
        statement_import = self.import_statement()

        event = AuditEvent.objects.get(
            event_type="BANK_STATEMENT_IMPORTED",
            object_id=str(statement_import.pk),
        )

        self.assertEqual(event.society, self.society)
        self.assertEqual(event.actor, self.financial_secretary)
        self.assertEqual(event.source, AuditEvent.EventSource.USER)
        self.assertEqual(event.details["imported_lines"], 2)
        self.assertEqual(event.details["file_sha256"], statement_import.file_sha256)

    def test_user_without_reconciliation_permission_is_rejected(self):
        unauthorized_user = User.objects.create_user(
            username="statement_unauthorized",
            password="testpassword123",
        )

        with self.assertRaises(PermissionDenied):
            import_bank_statement(
                user=unauthorized_user,
                society=self.society,
                bank_account=self.bank_account,
                uploaded_file=self.make_upload(),
                period_start=date(2026, 12, 1),
                period_end=date(2026, 12, 31),
            )

        self.assertEqual(BankStatementImport.objects.count(), 0)

    def test_invalid_csv_headers_create_failed_import_record(self):
        invalid_csv = (
            b"date,reference,debit,credit,narration\n"
            b"2026-12-01,BANK-REF-003,1000.00,,Invalid headers\n"
        )

        with self.assertRaises(ValidationError):
            self.import_statement(self.make_upload(invalid_csv))

        statement_import = BankStatementImport.objects.get()

        self.assertEqual(
            statement_import.import_status,
            BankStatementImport.ImportStatus.FAILED,
        )
        self.assertEqual(statement_import.imported_lines, 0)
        self.assertEqual(statement_import.rejected_lines, 0)
        self.assertEqual(
            BankStatementLine.objects.filter(
                statement_import=statement_import
            ).count(),
            0,
        )

        event = AuditEvent.objects.get(
            event_type="BANK_STATEMENT_IMPORT_REJECTED",
            object_id=str(statement_import.pk),
        )
        self.assertEqual(event.actor, self.financial_secretary)

    def test_duplicate_completed_statement_file_is_rejected(self):
        self.import_statement()

        with self.assertRaises(ValidationError):
            self.import_statement()

        self.assertEqual(BankStatementImport.objects.count(), 1)
        self.assertEqual(BankStatementLine.objects.count(), 2)

        rejection_event = AuditEvent.objects.filter(
            event_type="BANK_STATEMENT_IMPORT_REJECTED",
            society=self.society,
        ).latest("created_at")

        self.assertEqual(
            rejection_event.details["reason"],
            "Duplicate statement file",
        )

    def test_invalid_row_rolls_back_all_statement_lines(self):
        invalid_csv = self.valid_csv.replace(
            b"2026-12-02,BANK-REF-002,,5000.00,Savings deposit",
            b"2026-13-02,BANK-REF-002,,5000.00,Savings deposit",
        )

        with self.assertRaises(ValidationError):
            self.import_statement(self.make_upload(invalid_csv))

        statement_import = BankStatementImport.objects.get()

        self.assertEqual(
            statement_import.import_status,
            BankStatementImport.ImportStatus.FAILED,
        )
        self.assertEqual(statement_import.imported_lines, 0)
        self.assertEqual(
            BankStatementLine.objects.filter(
                statement_import=statement_import
            ).count(),
            0,
        )
        self.assertEqual(BankTransaction.objects.count(), 0)

    def test_invalid_statement_amount_formats_are_rejected(self):
        invalid_amounts = [
            "0.00",
            "-100.00",
            "100",
            "100.0",
            "100.000",
            "10000000000000000.00",
        ]

        for index, amount in enumerate(invalid_amounts, start=1):
            with self.subTest(amount=amount):
                invalid_csv = (
                    "transaction_date,transaction_reference,"
                    "debit_amount,credit_amount,narration\n"
                    f"2026-12-01,INVALID-{index},{amount},,"
                    "Invalid amount\n"
                ).encode("utf-8")

                with self.assertRaises(ValidationError):
                    self.import_statement(self.make_upload(invalid_csv))

        self.assertEqual(
            BankStatementImport.objects.filter(
                import_status=BankStatementImport.ImportStatus.FAILED
            ).count(),
            len(invalid_amounts),
        )
        self.assertEqual(BankStatementLine.objects.count(), 0)


    def test_invalid_statement_date_formats_and_periods_are_rejected(self):
        invalid_dates = [
            "2026-2-01",
            "2026-12-1",
            "2026-13-01",
            "2026-12-32",
            "2027-01-01",
        ]

        for index, transaction_date in enumerate(invalid_dates, start=1):
            with self.subTest(transaction_date=transaction_date):
                invalid_csv = (
                    "transaction_date,transaction_reference,"
                    "debit_amount,credit_amount,narration\\n"
                    f"{transaction_date},DATE-{index},100.00,,"
                    "Date validation test\\n"
                ).encode("utf-8")

                with self.assertRaises(ValidationError):
                    self.import_statement(self.make_upload(invalid_csv))

        self.assertEqual(
            BankStatementImport.objects.filter(
                import_status=BankStatementImport.ImportStatus.FAILED
            ).count(),
            len(invalid_dates),
        )
        self.assertEqual(BankStatementLine.objects.count(), 0)


    def test_missing_and_extra_csv_columns_are_rejected(self):
        invalid_csv_files = [
            (
                "transaction_date,transaction_reference,"
                "debit_amount,credit_amount\\n"
                "2026-12-01,REF-001,100.00,\\n"
            ),
            (
                "transaction_date,transaction_reference,"
                "debit_amount,credit_amount,narration,extra\\n"
                "2026-12-01,REF-001,100.00,,Test,unexpected\\n"
            ),
        ]

        for index, csv_content in enumerate(invalid_csv_files, start=1):
            with self.subTest(csv_case=index):
                with self.assertRaises(ValidationError):
                    self.import_statement(
                        self.make_upload(csv_content.encode("utf-8"))
                    )

        self.assertEqual(
            BankStatementImport.objects.filter(
                import_status=BankStatementImport.ImportStatus.FAILED
            ).count(),
            len(invalid_csv_files),
        )
        self.assertEqual(BankStatementLine.objects.count(), 0)


    def test_rows_with_both_or_neither_debit_and_credit_are_rejected(self):
        invalid_rows = [
            "2026-12-01,REF-BOTH,100.00,50.00,Both amounts",
            "2026-12-01,REF-NEITHER,,,No amount",
        ]

        for index, row in enumerate(invalid_rows, start=1):
            with self.subTest(row=index):
                invalid_csv = (
                    "transaction_date,transaction_reference,"
                    "debit_amount,credit_amount,narration\\n"
                    f"{row}\\n"
                ).encode("utf-8")

                with self.assertRaises(ValidationError):
                    self.import_statement(self.make_upload(invalid_csv))

        self.assertEqual(
            BankStatementImport.objects.filter(
                import_status=BankStatementImport.ImportStatus.FAILED
            ).count(),
            len(invalid_rows),
        )
        self.assertEqual(BankStatementLine.objects.count(), 0)


    def test_transaction_reference_over_150_characters_is_rejected(self):
        long_reference = "R" * 151

        invalid_csv = (
            "transaction_date,transaction_reference,"
            "debit_amount,credit_amount,narration\\n"
            f"2026-12-01,{long_reference},100.00,,"
            "Long reference test\\n"
        ).encode("utf-8")

        with self.assertRaises(ValidationError):
            self.import_statement(self.make_upload(invalid_csv))

        statement_import = BankStatementImport.objects.get()

        self.assertEqual(
            statement_import.import_status,
            BankStatementImport.ImportStatus.FAILED,
        )
        self.assertEqual(BankStatementLine.objects.count(), 0)


    def test_bank_account_belonging_to_another_society_is_rejected(self):
        other_society = Society.objects.create(
            name="Another Statement Cooperative",
            registration_number="STATEMENT-TEST-002",
            status=Society.Status.ACTIVE,
        )

        other_account = BankAccount.objects.create(
            society=other_society,
            bank_name="FirstBank",
            account_name="Another Statement Cooperative",
            account_number="5556667778",
            is_default=True,
            is_active=True,
            created_by=self.financial_secretary,
        )

        with self.assertRaises(ValidationError):
            import_bank_statement(
                user=self.financial_secretary,
                society=self.society,
                bank_account=other_account,
                uploaded_file=self.make_upload(),
                period_start=date(2026, 12, 1),
                period_end=date(2026, 12, 31),
            )

        self.assertEqual(BankStatementImport.objects.count(), 0)
        self.assertEqual(BankStatementLine.objects.count(), 0)

    def test_inactive_bank_account_is_rejected(self):
        self.bank_account.is_active = False
        self.bank_account.save(update_fields=["is_active"])

        with self.assertRaises(ValidationError):
            self.import_statement()

        self.assertEqual(BankStatementImport.objects.count(), 0)
        self.assertEqual(BankStatementLine.objects.count(), 0)


    def test_empty_statement_file_is_rejected(self):
        with self.assertRaises(ValidationError):
            self.import_statement(self.make_upload(b""))

        statement_import = BankStatementImport.objects.get()

        self.assertEqual(
            statement_import.import_status,
            BankStatementImport.ImportStatus.FAILED,
        )
        self.assertEqual(BankStatementLine.objects.count(), 0)

    def test_statement_file_over_10_mb_is_rejected(self):
        oversized_content = b"A" * (10 * 1024 * 1024 + 1)

        with self.assertRaises(ValidationError):
            self.import_statement(self.make_upload(oversized_content))

        self.assertEqual(BankStatementImport.objects.count(), 0)
        self.assertEqual(BankStatementLine.objects.count(), 0)

        self.assertTrue(
            AuditEvent.objects.filter(
                event_type="BANK_STATEMENT_IMPORT_REJECTED",
                society=self.society,
                actor=self.financial_secretary,
                object_type="BankAccount",
            ).exists()
        )

    def test_non_utf8_statement_file_is_rejected(self):
        invalid_content = b"\\xff\\xfe\\xfa\\xfb"

        with self.assertRaises(ValidationError):
            self.import_statement(self.make_upload(invalid_content))

        statement_import = BankStatementImport.objects.get()

        self.assertEqual(
            statement_import.import_status,
            BankStatementImport.ImportStatus.FAILED,
        )
        self.assertEqual(BankStatementLine.objects.count(), 0)


    def test_completed_statement_import_cannot_be_updated_or_deleted(self):
        statement_import = self.import_statement()

        with self.assertRaises(DatabaseError):
            with db_transaction.atomic():
                BankStatementImport.objects.filter(
                    pk=statement_import.pk
                ).update(original_file_name="tampered.csv")

        with self.assertRaises(DatabaseError):
            with db_transaction.atomic():
                BankStatementImport.objects.filter(
                    pk=statement_import.pk
                ).delete()

        self.assertTrue(
            BankStatementImport.objects.filter(
                pk=statement_import.pk,
                import_status=BankStatementImport.ImportStatus.COMPLETED,
            ).exists()
        )

    def test_completed_statement_lines_cannot_be_inserted_updated_or_deleted(self):
        statement_import = self.import_statement()
        line = BankStatementLine.objects.filter(
            statement_import=statement_import
        ).first()

        with self.assertRaises(DatabaseError):
            with db_transaction.atomic():
                BankStatementLine.objects.filter(
                    pk=line.pk
                ).update(narration="Tampered narration")

        with self.assertRaises(DatabaseError):
            with db_transaction.atomic():
                BankStatementLine.objects.filter(
                    pk=line.pk
                ).delete()

        with self.assertRaises(DatabaseError):
            with db_transaction.atomic():
                BankStatementLine.objects.create(
                    statement_import=statement_import,
                    row_number=99,
                    transaction_reference="UNAUTHORIZED-INSERT",
                    transaction_date=date(2026, 12, 3),
                    debit_amount=Decimal("100.00"),
                    credit_amount=None,
                    narration="Unauthorized insertion",
                    raw_data={},
                )

        self.assertEqual(
            BankStatementLine.objects.filter(
                statement_import=statement_import
            ).count(),
            2,
        )

    def test_statement_tables_block_truncate(self):
        statement_import = self.import_statement()

        for table_name in (
            "banking_bankstatementimport",
            "banking_bankstatementline",
        ):
            with self.subTest(table=table_name):
                with self.assertRaises(DatabaseError):
                    with db_transaction.atomic():
                        with connection.cursor() as cursor:
                            cursor.execute(
                                f"TRUNCATE TABLE {table_name}"
                            )

        self.assertTrue(
            BankStatementImport.objects.filter(
                pk=statement_import.pk
            ).exists()
        )
        self.assertEqual(BankStatementLine.objects.count(), 2)

class BankStatementReconciliationTests(TestCase):

    def setUp(self):
        self.society = Society.objects.create(
            name="Reconciliation Test Cooperative",
            registration_number="RECON-TEST-001",
            status=Society.Status.ACTIVE,
        )

        self.financial_secretary = User.objects.create_user(
            username="reconciliation_financial_secretary",
            password="testpassword123",
        )

        permission = SocietyPermission.objects.get(
            code="banking.reconcile",
            is_active=True,
        )

        role = SocietyRole.objects.create(
            society=self.society,
            name="Financial Secretary",
            code="reconciliation-financial-secretary",
            is_active=True,
        )
        role.permissions.add(permission)

        SocietyMembership.objects.create(
            user=self.financial_secretary,
            society=self.society,
            role=role,
            status=SocietyMembership.Status.ACTIVE,
        )

        self.bank_account = BankAccount.objects.create(
            society=self.society,
            bank_name="FirstBank",
            account_name="Reconciliation Test Cooperative",
            account_number="5556667778",
            is_default=True,
            is_active=True,
            created_by=self.financial_secretary,
        )

        beneficiary = BeneficiaryAccount.objects.create(
            society=self.society,
            beneficiary_name="Reconciliation Beneficiary",
            bank_name="Access Bank",
            bank_code="044",
            account_number="1234567890",
            created_by=self.financial_secretary,
        )

        batch = PaymentBatch.objects.create(
            society=self.society,
            debit_account=self.bank_account,
            batch_reference="RECON-BATCH-001",
            payment_mode=PaymentBatch.PaymentMode.INDIVIDUAL,
            created_by=self.financial_secretary,
        )

        self.instruction = PaymentInstruction.objects.create(
            society=self.society,
            batch=batch,
            beneficiary=beneficiary,
            payment_purpose=(
                PaymentInstruction.PaymentPurpose.LOAN_DISBURSEMENT
            ),
            source_reference="RECON-LOAN-001",
            debit_account_number=self.bank_account.account_number,
            credit_account_number=beneficiary.account_number,
            credit_bank_code=beneficiary.bank_code,
            beneficiary_name=beneficiary.beneficiary_name,
            narration="Reconciliation test payment",
            amount=Decimal("25000.00"),
        )

        csv_content = (
            b"transaction_date,transaction_reference,debit_amount,"
            b"credit_amount,narration\n"
            b"2026-12-01,RECON-BANK-001,25000.00,,Loan disbursement\n"
        )

        uploaded_file = SimpleUploadedFile(
            "reconciliation.csv",
            csv_content,
            content_type="text/csv",
        )

        self.statement_import = import_bank_statement(
            user=self.financial_secretary,
            society=self.society,
            bank_account=self.bank_account,
            uploaded_file=uploaded_file,
            period_start=date(2026, 12, 1),
            period_end=date(2026, 12, 31),
        )

        self.statement_line = BankStatementLine.objects.get(
            statement_import=self.statement_import,
            row_number=2,
        )

    def create_bank_transaction(self, **overrides):
        values = {
            "society": self.society,
            "payment_instruction": self.instruction,
            "bank_reference": "RECON-BANK-001",
            "amount": Decimal("25000.00"),
            "transaction_status": (
                BankTransaction.TransactionStatus.SUCCESSFUL
            ),
            "transaction_date": timezone.make_aware(
                datetime(2026, 12, 1, 10, 0),
                ZoneInfo("Africa/Lagos"),
            ),
            "source": BankTransaction.TransactionSource.USER,
            "recorded_by": self.financial_secretary,
        }
        values.update(overrides)

        transaction_record = BankTransaction(**values)
        transaction_record.full_clean()
        transaction_record.save()
        return transaction_record

    def test_statement_line_cannot_be_reconciled_twice(self):
        from django.core.exceptions import ValidationError

        transaction_record = self.create_bank_transaction()

        first_reconciliation = reconcile_bank_statement_line(
            self.financial_secretary,
            self.society,
            self.statement_line.pk,
        )

        self.assertEqual(
            first_reconciliation.reconciliation_status,
            PaymentReconciliation.ReconciliationStatus.MATCHED,
        )
        self.assertEqual(
            first_reconciliation.bank_transaction,
            transaction_record,
        )

        with self.assertRaisesMessage(
            ValidationError,
            "This statement line has already been reconciled.",
        ):
            reconcile_bank_statement_line(
                self.financial_secretary,
                self.society,
                self.statement_line.pk,
            )

        self.assertEqual(
            PaymentReconciliation.objects.filter(
                statement_line=self.statement_line
            ).count(),
            1,
        )

        self.assertEqual(
            AuditEvent.objects.filter(
                event_type="BANK_STATEMENT_LINE_MATCHED",
                object_id=str(first_reconciliation.pk),
            ).count(),
            1,
        )

    def test_bank_transaction_cannot_be_reconciled_twice(self):
        from django.core.exceptions import ValidationError

        transaction_record = self.create_bank_transaction()

        first_reconciliation = reconcile_bank_statement_line(
            self.financial_secretary,
            self.society,
            self.statement_line.pk,
        )

        self.assertEqual(
            first_reconciliation.reconciliation_status,
            PaymentReconciliation.ReconciliationStatus.MATCHED,
        )

        duplicate_csv = (
            b"transaction_date,transaction_reference,debit_amount,"
            b"credit_amount,narration\n"
            b"2026-12-01,RECON-BANK-001,25000.00,,Duplicate entry\n"
        )

        uploaded_file = SimpleUploadedFile(
            "duplicate-transaction-reference.csv",
            duplicate_csv,
            content_type="text/csv",
        )

        second_import = import_bank_statement(
            user=self.financial_secretary,
            society=self.society,
            bank_account=self.bank_account,
            uploaded_file=uploaded_file,
            period_start=date(2026, 12, 1),
            period_end=date(2026, 12, 31),
        )

        second_statement_line = BankStatementLine.objects.get(
            statement_import=second_import,
            row_number=2,
        )

        with self.assertRaisesMessage(
            ValidationError,
            "This bank transaction has already been reconciled.",
        ):
            reconcile_bank_statement_line(
                self.financial_secretary,
                self.society,
                second_statement_line.pk,
            )

        self.assertEqual(
            PaymentReconciliation.objects.filter(
                bank_transaction=transaction_record
            ).count(),
            1,
        )

        self.assertFalse(
            PaymentReconciliation.objects.filter(
                statement_line=second_statement_line
            ).exists()
        )

        self.assertEqual(
            AuditEvent.objects.filter(
                event_type="BANK_STATEMENT_LINE_MATCHED",
                object_id=str(first_reconciliation.pk),
            ).count(),
            1,
        )

    def test_member_without_reconcile_permission_is_denied(self):
        unauthorized_user = User.objects.create_user(
            username="reconciliation_unauthorized_member",
            password="testpassword123",
        )

        unauthorized_role = SocietyRole.objects.create(
            society=self.society,
            name="Member Without Reconciliation Permission",
            code="reconciliation-no-reconcile",
            is_active=True,
        )

        SocietyMembership.objects.create(
            user=unauthorized_user,
            society=self.society,
            role=unauthorized_role,
            status=SocietyMembership.Status.ACTIVE,
        )

        with self.assertRaisesMessage(
            PermissionDenied,
            "You do not have permission: banking.reconcile",
        ):
            reconcile_bank_statement_line(
                unauthorized_user,
                self.society,
                self.statement_line.pk,
            )

        self.assertFalse(
            PaymentReconciliation.objects.filter(
                statement_line=self.statement_line,
            ).exists()
        )

        self.assertFalse(
            AuditEvent.objects.filter(
                society=self.society,
                event_type__in=[
                    "BANK_STATEMENT_LINE_MATCHED",
                    "BANK_RECONCILIATION_DISCREPANCY",
                    "BANK_STATEMENT_LINE_UNMATCHED",
                ],
            ).exists()
        )

    def test_missing_bank_reference_remains_unmatched(self):
        transaction_record = self.create_bank_transaction()

        csv_content = (
            b"transaction_date,transaction_reference,debit_amount,"
            b"credit_amount,narration\n"
            b"2026-12-01,,25000.00,,Payment without reference\n"
        )

        uploaded_file = SimpleUploadedFile(
            "missing-reference.csv",
            csv_content,
            content_type="text/csv",
        )

        statement_import = import_bank_statement(
            user=self.financial_secretary,
            society=self.society,
            bank_account=self.bank_account,
            uploaded_file=uploaded_file,
            period_start=date(2026, 12, 1),
            period_end=date(2026, 12, 31),
        )

        statement_line = BankStatementLine.objects.get(
            statement_import=statement_import,
            row_number=2,
        )

        reconciliation = reconcile_bank_statement_line(
            self.financial_secretary,
            self.society,
            statement_line.pk,
        )

        self.assertEqual(
            reconciliation.reconciliation_status,
            PaymentReconciliation.ReconciliationStatus.UNMATCHED,
        )
        self.assertIsNone(reconciliation.bank_transaction)
        self.assertEqual(reconciliation.statement_line, statement_line)
        self.assertIn(
            "no bank transaction reference",
            reconciliation.notes.lower(),
        )

        transaction_record.refresh_from_db()
        self.assertIsNone(
            PaymentReconciliation.objects.filter(
                bank_transaction=transaction_record
            ).first()
        )

        self.assertEqual(
            transaction_record.transaction_status,
            BankTransaction.TransactionStatus.SUCCESSFUL,
        )

        audit_event = AuditEvent.objects.get(
            event_type="BANK_STATEMENT_LINE_UNMATCHED",
            object_id=str(reconciliation.pk),
        )
        self.assertEqual(audit_event.actor, self.financial_secretary)
        self.assertEqual(audit_event.society, self.society)

    def test_credit_statement_entry_remains_unmatched(self):
        csv_content = (
            b"transaction_date,transaction_reference,debit_amount,"
            b"credit_amount,narration\n"
            b"2026-12-01,RECON-CREDIT-001,,5000.00,Member deposit\n"
        )

        uploaded_file = SimpleUploadedFile(
            "credit-reconciliation.csv",
            csv_content,
            content_type="text/csv",
        )

        credit_import = import_bank_statement(
            user=self.financial_secretary,
            society=self.society,
            bank_account=self.bank_account,
            uploaded_file=uploaded_file,
            period_start=date(2026, 12, 1),
            period_end=date(2026, 12, 31),
        )

        credit_line = BankStatementLine.objects.get(
            statement_import=credit_import,
            row_number=2,
        )

        reconciliation = reconcile_bank_statement_line(
            self.financial_secretary,
            self.society,
            credit_line.pk,
        )

        self.assertEqual(
            reconciliation.reconciliation_status,
            PaymentReconciliation.ReconciliationStatus.UNMATCHED,
        )
        self.assertIsNone(reconciliation.bank_transaction)
        self.assertEqual(reconciliation.statement_line, credit_line)
        self.assertIn(
            "Credit entry excluded",
            reconciliation.notes,
        )

        audit_event = AuditEvent.objects.get(
            event_type="BANK_STATEMENT_LINE_UNMATCHED",
            object_id=str(reconciliation.pk),
        )
        self.assertEqual(audit_event.actor, self.financial_secretary)
        self.assertEqual(audit_event.society, self.society)

    def test_statement_reference_without_transaction_is_unmatched(self):
        reconciliation = reconcile_bank_statement_line(
            self.financial_secretary,
            self.society,
            self.statement_line.pk,
        )

        self.assertEqual(
            reconciliation.reconciliation_status,
            PaymentReconciliation.ReconciliationStatus.UNMATCHED,
        )
        self.assertIsNone(reconciliation.bank_transaction)
        self.assertEqual(
            reconciliation.statement_line,
            self.statement_line,
        )
        self.assertIn(
            "No bank transaction with this reference was found",
            reconciliation.notes,
        )

        audit_event = AuditEvent.objects.get(
            event_type="BANK_STATEMENT_LINE_UNMATCHED",
            object_id=str(reconciliation.pk),
        )
        self.assertEqual(audit_event.actor, self.financial_secretary)


    def test_bank_account_mismatch_remains_unmatched_and_transaction_is_reusable(self):
        second_account = BankAccount.objects.create(
            society=self.society,
            bank_name="FirstBank",
            account_name="Reconciliation Second Account",
            account_number="5556668889",
            is_default=False,
            is_active=True,
            created_by=self.financial_secretary,
        )

        second_batch = PaymentBatch.objects.create(
            society=self.society,
            debit_account=second_account,
            batch_reference="RECON-BATCH-002",
            payment_mode=PaymentBatch.PaymentMode.INDIVIDUAL,
            created_by=self.financial_secretary,
        )

        second_instruction = PaymentInstruction.objects.create(
            society=self.society,
            batch=second_batch,
            beneficiary=self.instruction.beneficiary,
            payment_purpose=(
                PaymentInstruction.PaymentPurpose.LOAN_DISBURSEMENT
            ),
            source_reference="RECON-LOAN-002",
            debit_account_number=second_account.account_number,
            credit_account_number=self.instruction.credit_account_number,
            credit_bank_code=self.instruction.credit_bank_code,
            beneficiary_name=self.instruction.beneficiary_name,
            narration="Second account reconciliation test",
            amount=Decimal("25000.00"),
        )

        transaction_record = self.create_bank_transaction(
            payment_instruction=second_instruction,
        )

        first_reconciliation = reconcile_bank_statement_line(
            self.financial_secretary,
            self.society,
            self.statement_line.pk,
        )

        self.assertEqual(
            first_reconciliation.reconciliation_status,
            PaymentReconciliation.ReconciliationStatus.UNMATCHED,
        )
        self.assertIsNone(first_reconciliation.bank_transaction)
        self.assertEqual(
            first_reconciliation.statement_line,
            self.statement_line,
        )
        self.assertIn(
            "BANK_ACCOUNT_MISMATCH",
            first_reconciliation.notes,
        )
        self.assertFalse(
            PaymentReconciliation.objects.filter(
                bank_transaction=transaction_record,
            ).exists()
        )

        audit_event = AuditEvent.objects.get(
            event_type="BANK_STATEMENT_LINE_UNMATCHED",
            object_id=str(first_reconciliation.pk),
        )
        self.assertEqual(audit_event.actor, self.financial_secretary)
        self.assertEqual(audit_event.society, self.society)

        csv_content = (
            b"transaction_date,transaction_reference,debit_amount,"
            b"credit_amount,narration\n"
            b"2026-12-01,RECON-BANK-001,25000.00,,Loan disbursement\n"
        )

        uploaded_file = SimpleUploadedFile(
            "second-account-reconciliation.csv",
            csv_content,
            content_type="text/csv",
        )

        second_import = import_bank_statement(
            user=self.financial_secretary,
            society=self.society,
            bank_account=second_account,
            uploaded_file=uploaded_file,
            period_start=date(2026, 12, 1),
            period_end=date(2026, 12, 31),
        )

        second_statement_line = BankStatementLine.objects.get(
            statement_import=second_import,
            row_number=2,
        )

        second_reconciliation = reconcile_bank_statement_line(
            self.financial_secretary,
            self.society,
            second_statement_line.pk,
        )

        self.assertEqual(
            second_reconciliation.reconciliation_status,
            PaymentReconciliation.ReconciliationStatus.MATCHED,
        )
        self.assertEqual(
            second_reconciliation.bank_transaction,
            transaction_record,
        )
        self.assertEqual(
            second_reconciliation.statement_line,
            second_statement_line,
        )

        matched_audit_event = AuditEvent.objects.get(
            event_type="BANK_STATEMENT_LINE_MATCHED",
            object_id=str(second_reconciliation.pk),
        )
        self.assertEqual(
            matched_audit_event.actor,
            self.financial_secretary,
        )
        self.assertEqual(matched_audit_event.society, self.society)

    def test_transaction_from_another_society_remains_unmatched(self):
        other_society = Society.objects.create(
            name="Other Reconciliation Cooperative",
            registration_number="RECON-OTHER-001",
            status=Society.Status.ACTIVE,
        )

        other_account = BankAccount.objects.create(
            society=other_society,
            bank_name="FirstBank",
            account_name="Other Reconciliation Cooperative",
            account_number="7778889990",
            is_default=True,
            is_active=True,
            created_by=self.financial_secretary,
        )

        other_beneficiary = BeneficiaryAccount.objects.create(
            society=other_society,
            beneficiary_name="Other Cooperative Beneficiary",
            bank_name="Access Bank",
            bank_code="044",
            account_number="2223334445",
            created_by=self.financial_secretary,
        )

        other_batch = PaymentBatch.objects.create(
            society=other_society,
            debit_account=other_account,
            batch_reference="RECON-OTHER-BATCH-001",
            payment_mode=PaymentBatch.PaymentMode.INDIVIDUAL,
            created_by=self.financial_secretary,
        )

        other_instruction = PaymentInstruction.objects.create(
            society=other_society,
            batch=other_batch,
            beneficiary=other_beneficiary,
            payment_purpose=(
                PaymentInstruction.PaymentPurpose.LOAN_DISBURSEMENT
            ),
            source_reference="RECON-OTHER-LOAN-001",
            debit_account_number=other_account.account_number,
            credit_account_number=other_beneficiary.account_number,
            credit_bank_code=other_beneficiary.bank_code,
            beneficiary_name=other_beneficiary.beneficiary_name,
            narration="Other cooperative payment",
            amount=Decimal("25000.00"),
        )

        other_transaction = BankTransaction(
            society=other_society,
            payment_instruction=other_instruction,
            bank_reference="RECON-BANK-001",
            amount=Decimal("25000.00"),
            transaction_status=(
                BankTransaction.TransactionStatus.SUCCESSFUL
            ),
            transaction_date=timezone.make_aware(
                datetime(2026, 12, 1, 10, 0),
                ZoneInfo("Africa/Lagos"),
            ),
            source=BankTransaction.TransactionSource.USER,
            recorded_by=self.financial_secretary,
        )
        other_transaction.full_clean()
        other_transaction.save()

        reconciliation = reconcile_bank_statement_line(
            user=self.financial_secretary,
            society=self.society,
            statement_line_id=self.statement_line.id,
        )

        self.assertEqual(
            reconciliation.reconciliation_status,
            PaymentReconciliation.ReconciliationStatus.UNMATCHED,
        )
        self.assertIsNone(reconciliation.bank_transaction)
        self.assertEqual(
            reconciliation.statement_line,
            self.statement_line,
        )
        self.assertIn(
            "No bank transaction with this reference was found",
            reconciliation.notes,
        )

        self.assertFalse(
            PaymentReconciliation.objects.filter(
                bank_transaction=other_transaction
            ).exists()
        )

        other_transaction.refresh_from_db()
        self.assertEqual(other_transaction.society, other_society)

        audit_event = AuditEvent.objects.get(
            society=self.society,
            event_type="BANK_STATEMENT_LINE_UNMATCHED",
            object_id=str(reconciliation.id),
        )
        self.assertEqual(audit_event.actor, self.financial_secretary)

    def test_amount_mismatch_is_recorded_as_discrepancy(self):
        transaction_record = self.create_bank_transaction(
            amount=Decimal("24000.00"),
        )

        reconciliation = reconcile_bank_statement_line(
            self.financial_secretary,
            self.society,
            self.statement_line.pk,
        )

        self.assertEqual(
            reconciliation.reconciliation_status,
            PaymentReconciliation.ReconciliationStatus.DISCREPANCY,
        )
        self.assertEqual(
            reconciliation.bank_transaction,
            transaction_record,
        )
        self.assertEqual(
            reconciliation.statement_line,
            self.statement_line,
        )
        self.assertIn("AMOUNT_MISMATCH", reconciliation.notes)

        audit_event = AuditEvent.objects.get(
            event_type="BANK_RECONCILIATION_DISCREPANCY",
            object_id=str(reconciliation.pk),
        )
        self.assertEqual(audit_event.actor, self.financial_secretary)
        self.assertEqual(audit_event.society, self.society)

    def test_transaction_date_mismatch_is_recorded_as_discrepancy(self):
        transaction_record = self.create_bank_transaction(
            transaction_date=timezone.make_aware(
                datetime(2026, 12, 2, 10, 0),
                ZoneInfo("Africa/Lagos"),
            ),
        )

        reconciliation = reconcile_bank_statement_line(
            self.financial_secretary,
            self.society,
            self.statement_line.pk,
        )

        self.assertEqual(
            reconciliation.reconciliation_status,
            PaymentReconciliation.ReconciliationStatus.DISCREPANCY,
        )
        self.assertEqual(
            reconciliation.bank_transaction,
            transaction_record,
        )
        self.assertEqual(
            reconciliation.statement_line,
            self.statement_line,
        )
        self.assertIn("DATE_MISMATCH", reconciliation.notes)

        audit_event = AuditEvent.objects.get(
            event_type="BANK_RECONCILIATION_DISCREPANCY",
            object_id=str(reconciliation.pk),
        )
        self.assertEqual(audit_event.actor, self.financial_secretary)
        self.assertEqual(audit_event.society, self.society)

    def test_exact_bank_statement_match(self):
        transaction_record = self.create_bank_transaction()

        original_transaction_status = transaction_record.transaction_status
        original_instruction_status = self.instruction.status
        original_line_status = self.statement_line.matching_status

        reconciliation = reconcile_bank_statement_line(
            self.financial_secretary,
            self.society,
            self.statement_line.pk,
        )

        self.assertEqual(
            reconciliation.reconciliation_status,
            PaymentReconciliation.ReconciliationStatus.MATCHED,
        )
        self.assertEqual(
            reconciliation.bank_transaction,
            transaction_record,
        )
        self.assertEqual(
            reconciliation.statement_line,
            self.statement_line,
        )
        self.assertEqual(
            reconciliation.statement_reference,
            "RECON-BANK-001",
        )
        self.assertEqual(
            reconciliation.statement_amount,
            Decimal("25000.00"),
        )

        transaction_record.refresh_from_db()
        self.instruction.refresh_from_db()
        self.statement_line.refresh_from_db()

        self.assertEqual(
            transaction_record.transaction_status,
            original_transaction_status,
        )
        self.assertEqual(
            self.instruction.status,
            original_instruction_status,
        )
        self.assertEqual(
            self.statement_line.matching_status,
            original_line_status,
        )

        audit_event = AuditEvent.objects.get(
            event_type="BANK_STATEMENT_LINE_MATCHED",
            object_id=str(reconciliation.pk),
        )
        self.assertEqual(audit_event.actor, self.financial_secretary)
        self.assertEqual(audit_event.society, self.society)
