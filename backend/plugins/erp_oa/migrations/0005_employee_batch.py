from django.db import migrations, models


def link_loans(apps, schema_editor):
    Payment = apps.get_model('erp_oa', 'OaPayment')
    Line = apps.get_model('erp_finance', 'VoucherLine')
    for payment in Payment.objects.filter(instance__template__finance_kind='loan'):
        payment.loan_line = Line.objects.get(voucher_id=payment.voucher_id, line_no=2)
        payment.save(update_fields=['loan_line'])


class Migration(migrations.Migration):
    dependencies = [('erp_oa', '0004_travel')]
    operations = [
        migrations.AlterField(model_name='oapayment', name='voucher',
            field=models.ForeignKey(to='erp_finance.voucher', on_delete=models.PROTECT, related_name='oa_payments')),
        migrations.AddField(model_name='oapayment', name='batch_no', field=models.CharField(blank=True, max_length=80)),
        migrations.AddField(model_name='oapayment', name='loan_line',
            field=models.ForeignKey(to='erp_finance.voucherline', on_delete=models.PROTECT, blank=True, null=True)),
        migrations.RunPython(link_loans, migrations.RunPython.noop),
    ]
