"""PostgreSQL 采购参考价按标准化物料码查正价明细，不依赖历史导入批次。"""
from django.db import migrations


def add_lookup(apps, schema_editor):
    if schema_editor.connection.vendor == 'postgresql':
        schema_editor.execute(
            'CREATE INDEX CONCURRENTLY wh_stuffin_price_code ON src_dye_stuffindetail '
            '(UPPER(RTRIM(old_stuff_id))) WHERE old_price > 0'
        )


def remove_lookup(apps, schema_editor):
    if schema_editor.connection.vendor == 'postgresql':
        schema_editor.execute('DROP INDEX CONCURRENTLY wh_stuffin_price_code')


class Migration(migrations.Migration):
    atomic = False
    dependencies = [('erp_warehouse', '0026_nullable_stock_lots')]
    operations = [migrations.RunPython(add_lookup, remove_lookup)]
