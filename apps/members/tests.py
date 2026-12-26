from datetime import date

from django.contrib import admin
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.test import RequestFactory, TestCase

from apps.accounts.models import (
    PlatformAdministrator,
    SocietyMembership,
    SocietyPermission,
    SocietyRole,
)
from apps.audit.models import AuditEvent
from apps.members.admin import MemberAdmin, MemberConfigurationAdmin
from apps.members.models import (
    Member,
    MemberBankAccount,
    MemberConfiguration,
)
from apps.members.services import (
    change_member_status,
    configure_member_identification,
    get_member,
    list_members,
    register_member,
    update_member,
    get_member_bank_account,
    list_member_bank_accounts,
    register_member_bank_account,
    reject_member_bank_account,
    verify_member_bank_account,
)
from apps.tenancy.models import Society

User = get_user_model()


class MemberServiceTestMixin:

    def setUp(self):
        self.society = Society.objects.create(
            name="Members Test Cooperative",
            registration_number="MEM-TEST-001",
            status=Society.Status.ACTIVE,
        )

        self.other_society = Society.objects.create(
            name="Other Members Cooperative",
            registration_number="MEM-TEST-002",
            status=Society.Status.ACTIVE,
        )

        self.user = User.objects.create_user(
            username="member_manager",
            password="testpassword123",
        )

        self.permissions = {}

        for code, name in [
            ("members.view", "View Members"),
            ("members.create", "Register Members"),
            ("members.update", "Update Members"),
            ("members.manage_status", "Manage Member Status"),
	    ("members.view_bank_accounts", "View Member Bank Accounts"),
	    ("members.manage_bank_accounts", "Manage Member Bank Accounts"),
	    ("members.verify_bank_accounts", "Verify Member Bank Accounts"),
        ]:
            permission, _ = SocietyPermission.objects.get_or_create(
                code=code,
                defaults={
                    "name": name,
                    "category": "Members",
                },
            )
            self.permissions[code] = permission

        self.role = SocietyRole.objects.create(
            society=self.society,
            name="Financial Secretary",
            code="member-financial-secretary",
        )

        self.role.permissions.add(*self.permissions.values())

        SocietyMembership.objects.create(
            user=self.user,
            society=self.society,
            role=self.role,
        )

        self.configuration = MemberConfiguration.objects.create(
            society=self.society,
            identifier_label="Staff ID Number",
            identifier_required=True,
        )

        self.other_configuration = MemberConfiguration.objects.create(
            society=self.other_society,
            identifier_label="Membership Number",
            identifier_required=False,
        )

    def create_member(self, **overrides):
        data = {
            "actor": self.user,
            "society": self.society,
            "first_name": "John",
            "last_name": "Doe",
            "date_joined": date(2026, 1, 15),
            "identifier_value": "STAFF-001",
        }
        data.update(overrides)

        return register_member(**data)
class MemberConfigurationTests(MemberServiceTestMixin, TestCase):

    def test_identification_configuration_is_updated_and_audited(self):
        configuration = configure_member_identification(
            actor=self.user,
            society=self.society,
            identifier_label="  Employee Number  ",
            identifier_required=True,
        )

        self.assertEqual(
            configuration.identifier_label,
            "Employee Number",
        )
        self.assertTrue(configuration.identifier_required)

        event = AuditEvent.objects.get(
            society=self.society,
            event_type="MEMBER_CONFIGURATION_UPDATED",
        )

        self.assertEqual(event.actor, self.user)
        self.assertEqual(
            event.details["new_values"]["identifier_label"],
            "Employee Number",
        )

    def test_unchanged_configuration_does_not_create_audit_event(self):
        initial_count = AuditEvent.objects.filter(
            society=self.society,
        ).count()

        configure_member_identification(
            actor=self.user,
            society=self.society,
            identifier_label="Staff ID Number",
            identifier_required=True,
        )

        final_count = AuditEvent.objects.filter(
            society=self.society,
        ).count()

        self.assertEqual(final_count, initial_count)

    def test_compulsory_identification_rejects_existing_blank_identifiers(self):
        configure_member_identification(
            actor=self.user,
            society=self.society,
            identifier_label="Staff ID Number",
            identifier_required=False,
        )

        self.create_member(identifier_value="")

        with self.assertRaises(ValidationError):
            configure_member_identification(
                actor=self.user,
                society=self.society,
                identifier_label="Staff ID Number",
                identifier_required=True,
            )

        self.configuration.refresh_from_db()

        self.assertFalse(self.configuration.identifier_required)
