from decimal import Decimal

from . import generation, posting
from .models import (AuxItem, CashBankAccount, FinanceInvoice, StockSource,
                     VoucherGenerationLog, VoucherRule)
from .test_generation import FinanceChainCase
from .tests import DAY


class SelectionTests(FinanceChainCase):
    def setUp(self):
        self.bank = CashBankAccount.objects.get(book=self.book,code='1002')
        self.rule = VoucherRule.objects.get(book=self.book,code='invoice')
        self.voucher = self.make_draft()
        self.params = dict(targets='payable',partner_item=self.supplier.pk,cash_account=self.bank.pk,picker=1,open_only=1,page=1,limit=50)

    def make_draft(self):
        return posting.save_draft(self.book.pk,self.maker,{
            'period':self.period.pk,'voucher_word':self.word.pk,'voucher_date':DAY,'attachment_count':0,'summary':'选单测试',
            'lines':[{'account':self.bank.account_id,'debit':Decimal('680.00')},
                     {'account':self.bank.account_id,'credit':Decimal('680.00')}],
        })

    def payable(self, n, material=None):
        return VoucherGenerationLog(voucher=self.voucher, rule=self.rule, partner_item=self.supplier,
            source_number=f'RK{n:04}',business_reference=f'FP{n:04}',material=material,
            idempotency_key=f'picker-{n}',allocated_amount=Decimal('680') if n<55 else Decimal('0'))

    def test_search_before_paging_and_red(self):
        material = AuxItem.objects.create(category=self.book.auxcategory_set.get(code='material'),
            code='D-LOOKUP',name='分散蓝',source_archive='stuff')
        rows = VoucherGenerationLog.objects.bulk_create([self.payable(i,material if i==0 else None) for i in range(111)])
        args = dict(self.params,search='分散蓝',date_from=DAY.isoformat(),date_to=DAY.isoformat(),amount_min='680')
        result=self.call('cash-journals/',args,method='get')
        self.assertEqual([r['id'] for r in result],[rows[0].pk])
        self.assertEqual(result[0]['material_name'],'分散蓝')
        self.assertEqual(Decimal(result[0]['open_amount']),generation.open_amount(rows[0]))
        self.assertEqual(len(self.call('cash-journals/',dict(self.params,page=2),method='get')),5)
        selected=dict(self.params,selected_ids=f'{rows[0].pk},{rows[-1].pk}',open_only='false')
        verified=self.call('cash-journals/',selected,method='get')
        self.assertEqual({r['id']:r['selectable'] for r in verified},{rows[0].pk:True,rows[-1].pk:False})
        self.assertEqual(self.call('cash-journals/',dict(selected,partner_item=self.customer.pk),method='get'),[])
        red = self.make_draft()
        red.reversed_from = self.voucher
        red.correction = 'red'
        red.status = 'posted'
        red.save()
        self.assertEqual(self.call('cash-journals/',args,method='get'),[])

    def test_alias_paging_and_invoice(self):
        result=self.call('reference/',dict(options=1,aux=1,family='supplier',mode='dialog',search='T2SU'),method='get')
        self.assertIn(self.supplier.pk,[r['id'] for r in result['items']])
        invoice=FinanceInvoice.objects.create(book=self.book,partner=self.supplier,direction='purchase',
            invoice_date=DAY,number='LOOKUP-BLUE',invoice_code='CODE-A',currency='CNY',net=100,tax=13,status='confirmed')
        blue=self.call('invoices/',dict(page=1,blue=1,partner=self.supplier.pk,direction='purchase'),method='get')
        self.assertEqual(blue[0]['id'],invoice.pk)
        args=dict(page=1,blue=1,partner=self.supplier.pk,direction='purchase',search='CODE-A')
        self.assertEqual(self.call('invoices/',args,method='get')[0]['invoice_code'],'CODE-A')
        self.assertEqual(self.call('invoices/',dict(args,red_date='2000-01-01'),method='get'),[])
        self.assertEqual(Decimal(blue[0]['open_amount']),100)
        self.assertEqual(self.call('invoices/',dict(page=1,number=invoice.number),method='get')[0]['partner_name'],self.supplier.name)

    def test_stock_search_uses_override_and_returns_selected_version(self):
        invoice=FinanceInvoice.objects.create(book=self.book,partner=self.supplier,direction='purchase',
            invoice_date=DAY,number='LOOKUP-STOCK',currency='CNY',net=100,tax=13,status='pending')
        facts=dict(supplier=self.supplier.code,kind='purchase',owner='own',series='DEMO-STOCK',
                   material='D-1',quantity='8.500',stage='stuff',unit='kg',detail='A')
        row=StockSource.objects.create(period=self.period,key='DEMO-STOCK',day=DAY,facts=facts,
            inputs={'supplier':' '+self.supplier.code+' ','quantity':'5.000','detail':'LOOKUP-DETAIL'},version=6)
        params=dict(page=1,limit=10,receipts=invoice.pk,search='LOOKUP-DETAIL')
        result=self.call('invoices/',params,method='get')
        self.assertEqual([r['id'] for r in result],[row.pk])
        self.assertEqual(Decimal(result[0]['open_quantity']),5)
        self.assertEqual(result[0]['version'],6)
        self.assertEqual(self.call('invoices/',dict(params,quantity_min=6),method='get'),[])
        self.assertEqual(self.call('invoices/',dict(params,probe=1),method='get'),{'available':True})
        row.inputs={'supplier':'OTHER'}
        row.save()
        self.assertEqual(self.call('invoices/',params,method='get'),[])

    def test_direct_apply_refund_and_regenerated_history(self):
        from .models import Account
        self.book.auto_voucher=True
        self.book.save()
        account=Account.objects.get(book=self.book,code='220201')
        target=self.payable(15)
        target.allocated_amount=Decimal('1000')
        target.source_values={'finance_accounts':{'credit':account.pk},'finance_aux':{'credit':[self.supplier.pk]}}
        target.save()
        self.post({'id':self.voucher.pk})
        journal=dict(cash_account=self.bank.pk,entry_date=DAY.isoformat(),credit=1000,
                     document_no='HIST-A',summary='付货款')
        entry=self.call('cash-journals/',journal)
        path=f"cash-journals/{entry['id']}/"
        params=dict(voucher_word=self.word.pk,purpose='purchase_payment',partner=self.supplier.pk,advance=True)
        def history():
            return self.call('cash-journals/',dict(history=entry['id']),method='get')['groups']
        for amount in (500,550):
            self.call(path+'generate/',dict(params,allocations=[dict(match=target.pk,amount=amount)]))
            self.call(path+'withdraw/',dict(reason='复核历史'))
            self.assertEqual(history()[0]['status'],'已撤销')
        self.post(self.call(path+'generate/',dict(params,allocations=[dict(match=target.pk,amount=600)])))
        self.call(path+'prepay/',dict(reference='HIST-B',date=DAY.isoformat(),voucher_word=self.word.pk,
                                    allocations=[dict(match=target.pk,amount=250)]))
        self.call('cash-journals/',dict(journal,credit=0,debit=50,document_no='HIST-C',
            voucher=dict(purpose='supplier_refund',voucher_word=self.word.pk,partner=self.supplier.pk,
                         allocations=[dict(match=VoucherGenerationLog.objects.get(
                            idempotency_key=f"{self.book.pk}:cash-journal:{entry['id']}",is_active=True).pk,amount=50)])))
        current,second,first=history()
        self.assertEqual([Decimal(g['items'][0]['amount']) for g in (second,first)],[550,500])
        self.assertEqual((Decimal(current['advance']),Decimal(current['remaining'])),(400,100))
        self.assertCountEqual([(r['action'],Decimal(r['amount'])) for r in current['items']],
                              [('当次核销',600),('后续转抵',250),('退款',50)])

    def test_prepayment_recheck_refund_and_account_scope(self):
        from . import allocation_history
        from .models import CashBankJournal
        self.book.auto_voucher=True
        self.book.save()
        journal=dict(cash_account=self.bank.pk,entry_date=DAY.isoformat(),credit=300,
                     document_no='CHECK-ADV',summary='预付')
        entry=self.call('cash-journals/',journal)
        path=f"cash-journals/{entry['id']}/"
        payment=self.call(path+'generate/',dict(voucher_word=self.word.pk,
            purpose='purchase_payment',partner=self.supplier.pk,advance=True))
        main=self.post(payment)
        args=dict(self.params,targets='supplier-advance',selected_ids=main.pk)
        self.assertEqual(Decimal(self.call('cash-journals/',args,method='get')[0]['open_amount']),300)
        self.call('cash-journals/',dict(journal,credit=0,debit=120,document_no='CHECK-REFUND',
            voucher=dict(purpose='supplier_refund',voucher_word=self.word.pk,partner=self.supplier.pk,
                         allocations=[dict(match=main.pk,amount=120)])))
        self.assertEqual(Decimal(self.call('cash-journals/',args,method='get')[0]['open_amount']),180)
        record=CashBankJournal.objects.get(pk=entry['id'])
        self.assertEqual(allocation_history.prepayments([record]),{record.pk:'180.00'})
        group=allocation_history.history(self.book,entry=record,cash_ids={self.bank.pk})['groups'][0]
        self.assertEqual([item['action'] for item in group['items']],['退款'])
        self.assertEqual(allocation_history.history(self.book,entry=record,cash_ids=set())['groups'],[])
        main.source_values={**main.source_values,'cash_journal':-1}
        main.save()
        self.assertEqual(allocation_history.prepayments([record]),{})
        self.call(path+'prepay/',dict(reference='CHECK-STALE',date=DAY.isoformat(),voucher_word=self.word.pk,
                                    allocations=[dict(match=main.pk,amount=10)]),status=400)

    def test_collection_history_and_legacy_fields(self):
        self.book.auto_voucher=True
        self.book.save()
        row=self.delivery('LOOKUP-R')
        pending=self.call('pending-documents/',dict(rule='delivery',search=self.customer.name),method='get')
        self.assertIn(row.pk,[item['id'] for item in pending])
        log=self.generate('delivery',[self.item(self.customer,'LOOKUP-R',source_id=row.pk,net=400,tax=0)])[0]
        log=VoucherGenerationLog.objects.get(voucher_id=log['id'],matched__isnull=True)
        args=dict(cash_account=self.bank.pk,targets='cash-receivable',partner_item=self.customer.pk)
        legacy=self.call('cash-journals/',args,method='get')
        self.assertEqual(set(legacy[0]),{'id','source','reference','open_amount','voucher_date'})
        journal=dict(cash_account=self.bank.pk,entry_date=DAY.isoformat(),debit=400,document_no='LOOKUP-CASH',
            summary='收款',voucher=dict(purpose='sales_receipt',voucher_word=self.word.pk,partner=self.customer.pk,
            allocations=[dict(match=log.pk,amount=400)]))
        entry=self.call('cash-journals/',journal)
        history=self.call('cash-journals/',dict(history=entry['id']),method='get')
        self.assertEqual(len(history['groups']),1)
        item=history['groups'][0]['items'][0]
        self.assertEqual(Decimal(item['amount']),400)
        self.assertIn('LOOKUP-R',item['source'])
        self.assertEqual(self.call('cash-journals/',dict(args,picker=1,open_only=1),method='get'),[])
        from . import allocation_history
        from .models import CashBankJournal
        self.call(f"cash-journals/{entry['id']}/withdraw/",dict(reason='更换账户'))
        other=CashBankAccount.objects.filter(book=self.book).exclude(pk=self.bank.pk).first()
        self.call(f"cash-journals/{entry['id']}/",dict(cash_account=other.pk,entry_date=DAY.isoformat(),
                  debit=400,document_no='LOOKUP-CASH',summary='收款'),method='put')
        moved=CashBankJournal.objects.get(pk=entry['id'])
        self.assertIsNone(moved.partner_id)
        self.assertEqual(allocation_history.history(self.book,entry=moved,cash_ids={other.pk})['groups'],[])
        self.assertEqual(len(allocation_history.history(self.book,entry=moved,cash_ids={other.pk,self.bank.pk})['groups']),1)

    def test_monthly_purchase_and_cross_period_invoice_id_paths(self):
        from .models import FinanceInvoiceAllocation, InventoryCostLine, InventoryCostRun
        invoice=FinanceInvoice.objects.create(book=self.book,partner=self.supplier,direction='purchase',
            invoice_date=DAY,number='LOOKUP-UNIQUE',currency='CNY',net=100,tax=13,status='confirmed')
        stock=StockSource.objects.create(period=self.period,key='SEARCH-INVOICE',day=DAY,facts={})
        allocation=FinanceInvoiceAllocation.objects.create(invoice=invoice,stock_source=stock,unit='kg',
            quantity=10,net=100,tax=13)
        run=InventoryCostRun.objects.create(period=self.period,version=8181,fingerprint='picker')
        def add(index,purpose,**basis):
            line=InventoryCostLine.objects.create(run=run,key=str(index),group_key='picker',
                purpose=purpose,quantity=10,basis=basis)
            log=self.payable(index)
            log.inventory_line=line
            log.save()
            return log.pk
        first=add(1,'purchase',invoices=[[allocation.pk,'10',self.supplier.pk]])
        second=add(2,'settle',invoice=invoice.pk)
        add(3,'purchase',invoices=[[allocation.pk+1,'10',allocation.pk]])
        result=self.call('cash-journals/',dict(self.params,search=invoice.number),method='get')
        self.assertEqual([r['id'] for r in result],[second,first])
        self.assertTrue(all(r['invoice_nos']==[invoice.number] for r in result))
