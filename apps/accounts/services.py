from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction

from apps.accounts.models import (
    PlatformAdministrator,
    SocietyMembership,
)
from apps.tenancy.models import Society
from apps.audit.models import AuditEvent
from apps.audit.services import record_audit_event


PLATFORM_ADMIN_LOCK_NAMESPACE = 20261216
PLATFORM_ADMIN_LOCK_ID = 1


def lock_platform_administration():
    """
    Acquire a transaction-scoped PostgreSQL advisory lock.

    Call this inside an atomic transaction before changing
    platform administrator records.
    """

    if connection.vendor != "postgresql":
        raise RuntimeError(
            "Platform administration requires PostgreSQL."
        )

    if not connection.in_atomic_block:
        raise RuntimeError(
            "The platform administration lock requires "
            "an active database transaction."
        )

    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT pg_advisory_xact_lock(%s, %s)",
            [
                PLATFORM_ADMIN_LOCK_NAMESPACE,
                PLATFORM_ADMIN_LOCK_ID,
            ],
        )


def is_platform_administrator(user):
    """
    Return True only for an authenticated, active user
    with an explicitly active PlatformAdministrator record.
    """

    if not user or not user.is_authenticated or not user.is_active:
        return False

    return PlatformAdministrator.objects.filter(
        user_id=user.pk,
        is_active=True,
    ).exists()


def require_platform_administrator(user):
    """
    Require explicit platform administrator authority.
    """

    if not is_platform_administrator(user):
        raise PermissionDenied(
            "Active CyberSafe Africa platform administrator "
            "authority is required."
        )

    return user


def require_society_permission(user, society, permission_code):
    """
    Require an active user, active society, active membership,
    active role and active permission.
    """

    if not user or not user.is_authenticated or not user.is_active:
        raise PermissionDenied("An active authenticated account is required.")

    if (
        society is None
        or not getattr(society, "pk", None)
        or not Society.objects.filter(
            pk=society.pk,
            status=Society.Status.ACTIVE,
        ).exists()
    ):
        raise PermissionDenied(
            "This cooperative is not active. Its operations are restricted."
        )

    membership = (
        SocietyMembership.objects
        .select_related("role", "society")
        .prefetch_related("role__permissions")
        .filter(
            user=user,
            society=society,
            status=SocietyMembership.Status.ACTIVE,
            role__is_active=True,
        )
        .first()
    )

    if membership is None:
        raise PermissionDenied(
            "You do not have an active membership in this society."
        )

    has_permission = membership.role.permissions.filter(
        code=permission_code,
        is_active=True,
    ).exists()

    if not has_permission:
        raise PermissionDenied(
            f"You do not have permission: {permission_code}"
        )

    return membership


def lock_platform_users(User, actor_id, target_user_id):
    """Lock actor and target user rows in a consistent order."""

    users = {}
    user_ids = sorted({actor_id, target_user_id})

    for user in User.objects.select_for_update().filter(
        pk__in=user_ids
    ).order_by("pk"):
        users[user.pk] = user

    if actor_id not in users or target_user_id not in users:
        raise ValidationError(
            "The actor or target user account does not exist."
        )

    return users[actor_id], users[target_user_id]


def grant_platform_administrator(actor, target_user):
    """Grant or reactivate explicit platform administrator authority."""

    User = get_user_model()

    with transaction.atomic():
        lock_platform_administration()

        locked_actor, locked_target = lock_platform_users(
            User, actor.pk, target_user.pk
        )

        require_platform_administrator(locked_actor)

        if not locked_target.is_active:
            raise ValidationError(
                "Platform administrator authority cannot be granted to an inactive account."
            )

        administrator = (
            PlatformAdministrator.objects.select_for_update()
            .filter(user=locked_target)
            .first()
        )

        if administrator is None:
            administrator = PlatformAdministrator.objects.create(
                user=locked_target,
                is_active=True,
                created_by=locked_actor,
            )
            event_type = "PLATFORM_ADMIN_CREATED"
        elif not administrator.is_active:
            administrator.is_active = True
            administrator.save(update_fields=["is_active", "updated_at"])
            event_type = "PLATFORM_ADMIN_ACTIVATED"
        else:
            return administrator

        record_audit_event(
            event_type=event_type,
            source=AuditEvent.EventSource.USER,
            object_type="PlatformAdministrator",
            object_id=administrator.pk,
            actor=locked_actor,
            details={"username": locked_target.get_username()},
        )

        return administrator


def deactivate_platform_administrator(actor, target_user):
    """Revoke platform administrator authority without deleting its record."""

    User = get_user_model()

    with transaction.atomic():
        lock_platform_administration()

        locked_actor, locked_target = lock_platform_users(
            User, actor.pk, target_user.pk
        )

        require_platform_administrator(locked_actor)

        administrator = (
            PlatformAdministrator.objects.select_for_update()
            .filter(user=locked_target, is_active=True)
            .first()
        )

        if administrator is None:
            raise ValidationError(
                "The target user does not have active platform administrator authority."
            )

        active_count = PlatformAdministrator.objects.filter(is_active=True).count()

        if active_count <= 1:
            raise ValidationError(
                "The last active platform administrator cannot be deactivated."
            )

        administrator.is_active = False
        administrator.save(update_fields=["is_active", "updated_at"])

        record_audit_event(
            event_type="PLATFORM_ADMIN_DEACTIVATED",
            source=AuditEvent.EventSource.USER,
            object_type="PlatformAdministrator",
            object_id=administrator.pk,
            actor=locked_actor,
            details={"username": locked_target.get_username()},
        )

        return administrator
