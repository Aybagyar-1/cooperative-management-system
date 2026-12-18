from django.db import migrations


def add_permission(apps, schema_editor):
    SocietyPermission = apps.get_model("accounts", "SocietyPermission")

    SocietyPermission.objects.update_or_create(
        code="accounting.manage_journals",
        defaults={
            "name": "Manage Journal Entries",
            "category": "Accounting",
            "description": "Permission to create and manage draft journal entries.",
            "is_active": True,
        },
    )


def remove_permission(apps, schema_editor):
    SocietyPermission = apps.get_model("accounts", "SocietyPermission")
    SocietyPermission.objects.filter(
        code="accounting.manage_journals"
    ).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0006_platformadministrator"),
    ]

    operations = [
        migrations.RunPython(
            add_permission,
            remove_permission,
        ),
    ]
