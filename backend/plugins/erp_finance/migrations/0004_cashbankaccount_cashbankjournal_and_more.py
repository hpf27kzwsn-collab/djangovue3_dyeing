import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('erp_finance', '0003_voucherrule_vouchergenerationlog_voucherruleline_and_more'),
        ('system', '0022_retire_development_menus'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='CashBankAccount',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('description', models.CharField(blank=True, max_length=255, verbose_name='描述')),
                ('create_datetime', models.DateTimeField(auto_now_add=True, verbose_name='创建时间')),
                ('update_datetime', models.DateTimeField(auto_now=True, verbose_name='修改时间')),
                ('code', models.CharField(max_length=24, verbose_name='资金账户编码')),
                ('name', models.CharField(max_length=80, verbose_name='资金账户名称')),
                ('account', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='erp_finance.account')),
                ('bank_item', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, to='erp_finance.auxitem')),
                ('book', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='erp_finance.accountbook')),
                ('creator', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to=settings.AUTH_USER_MODEL, verbose_name='创建人')),
                ('dept_belong', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to='system.dept', verbose_name='数据归属部门')),
                ('modifier', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to=settings.AUTH_USER_MODEL, verbose_name='修改人')),
            ],
            options={
                'verbose_name': '资金账户',
            },
        ),
        migrations.CreateModel(
            name='CashBankJournal',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('description', models.CharField(blank=True, max_length=255, verbose_name='描述')),
                ('create_datetime', models.DateTimeField(auto_now_add=True, verbose_name='创建时间')),
                ('update_datetime', models.DateTimeField(auto_now=True, verbose_name='修改时间')),
                ('entry_date', models.DateField(verbose_name='记账日期')),
                ('document_no', models.CharField(blank=True, max_length=80, verbose_name='单据编号')),
                ('summary', models.CharField(max_length=255, verbose_name='摘要')),
                ('debit', models.DecimalField(decimal_places=2, default=0, max_digits=18, verbose_name='借方金额')),
                ('credit', models.DecimalField(decimal_places=2, default=0, max_digits=18, verbose_name='贷方金额')),
                ('origin', models.CharField(choices=[('manual', '手工登账'), ('ledger', '总账引入')], default='manual', max_length=8, verbose_name='数据来源')),
                ('cash_account', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='entries', to='erp_finance.cashbankaccount')),
                ('creator', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to=settings.AUTH_USER_MODEL, verbose_name='创建人')),
                ('dept_belong', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to='system.dept', verbose_name='数据归属部门')),
                ('modifier', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to=settings.AUTH_USER_MODEL, verbose_name='修改人')),
                ('voucher_line', models.OneToOneField(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='cash_journal', to='erp_finance.voucherline')),
            ],
            options={
                'verbose_name': '资金日记账',
            },
        ),
        migrations.AddConstraint(
            model_name='cashbankaccount',
            constraint=models.UniqueConstraint(fields=('book', 'code'), name='fin_cash_account_code'),
        ),
        migrations.AddConstraint(
            model_name='cashbankaccount',
            constraint=models.UniqueConstraint(condition=models.Q(('bank_item__isnull', True)), fields=('book', 'account'), name='fin_cash_account_default'),
        ),
        migrations.AddConstraint(
            model_name='cashbankaccount',
            constraint=models.UniqueConstraint(condition=models.Q(('bank_item__isnull', False)), fields=('book', 'account', 'bank_item'), name='fin_cash_account_item'),
        ),
        migrations.AddIndex(
            model_name='cashbankjournal',
            index=models.Index(fields=['cash_account', 'entry_date', 'id'], name='fin_cash_entry_date'),
        ),
        migrations.AddConstraint(
            model_name='cashbankjournal',
            constraint=models.CheckConstraint(condition=models.Q(models.Q(('debit', 0), models.Q(('credit', 0), _negated=True)), models.Q(('credit', 0), models.Q(('debit', 0), _negated=True)), _connector='OR'), name='fin_cash_one_side'),
        ),
    ]
