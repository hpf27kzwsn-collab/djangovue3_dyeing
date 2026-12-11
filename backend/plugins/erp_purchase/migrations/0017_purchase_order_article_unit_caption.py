from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ('erp_purchase', '0014_purchase_pricing'),
        ('erp_purchase', '0016_standardize_supply_captions'),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.AlterField(
                    model_name='sourcedyepurdetail',
                    name='old_price',
                    field=models.DecimalField(blank=True, decimal_places=6, max_digits=18, null=True, verbose_name='采购单价'),
                ),
                migrations.AlterField(
                    model_name='sourcedyepurdetail',
                    name='old_qty',
                    field=models.DecimalField(blank=True, decimal_places=6, max_digits=18, null=True, verbose_name='采购数量'),
                ),
                migrations.AlterField(
                    model_name='sourcedyepurdetail',
                    name='old_article_unit',
                    field=models.CharField(blank=True, max_length=50, null=True, verbose_name='物料单位'),
                ),
            ],
        ),
    ]
