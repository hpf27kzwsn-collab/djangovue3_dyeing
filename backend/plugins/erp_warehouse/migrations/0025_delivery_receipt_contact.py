from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [('erp_warehouse', '0024_standardize_business_output_captions')]

    operations = [
        migrations.AddField(
            model_name='sourcedyeprodout', name='receipt_contact',
            field=models.ForeignKey('erp_base.sourcedyepcustlinker', verbose_name='选择收货联系人',
                                    blank=True, null=True, related_name='+', on_delete=django.db.models.deletion.SET_NULL),
        ),
        migrations.AddField(
            model_name='sourcedyeprodout', name='receipt_contact_name',
            field=models.CharField('收货联系人', max_length=60, blank=True, editable=False, default=''),
            preserve_default=False,
        ),
        migrations.AddField(
            model_name='sourcedyeprodout', name='receipt_mobile',
            field=models.CharField('收货手机', max_length=15, blank=True, editable=False, default=''),
            preserve_default=False,
        ),
    ]
