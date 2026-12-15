from django.core.exceptions import ValidationError
from django.db import transaction

from apps.audit.models import AuditEvent


@transaction.atomic
def record_audit_event(
    event_type,
    source,
    object_type,
    object_id,
    society=None,
    actor=None,
    details=None,
):
    """
    Record an audit event for any application module.
    """

    if source == AuditEvent.EventSource.USER and actor is None:
        raise ValidationError(
            "User-generated events must identify the actor."
        )

    if source != AuditEvent.EventSource.USER and actor is not None:
        raise ValidationError(
            "Automated events must not identify a human actor."
        )

    event = AuditEvent(
        society=society,
        actor=actor,
        event_type=event_type,
        source=source,
        object_type=object_type,
        object_id=str(object_id),
        details=details or {},
    )

    event.full_clean()
    event.save()

    return event
