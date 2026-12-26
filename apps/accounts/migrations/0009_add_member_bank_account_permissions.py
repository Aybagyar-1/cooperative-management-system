from django.db import migrations


PERMISSIONS = [
    (
        "members.view_bank_accounts",
        "View Member Bank Accounts",
        "Members",
    ),
    (
        "members.manage_bank_accounts",
        "Manage Member Bank Accounts",
        "Members",
    ),
    (
        "members.verify_bank_accounts",
        "Verify Member Bank Accounts",
        "Members",
    ),
]


def seed_permissions(apps, schema_editor):
    SocietyPermission = apps.get_model(
        "accounts",
        "SocietyPermission",
    )

    for code, name, category in PERMISSIONS:
        SocietyPermission.objects.update_or_create(
            code=code,
            defaults={
                "name": name,
                "category": category,
                "description": f"Permission to {name.lower()}.",
                "is_active": True,
            },
        )


def remove_permissions(apps, schema_editor):
    SocietyPermission = apps.get_model(
        "accounts",
        "SocietyPermission",
    )

    SocietyPermission.objects.filter(
        code__in=[permission[0] for permission in PERMISSIONS]
    ).delete()


class Migration(migrations.Migration):

    dependencies = [
        (
            "accounts",
            "0008_add_savings_management_permissions",
        ),
    ]

    operations = [
        migrations.RunPython(
            seed_permissions,
            remove_permissions,
        ),
    ]
