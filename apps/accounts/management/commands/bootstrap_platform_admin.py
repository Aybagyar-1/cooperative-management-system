from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.accounts.models import PlatformAdministrator
from apps.audit.models import AuditEvent
from apps.audit.services import record_audit_event


class Command(BaseCommand):
    help = "Bootstrap the first CyberSafe Africa platform administrator."

    def add_arguments(self, parser):
        parser.add_argument(
            "--username",
            required=True,
            help="Username of the existing active Django superuser.",
        )

    @transaction.atomic
    def handle(self, *args, **options):
        from django.db import connection

        User = get_user_model()
        username = options["username"]

        # Serialize bootstrap attempts across concurrent database sessions.
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT pg_advisory_xact_lock(%s, %s)",
                [20261216, 1],
            )

        if PlatformAdministrator.objects.exists():
            raise CommandError(
                "Bootstrap refused: a platform administrator record "
                "already exists. Use the controlled platform "
                "administrator management process."
            )

        try:
            user = User.objects.select_for_update().get(username=username)
        except User.DoesNotExist:
            raise CommandError(
                f"No user with username '{username}' exists."
            )

        if not user.is_active:
            raise CommandError(
                "Bootstrap refused: the selected user account is inactive."
            )

        if not user.is_superuser:
            raise CommandError(
                "Bootstrap refused: the selected user must be a Django "
                "superuser for initial provisioning."
            )

        administrator = PlatformAdministrator.objects.create(
            user=user,
            is_active=True,
            created_by=None,
        )

        record_audit_event(
            event_type="PLATFORM_ADMIN_BOOTSTRAPPED",
            source=AuditEvent.EventSource.USER,
            object_type="PlatformAdministrator",
            object_id=administrator.pk,
            actor=user,
            details={
                "username": user.get_username(),
                "method": "one_time_management_command",
            },
        )

        self.stdout.write(
            self.style.SUCCESS(
                f"Platform administrator successfully bootstrapped "
                f"for '{user.get_username()}'."
            )
        )