class MemberRegistrationTests(MemberServiceTestMixin, TestCase):

    def test_member_is_registered_and_audited(self):
        member = self.create_member(
            first_name="  Musa  ",
            last_name="  Ibrahim  ",
        )

        self.assertEqual(member.first_name, "Musa")
        self.assertEqual(member.last_name, "Ibrahim")
        self.assertEqual(member.identifier_value, "STAFF-001")
        self.assertEqual(member.registered_by, self.user)
        self.assertEqual(member.society, self.society)

        self.assertTrue(
            AuditEvent.objects.filter(
                society=self.society,
                actor=self.user,
                event_type="MEMBER_REGISTERED",
                object_id=str(member.pk),
            ).exists()
        )

    def test_registration_rejects_missing_required_staff_id(self):
        with self.assertRaises(ValidationError):
            self.create_member(identifier_value="")

    def test_duplicate_staff_id_is_rejected_within_same_society(self):
        self.create_member()

        with self.assertRaises(ValidationError):
            self.create_member(
                first_name="Another",
                identifier_value="STAFF-001",
            )

    def test_same_staff_id_is_allowed_in_another_society(self):
        other_role = SocietyRole.objects.create(
            society=self.other_society,
            name="Other Financial Secretary",
            code="other-financial-secretary",
        )

        other_role.permissions.add(
            self.permissions["members.create"],
        )

        SocietyMembership.objects.create(
            user=self.user,
            society=self.other_society,
            role=other_role,
        )

        member = register_member(
            actor=self.user,
            society=self.other_society,
            first_name="Another",
            last_name="Member",
            date_joined=date(2026, 2, 1),
            identifier_value="STAFF-001",
        )

        self.assertEqual(member.identifier_value, "STAFF-001")
        self.assertEqual(member.society, self.other_society)

    def test_registration_requires_identification_configuration(self):
        MemberConfiguration.objects.filter(
            society=self.society,
        ).delete()

        with self.assertRaises(ValidationError):
            self.create_member()

    def test_registration_rejects_datetime_as_joining_date(self):
        from datetime import datetime

        with self.assertRaises(ValidationError):
            self.create_member(
                date_joined=datetime(2026, 1, 15, 10, 30),
            )

    def test_member_can_be_linked_to_active_system_account(self):
        member = self.create_member(
            linked_user=self.user,
        )

        self.assertEqual(member.user, self.user)

    def test_member_rejects_system_account_without_society_access(self):
        unlinked_user = User.objects.create_user(
            username="unlinked_member",
            password="testpassword123",
        )

        with self.assertRaises(ValidationError):
            self.create_member(
                linked_user=unlinked_user,
            )
