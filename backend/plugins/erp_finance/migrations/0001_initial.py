import django.db.models.deletion
import uuid
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    initial = True

    dependencies = [
        ('system', '0022_retire_development_menus'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='AccountBook',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('description', models.CharField(blank=True, max_length=255, verbose_name='描述')),
                ('create_datetime', models.DateTimeField(auto_now_add=True, verbose_name='创建时间')),
                ('update_datetime', models.DateTimeField(auto_now=True, verbose_name='修改时间')),
                ('code', models.CharField(max_length=24, unique=True, verbose_name='账套代码')),
                ('name', models.CharField(max_length=80, verbose_name='名称')),
                ('currency', models.CharField(default='CNY', max_length=3, verbose_name='本位币')),
                ('creator', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to=settings.AUTH_USER_MODEL, verbose_name='创建人')),
                ('dept_belong', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to='system.dept', verbose_name='数据归属部门')),
                ('modifier', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to=settings.AUTH_USER_MODEL, verbose_name='修改人')),
            ],
            options={
                'verbose_name': '账套',
            },
        ),
        migrations.CreateModel(
            name='Account',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('description', models.CharField(blank=True, max_length=255, verbose_name='描述')),
                ('create_datetime', models.DateTimeField(auto_now_add=True, verbose_name='创建时间')),
                ('update_datetime', models.DateTimeField(auto_now=True, verbose_name='修改时间')),
                ('code', models.CharField(max_length=24, verbose_name='科目编码')),
                ('name', models.CharField(max_length=128, verbose_name='科目名称')),
                ('direction', models.CharField(choices=[('D', '借'), ('C', '贷')], max_length=1, verbose_name='余额方向')),
                ('enabled', models.BooleanField(default=True, verbose_name='启用')),
                ('is_cash', models.BooleanField(default=False, verbose_name='现金')),
                ('is_bank', models.BooleanField(default=False, verbose_name='银行')),
                ('is_quantity', models.BooleanField(default=False, verbose_name='数量核算')),
                ('unit', models.CharField(blank=True, max_length=16, verbose_name='计量单位')),
                ('aux_category_ids', models.JSONField(blank=True, default=list, verbose_name='必填核算类别')),
                ('creator', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to=settings.AUTH_USER_MODEL, verbose_name='创建人')),
                ('dept_belong', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to='system.dept', verbose_name='数据归属部门')),
                ('modifier', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to=settings.AUTH_USER_MODEL, verbose_name='修改人')),
                ('parent', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='children', to='erp_finance.account')),
                ('book', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='erp_finance.accountbook')),
            ],
            options={
                'verbose_name': '会计科目',
                'ordering': ['code'],
            },
        ),
        migrations.CreateModel(
            name='AccountingPeriod',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('description', models.CharField(blank=True, max_length=255, verbose_name='描述')),
                ('create_datetime', models.DateTimeField(auto_now_add=True, verbose_name='创建时间')),
                ('update_datetime', models.DateTimeField(auto_now=True, verbose_name='修改时间')),
                ('year', models.PositiveSmallIntegerField(verbose_name='年度')),
                ('month', models.PositiveSmallIntegerField(verbose_name='月份')),
                ('is_closed', models.BooleanField(default=False, verbose_name='已结账')),
                ('book', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='erp_finance.accountbook')),
                ('creator', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to=settings.AUTH_USER_MODEL, verbose_name='创建人')),
                ('dept_belong', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to='system.dept', verbose_name='数据归属部门')),
                ('modifier', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to=settings.AUTH_USER_MODEL, verbose_name='修改人')),
            ],
            options={
                'verbose_name': '会计期间',
            },
        ),
        migrations.CreateModel(
            name='AccountPeriodBalance',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('description', models.CharField(blank=True, max_length=255, verbose_name='描述')),
                ('create_datetime', models.DateTimeField(auto_now_add=True, verbose_name='创建时间')),
                ('update_datetime', models.DateTimeField(auto_now=True, verbose_name='修改时间')),
                ('currency', models.CharField(max_length=3)),
                ('aux_key', models.CharField(blank=True, max_length=200)),
                ('debit', models.DecimalField(decimal_places=2, default=0, max_digits=18)),
                ('credit', models.DecimalField(decimal_places=2, default=0, max_digits=18)),
                ('debit_quantity', models.DecimalField(decimal_places=6, default=0, max_digits=18)),
                ('credit_quantity', models.DecimalField(decimal_places=6, default=0, max_digits=18)),
                ('account', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='erp_finance.account')),
                ('book', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='erp_finance.accountbook')),
                ('creator', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to=settings.AUTH_USER_MODEL, verbose_name='创建人')),
                ('dept_belong', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to='system.dept', verbose_name='数据归属部门')),
                ('modifier', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to=settings.AUTH_USER_MODEL, verbose_name='修改人')),
                ('period', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='erp_finance.accountingperiod')),
            ],
            options={
                'verbose_name': '科目期间发生额',
            },
        ),
        migrations.CreateModel(
            name='AuxCategory',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('description', models.CharField(blank=True, max_length=255, verbose_name='描述')),
                ('create_datetime', models.DateTimeField(auto_now_add=True, verbose_name='创建时间')),
                ('update_datetime', models.DateTimeField(auto_now=True, verbose_name='修改时间')),
                ('code', models.SlugField(max_length=24, verbose_name='编码')),
                ('name', models.CharField(max_length=64, verbose_name='名称')),
                ('book', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='erp_finance.accountbook')),
                ('creator', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to=settings.AUTH_USER_MODEL, verbose_name='创建人')),
                ('dept_belong', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to='system.dept', verbose_name='数据归属部门')),
                ('modifier', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to=settings.AUTH_USER_MODEL, verbose_name='修改人')),
            ],
            options={
                'verbose_name': '核算类别',
            },
        ),
        migrations.CreateModel(
            name='AuxItem',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('description', models.CharField(blank=True, max_length=255, verbose_name='描述')),
                ('create_datetime', models.DateTimeField(auto_now_add=True, verbose_name='创建时间')),
                ('update_datetime', models.DateTimeField(auto_now=True, verbose_name='修改时间')),
                ('code', models.CharField(max_length=40, verbose_name='编码')),
                ('name', models.CharField(max_length=100, verbose_name='名称')),
                ('enabled', models.BooleanField(default=True, verbose_name='启用')),
                ('category', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='erp_finance.auxcategory')),
                ('creator', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to=settings.AUTH_USER_MODEL, verbose_name='创建人')),
                ('dept_belong', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to='system.dept', verbose_name='数据归属部门')),
                ('modifier', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to=settings.AUTH_USER_MODEL, verbose_name='修改人')),
            ],
            options={
                'verbose_name': '核算项目',
            },
        ),
        migrations.CreateModel(
            name='Voucher',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('description', models.CharField(blank=True, max_length=255, verbose_name='描述')),
                ('create_datetime', models.DateTimeField(auto_now_add=True, verbose_name='创建时间')),
                ('update_datetime', models.DateTimeField(auto_now=True, verbose_name='修改时间')),
                ('draft_no', models.UUIDField(default=uuid.uuid4, editable=False, unique=True)),
                ('voucher_no', models.PositiveIntegerField(blank=True, null=True, verbose_name='正式凭证号')),
                ('voucher_date', models.DateField(verbose_name='凭证日期')),
                ('summary', models.CharField(max_length=255, verbose_name='摘要')),
                ('attachment_count', models.PositiveIntegerField(default=0, verbose_name='附件数')),
                ('status', models.CharField(choices=[('draft', '草稿'), ('audited', '已审核'), ('posted', '已过账')], default='draft', max_length=8, verbose_name='状态')),
                ('voided_at', models.DateTimeField(blank=True, null=True, verbose_name='作废时间')),
                ('audited_at', models.DateTimeField(blank=True, null=True)),
                ('posted_at', models.DateTimeField(blank=True, null=True)),
                ('is_readonly_source', models.BooleanField(default=False, verbose_name='业务生成只读')),
                ('is_closing_pnl', models.BooleanField(default=False, verbose_name='损益结转')),
                ('correction', models.CharField(blank=True, choices=[('red', '红字冲销'), ('supplement', '补充凭证')], max_length=10)),
                ('auditor', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='+', to=settings.AUTH_USER_MODEL)),
                ('book', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='erp_finance.accountbook')),
                ('creator', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to=settings.AUTH_USER_MODEL, verbose_name='创建人')),
                ('dept_belong', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to='system.dept', verbose_name='数据归属部门')),
                ('modifier', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to=settings.AUTH_USER_MODEL, verbose_name='修改人')),
                ('period', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='erp_finance.accountingperiod')),
                ('poster', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='+', to=settings.AUTH_USER_MODEL)),
                ('reversed_from', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='corrections', to='erp_finance.voucher')),
            ],
            options={
                'verbose_name': '凭证',
            },
        ),
        migrations.CreateModel(
            name='VoucherLine',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('description', models.CharField(blank=True, max_length=255, verbose_name='描述')),
                ('create_datetime', models.DateTimeField(auto_now_add=True, verbose_name='创建时间')),
                ('update_datetime', models.DateTimeField(auto_now=True, verbose_name='修改时间')),
                ('line_no', models.PositiveIntegerField(verbose_name='行号')),
                ('summary', models.CharField(max_length=255, verbose_name='分录摘要')),
                ('debit', models.DecimalField(decimal_places=2, default=0, max_digits=18, verbose_name='借方')),
                ('credit', models.DecimalField(decimal_places=2, default=0, max_digits=18, verbose_name='贷方')),
                ('currency', models.CharField(max_length=3, verbose_name='币别')),
                ('original_amount', models.DecimalField(decimal_places=2, max_digits=18, verbose_name='原币金额')),
                ('exchange_rate', models.DecimalField(decimal_places=6, default=1, max_digits=18, verbose_name='汇率')),
                ('quantity', models.DecimalField(decimal_places=6, default=0, max_digits=18, verbose_name='数量')),
                ('unit', models.CharField(blank=True, max_length=16, verbose_name='计量单位')),
                ('unit_price', models.DecimalField(blank=True, decimal_places=6, max_digits=18, null=True, verbose_name='单价')),
                ('aux_key', models.CharField(blank=True, max_length=200, verbose_name='核算组合')),
                ('account', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='erp_finance.account')),
                ('creator', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to=settings.AUTH_USER_MODEL, verbose_name='创建人')),
                ('dept_belong', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to='system.dept', verbose_name='数据归属部门')),
                ('modifier', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to=settings.AUTH_USER_MODEL, verbose_name='修改人')),
                ('voucher', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='lines', to='erp_finance.voucher')),
            ],
            options={
                'verbose_name': '凭证分录',
                'ordering': ['line_no'],
            },
        ),
        migrations.CreateModel(
            name='VoucherLineAux',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('description', models.CharField(blank=True, max_length=255, verbose_name='描述')),
                ('create_datetime', models.DateTimeField(auto_now_add=True, verbose_name='创建时间')),
                ('update_datetime', models.DateTimeField(auto_now=True, verbose_name='修改时间')),
                ('code', models.CharField(max_length=40)),
                ('name', models.CharField(max_length=100)),
                ('category', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='erp_finance.auxcategory')),
                ('creator', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to=settings.AUTH_USER_MODEL, verbose_name='创建人')),
                ('dept_belong', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to='system.dept', verbose_name='数据归属部门')),
                ('item', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='erp_finance.auxitem')),
                ('line', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='aux_links', to='erp_finance.voucherline')),
                ('modifier', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to=settings.AUTH_USER_MODEL, verbose_name='修改人')),
            ],
            options={
                'verbose_name': '分录核算项目',
            },
        ),
        migrations.CreateModel(
            name='VoucherWord',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('description', models.CharField(blank=True, max_length=255, verbose_name='描述')),
                ('create_datetime', models.DateTimeField(auto_now_add=True, verbose_name='创建时间')),
                ('update_datetime', models.DateTimeField(auto_now=True, verbose_name='修改时间')),
                ('name', models.CharField(max_length=12, verbose_name='凭证字')),
                ('book', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='erp_finance.accountbook')),
                ('creator', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to=settings.AUTH_USER_MODEL, verbose_name='创建人')),
                ('dept_belong', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to='system.dept', verbose_name='数据归属部门')),
                ('modifier', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to=settings.AUTH_USER_MODEL, verbose_name='修改人')),
            ],
            options={
                'verbose_name': '凭证字',
            },
        ),
        migrations.AddField(
            model_name='voucher',
            name='voucher_word',
            field=models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='erp_finance.voucherword'),
        ),
        migrations.AddConstraint(
            model_name='account',
            constraint=models.UniqueConstraint(fields=('book', 'code'), name='fin_account_key'),
        ),
        migrations.AddConstraint(
            model_name='accountingperiod',
            constraint=models.UniqueConstraint(fields=('book', 'year', 'month'), name='fin_period_key'),
        ),
        migrations.AddConstraint(
            model_name='accountingperiod',
            constraint=models.CheckConstraint(condition=models.Q(('month__gte', 1), ('month__lte', 12), ('year__gte', 1), ('year__lte', 9999)), name='fin_period_calendar'),
        ),
        migrations.AddConstraint(
            model_name='accountperiodbalance',
            constraint=models.UniqueConstraint(fields=('book', 'period', 'account', 'currency', 'aux_key'), name='fin_balance_key'),
        ),
        migrations.AddConstraint(
            model_name='auxcategory',
            constraint=models.UniqueConstraint(fields=('book', 'code'), name='fin_aux_category_key'),
        ),
        migrations.AddConstraint(
            model_name='auxitem',
            constraint=models.UniqueConstraint(fields=('category', 'code'), name='fin_aux_item_key'),
        ),
        migrations.AddConstraint(
            model_name='voucherline',
            constraint=models.UniqueConstraint(fields=('voucher', 'line_no'), name='fin_voucher_line_no'),
        ),
        migrations.AddConstraint(
            model_name='voucherline',
            constraint=models.CheckConstraint(condition=models.Q(models.Q(('debit', 0), models.Q(('credit', 0), _negated=True)), models.Q(('credit', 0), models.Q(('debit', 0), _negated=True)), _connector='OR'), name='fin_line_one_side'),
        ),
        migrations.AddConstraint(
            model_name='voucherlineaux',
            constraint=models.UniqueConstraint(fields=('line', 'category'), name='fin_line_aux_category'),
        ),
        migrations.AddConstraint(
            model_name='voucherword',
            constraint=models.UniqueConstraint(fields=('book', 'name'), name='fin_word_key'),
        ),
        migrations.AddIndex(
            model_name='voucher',
            index=models.Index(fields=['book', 'period', 'status'], name='fin_voucher_period_status'),
        ),
        migrations.AddIndex(
            model_name='voucher',
            index=models.Index(fields=['book', 'voucher_date'], name='fin_voucher_date'),
        ),
        migrations.AddConstraint(
            model_name='voucher',
            constraint=models.UniqueConstraint(condition=models.Q(('voucher_no__isnull', False)), fields=('book', 'period', 'voucher_word', 'voucher_no'), name='fin_voucher_number'),
        ),
        migrations.AddConstraint(
            model_name='voucher',
            constraint=models.UniqueConstraint(condition=models.Q(('correction', 'red'), ('voided_at__isnull', True)), fields=('reversed_from',), name='fin_one_active_red'),
        ),
        migrations.AddConstraint(
            model_name='voucher',
            constraint=models.CheckConstraint(condition=models.Q(('status__in', ['draft', 'audited', 'posted'])), name='fin_voucher_status'),
        ),
    ]
