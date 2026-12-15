from django.db import migrations


FORWARD_SQL = """
CREATE OR REPLACE FUNCTION banking_prevent_status_history_mutation()
RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION
        'Bank transaction status history records cannot be modified or deleted';
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER banking_status_history_no_update_delete
BEFORE UPDATE OR DELETE
ON banking_banktransactionstatushistory
FOR EACH ROW
EXECUTE FUNCTION banking_prevent_status_history_mutation();

CREATE TRIGGER banking_status_history_no_truncate
BEFORE TRUNCATE
ON banking_banktransactionstatushistory
FOR EACH STATEMENT
EXECUTE FUNCTION banking_prevent_status_history_mutation();
"""


REVERSE_SQL = """
DROP TRIGGER IF EXISTS banking_status_history_no_truncate
ON banking_banktransactionstatushistory;

DROP TRIGGER IF EXISTS banking_status_history_no_update_delete
ON banking_banktransactionstatushistory;

DROP FUNCTION IF EXISTS banking_prevent_status_history_mutation();
"""


class Migration(migrations.Migration):

    dependencies = [
        ('banking', '0010_banktransactionstatushistory'),
    ]

    operations = [
        migrations.RunSQL(
            sql=FORWARD_SQL,
            reverse_sql=REVERSE_SQL,
        ),
    ]
