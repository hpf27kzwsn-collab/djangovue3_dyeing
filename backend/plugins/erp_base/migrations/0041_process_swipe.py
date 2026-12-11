from django.db import migrations, models


def register_workstation(apps, schema_editor):
    from plugins.erp_base.process_swipe_menu import register

    register(apps, schema_editor.connection.alias)


def remove_workstation(apps, schema_editor):
    apps.get_model('system', 'Menu').objects.using(schema_editor.connection.alias).filter(
        component_name='erp_process_swipe').delete()


class Migration(migrations.Migration):
    dependencies = [
        ('erp_base', '0040_business_dropdown_title'),
        ('system', '0021_remove_loginlog_area_code_remove_loginlog_city_and_more'),
    ]

    operations = [
        migrations.CreateModel(
            name='ProcessSwipeReceipt',
            fields=[
                ('request_id', models.UUIDField(editable=False, primary_key=True, serialize=False)),
                ('operator_id', models.BigIntegerField()),
                ('fingerprint', models.CharField(max_length=64)),
                ('result', models.JSONField(default=dict)),
            ],
        ),
        migrations.RunPython(register_workstation, remove_workstation),
    ]