class MemberUpdateTests(MemberServiceTestMixin, TestCase):

    def setUp(self):
        super().setUp()
        self.member = self.create_member()

    def test_staff_id_can_be_corrected_and_audited(self):
        updated = update_member(
            actor=self.user,
            society=self.society,
            member=self.member,
            identifier_value="  STAFF-002  ",
        )

        self.assertEqual(updated.identifier_value, "STAFF-002")

        event = AuditEvent.objects.get(
            society=self.society,
            event_type="MEMBER_UPDATED",
            object_id=str(self.member.pk),
        )

        self.assertEqual(
            event.details["old_values"]["identifier_value"],
            "STAFF-001",
        )
        self.assertEqual(
            event.details["new_values"]["identifier_value"],
            "STAFF-002",
        )

    def test_member_profile_fields_can_be_updated(self):
        updated = update_member(
            actor=self.user,
            society=self.society,
            member=self.member,
            first_name="  Musa  ",
            middle_name="  Bello  ",
            last_name="  Ibrahim  ",
            phone="  08012345678  ",
            email="  musa@example.com  ",
            address="  Jos, Plateau State  ",
        )

        self.assertEqual(updated.first_name, "Musa")
        self.assertEqual(updated.middle_name, "Bello")
        self.assertEqual(updated.last_name, "Ibrahim")
        self.assertEqual(updated.phone, "08012345678")
        self.assertEqual(updated.email, "musa@example.com")
        self.assertEqual(updated.address, "Jos, Plateau State")

    def test_staff_id_cannot_be_changed_to_another_members_id(self):
        self.create_member(
            first_name="Another",
            identifier_value="STAFF-002",
        )

        with self.assertRaises(ValidationError):
            update_member(
                actor=self.user,
                society=self.society,
                member=self.member,
                identifier_value="STAFF-002",
            )

    def test_required_staff_id_cannot_be_cleared(self):
        with self.assertRaises(ValidationError):
            update_member(
                actor=self.user,
                society=self.society,
                member=self.member,
                identifier_value="",
            )

    def test_member_status_cannot_be_changed_through_profile_update(self):
        with self.assertRaises(ValidationError):
            update_member(
                actor=self.user,
                society=self.society,
                member=self.member,
                status=Member.Status.INACTIVE,
            )

        self.member.refresh_from_db()
        self.assertEqual(self.member.status, Member.Status.ACTIVE)

    def test_empty_update_is_rejected(self):
        with self.assertRaises(ValidationError):
            update_member(
                actor=self.user,
                society=self.society,
                member=self.member,
            )

    def test_unchanged_profile_does_not_create_audit_event(self):
        initial_count = AuditEvent.objects.filter(
            society=self.society,
            event_type="MEMBER_UPDATED",
        ).count()

        update_member(
            actor=self.user,
            society=self.society,
            member=self.member,
            first_name=self.member.first_name,
        )

        final_count = AuditEvent.objects.filter(
            society=self.society,
            event_type="MEMBER_UPDATED",
        ).count()

        self.assertEqual(final_count, initial_count)

    def test_member_cannot_be_updated_through_another_society(self):
        other_role = SocietyRole.objects.create(
            society=self.other_society,
            name="Other Financial Secretary",
            code="other-member-financial-secretary",
        )

        other_role.permissions.add(
            self.permissions["members.update"],
        )

        SocietyMembership.objects.create(
            user=self.user,
            society=self.other_society,
            role=other_role,
        )

        with self.assertRaises(ValidationError):
            update_member(
                actor=self.user,
                society=self.other_society,
                member=self.member,
                first_name="Changed",
            )
class MemberStatusTests(MemberServiceTestMixin, TestCase):

    def setUp(self):
        super().setUp()
        self.member = self.create_member()

    def test_member_status_can_be_changed_and_audited(self):
        updated = change_member_status(
            actor=self.user,
            society=self.society,
            member=self.member,
            new_status=Member.Status.INACTIVE,
            reason="Member requested temporary inactivity.",
        )

        self.assertEqual(updated.status, Member.Status.INACTIVE)

        event = AuditEvent.objects.get(
            society=self.society,
            event_type="MEMBER_STATUS_CHANGED",
            object_id=str(self.member.pk),
        )

        self.assertEqual(
            event.details["old_status"],
            Member.Status.ACTIVE,
        )
        self.assertEqual(
            event.details["new_status"],
            Member.Status.INACTIVE,
        )
        self.assertEqual(
            event.details["reason"],
            "Member requested temporary inactivity.",
        )

    def test_status_change_requires_a_reason(self):
        with self.assertRaises(ValidationError):
            change_member_status(
                actor=self.user,
                society=self.society,
                member=self.member,
                new_status=Member.Status.SUSPENDED,
                reason="   ",
            )

    def test_invalid_status_is_rejected(self):
        with self.assertRaises(ValidationError):
            change_member_status(
                actor=self.user,
                society=self.society,
                member=self.member,
                new_status="UNKNOWN",
                reason="Testing invalid status.",
            )

    def test_unchanged_status_does_not_create_audit_event(self):
        initial_count = AuditEvent.objects.filter(
            society=self.society,
            event_type="MEMBER_STATUS_CHANGED",
        ).count()

        change_member_status(
            actor=self.user,
            society=self.society,
            member=self.member,
            new_status=Member.Status.ACTIVE,
            reason="No actual status change.",
        )

        final_count = AuditEvent.objects.filter(
            society=self.society,
            event_type="MEMBER_STATUS_CHANGED",
        ).count()

        self.assertEqual(final_count, initial_count)

    def test_member_from_another_society_cannot_have_status_changed(self):
        other_role = SocietyRole.objects.create(
            society=self.other_society,
            name="Other Status Manager",
            code="other-member-status-manager",
        )

        other_role.permissions.add(
            self.permissions["members.manage_status"],
        )

        SocietyMembership.objects.create(
            user=self.user,
            society=self.other_society,
            role=other_role,
        )

        with self.assertRaises(ValidationError):
            change_member_status(
                actor=self.user,
                society=self.other_society,
                member=self.member,
                new_status=Member.Status.SUSPENDED,
                reason="Attempted cross-society update.",
            )
