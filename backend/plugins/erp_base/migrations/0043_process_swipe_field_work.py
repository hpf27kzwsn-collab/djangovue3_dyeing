from django.db import migrations


def register_actions(apps, schema_editor):
    from plugins.erp_base.process_swipe_menu import COMPONENT_NAME, register_field_work

    using = schema_editor.connection.alias
    # Earlier initialization could retire the default workstation as an unknown resource.
    apps.get_model('system', 'Menu').objects.using(using).filter(
        component_name=COMPONENT_NAME, resource=COMPONENT_NAME, web_path='/erp/production/process-swipe',
        status=False, visible=False,
    ).update(status=True, visible=True)
    register_field_work(apps, using)


def remove_actions(apps, schema_editor):
    from plugins.erp_base.process_swipe_menu import COMPONENT_NAME, FIELD_WORK_BUTTONS

    keys = [f'{COMPONENT_NAME}:{item[1]}' for item in FIELD_WORK_BUTTONS]
    apps.get_model('system', 'MenuButton').objects.using(schema_editor.connection.alias).filter(value__in=keys).delete()


class Migration(migrations.Migration):
    dependencies = [('erp_base', '0042_process_swipe_operations')]
    operations = [migrations.RunPython(register_actions, remove_actions)]
