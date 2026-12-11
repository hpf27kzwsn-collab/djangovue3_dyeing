from django.db import migrations


def install_navigation_and_templates(apps, schema_editor):
    from plugins.erp_oa.initialize import install

    install(apps)
    book_model = apps.get_model('erp_finance', 'AccountBook')
    category_model = apps.get_model('erp_finance', 'AuxCategory')
    for book in book_model.objects.all():
        category_model.objects.get_or_create(book_id=book.pk, code='employee', defaults={'name': '职员'})


class Migration(migrations.Migration):
    dependencies = [('erp_oa', '0002_oabookconfig_oaexpensetype_oafinancerequest_and_more')]
    operations = [migrations.RunPython(install_navigation_and_templates, migrations.RunPython.noop)]