class MemberRetrievalTests(MemberServiceTestMixin, TestCase):

    def setUp(self):
        super().setUp()

        self.member = self.create_member(
            first_name="Musa",
            middle_name="Bello",
            last_name="Ibrahim",
            identifier_value="STAFF-001",
            phone="08012345678",
            email="musa@example.com",
        )

        self.second_member = self.create_member(
            first_name="Amina",
            last_name="Yusuf",
            identifier_value="STAFF-002",
            phone="08087654321",
            email="amina@example.com",
        )

        change_member_status(
            actor=self.user,
            society=self.society,
            member=self.second_member,
            new_status=Member.Status.INACTIVE,
            reason="Testing status filtering.",
        )

    def test_member_can_be_retrieved_by_id(self):
        member = get_member(
            actor=self.user,
            society=self.society,
            member_id=self.member.pk,
        )

        self.assertEqual(member, self.member)

    def test_member_from_another_society_cannot_be_retrieved(self):
        other_role = SocietyRole.objects.create(
            society=self.other_society,
            name="Other Member Viewer",
            code="other-member-viewer",
        )

        other_role.permissions.add(
            self.permissions["members.view"],
        )

        SocietyMembership.objects.create(
            user=self.user,
            society=self.other_society,
            role=other_role,
        )

        with self.assertRaises(ValidationError):
            get_member(
                actor=self.user,
                society=self.other_society,
                member_id=self.member.pk,
            )

    def test_missing_member_returns_validation_error(self):
        with self.assertRaises(ValidationError):
            get_member(
                actor=self.user,
                society=self.society,
                member_id="00000000-0000-0000-0000-000000000000",
            )

    def test_all_members_can_be_listed(self):
        members = list_members(
            actor=self.user,
            society=self.society,
        )

        self.assertEqual(members.count(), 2)

    def test_members_can_be_filtered_by_status(self):
        active_members = list_members(
            actor=self.user,
            society=self.society,
            status=Member.Status.ACTIVE,
        )

        inactive_members = list_members(
            actor=self.user,
            society=self.society,
            status=Member.Status.INACTIVE,
        )

        self.assertEqual(active_members.count(), 1)
        self.assertEqual(inactive_members.count(), 1)

    def test_invalid_status_filter_is_rejected(self):
        with self.assertRaises(ValidationError):
            list_members(
                actor=self.user,
                society=self.society,
                status="UNKNOWN",
            )

    def test_members_can_be_searched_by_staff_id(self):
        results = list_members(
            actor=self.user,
            society=self.society,
            search="STAFF-001",
        )

        self.assertEqual(results.count(), 1)
        self.assertEqual(results.first(), self.member)

    def test_members_can_be_searched_by_name(self):
        results = list_members(
            actor=self.user,
            society=self.society,
            search="Ibrahim",
        )

        self.assertEqual(results.count(), 1)
        self.assertEqual(results.first(), self.member)

    def test_members_can_be_searched_by_phone(self):
        results = list_members(
            actor=self.user,
            society=self.society,
            search="08087654321",
        )

        self.assertEqual(results.count(), 1)
        self.assertEqual(results.first(), self.second_member)

    def test_members_can_be_searched_by_email(self):
        results = list_members(
            actor=self.user,
            society=self.society,
            search="amina@example.com",
        )

        self.assertEqual(results.count(), 1)
        self.assertEqual(results.first(), self.second_member)

    def test_search_is_trimmed(self):
        results = list_members(
            actor=self.user,
            society=self.society,
            search="  Musa  ",
        )

        self.assertEqual(results.count(), 1)
        self.assertEqual(results.first(), self.member)

    def test_search_must_be_a_string(self):
        with self.assertRaises(ValidationError):
            list_members(
                actor=self.user,
                society=self.society,
                search=12345,
            )

    def test_members_are_never_listed_from_another_society(self):
        results = list_members(
            actor=self.user,
            society=self.society,
        )

        self.assertFalse(
            results.filter(society=self.other_society).exists()
        )
