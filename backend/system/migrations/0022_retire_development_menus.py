from django.db import migrations
from django.db.models import Q


PLATFORM_RESOURCES = {
    'erp_base_sourcedyealarmlog', 'erp_base_sourcedyeemoplog',
    'erp_base_sourcedyesecuritydetails', 'erp_base_sourcedyeserverlog',
    'erp_base_sourcedyesystemlog', 'erp_base_sourcedyeuserupdates',
}


def retire_development_menus(apps, schema_editor):
    alias = schema_editor.connection.alias
    menus = apps.get_model('system', 'Menu').objects.using(alias)
    retired = menus.filter(
        Q(resource__in=PLATFORM_RESOURCES)
        | Q(component_name__in=PLATFORM_RESOURCES | {'component_demo', 'chart_demo'})
    )
    ids = set(retired.values_list('pk', flat=True))
    for menu in retired.select_related('parent'):
        parent = menu.parent
        while parent is not None and parent.pk in ids:
            parent = parent.parent
        menus.filter(parent_id=menu.pk).exclude(pk__in=ids).update(parent=parent)
    retired.delete()
    apps.get_model('system', 'MenuButton').objects.using(alias).filter(
        Q(api__endswith='/app_order_check_save/') | Q(api__endswith='/init_data/')
    ).delete()


class Migration(migrations.Migration):
    dependencies = [
        ('system', '0021_remove_loginlog_area_code_remove_loginlog_city_and_more'),
    ]

    operations = [
        migrations.RunPython(retire_development_menus, migrations.RunPython.noop),
    ]
