import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('erp_finance', '0004_cashbankaccount_cashbankjournal_and_more'),
        ('system', '0022_retire_development_menus'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name='accountbook',
            name='opening_date',
            field=models.DateField(blank=True, null=True, verbose_name='启用日期'),
        ),
        migrations.AddField(
            model_name='voucher',
            name='is_opening',
            field=models.BooleanField(default=False, verbose_name='期初导入'),
        ),
        migrations.AddField(
            model_name='vouchergenerationlog',
            name='material',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, to='erp_finance.auxitem'),
        ),
        migrations.CreateModel(
            name='InventoryCostPeriod',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('description', models.CharField(blank=True, max_length=255, verbose_name='描述')),
                ('create_datetime', models.DateTimeField(auto_now_add=True, verbose_name='创建时间')),
                ('update_datetime', models.DateTimeField(auto_now=True, verbose_name='修改时间')),
                ('available_quantity', models.DecimalField(decimal_places=6, max_digits=18)),
                ('available_amount', models.DecimalField(decimal_places=2, max_digits=18)),
                ('unit_price', models.DecimalField(decimal_places=6, max_digits=18)),
                ('issue_quantity', models.DecimalField(decimal_places=6, max_digits=18)),
                ('issue_amount', models.DecimalField(decimal_places=2, max_digits=18)),
                ('account', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='erp_finance.account')),
                ('creator', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to=settings.AUTH_USER_MODEL, verbose_name='创建人')),
                ('dept_belong', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to='system.dept', verbose_name='数据归属部门')),
                ('material', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='erp_finance.auxitem')),
                ('modifier', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to=settings.AUTH_USER_MODEL, verbose_name='修改人')),
                ('period', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='erp_finance.accountingperiod')),
                ('voucher', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='erp_finance.voucher')),
            ],
            options={
                'verbose_name': '材料期间计价',
                'constraints': [models.UniqueConstraint(fields=('period', 'account', 'material'), name='fin_inventory_cost_key')],
            },
        ),
    ]
