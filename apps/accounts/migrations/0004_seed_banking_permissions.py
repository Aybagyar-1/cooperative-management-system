
from django.db import migrations


def seed_banking_permissions(apps, schema_editor):
    SocietyPermission = apps.get_model(
        'accounts',
        'SocietyPermission'
    )

    permissions = [
        (
            'banking.view',
            'View Banking Records',
            'View cooperative bank accounts, beneficiaries and payments.',
        ),
        (
            'banking.manage_accounts',
            'Manage Bank Accounts',
            'Create and manage cooperative bank accounts.',
        ),
        (
            'banking.manage_beneficiaries',
            'Manage Beneficiary Accounts',
            'Create and manage beneficiary banking details.',
        ),
        (
            'banking.create_payment',
            'Create Payment Instructions',
            'Create individual and bulk payment instructions.',
        ),
        (
            'banking.prepare_payment',
            'Prepare Payments',
            'Prepare payment batches and FirstDirect payment files.',
        ),
        (
            'banking.verify_payment',
            'Verify Payments',
            'Verify payment details before bank authorization.',
        ),
        (
            'banking.authorize_secretary',
            'First Bank Authorization',
            'Record the Secretary first-stage bank authorization.',
        ),
        (
            'banking.authorize_president',
            'Final Bank Authorization',
            'Record the President final-stage bank authorization.',
        ),
        (
            'banking.record_bank_outcome',
            'Record Bank Transaction Outcomes',
            'Record successful, failed or reversed bank transactions.',
        ),
        (
            'banking.reconcile',
            'Reconcile Bank Transactions',
            'Reconcile CSMS payments against bank statements.',
        ),
        (
            'banking.export_payment',
            'Export Payment Files',
            'Generate payment files for supported banking platforms.',
        ),
    ]

    for code, name, description in permissions:
        SocietyPermission.objects.get_or_create(
            code=code,
            defaults={
                'name': name,
                'description': description,
                'category': 'Banking',
                'is_active': True,
            }
        )


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0003_seed_society_permissions'),
    ]

    operations = [
        migrations.RunPython(
            seed_banking_permissions,
            migrations.RunPython.noop
        ),
    ]
