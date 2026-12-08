from django.db import migrations


def register_actions(apps, schema_editor):
    from plugins.erp_base.process_swipe_menu import register_second_phase

    register_second_phase(apps, schema_editor.connection.alias)


def remove_actions(apps, schema_editor):
    from plugins.erp_base.process_swipe_menu import COMPONENT_NAME, SECOND_PHASE_BUTTONS

    buttons = [f'{COMPONENT_NAME}:{action[1]}' for action in SECOND_PHASE_BUTTONS]
    apps.get_model('system', 'MenuButton').objects.using(schema_editor.connection.alias).filter(value__in=buttons).delete()


class Migration(migrations.Migration):
    dependencies = [('erp_base', '0041_process_swipe')]
    operations = [migrations.RunPython(register_actions, remove_actions)]
