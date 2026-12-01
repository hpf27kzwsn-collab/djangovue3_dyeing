from django.db import migrations


SQL = (
    """
    CREATE FUNCTION fin_check_voucher_balance() RETURNS trigger LANGUAGE plpgsql AS $$
    DECLARE
        target_id bigint;
        target_status text;
        line_count bigint;
        net numeric;
    BEGIN
        IF TG_TABLE_NAME = 'erp_finance_voucher' THEN
            target_id := NEW.id;
        ELSIF TG_OP = 'DELETE' THEN
            target_id := OLD.voucher_id;
        ELSE
            target_id := NEW.voucher_id;
        END IF;

        SELECT status INTO target_status
        FROM erp_finance_voucher WHERE id = target_id;

        IF target_status IN ('audited', 'posted') THEN
            SELECT COUNT(*), COALESCE(SUM(debit - credit), 0) INTO line_count, net
            FROM erp_finance_voucherline WHERE voucher_id = target_id;
            IF line_count < 2 OR net <> 0 THEN
                RAISE EXCEPTION USING ERRCODE = '23514',
                    MESSAGE = 'Voucher ' || target_id || ' requires at least two balanced lines';
            END IF;
        END IF;
        RETURN NULL;
    END;
    $$;
    """,
    """
    CREATE CONSTRAINT TRIGGER fin_voucher_header_balance
    AFTER INSERT OR UPDATE OF status ON erp_finance_voucher
    DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW EXECUTE FUNCTION fin_check_voucher_balance();
    """,
    """
    CREATE CONSTRAINT TRIGGER fin_voucher_line_balance
    AFTER INSERT OR UPDATE OR DELETE ON erp_finance_voucherline
    DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW EXECUTE FUNCTION fin_check_voucher_balance();
    """,
    """
    CREATE FUNCTION fin_keep_line_voucher() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        RAISE EXCEPTION 'Voucher lines cannot move between vouchers' USING ERRCODE = '23514';
    END;
    $$;
    """,
    """
    CREATE TRIGGER fin_voucher_line_owner BEFORE UPDATE OF voucher_id ON erp_finance_voucherline
    FOR EACH ROW WHEN (OLD.voucher_id IS DISTINCT FROM NEW.voucher_id)
    EXECUTE FUNCTION fin_keep_line_voucher();
    """,
)

DROP = (
    'DROP TRIGGER fin_voucher_line_owner ON erp_finance_voucherline',
    'DROP FUNCTION fin_keep_line_voucher()',
    'DROP TRIGGER fin_voucher_line_balance ON erp_finance_voucherline',
    'DROP TRIGGER fin_voucher_header_balance ON erp_finance_voucher',
    'DROP FUNCTION fin_check_voucher_balance()',
)


def install(apps, schema_editor):
    if schema_editor.connection.vendor == 'postgresql':
        for statement in SQL:
            schema_editor.execute(statement)


def uninstall(apps, schema_editor):
    if schema_editor.connection.vendor == 'postgresql':
        for statement in DROP:
            schema_editor.execute(statement)


class Migration(migrations.Migration):
    dependencies = [('erp_finance', '0001_initial')]
    operations = [migrations.RunPython(install, uninstall)]
