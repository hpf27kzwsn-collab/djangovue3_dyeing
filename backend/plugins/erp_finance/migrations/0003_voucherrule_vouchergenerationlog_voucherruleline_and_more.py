import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('erp_finance', '0002_voucher_integrity'),
        ('system', '0022_retire_development_menus'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='VoucherRule',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('description', models.CharField(blank=True, max_length=255, verbose_name='描述')),
                ('create_datetime', models.DateTimeField(auto_now_add=True, verbose_name='创建时间')),
                ('update_datetime', models.DateTimeField(auto_now=True, verbose_name='修改时间')),
                ('code', models.SlugField(max_length=40)),
                ('name', models.CharField(max_length=64)),
                ('enabled', models.BooleanField(default=True)),
                ('book', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='erp_finance.accountbook')),
                ('creator', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to=settings.AUTH_USER_MODEL, verbose_name='创建人')),
                ('dept_belong', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to='system.dept', verbose_name='数据归属部门')),
                ('modifier', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to=settings.AUTH_USER_MODEL, verbose_name='修改人')),
            ],
            options={
                'verbose_name': '生成凭证规则',
            },
        ),
        migrations.CreateModel(
            name='VoucherGenerationLog',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('description', models.CharField(blank=True, max_length=255, verbose_name='描述')),
                ('create_datetime', models.DateTimeField(auto_now_add=True, verbose_name='创建时间')),
                ('update_datetime', models.DateTimeField(auto_now=True, verbose_name='修改时间')),
                ('source_model', models.CharField(blank=True, max_length=100)),
                ('source_pk', models.PositiveBigIntegerField(null=True)),
                ('source_line_pk', models.PositiveBigIntegerField(null=True)),
                ('source_number', models.CharField(blank=True, max_length=80)),
                ('business_reference', models.CharField(max_length=100)),
                ('idempotency_key', models.CharField(max_length=255)),
                ('is_active', models.BooleanField(default=True)),
                ('allocated_amount', models.DecimalField(decimal_places=2, max_digits=18)),
                ('allocated_quantity', models.DecimalField(decimal_places=6, default=0, max_digits=18)),
                ('estimate_cleared', models.DecimalField(decimal_places=2, default=0, max_digits=18)),
                ('advance_amount', models.DecimalField(decimal_places=2, default=0, max_digits=18)),
                ('partner', models.CharField(blank=True, max_length=40)),
                ('source_values', models.JSONField(blank=True, default=dict)),
                ('advance', models.ForeignKey(null=True, on_delete=django.db.models.deletion.PROTECT, related_name='advance_uses', to='erp_finance.vouchergenerationlog')),
                ('creator', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to=settings.AUTH_USER_MODEL, verbose_name='创建人')),
                ('dept_belong', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to='system.dept', verbose_name='数据归属部门')),
                ('matched', models.ForeignKey(null=True, on_delete=django.db.models.deletion.PROTECT, related_name='allocations', to='erp_finance.vouchergenerationlog')),
                ('modifier', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to=settings.AUTH_USER_MODEL, verbose_name='修改人')),
                ('voucher', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='generation_rows', to='erp_finance.voucher')),
                ('rule', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='erp_finance.voucherrule')),
            ],
            options={
                'verbose_name': '凭证生成关联',
            },
        ),
        migrations.CreateModel(
            name='VoucherRuleLine',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('description', models.CharField(blank=True, max_length=255, verbose_name='描述')),
                ('create_datetime', models.DateTimeField(auto_now_add=True, verbose_name='创建时间')),
                ('update_datetime', models.DateTimeField(auto_now=True, verbose_name='修改时间')),
                ('component', models.CharField(max_length=32)),
                ('side', models.CharField(choices=[('D', '借'), ('C', '贷')], max_length=1)),
                ('with_auxiliary', models.BooleanField(default=False)),
                ('with_quantity', models.BooleanField(default=False)),
                ('account', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='erp_finance.account')),
                ('creator', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to=settings.AUTH_USER_MODEL, verbose_name='创建人')),
                ('dept_belong', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to='system.dept', verbose_name='数据归属部门')),
                ('modifier', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to=settings.AUTH_USER_MODEL, verbose_name='修改人')),
                ('rule', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='lines', to='erp_finance.voucherrule')),
            ],
            options={
                'verbose_name': '生成凭证规则分录',
                'ordering': ['id'],
            },
        ),
        migrations.AddConstraint(
            model_name='voucherrule',
            constraint=models.UniqueConstraint(fields=('book', 'code'), name='fin_rule_code'),
        ),
        migrations.AddIndex(
            model_name='vouchergenerationlog',
            index=models.Index(condition=models.Q(('is_active', True)), fields=['source_model', 'source_pk'], name='fin_active_source_idx'),
        ),
        migrations.AddConstraint(
            model_name='vouchergenerationlog',
            constraint=models.UniqueConstraint(condition=models.Q(('is_active', True)), fields=('idempotency_key',), name='fin_active_generation_key'),
        ),
    ]
