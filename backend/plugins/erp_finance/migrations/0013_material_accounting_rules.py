from django.db import migrations


def seed_material_rules(apps, schema_editor):
    alias = schema_editor.connection.alias
    books = apps.get_model('erp_finance', 'AccountBook').objects.using(alias)
    accounts = apps.get_model('erp_finance', 'Account').objects.using(alias)
    rules = apps.get_model('erp_finance', 'VoucherRule').objects.using(alias)
    lines = apps.get_model('erp_finance', 'VoucherRuleLine').objects.using(alias)
    for book_id in books.values_list('pk', flat=True):
        rules.get_or_create(book_id=book_id, code='delivery-cost-return', defaults={'name': '销售退回冲回成品成本'})
        configured = dict(accounts.filter(book_id=book_id, code__in=('510101', '220202')).values_list('code', 'pk'))
        if len(configured) != 2:
            continue
        repair, created = rules.get_or_create(book_id=book_id, code='repair-service', defaults={'name': '外修服务验收'})
        if created:
            lines.bulk_create([
                lines.model(rule=repair, account_id=configured['510101'], side='D', component='net'),
                lines.model(rule=repair, account_id=configured['220202'], side='C', component='net', with_auxiliary=True),
            ])


class Migration(migrations.Migration):
    dependencies = [('erp_finance', '0012_aux_item_material_archive')]
    operations = [migrations.RunPython(seed_material_rules, migrations.RunPython.noop)]
