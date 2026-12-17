from django.db import migrations


FORWARD_SQL = """
CREATE FUNCTION banking_guard_statement_import()
RETURNS TRIGGER AS $$
BEGIN
    IF OLD.import_status IN ('COMPLETED', 'FAILED') THEN
        RAISE EXCEPTION
            'Completed or failed bank statement imports are immutable.';
    END IF;

    IF TG_OP = 'DELETE' THEN
        RETURN OLD;
    END IF;

    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER banking_statement_import_immutable
BEFORE UPDATE OR DELETE
ON banking_bankstatementimport
FOR EACH ROW
EXECUTE FUNCTION banking_guard_statement_import();


CREATE FUNCTION banking_guard_statement_line()
RETURNS TRIGGER AS $$
DECLARE
    parent_status varchar(20);
BEGIN
    IF TG_OP = 'UPDATE'
       AND OLD.statement_import_id IS DISTINCT FROM NEW.statement_import_id THEN
        RAISE EXCEPTION
            'A statement line cannot be moved to another import.';
    END IF;

    IF TG_OP IN ('UPDATE', 'DELETE') THEN
        SELECT import_status
        INTO parent_status
        FROM banking_bankstatementimport
        WHERE id = OLD.statement_import_id
        FOR UPDATE;

        IF parent_status IS DISTINCT FROM 'PROCESSING' THEN
            RAISE EXCEPTION
                'Statement lines belonging to completed or failed imports are immutable.';
        END IF;
    END IF;

    IF TG_OP = 'INSERT' THEN
        SELECT import_status
        INTO parent_status
        FROM banking_bankstatementimport
        WHERE id = NEW.statement_import_id
        FOR UPDATE;

        IF parent_status IS DISTINCT FROM 'PROCESSING' THEN
            RAISE EXCEPTION
                'Statement lines can only be inserted while their import is processing.';
        END IF;

        RETURN NEW;
    END IF;

    IF TG_OP = 'UPDATE' THEN
        RETURN NEW;
    END IF;

    RETURN OLD;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER banking_statement_line_immutable
BEFORE INSERT OR UPDATE OR DELETE
ON banking_bankstatementline
FOR EACH ROW
EXECUTE FUNCTION banking_guard_statement_line();


CREATE FUNCTION banking_prevent_statement_truncate()
RETURNS TRIGGER AS $$
BEGIN
    RAISE EXCEPTION
        'TRUNCATE is not permitted on bank statement records.';
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER banking_statement_import_no_truncate
BEFORE TRUNCATE
ON banking_bankstatementimport
FOR EACH STATEMENT
EXECUTE FUNCTION banking_prevent_statement_truncate();

CREATE TRIGGER banking_statement_line_no_truncate
BEFORE TRUNCATE
ON banking_bankstatementline
FOR EACH STATEMENT
EXECUTE FUNCTION banking_prevent_statement_truncate();
"""


REVERSE_SQL = """
DROP TRIGGER IF EXISTS banking_statement_line_no_truncate
ON banking_bankstatementline;

DROP TRIGGER IF EXISTS banking_statement_import_no_truncate
ON banking_bankstatementimport;

DROP TRIGGER IF EXISTS banking_statement_line_immutable
ON banking_bankstatementline;

DROP TRIGGER IF EXISTS banking_statement_import_immutable
ON banking_bankstatementimport;

DROP FUNCTION IF EXISTS banking_prevent_statement_truncate();
DROP FUNCTION IF EXISTS banking_guard_statement_line();
DROP FUNCTION IF EXISTS banking_guard_statement_import();
"""


class Migration(migrations.Migration):

    dependencies = [
        ('banking', '0012_alter_paymentreconciliation_bank_transaction_and_more'),
    ]

    operations = [
        migrations.RunSQL(
            sql=FORWARD_SQL,
            reverse_sql=REVERSE_SQL,
        ),
    ]
