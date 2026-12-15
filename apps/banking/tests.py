
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, IntegrityError, connection, transaction as db_transaction
from django.test import TestCase
from apps.audit.models import AuditEvent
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
            "banking.record_transaction",
            "banking.reconcile_transaction",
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
                "banking.record_transaction",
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
                PaymentInstruction.PaymentPurpose.LOAN_DISBURSEMENT
            ),
            source_reference="TEST-LOAN-001",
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
        )

        # Give the Treasurer permission in the second cooperative too.
        other_role = SocietyRole.objects.create(
            society=other_society,
            name="Treasurer",
            code="other-treasurer",
        )
        other_role.permissions.set([
            self.permissions["banking.record_transaction"],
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