class MemberPermissionTests(MemberServiceTestMixin, TestCase):

    def setUp(self):
        super().setUp()
        self.member = self.create_member()

    def test_configuration_requires_update_permission(self):
        self.role.permissions.remove(
            self.permissions["members.update"],
        )

        with self.assertRaises(PermissionDenied):
            configure_member_identification(
                actor=self.user,
                society=self.society,
                identifier_label="Employee Number",
                identifier_required=True,
            )

    def test_registration_requires_create_permission(self):
        self.role.permissions.remove(
            self.permissions["members.create"],
        )

        with self.assertRaises(PermissionDenied):
            self.create_member(
                first_name="Another",
                identifier_value="STAFF-002",
            )

    def test_profile_update_requires_update_permission(self):
        self.role.permissions.remove(
            self.permissions["members.update"],
        )

        with self.assertRaises(PermissionDenied):
            update_member(
                actor=self.user,
                society=self.society,
                member=self.member,
                first_name="Changed",
            )

    def test_status_change_requires_manage_status_permission(self):
        self.role.permissions.remove(
            self.permissions["members.manage_status"],
        )

        with self.assertRaises(PermissionDenied):
            change_member_status(
                actor=self.user,
                society=self.society,
                member=self.member,
                new_status=Member.Status.SUSPENDED,
                reason="Testing permission enforcement.",
            )

    def test_member_retrieval_requires_view_permission(self):
        self.role.permissions.remove(
            self.permissions["members.view"],
        )

        with self.assertRaises(PermissionDenied):
            get_member(
                actor=self.user,
                society=self.society,
                member_id=self.member.pk,
            )

    def test_member_listing_requires_view_permission(self):
        self.role.permissions.remove(
            self.permissions["members.view"],
        )

        with self.assertRaises(PermissionDenied):
            list_members(
                actor=self.user,
                society=self.society,
            )


class MemberModelTests(MemberServiceTestMixin, TestCase):

    def setUp(self):
        super().setUp()
        self.member = self.create_member(
            first_name="Musa",
            middle_name="Bello",
            last_name="Ibrahim",
        )

    def test_full_name_includes_middle_name(self):
        self.assertEqual(
            self.member.full_name,
            "Musa Bello Ibrahim",
        )

    def test_full_name_without_middle_name(self):
        self.member.middle_name = ""

        self.assertEqual(
            self.member.full_name,
            "Musa Ibrahim",
        )

    def test_string_representation(self):
        self.assertEqual(
            str(self.member),
            f"Musa Bello Ibrahim - {self.society.name}",
        )

    def test_required_identifier_rejected_by_model_validation(self):
        self.member.identifier_value = ""

        with self.assertRaises(ValidationError):
            self.member.full_clean()

    def test_optional_identifier_allowed_by_model_validation(self):
        self.member.society = self.other_society
        self.member.identifier_value = ""

        self.member.full_clean()

    def test_duplicate_identifier_rejected_by_model_validation(self):
        duplicate = Member(
            society=self.society,
            identifier_value=self.member.identifier_value,
            first_name="Amina",
            last_name="Yusuf",
            date_joined=date(2026, 2, 1),
            registered_by=self.user,
        )

        with self.assertRaises(ValidationError):
            duplicate.full_clean()

    def test_duplicate_linked_user_rejected_within_society(self):
        linked_user = User.objects.create_user(
            username="linked_member",
            password="test-password",
        )

        self.member.user = linked_user
        self.member.save()

        duplicate = Member(
            society=self.society,
            identifier_value="STAFF-999",
            user=linked_user,
            first_name="Another",
            last_name="Member",
            date_joined=date(2026, 2, 1),
            registered_by=self.user,
        )

        with self.assertRaises(ValidationError):
            duplicate.full_clean()


