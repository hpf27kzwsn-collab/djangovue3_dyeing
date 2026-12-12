from django.db import migrations


def remove_menu(apps, schema_editor):
    apps.get_model('system', 'Menu').objects.using(schema_editor.connection.alias).filter(
        component_name='oa_settings').delete()


class Migration(migrations.Migration):
    dependencies = [('system', '0025_department_owner'), ('erp_oa', '0007_equipment_payment')]
    operations = [migrations.RunPython(remove_menu), migrations.DeleteModel('OaDeptLeader')]
