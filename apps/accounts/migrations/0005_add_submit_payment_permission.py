from django.db import migrations


def add_submit_payment_permission(apps, schema_editor):
    SocietyPermission = apps.get_model(
        'accounts',
        'SocietyPermission'
    )

    SocietyPermission.objects.get_or_create(
        code='banking.submit_payment',
        defaults={
            'name': 'Submit Payments to Bank',
            'description': (
                'Record submission of authorized payments '
                'through the bank channel.'
            ),
            'category': 'Banking',
            'is_active': True,
        }
    )


def remove_submit_payment_permission(apps, schema_editor):
    SocietyPermission = apps.get_model(
        'accounts',
        'SocietyPermission'
    )
    SocietyPermission.objects.filter(
        code='banking.submit_payment'
    ).delete()


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0004_seed_banking_permissions'),
    ]

    operations = [
        migrations.RunPython(
            add_submit_payment_permission,
            remove_submit_payment_permission
        ),
    ]
