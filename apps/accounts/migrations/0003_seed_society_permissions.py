
from django.db import migrations


PERMISSIONS = [
    # Members
    ("members.view", "View Members", "Members"),
    ("members.create", "Register Members", "Members"),
    ("members.update", "Update Members", "Members"),
    ("members.manage_status", "Manage Member Status", "Members"),

    # Savings
    ("savings.view", "View Savings", "Savings"),
    ("savings.record", "Record Savings", "Savings"),
    ("savings.verify", "Verify Savings", "Savings"),
    ("savings.approve_withdrawal", "Approve Savings Withdrawals", "Savings"),

    # Loans
    ("loans.view", "View Loans", "Loans"),
    ("loans.assess_eligibility", "Assess Loan Eligibility", "Loans"),
    ("loans.set_disbursement_amount", "Set Disbursement Amount", "Loans"),
    ("loans.verify", "Verify Loan Applications", "Loans"),
    ("loans.approve", "Approve Loans", "Loans"),
    ("loans.record_disbursement", "Record Loan Disbursement", "Loans"),

    # Repayments
    ("repayments.view", "View Repayments", "Repayments"),
    ("repayments.record", "Record Repayments", "Repayments"),
    ("repayments.verify", "Verify Repayments", "Repayments"),

    # Accounting
    ("accounting.view", "View Accounting Records", "Accounting"),
    ("accounting.manage_accounts", "Manage Accounts", "Accounting"),
    ("accounting.post_journal", "Post Journal Entries", "Accounting"),
    ("accounting.reverse_journal", "Reverse Journal Entries", "Accounting"),

    # Onboarding
    ("onboarding.upload", "Upload Existing Records", "Onboarding"),
    ("onboarding.validate", "Validate Imported Records", "Onboarding"),
    ("onboarding.approve", "Approve Data Imports", "Onboarding"),

    # Reports
    ("reports.view", "View Reports", "Reports"),
    ("reports.export", "Export Reports", "Reports"),

    # Administration
    ("roles.manage", "Manage Society Roles", "Administration"),
    ("workflows.manage", "Manage Approval Workflows", "Administration"),
    ("audit.view", "View Audit Logs", "Administration"),
    ("society.settings.manage", "Manage Society Settings", "Administration"),
]


def seed_permissions(apps, schema_editor):
    SocietyPermission = apps.get_model("accounts", "SocietyPermission")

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
    SocietyPermission = apps.get_model("accounts", "SocietyPermission")
    SocietyPermission.objects.filter(
        code__in=[permission[0] for permission in PERMISSIONS]
    ).delete()


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0002_societypermission_remove_societyrole_permissions_and_more"),
    ]

    operations = [
        migrations.RunPython(
            seed_permissions,
            remove_permissions,
        ),
    ]
