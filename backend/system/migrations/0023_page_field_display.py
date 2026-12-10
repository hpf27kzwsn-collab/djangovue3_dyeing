from django.db import migrations, models


def add_menu(apps, schema_editor):
    menus = apps.get_model('system', 'Menu').objects.using(schema_editor.connection.alias)
    folder = menus.filter(component_name='system_configuration').first()
    if folder:
        menus.get_or_create(component_name='page_field_display', defaults={
            'name': '页面字段显示', 'parent': folder, 'web_path': '/management/page-field-display',
            'component': 'pages/PageFieldDisplay', 'sort': 30,
        })


def remove_menu(apps, schema_editor):
    apps.get_model('system', 'Menu').objects.using(schema_editor.connection.alias).filter(
        component_name='page_field_display', web_path='/management/page-field-display',
    ).delete()


class Migration(migrations.Migration):
    dependencies = [('system', '0022_retire_development_menus')]

    operations = [
        migrations.CreateModel(
            name='PageFieldDisplayRule',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('entry', models.CharField(max_length=128)),
                ('mode', models.CharField(max_length=32)),
                ('region', models.CharField(max_length=128)),
                ('enabled', models.BooleanField(default=False)),
                ('required_fields', models.JSONField(blank=True, default=list)),
            ],
            options={'constraints': [models.UniqueConstraint(fields=('entry', 'mode', 'region'), name='system_unique_page_field_display')]},
        ),
        migrations.RunPython(add_menu, remove_menu),
    ]