class MemberAdminPermissionTests(MemberServiceTestMixin, TestCase):

    def setUp(self):
        super().setUp()

        self.factory = RequestFactory()

        self.member = self.create_member()

        self.platform_admin_user = User.objects.create_user(
            username="platform_admin_staff",
            password="test-password",
            is_staff=True,
        )

        self.platform_admin_record = PlatformAdministrator.objects.create(
            user=self.platform_admin_user,
            is_active=True,
        )

        self.member_admin = MemberAdmin(Member, admin.site)

        self.configuration_admin = MemberConfigurationAdmin(
            MemberConfiguration,
            admin.site,
        )

    def make_request(self, user):
        request = self.factory.get("/admin/members/member/")
        request.user = user
        return request

    def test_active_platform_admin_can_view_members(self):
        request = self.make_request(self.platform_admin_user)

        self.assertTrue(
            self.member_admin.has_module_permission(request)
        )
        self.assertTrue(
            self.member_admin.has_view_permission(request)
        )
        self.assertEqual(
            self.member_admin.get_queryset(request).count(),
            1,
        )

    def test_active_platform_admin_can_view_member_configuration(self):
        request = self.make_request(self.platform_admin_user)

        self.assertTrue(
            self.configuration_admin.has_module_permission(request)
        )
        self.assertTrue(
            self.configuration_admin.has_view_permission(request)
        )

    def test_ordinary_staff_user_cannot_view_members(self):
        ordinary_staff = User.objects.create_user(
            username="ordinary_staff",
            password="test-password",
            is_staff=True,
        )

        request = self.make_request(ordinary_staff)

        self.assertFalse(
            self.member_admin.has_module_permission(request)
        )
        self.assertFalse(
            self.member_admin.has_view_permission(request)
        )
        self.assertEqual(
            self.member_admin.get_queryset(request).count(),
            0,
        )

    def test_inactive_platform_admin_cannot_view_members(self):
        self.platform_admin_record.is_active = False
        self.platform_admin_record.save(update_fields=["is_active"])

        request = self.make_request(self.platform_admin_user)

        self.assertFalse(
            self.member_admin.has_module_permission(request)
        )
        self.assertFalse(
            self.member_admin.has_view_permission(request)
        )
        self.assertEqual(
            self.member_admin.get_queryset(request).count(),
            0,
        )

    def test_superuser_without_platform_authority_cannot_view_members(self):
        superuser = User.objects.create_superuser(
            username="unregistered_superuser",
            email="superuser@example.com",
            password="test-password",
        )

        request = self.make_request(superuser)

        self.assertFalse(
            self.member_admin.has_module_permission(request)
        )
        self.assertFalse(
            self.member_admin.has_view_permission(request)
        )

    def test_platform_admin_cannot_add_change_or_delete_members(self):
        request = self.make_request(self.platform_admin_user)

        self.assertFalse(
            self.member_admin.has_add_permission(request)
        )
        self.assertFalse(
            self.member_admin.has_change_permission(request)
        )
        self.assertFalse(
            self.member_admin.has_delete_permission(request)
        )

    def test_platform_admin_cannot_modify_member_configuration(self):
        request = self.make_request(self.platform_admin_user)

        self.assertFalse(
            self.configuration_admin.has_add_permission(request)
        )
        self.assertFalse(
            self.configuration_admin.has_change_permission(request)
        )
        self.assertFalse(
            self.configuration_admin.has_delete_permission(request)
        )
