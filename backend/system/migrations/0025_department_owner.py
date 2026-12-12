from django.db import migrations, models


def move_leaders(apps, schema_editor):
    db = schema_editor.connection.alias
    departments = apps.get_model('system', 'Dept').objects.using(db)
    leaders = apps.get_model('erp_oa', 'OaDeptLeader').objects.using(db)
    for dept, user in leaders.values_list('dept_id', 'leader_id'):
        departments.filter(pk=dept).update(owner_id=user)


class Migration(migrations.Migration):
    dependencies = [('system', '0024_normalize_default_menu_captions'), ('erp_oa', '0007_equipment_payment')]
    operations = [
        migrations.RenameField('dept', 'owner', 'owner_text'),
        migrations.AddField('dept', 'owner', models.ForeignKey(
            'system.Users', on_delete=models.PROTECT, related_name='departments_led',
            null=True, blank=True, verbose_name='负责人')),
        migrations.RunPython(move_leaders),
        migrations.RemoveField('dept', 'owner_text'),
    ]
