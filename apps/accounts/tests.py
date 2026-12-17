from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase

from apps.accounts.models import (
    PlatformAdministrator,
    SocietyMembership,
    SocietyPermission,
    SocietyRole,
)
from apps.accounts.services import (
    deactivate_platform_administrator,
    grant_platform_administrator,
    require_society_permission,
)
from apps.audit.models import AuditEvent
from apps.tenancy.models import Society


class PlatformAdministratorServiceTests(TestCase):

    def setUp(self):
        User = get_user_model()

        self.actor = User.objects.create_user(
            username="platform-actor",
            password="test-password",
        )
        self.target = User.objects.create_user(
            username="platform-target",
            password="test-password",
        )

        self.actor_admin = PlatformAdministrator.objects.create(
            user=self.actor,
            is_active=True,
        )

    def test_grant_creates_platform_administrator_and_audit(self):
        administrator = grant_platform_administrator(
            self.actor, self.target
        )

        self.assertTrue(administrator.is_active)
        self.assertEqual(administrator.user, self.target)
        self.assertEqual(administrator.created_by, self.actor)

        event = AuditEvent.objects.get(
            event_type="PLATFORM_ADMIN_CREATED",
            object_id=str(administrator.pk),
        )
        self.assertEqual(event.actor, self.actor)
        self.assertEqual(event.source, AuditEvent.EventSource.USER)
        self.assertIsNone(event.society_id)

    def test_grant_is_idempotent_for_active_administrator(self):
        first = grant_platform_administrator(self.actor, self.target)
        event_count = AuditEvent.objects.count()

        second = grant_platform_administrator(self.actor, self.target)

        self.assertEqual(first.pk, second.pk)
        self.assertEqual(AuditEvent.objects.count(), event_count)

    def test_grant_reactivates_existing_inactive_record(self):
        existing = PlatformAdministrator.objects.create(
            user=self.target,
            is_active=False,
            created_by=self.actor,
        )

        administrator = grant_platform_administrator(
            self.actor, self.target
        )

        self.assertEqual(administrator.pk, existing.pk)
        self.assertTrue(administrator.is_active)
        self.assertEqual(administrator.created_by, self.actor)
        self.assertTrue(
            AuditEvent.objects.filter(
                event_type="PLATFORM_ADMIN_ACTIVATED",
                object_id=str(existing.pk),
            ).exists()
        )

    def test_non_platform_administrator_cannot_grant(self):
        with self.assertRaises(PermissionDenied):
            grant_platform_administrator(self.target, self.actor)

    def test_inactive_user_cannot_receive_platform_authority(self):
        self.target.is_active = False
        self.target.save(update_fields=["is_active"])

        with self.assertRaises(ValidationError):
            grant_platform_administrator(self.actor, self.target)

        self.assertFalse(
            PlatformAdministrator.objects.filter(user=self.target).exists()
        )

    def test_deactivation_revokes_authority_and_creates_audit(self):
        target_admin = PlatformAdministrator.objects.create(
            user=self.target,
            is_active=True,
            created_by=self.actor,
        )

        result = deactivate_platform_administrator(
            self.actor, self.target
        )

        self.assertEqual(result.pk, target_admin.pk)
        self.assertFalse(result.is_active)
        self.assertTrue(
            AuditEvent.objects.filter(
                event_type="PLATFORM_ADMIN_DEACTIVATED",
                object_id=str(target_admin.pk),
                actor=self.actor,
            ).exists()
        )

    def test_last_active_administrator_cannot_be_deactivated(self):
        with self.assertRaises(ValidationError):
            deactivate_platform_administrator(self.actor, self.actor)

        self.actor_admin.refresh_from_db()
        self.assertTrue(self.actor_admin.is_active)

    def test_administrator_can_deactivate_self_if_another_remains(self):
        PlatformAdministrator.objects.create(
            user=self.target,
            is_active=True,
            created_by=self.actor,
        )

        result = deactivate_platform_administrator(
            self.actor, self.actor
        )

        self.assertFalse(result.is_active)
        self.assertTrue(
            PlatformAdministrator.objects.filter(
                user=self.target,
                is_active=True,
            ).exists()
        )

    def test_non_administrator_cannot_deactivate_authority(self):
        with self.assertRaises(PermissionDenied):
            deactivate_platform_administrator(
                self.target, self.actor
            )


class SocietyPermissionServiceTests(TestCase):

    def setUp(self):
        User = get_user_model()

        self.user = User.objects.create_user(
            username="society-user",
            password="test-password",
        )

        self.society = Society.objects.create(
            name="Test Cooperative",
            status=Society.Status.ACTIVE,
        )

        self.role = SocietyRole.objects.create(
            society=self.society,
            name="Treasurer",
            code="treasurer",
        )

        self.permission = SocietyPermission.objects.create(
            code="test.permission",
            name="Test Permission",
            category="Testing",
        )

        self.role.permissions.add(self.permission)

        self.membership = SocietyMembership.objects.create(
            user=self.user,
            society=self.society,
            role=self.role,
            status=SocietyMembership.Status.ACTIVE,
        )

    def test_active_member_with_permission_is_authorized(self):
        result = require_society_permission(
            self.user, self.society, "test.permission"
        )

        self.assertEqual(result.pk, self.membership.pk)

    def test_suspended_society_is_rejected(self):
        Society.objects.filter(pk=self.society.pk).update(
            status=Society.Status.SUSPENDED
        )

        with self.assertRaises(PermissionDenied):
            require_society_permission(
                self.user, self.society, "test.permission"
            )

    def test_stale_society_object_cannot_bypass_suspension(self):
        stale_society = Society.objects.get(pk=self.society.pk)

        Society.objects.filter(pk=self.society.pk).update(
            status=Society.Status.SUSPENDED
        )

        with self.assertRaises(PermissionDenied):
            require_society_permission(
                self.user, stale_society, "test.permission"
            )

    def test_inactive_user_is_rejected(self):
        self.user.is_active = False
        self.user.save(update_fields=["is_active"])

        with self.assertRaises(PermissionDenied):
            require_society_permission(
                self.user, self.society, "test.permission"
            )

    def test_user_without_permission_is_rejected(self):
        with self.assertRaises(PermissionDenied):
            require_society_permission(
                self.user, self.society, "another.permission"
            )

    def test_inactive_membership_is_rejected(self):
        self.membership.status = SocietyMembership.Status.SUSPENDED
        self.membership.save(update_fields=["status"])

        with self.assertRaises(PermissionDenied):
            require_society_permission(
                self.user, self.society, "test.permission"
            )

    def test_inactive_role_is_rejected(self):
        self.role.is_active = False
        self.role.save(update_fields=["is_active"])

        with self.assertRaises(PermissionDenied):
            require_society_permission(
                self.user, self.society, "test.permission"
            )

    def test_inactive_permission_is_rejected(self):
        self.permission.is_active = False
        self.permission.save(update_fields=["is_active"])

        with self.assertRaises(PermissionDenied):
            require_society_permission(
                self.user, self.society, "test.permission"
            )
