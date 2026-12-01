from django.db import migrations


def install_menus(apps, schema_editor):
    from plugins.erp_kanban.initialize import install_navigation

    install_navigation(
        apps.get_model('system', 'Menu').objects.using(schema_editor.connection.alias),
        apps.get_model('system', 'MenuButton').objects.using(schema_editor.connection.alias),
    )


class Migration(migrations.Migration):
    dependencies = [
        ('system', '0022_retire_development_menus'),
        ('erp_production', '0026_kanban_query_indexes'),
    ]
    operations = [migrations.RunPython(install_menus, migrations.RunPython.noop)]
