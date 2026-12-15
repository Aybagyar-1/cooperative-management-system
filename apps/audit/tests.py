from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase

from apps.tenancy.models import Society
from apps.audit.models import AuditEvent
from apps.audit.services import record_audit_event


User = get_user_model()


class AuditEventServiceTests(TestCase):

    def setUp(self):
        self.user = User.objects.create_user(
            username="audit_test_user",
            password="TestPassword123!"
        )

        self.society = Society.objects.create(
            name="Audit Test Society"
        )

    def test_user_event_requires_actor(self):
        with self.assertRaises(ValidationError):
            record_audit_event(
                event_type="PAYMENT_APPROVED",
                source=AuditEvent.EventSource.USER,
                object_type="PaymentInstruction",
                object_id="PAY-001",
                society=self.society,
            )

    def test_bank_event_cannot_have_human_actor(self):
        with self.assertRaises(ValidationError):
            record_audit_event(
                event_type="BANK_PAYMENT_CONFIRMED",
                source=AuditEvent.EventSource.BANK_INTEGRATION,
                object_type="BankTransaction",
                object_id="BANK-001",
                society=self.society,
                actor=self.user,
            )

    def test_valid_bank_event_is_recorded(self):
        event = record_audit_event(
            event_type="BANK_PAYMENT_CONFIRMED",
            source=AuditEvent.EventSource.BANK_INTEGRATION,
            object_type="BankTransaction",
            object_id="BANK-001",
            society=self.society,
            details={"status": "SUCCESSFUL"},
        )

        self.assertIsNone(event.actor)
        self.assertEqual(
            event.source,
            AuditEvent.EventSource.BANK_INTEGRATION
        )
        self.assertEqual(
            AuditEvent.objects.count(),
            1
        )

    def test_valid_user_event_is_recorded(self):
        event = record_audit_event(
            event_type="PAYMENT_APPROVED",
            source=AuditEvent.EventSource.USER,
            object_type="PaymentInstruction",
            object_id="PAY-001",
            society=self.society,
            actor=self.user,
        )

        self.assertEqual(event.actor, self.user)
        self.assertEqual(
            AuditEvent.objects.count(),
            1
        )
    def test_audit_event_cannot_be_modified(self):
        event = record_audit_event(
            event_type="PAYMENT_APPROVED",
            source=AuditEvent.EventSource.USER,
            object_type="PaymentInstruction",
            object_id="PAY-002",
            society=self.society,
            actor=self.user,
        )

        event.event_type = "PAYMENT_CANCELLED"

        with self.assertRaises(ValidationError):
            event.save()

    def test_audit_event_cannot_be_deleted(self):
        event = record_audit_event(
            event_type="PAYMENT_APPROVED",
            source=AuditEvent.EventSource.USER,
            object_type="PaymentInstruction",
            object_id="PAY-003",
            society=self.society,
            actor=self.user,
        )

        with self.assertRaises(ValidationError):
            event.delete()
