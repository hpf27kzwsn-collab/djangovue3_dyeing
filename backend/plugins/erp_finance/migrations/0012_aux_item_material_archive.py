from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('erp_finance', '0011_invoice_identity_and_rule_setup')]

    operations = [
        migrations.AddField(
            model_name='auxitem',
            name='source_archive',
            field=models.CharField(
                '所属档案', max_length=16, blank=True, default='',
                choices=[('fabric', '本厂规格'), ('stuff', '染化料'), ('article', '机物料'), ('cook', '厨房用品')],
            ),
        ),
        migrations.RemoveConstraint(model_name='auxitem', name='fin_aux_item_key'),
        migrations.AddConstraint(
            model_name='auxitem',
            constraint=models.UniqueConstraint(
                fields=('category', 'source_archive', 'code'), name='fin_aux_item_archive_key',
            ),
        ),
    ]
