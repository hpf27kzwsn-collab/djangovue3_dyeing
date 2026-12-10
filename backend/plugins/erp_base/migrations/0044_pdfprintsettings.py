from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('erp_base', '0040_business_dropdown_title')]

    operations = [
        migrations.CreateModel(
            name='PdfPrintSettings',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('entry', models.CharField(max_length=128, unique=True)),
                ('settings', models.JSONField(default=dict)),
            ],
        ),
    ]