class MemberBankAccountTests(MemberServiceTestMixin, TestCase):

    def setUp(self):
        super().setUp()
        self.member = self.create_member()

    def create_bank_account(self):
        return register_member_bank_account(
            actor=self.user,
            society=self.society,
            member=self.member,
            bank_name="First Bank",
            bank_code="011",
            account_number="0123456789",
            account_name="John Doe",
        )

    def create_verifier(self):
        verifier = User.objects.create_user(
            username="bank_account_verifier",
            password="testpassword123",
        )

        role = SocietyRole.objects.create(
            society=self.society,
            name="Bank Account Verifier",
            code="bank-account-verifier",
        )
        role.permissions.add(
            self.permissions["members.verify_bank_accounts"],
            self.permissions["members.view_bank_accounts"],
        )

        SocietyMembership.objects.create(
            user=verifier,
            society=self.society,
            role=role,
        )

        return verifier

    def test_bank_account_registration_creates_pending_record(self):
        bank_account = self.create_bank_account()

        self.assertEqual(
            bank_account.verification_status,
            MemberBankAccount.VerificationStatus.PENDING,
        )
        self.assertEqual(bank_account.created_by, self.user)

    def test_registration_is_audited_with_masked_account_number(self):
        bank_account = self.create_bank_account()

        event = AuditEvent.objects.get(
            society=self.society,
            event_type="MEMBER_BANK_ACCOUNT_REGISTERED",
            object_id=str(bank_account.pk),
        )

        self.assertEqual(
            event.details["account_number"],
            "******6789",
        )
        self.assertNotIn(
            "0123456789",
            str(event.details),
        )

    def test_bank_account_can_be_verified_by_another_officer(self):
        bank_account = self.create_bank_account()
        verifier = self.create_verifier()

        verified = verify_member_bank_account(
            actor=verifier,
            society=self.society,
            bank_account_id=bank_account.pk,
            verification_notes="Account details confirmed.",
        )

        self.assertEqual(
            verified.verification_status,
            MemberBankAccount.VerificationStatus.VERIFIED,
        )
        self.assertEqual(verified.verified_by, verifier)
        self.assertIsNotNone(verified.verified_at)

    def test_verification_is_audited_with_masked_account_number(self):
        bank_account = self.create_bank_account()
        verifier = self.create_verifier()

        verify_member_bank_account(
            actor=verifier,
            society=self.society,
            bank_account_id=bank_account.pk,
            verification_notes="Confirmed.",
        )

        event = AuditEvent.objects.get(
            society=self.society,
            event_type="MEMBER_BANK_ACCOUNT_VERIFIED",
            object_id=str(bank_account.pk),
        )

        self.assertEqual(
            event.details["account_number"],
            "******6789",
        )

    def test_creator_cannot_verify_own_bank_account(self):
        bank_account = self.create_bank_account()

        with self.assertRaises(ValidationError):
            verify_member_bank_account(
                actor=self.user,
                society=self.society,
                bank_account_id=bank_account.pk,
            )

    def test_bank_account_can_be_rejected_with_reason(self):
        bank_account = self.create_bank_account()
        verifier = self.create_verifier()

        rejected = reject_member_bank_account(
            actor=verifier,
            society=self.society,
            bank_account_id=bank_account.pk,
            rejection_reason="Account name does not match.",
        )

        self.assertEqual(
            rejected.verification_status,
            MemberBankAccount.VerificationStatus.REJECTED,
        )
        self.assertEqual(rejected.rejected_by, verifier)
        self.assertIsNotNone(rejected.rejected_at)
        self.assertEqual(
            rejected.verification_notes,
            "Account name does not match.",
        )

    def test_rejection_requires_a_reason(self):
        bank_account = self.create_bank_account()
        verifier = self.create_verifier()

        with self.assertRaises(ValidationError):
            reject_member_bank_account(
                actor=verifier,
                society=self.society,
                bank_account_id=bank_account.pk,
                rejection_reason="   ",
            )

    def test_creator_cannot_reject_own_bank_account(self):
        bank_account = self.create_bank_account()

        with self.assertRaises(ValidationError):
            reject_member_bank_account(
                actor=self.user,
                society=self.society,
                bank_account_id=bank_account.pk,
                rejection_reason="Testing self-rejection.",
            )

    def test_bank_account_can_be_retrieved(self):
        bank_account = self.create_bank_account()

        retrieved = get_member_bank_account(
            actor=self.user,
            society=self.society,
            bank_account_id=bank_account.pk,
        )

        self.assertEqual(retrieved, bank_account)

    def test_bank_accounts_can_be_listed_by_member(self):
        bank_account = self.create_bank_account()

        results = list_member_bank_accounts(
            actor=self.user,
            society=self.society,
            member_id=self.member.pk,
        )

        self.assertEqual(results.count(), 1)
        self.assertEqual(results.first(), bank_account)
