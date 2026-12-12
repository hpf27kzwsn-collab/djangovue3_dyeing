from django.db import migrations, models


def add_field(apps, schema_editor):
    db = schema_editor.connection.alias
    menu = apps.get_model('system', 'Menu').objects.using(db).filter(component_name='post').first()
    if menu:
        apps.get_model('system', 'MenuField').objects.using(db).get_or_create(
            menu=menu, model='system.Post', field_name='roles', defaults={'title': '关联角色'})


class Migration(migrations.Migration):
    dependencies = [('system', '0025_department_owner')]
    operations = [
        migrations.AddField('post', 'roles', models.ManyToManyField(
            'system.Role', related_name='posts', blank=True, verbose_name='关联角色')),
        migrations.RunPython(add_field, migrations.RunPython.noop),
    ]
