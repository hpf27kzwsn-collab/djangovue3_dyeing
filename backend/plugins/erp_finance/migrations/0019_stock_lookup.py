"""Cover finance source checks on the warehouse ledger without copying legacy data."""
from django.db import migrations


TABLES = ('stuff', 'prod', 'gray', 'article')


def change(schema_editor, install):
    if schema_editor.connection.vendor != 'postgresql':
        return
    for prefix in TABLES:
        name = f'fin_{prefix}_move_source'
        if install:
            schema_editor.execute(f'CREATE INDEX {name} ON src_dye_{prefix}stockbook '
                                  '(old_sheet_series, old_detail_no, old_book_kind)')
        else:
            schema_editor.execute(f'DROP INDEX {name}')


def create(apps, schema_editor):
    change(schema_editor, True)


def remove(apps, schema_editor):
    change(schema_editor, False)


class Migration(migrations.Migration):
    dependencies = [
        ('erp_warehouse', '0026_nullable_stock_lots'),
        ('erp_finance', '0018_inventory_cutoff'),
    ]
    operations = [migrations.RunPython(create, remove)]
