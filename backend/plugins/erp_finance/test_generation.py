from datetime import date, datetime, timezone
from decimal import Decimal

from django.apps import apps
from django.contrib.auth import get_user_model
from django.db.models import Max
from django.test import TestCase
from rest_framework.test import APIClient

from plugins.erp_base.source_context import SourceDocumentContext
from system.models import Menu, MenuButton, Role, RoleMenuButtonPermission

from .initialize import load
from .material_items import ARCHIVE_FIELDS, RULE_ARCHIVES
from .models import Account, AccountingPeriod, AuxCategory, AuxItem, CashBankAccount, VoucherGenerationLog
from .source_adapters import SOURCES
from .tests import DAY, ROOT, finance_access, master


class FinanceFixtures:
    client_class = APIClient
    source_day = datetime(2026, 1, 10, tzinfo=timezone.utc)

    @classmethod
    def setUpTestData(cls):
        load()
        cls.book, cls.period, cls.word = master()
        user = get_user_model()
        cls.maker = user.objects.create(username='finance_test_generate', is_superuser=True)
        cls.reviewer = user.objects.create(username='finance_test_generate_review', is_superuser=True)
        cls.customer = cls.partner('customer', 'T2CU')
        cls.supplier = cls.partner('supplier', 'T2SU')

    @classmethod
    def partner(cls, family, code):
        return AuxItem.objects.create(category=AuxCategory.objects.get(book=cls.book, code=family),
                                      code=code, name=code)

    def call(self, path, data=None, method='post', status=200, user=None):
        self.client.force_authenticate(user or self.maker)
        reply = getattr(self.client, method)(ROOT + path, data, format='json')
        self.assertEqual(reply.status_code, status, reply.data)
        return reply.data['data']

    def item(self, partner, reference, **values):
        return {'partner_item': partner.pk, 'reference': reference, **values}

    def generate(self, code, items, *, status=200, group='per_doc', period=None, day=DAY, user=None):
        return self.call('generate-vouchers/', {
            'rule': code, 'period': (period or self.period).pk, 'voucher_word': self.word.pk,
            'voucher_date': day.isoformat(), 'group_by': group, 'items': items,
        }, status=status, user=user)

    def post(self, voucher):
        for action in ('audit', 'post'):
            self.call(f'vouchers/{voucher["id"]}/{action}/', {}, user=self.reviewer)
        return VoucherGenerationLog.objects.get(voucher_id=voucher['id'], matched__isnull=True)

    def head(self, code, number, *, partner=None, **fields):
        spec = SOURCES[code]
        model = apps.get_model(spec.head)
        if 'RightStatus' in model.SOURCE_FIELDS:
            fields.setdefault('old_right_status', 10)
        party = partner or self.customer
        return model.objects.create(
            old_sheet_no=number, old_sheet_series=number, old_sheet_date=self.source_day,
            **{spec.partner: party if isinstance(party, str) else party.code}, **fields,
        )

    def stock(self, code, head, **fields):
        spec = SOURCES[code]
        model = apps.get_model(spec.stock)
        next_book = (model.objects.aggregate(n=Max('old_book_no'))['n'] or 0) + 1
        model.objects.create(old_sheet_series=head.old_sheet_series, old_book_no=next_book,
                             old_book_kind=spec.kinds[0], **fields)

    def delivery(self, number, **fields):
        head = self.head('delivery', number, old_sheet_kind=22, **fields)
        self.stock('delivery', head)
        return apps.get_model(SOURCES['delivery'].detail).objects.create(
            source_parent_1=head, old_sheet_series=number, old_weight_qty=Decimal('10'), old_amount=0,
        )

    def receipt_source(self, code, number, **fields):
        spec = SOURCES[code]
        model, material_field, name, *_ = ARCHIVE_FIELDS[RULE_ARCHIVES[code]]
        if material_field not in fields:
            fields[material_field] = {'stuff-in': 'TSTUFF', 'fabric-in': 'TGRAY', 'article-in': 'TARTICLE'}[code]
            AuxItem.objects.get_or_create(category=AuxCategory.objects.get(book=self.book, code='material'),
                                          code=fields[material_field], defaults={'name': fields[material_field]})
            stock_unit = {'stuff-in': {'old_stock_unit': 'K'}, 'fabric-in': {'old_stock_unit': 1},
                          'article-in': {'old_unit': '件'}}
            apps.get_model('erp_base', model).objects.get_or_create(
                **{material_field: fields[material_field]},
                defaults={name: fields[material_field], **stock_unit[code]},
            )
        extra = {'old_stock_unit': 1} if code == 'fabric-in' else {}
        head = self.head(code, number, partner=self.supplier, old_sheet_kind=spec.kinds[0], **extra)
        detail_field = 'old_rece_sheet_no' if code == 'fabric-in' else 'old_detail_no'
        stock_quantity = 'old_in_weight_qty' if code == 'fabric-in' else 'old_in_qty'
        fields.setdefault(detail_field, number + '-1')
        line = apps.get_model(spec.detail).objects.create(
            source_parent_1=head, old_sheet_series=number, old_amount=Decimal('1000.00'),
            **{spec.quantity: Decimal('100')}, **fields,
        )
        self.stock(code, head, old_detail_no=getattr(line, detail_field), **{stock_quantity: Decimal('100')})
        return line

    def totals(self, account, period=None):
        account = Account.objects.get(book=self.book, code=account)
        rows = self.call('reports/account-balances/', {'period': (period or self.period).pk, 'account': account.pk}, method='get')
        return rows['rows'][0]['closing']

