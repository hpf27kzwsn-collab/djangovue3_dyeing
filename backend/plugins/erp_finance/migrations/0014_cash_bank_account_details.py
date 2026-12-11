from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('erp_finance', '0013_material_accounting_rules')]

    operations = [
        migrations.AddField(
            model_name='cashbankaccount',
            name='bank_account_number',
            field=models.CharField('实际银行账号', max_length=64, blank=True, null=True),
        ),
        migrations.AddField(
            model_name='cashbankaccount',
            name='bank_name',
            field=models.CharField('开户行', max_length=160, blank=True),
        ),
        migrations.AddField(
            model_name='cashbankaccount',
            name='bank_account_holder',
            field=models.CharField('户名', max_length=160, blank=True),
        ),
        migrations.AddConstraint(
            model_name='cashbankaccount',
            constraint=models.UniqueConstraint(
                fields=['book', 'bank_account_number'],
                condition=models.Q(bank_account_number__isnull=False),
                name='fin_cash_bank_number',
            ),
        ),
    ]
