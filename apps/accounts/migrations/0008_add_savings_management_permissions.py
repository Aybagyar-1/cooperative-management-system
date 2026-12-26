from django.db import migrations


PERMISSIONS = [
    (
        "savings.manage_configuration",
        "Manage Savings Configuration",
        "Savings",
    ),
    (
        "savings.manage_products",
        "Manage Savings Products",
        "Savings",
    ),
    (
        "savings.manage_accounts",
        "Manage Savings Accounts",
        "Savings",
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
            "0007_add_accounting_journal_management_permission",
        ),
    ]

    operations = [
        migrations.RunPython(
            seed_permissions,
            remove_permissions,
        ),
    ]