class FinanceChainCase(FinanceFixtures, TestCase):
    pass


class GenerationTests(FinanceChainCase):
    def test_source_change_and_factory_return(self):
        row = self.delivery('T-20')
        returned = self.delivery('T-R', old_fact_id='F')
        body = self.item(self.customer, '签收确认', source_id=row.pk, net='100.00')
        self.generate('delivery', [self.item(self.customer, '返厂', source_id=returned.pk, net='100.00')], status=400)
        voucher = self.generate('delivery', [body])[0]
        pk = voucher['id']
        self.call(f'vouchers/{pk}/audit/', {}, user=self.reviewer)
        type(row).objects.filter(pk=row.pk).update(old_weight_qty=20)
        self.call(f'vouchers/{pk}/post/', {}, status=400, user=self.reviewer)
        self.call(f'vouchers/{pk}/withdraw-generation/', {'reason': '来源变更'}, status=400)
        self.call(f'vouchers/{pk}/unaudit/', {}, user=self.reviewer)
        self.call(f'vouchers/{pk}/withdraw-generation/', {'reason': '来源变更'})
        new = self.generate('delivery', [body])[0]
        self.assertNotEqual(new['id'], pk)

    def test_entry_and_draft_share_one_collection(self):
        from .generation import open_amount
        from .models import CashBankJournal

        self.book.auto_voucher = True
        self.book.save()
        bank = CashBankAccount.objects.get(book=self.book, code='1002')
        allocations = []
        for amount in (600, 400):
            number = 'SALE' + str(amount)
            row = self.delivery(number)
            target = self.post(self.generate('delivery', [self.item(
                self.customer, number, source_id=row.pk, net=amount, tax=0)])[0])
            allocations.append(dict(match=target.pk, amount=amount))
        params = dict(cash_account=bank.pk, targets='cash-receivable', partner_item=self.customer.pk)
        available = self.call('cash-journals/', params, method='get')
        self.assertEqual({a['open_amount'] for a in available}, {'600.00', '400.00'})
        journal = dict(cash_account=bank.pk, entry_date=DAY.isoformat(), debit=1200,
                       document_no='BANK-A', summary='合并收款')
        voucher = dict(purpose='sales_receipt', voucher_word=self.word.pk, partner=self.customer.pk,
                       allocations=allocations)
        clerk = get_user_model().objects.create(username='journal-only')
        finance_access(clerk, 'finance_cashbook:add-entry', cash=[bank.pk])
        self.call('cash-journals/', dict(journal, voucher=dict(voucher, advance=True)), status=403, user=clerk)
        self.call('cash-journals/', dict(journal, voucher=voucher), status=400)
        self.assertFalse(CashBankJournal.objects.filter(document_no='BANK-A').exists())
        voucher['advance'] = True
        data = dict(journal, voucher=voucher)
        entry = self.call('cash-journals/', data)
        self.assertTrue(entry['linked'])
        self.call('cash-journals/', data, status=400)
        self.generate('bank-receipt', [self.item(self.customer, 'bank-a', net=1200)], status=400)
        self.assertEqual(CashBankJournal.objects.filter(document_no='BANK-A').count(), 1)
        head = CashBankJournal.objects.get(pk=entry['id']).voucher_line.voucher
        advance = self.post({'id': head.pk})
        self.assertEqual(open_amount(advance), 200)
        self.call('cash-journals/', dict(journal, debit=0, credit=50, document_no='RF-A',
            voucher=dict(voucher, purpose='customer_refund', advance=False,
                         allocations=[dict(match=advance.pk, amount=50)])))
        self.assertEqual(open_amount(advance), 150)
        self.assertEqual(open_amount(advance, posted=True), 200)

    def test_default_dates_split_same_partner_and_preview(self):
        items = []
        for day in (11, 13):
            self.source_day = self.source_day.replace(day=day)
            line = self.delivery('DAY' + str(day))
            items.append(self.item(self.customer, line.old_sheet_series, source_id=line.pk, net=100, tax=0))
        data = dict(rule='delivery', period=self.period.pk, voucher_word=self.word.pk, voucher_date='2026-01-31',
                    group_by='by_partner', source_dates=True, items=items)
        expected = ['2026-01-11', '2026-01-13']
        preview = self.call('generate-vouchers/preview/', data)
        self.assertEqual([r['voucher_date'] for r in preview], expected)
        self.assertFalse(VoucherGenerationLog.objects.filter(voucher__book=self.book).exists())
        drafts = self.call('generate-vouchers/', data)
        self.assertEqual([r['voucher_date'] for r in drafts], expected)
        self.call('generate-vouchers/', data, status=400)

    def test_case_a_receipt_and_allowance(self):
        advance = self.post(self.generate('bank-receipt', [self.item(self.customer, 'TEST-ADV', net='300.00')])[0])
        # Actual cash/bank references share one identity regardless of a template switch.
        self.generate('cash-receipt', [self.item(self.customer, 'test-adv', net='300.00')], status=400)
        related = []
        for number, amount, tax in [('T-60', '600.00', '78.00'), ('T-40', '400.00', '52.00')]:
            row = self.delivery(number)
            related.append(self.post(self.generate('delivery', [
                self.item(self.customer, number, source_id=row.pk, net=amount, tax=tax),
            ])[0]))
        applied = self.generate('advance-apply', [self.item(
            self.customer, 'TEST-APPLY', net='300.00', advance=advance.pk, match=related[0].pk,
        )])[0]
        self.call(f'vouchers/{applied["id"]}/audit/', {}, user=self.reviewer)
        self.call(f'vouchers/{applied["id"]}/post/', {}, user=self.reviewer)
        receipt = self.generate('bank-receipt', [self.item(self.customer, 'TEST-RECEIPT', net='600.00', allocations=[
            {'match': related[0].pk, 'amount': '378.00'}, {'match': related[1].pk, 'amount': '222.00'},
        ])])[0]
        log = self.post(receipt)
        self.assertEqual(log.allocated_amount, Decimal('600.00'))
        self.assertEqual(self.totals('1122'), '230.00')
        self.assertEqual(self.totals('1002'), '900.00')
        self.assertEqual(self.totals('2204'), '0.00')
        bank = CashBankAccount.objects.get(book=self.book, code='1002')
        bank_filter = {'cash_account': bank.pk, 'period': self.period.pk}
        def balance_by_book():
            report = self.call('reports/cash-reconcile/', bank_filter, method='get')['rows']
            return [row['closing'] for row in report]
        self.assertEqual(balance_by_book(), ['0.00', '900.00', '-900.00'])
        self.assertEqual(self.call('cash-journals/import/', bank_filter)['created'], 2)
        self.assertEqual(balance_by_book(), ['900.00', '900.00', '0.00'])
        self.call(f'vouchers/{receipt["id"]}/unpost/', {'reason': '样单A验证'}, user=self.reviewer)
        self.assertEqual(balance_by_book(), ['300.00', '300.00', '0.00'])
        self.call(f'vouchers/{receipt["id"]}/post/', {}, user=self.reviewer)
        self.assertEqual(self.call('cash-journals/import/', bank_filter)['created'], 1)
        self.assertEqual(balance_by_book(), ['900.00', '900.00', '0.00'])
        lost = self.head('allowance', 'T-LOSS')
        next_period, _ = AccountingPeriod.objects.get_or_create(book=self.book, year=2026, month=2)
        adjusted = self.generate('allowance', [self.item(self.customer, 'LOSS-1', source_id=lost.pk,
                                                        match=related[1].pk, net='100.00', tax='13.00')],
                                 period=next_period, day=date(2026, 2, 15))[0]
        self.call(f'vouchers/{adjusted["id"]}/audit/', {}, user=self.reviewer)
        self.call(f'vouchers/{adjusted["id"]}/post/', {}, user=self.reviewer)
        self.assertEqual(self.totals('1122'), '230.00')
        self.assertEqual(self.totals('1122', next_period), '117.00')
        self.assertEqual(self.totals('1002', next_period), '900.00')
        jan = self.call('reports/income-statement-2019/', {'period': self.period.pk}, method='get')['rows']
        feb = self.call('reports/income-statement-2019/', {'period': next_period.pk}, method='get')['rows']
        self.assertEqual(jan[0]['current_amount'], '1000.00')
        self.assertEqual((feb[0]['current_amount'], feb[0]['prior_amount']), ('-100.00', '1000.00'))
        assets = self.call('reports/balance-sheet-2019/', {'period': next_period.pk}, method='get')
        self.assertTrue(assets['is_balanced'])
        self.assertEqual(next(row['asset_current'] for row in assets['rows'] if row['asset'] == '应收账款'), '117.00')
        self.generate('allowance', [self.item(self.customer, 'DIFFERENT', source_id=lost.pk,
                                              match=related[1].pk, net='10.00')], status=400)
        self.call(f'vouchers/{related[1].voucher_id}/unpost/', {'reason': '存在核销'}, status=400)

    def test_sales_invoice_only_posts_price_difference(self):
        from .generation import open_amount
        row = self.delivery('SALE-INV')
        source = self.post(self.generate('delivery', [self.item(
            self.customer, 'SALE-INV', source_id=row.pk, net=100, tax=13)])[0])
        for number, net, tax in [('SAME', 50, '6.50'), ('DIFF', 60, '7.80')]:
            invoice = self.call('invoices/', dict(direction='sale', partner=self.customer.pk,
                invoice_date='2026-01-31', number=number, net=net, tax=tax))
            result = self.call(f"invoices/{invoice['id']}/confirm/", dict(allocations=[
                dict(source=source.pk, quantity=5, unit='kg', net=net, tax=tax)]))
            self.assertEqual(len(result['vouchers']), int(number == 'DIFF'))
        self.assertEqual(open_amount(source), Decimal('124.30'))
        self.assertEqual(open_amount(source, posted=True), Decimal('113.00'))
        self.call(f"invoices/{invoice['id']}/void/", {})
        self.assertEqual(open_amount(source), Decimal('113.00'))

    def test_case_b_inventory_and_partial_invoice(self):
        row = self.receipt_source('stuff-in', 'T-STUFF')
        received = self.post(self.generate('stuff-in', [self.item(
            self.supplier, '已确认暂估', source_id=row.pk, unit='kg',
        )])[0])
        cost = Account.objects.get(book=self.book, code='140302')
        invoice = self.item(self.supplier, 'INV-01', match=received.pk, quantity='60', net='660.00',
                            tax='85.80', variance_account=cost.pk)
        registration = dict(direction='purchase', number='INV-01', partner=self.supplier.pk,
                            invoice_date=DAY.isoformat(), net='660', tax='85.80')
        self.call('invoices/', dict(registration, number='INV-REG'))
        self.generate('invoice', [dict(invoice, reference='inv-reg')], status=400)
        first = self.generate('invoice', [invoice])[0]
        self.call('invoices/', registration, status=400)
        self.call(f'vouchers/{first["id"]}/audit/', {}, user=self.reviewer)
        self.call(f'vouchers/{first["id"]}/post/', {}, user=self.reviewer)
        self.assertEqual(self.totals('220202'), '-400.00')
        self.assertEqual(self.totals('220201'), '-745.80')
        self.generate('invoice', [{**invoice, 'reference': 'INV-OVER', 'quantity': '41'}], status=400)
        # Phase 3验收只使用样单已给定的领用单价，不运行Phase 4的自动成本结转。
        issue = self.call('vouchers/', {
            'period': self.period.pk, 'voucher_word': self.word.pk, 'voucher_date': '2026-01-19',
            'summary': '样单B 领用50 kg', 'lines': [
                {'account': Account.objects.get(book=self.book, code='500101').pk, 'debit': '530.00'},
                {'account': cost.pk, 'credit': '530.00', 'quantity': '50', 'aux_items': [received.material_id]},
            ],
        })
        for action in ('audit', 'post'):
            self.call(f'vouchers/{issue["id"]}/{action}/', {}, user=self.reviewer)
        def stock_total(period):
            params = {'period': period.pk, 'account': cost.pk}
            return self.call('reports/quantity-ledger/', params, method='get')['rows'][0]
        jan = stock_total(self.period)
        self.assertEqual((float(jan['closing_quantity']), jan['closing']), (50.0, '530.00'))
        next_period, _ = AccountingPeriod.objects.get_or_create(book=self.book, year=2026, month=2)
        second = self.generate('invoice', [{**invoice, 'reference': 'INV-02', 'quantity': '40',
                                           'net': '440.00', 'tax': '57.20'}],
                              period=next_period, day=date(2026, 2, 12))[0]
        self.call(f'vouchers/{second["id"]}/audit/', {}, user=self.reviewer)
        self.call(f'vouchers/{second["id"]}/post/', {}, user=self.reviewer)
        self.assertEqual(self.totals('220202', next_period), '0.00')
        self.assertEqual(self.totals('220201', next_period), '-1243.00')
        feb = stock_total(next_period)
        self.assertEqual((float(feb['closing_quantity']), feb['closing']), (50.0, '570.00'))
        actual = self.call('reports/balance-sheet-2019/', {'period': next_period.pk}, method='get')
        self.assertTrue(actual['is_balanced'])
        self.call(f'vouchers/{second["id"]}/unpost/', {'reason': '样单B撤回余票'}, user=self.reviewer)
        after = stock_total(next_period)
        self.assertEqual((float(after['closing_quantity']), after['closing']), (50.0, '530.00'))
        self.assertEqual(self.totals('140302', next_period), '530.00')
        self.assertEqual(self.totals('220202', next_period), '-400.00')
        self.assertEqual(self.totals('220201', next_period), '-745.80')

    def test_article_own_fabric_and_external_work(self):
        row = self.receipt_source('article-in', 'T-ARTICLE')
        result = self.generate('article-in', [self.item(self.supplier, '到货确认', source_id=row.pk)])[0]
        self.assertTrue(result['is_readonly_source'])
        purchase = apps.get_model('erp_purchase.SourceDyeFabricPurMain').objects.create(
            old_sheet_series='T-PUR', old_sheet_no='T-PUR', old_supplier_id=self.supplier.code, old_right_status=10,
        )
        fabric = self.receipt_source('fabric-in', 'T-FAB', old_purchase_orders=purchase.old_sheet_no)
        self.assertTrue(self.generate('fabric-in', [
            self.item(self.supplier, '自购收货', source_id=fabric.pk, unit='kg'),
        ])[0]['is_readonly_source'])
        material = self.receipt_source('fabric-in', 'T-CUST', old_purchase_orders=purchase.old_sheet_no)
        type(material.source_parent_1).objects.filter(pk=material.source_parent_1_id).update(old_customer_id=self.customer.code)
        self.generate('fabric-in', [self.item(self.supplier, '客户来料', source_id=material.pk, unit='kg')], status=400)
        work = self.head('outwork', 'T-OUT', partner=self.supplier)
        body = self.item(self.supplier, '结算单', source_id=work.pk, net='50.00')
        self.generate('outwork', [body], status=400)
        SourceDocumentContext.objects.create(entity=work._meta.label, object_id=work.pk,
                                             entry_name='explicit_outwork_closure', effects={'outwork_closure': {'state': 'closed'}})
        self.assertTrue(self.generate('outwork', [body])[0]['is_readonly_source'])
        ordered_head = apps.get_model('erp_purchase.SourceDyePurMain').objects.create(
            old_sheet_series='T-P-GEN', old_supplier_id=self.supplier.code, old_right_status=10,
        )
        ordered = apps.get_model('erp_purchase.SourceDyePurDetail').objects.create(
            old_sheet_series='T-P-GEN', old_detail_no='T-P-LINE', source_parent_2=ordered_head,
        )
        received = self.receipt_source('fabric-in', 'T-GEN', old_purchase_orders=ordered.old_detail_no)
        self.assertTrue(self.generate('fabric-in', [
            self.item(self.supplier, '普通采购分批收货', source_id=received.pk, unit='kg'),
        ])[0]['is_readonly_source'])

    def test_outwork_cost_stays_with_its_job(self):
        from .inventory_inputs import production_expenses

        items = []
        for n in (1, 2):
            ref = f'OW{n}'
            work = self.head('outwork', ref, partner=self.supplier)
            closure = dict(state='closed', closed_at=self.source_day.isoformat(),
                settlement=dict(reference=ref, net=str(50*n), tax='0'),
                reconciliation=dict(sources=[dict(direction='receipt', source=dict(old_job_sheet_no=f'J{n}'))]))
            SourceDocumentContext.objects.create(entity=work._meta.label, object_id=work.pk,
                entry_name='explicit_outwork_closure', effects={'outwork_closure': closure})
            items.append(self.item(self.supplier, ref, source_id=work.pk, net=50*n, tax=0))
        pending = self.call('pending-documents/', dict(rule='outwork'), method='get')
        self.assertEqual(len(pending), 2)
        self.assertTrue(all(row['suggestion']['confirmed'] for row in pending))
        drafts = self.generate('outwork', items, group='by_partner')
        self.assertEqual(len(drafts), 2)
        for draft in drafts:
            self.post(draft)
        self.assertEqual({s.facts['job']: Decimal(s.facts['amount']) for s in production_expenses(self.period)},
                         {'J1': 50, 'J2': 100})

    def test_permissions_batch_and_claim_payment(self):
        source = self.delivery('T-BATCH-1')
        clerk = get_user_model().objects.create(username='phase2_clerk_scope')
        finance_access(clerk, 'finance_generation:generate')
        one = self.item(self.customer, '交付1', source_id=source.pk, net='75.00')
        self.generate('delivery', [one], status=403, user=clerk)
        role = Role.objects.create(key='phase2_fixture_source', name='测试源单只读')
        clerk.role.add(role)
        menu = Menu.objects.get(component_name='finance_generation')
        for resource in ('erp_warehouse_sourcedyeprodout', 'erp_warehouse_sourcedyeprodoutdetail'):
            button = MenuButton.objects.create(
                value='test-finance:' + resource, api='/api/system/' + resource + '/', menu=menu, method=0, name='查询源单',
            )
            RoleMenuButtonPermission.objects.create(role=role, menu_button=button, data_range=3)
        second = self.delivery('T-BATCH-2')
        two = self.item(self.customer, '交付2', source_id=second.pk, net='25.00')
        vouchers = self.generate('delivery', [one, two], group='by_partner', user=clerk)
        self.assertEqual(len(vouchers), 1)
        self.assertEqual(VoucherGenerationLog.objects.filter(voucher_id=vouchers[0]['id']).count(), 2)
        source = self.head('claim-payment', 'T-CLAIM')
        voucher = self.generate('claim-payment', [
            self.item(self.customer, '已确认实付', source_id=source.pk, net='20.00'),
        ])[0]
        self.post(voucher)
        self.assertEqual(self.totals('1002'), '-20.00')
        self.assertEqual(self.totals('6711'), '20.00')

    def test_release_after_full_red(self):
        row = self.delivery('T-RED')
        body = self.item(self.customer, '待冲销确认', source_id=row.pk, net='35.00')
        one = self.generate('delivery', [body])[0]
        self.post(one)
        pk = one['id']
        self.call(f'vouchers/{pk}/release-reversed-source/', {'reason': '未冲销'}, status=400)
        red = self.call(f'vouchers/{pk}/corrections/', {
            'period': self.period.pk, 'voucher_word': self.word.pk, 'voucher_date': DAY.isoformat(),
            'correction': 'red', 'summary': '全额冲销',
        })['id']
        for action in ('audit', 'post'):
            self.call(f'vouchers/{red}/{action}/', {}, user=self.reviewer)
        self.call(f'vouchers/{pk}/release-reversed-source/', {'reason': '全额冲销后批准重办'})
        self.call(f'vouchers/{red}/unpost/', {'reason': '已释放，不能恢复'}, status=400, user=self.reviewer)
        self.assertNotEqual(self.generate('delivery', [body])[0]['id'], pk)
