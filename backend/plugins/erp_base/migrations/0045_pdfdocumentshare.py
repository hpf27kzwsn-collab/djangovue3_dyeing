from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('erp_base', '0044_pdfprintsettings')]

    operations = [
        migrations.CreateModel(
            name='PdfDocumentShare',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('entry', models.CharField(max_length=128)),
                ('document_id', models.PositiveBigIntegerField()),
                ('token', models.CharField(max_length=64, unique=True)),
                ('expires_at', models.DateTimeField()),
                ('content', models.JSONField()),
            ],
            options={'constraints': [models.UniqueConstraint(fields=('entry', 'document_id'),
                                                            name='pdf_share_document_unique')]},
        ),
    ]
