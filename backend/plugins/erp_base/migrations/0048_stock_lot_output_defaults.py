from django.db import migrations


SUPPLIER_LOT_MODELS = (
    'erp_warehouse.SourceDyeGrayInDetail',
    'erp_warehouse.SourceDyeSemiInDetail',
    'erp_warehouse.SourceDyeStuffInDetail',
)
PRINT_COLUMNS = {
    'erp_warehouse_sourcedyegrayin': 'supplier_lot_no',
    'erp_warehouse_sourcedyestuffin': 'supplier_lot_no',
    'erp_warehouse_sourcedyeprodout': 'LotNo',
    'erp_production_sourcedyetighttubeplan': 'LotNo',
}


def apply_lot_defaults(apps, schema_editor):
    db = schema_editor.connection.alias
    settings = apps.get_model('erp_base', 'PdfPrintSettings').objects.using(db)
    for setting in settings.filter(entry__in=PRINT_COLUMNS):
        columns = setting.settings.get('regions', {}).get('columns')
        new_column = PRINT_COLUMNS[setting.entry]
        if isinstance(columns, list) and columns and new_column not in columns:
            reference = 'LotNo' if 'LotNo' in columns else 'ColorNum'
            index = columns.index(reference) + 1 if reference in columns else len(columns)
            columns.insert(index, new_column)
            setting.save(update_fields=['settings'])

    fields = apps.get_model('system', 'MenuField').objects.using(db)
    grants = apps.get_model('system', 'FieldPermission').objects.using(db)
    for original in fields.filter(model__in=SUPPLIER_LOT_MODELS, field_name='old_lot_no'):
        field, created = fields.get_or_create(
            menu_id=original.menu_id, model=original.model, field_name='supplier_lot_no',
            defaults={'title': '供应商批号'},
        )
        if created:
            grants.bulk_create([
                grants.model(field_id=field.pk, role_id=grant.role_id, is_query=grant.is_query,
                             is_create=grant.is_create, is_update=grant.is_update)
                for grant in grants.filter(field_id=original.pk)
            ])


class Migration(migrations.Migration):
    dependencies = [
        ('erp_base', '0047_merge_swipe_printing'),
        ('erp_warehouse', '0026_nullable_stock_lots'),
        ('system', '0023_page_field_display'),
    ]
    operations = [migrations.RunPython(apply_lot_defaults, migrations.RunPython.noop)]
