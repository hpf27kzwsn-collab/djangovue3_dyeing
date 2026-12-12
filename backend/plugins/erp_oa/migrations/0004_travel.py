from django.db import migrations, models


def extend(schema):
    fields = [{'key': 'destination', 'label': '目的地', 'kind': 'text', 'required': True, 'summary': True},
              {'key': 'budget', 'label': '预计费用', 'kind': 'money'}]
    keys = {field['key'] for field in schema}
    return [*schema, *(field for field in fields if field['key'] not in keys)]


def upgrade(apps, schema_editor):
    Template = apps.get_model('erp_oa', 'OaTemplate')
    for template in Template.objects.filter(code='travel', kind='form'):
        current = template.current_version
        if current and extend(current.form_schema) != current.form_schema:
            template.current_version = template.versions.create(
                version=template.versions.order_by('-version').first().version + 1,
                form_schema=extend(current.form_schema), flow_json=current.flow_json, settings=current.settings)
        if template.draft:
            template.draft['form_schema'] = extend(template.draft.get('form_schema', []))
        template.save(update_fields=['draft', 'current_version'])


class Migration(migrations.Migration):
    dependencies = [('erp_oa', '0003_install_navigation_and_templates')]
    operations = [
        migrations.AddField(
            model_name='oafinancerequest', name='travel_instance',
            field=models.ForeignKey(to='erp_oa.oainstance', null=True, blank=True,
                                    on_delete=models.PROTECT, related_name='travel_expenses')),
        migrations.RunPython(upgrade, migrations.RunPython.noop),
    ]
