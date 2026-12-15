from django.conf import settings
from django.db import models
from django.core.exceptions import ValidationError

class AuditEvent(models.Model):

    class EventSource(models.TextChoices):
        USER = 'USER', 'User'
        BANK_INTEGRATION = (
            'BANK_INTEGRATION',
            'Bank Integration'
        )
        SYSTEM = 'SYSTEM', 'System'

    society = models.ForeignKey(
        'tenancy.Society',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='audit_events'
    )

    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='audit_events'
    )

    event_type = models.CharField(max_length=100)

    source = models.CharField(
        max_length=30,
        choices=EventSource.choices
    )

    object_type = models.CharField(max_length=100)

    object_id = models.CharField(max_length=100)

    details = models.JSONField(default=dict, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(
                fields=['society', 'created_at'],
                name='audit_society_created_idx'
            ),
            models.Index(
                fields=['object_type', 'object_id'],
                name='audit_object_lookup_idx'
            ),
            models.Index(
                fields=['event_type', 'created_at'],
                name='audit_event_type_idx'
            ),
        ]

    def __str__(self):
        return f'{self.event_type} - {self.object_type}:{self.object_id}'
    def save(self, *args, **kwargs):
        if self.pk and AuditEvent.objects.filter(pk=self.pk).exists():
            raise ValidationError(
                "Audit events cannot be modified."
            )

        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError(
            "Audit events cannot be deleted."
        )
