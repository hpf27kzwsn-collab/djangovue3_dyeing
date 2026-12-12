from decimal import Decimal as D

from django.test import SimpleTestCase,TransactionTestCase,skipUnlessDBFeature
from .test_generation import FinanceFixtures
from plugins.erp_base.tests.test_phase_report_audit import at, create
from . import generation
from .inventory_costing import calculate
from .models import (AccountingPeriod, InventoryCostRun, StockSource, Voucher, VoucherGenerationLog)
from .test_period_end import PeriodChainCase


def fact(key,qty,value=None,kind='purchase',**extra):
    return dict(key=key,quantity=str(qty),amount=value,kind=kind,stage='stuff',material='A',unit='kg',
                owner='own',source=key,invoices=[],**extra)


class AmountTests(SimpleTestCase):
    def test_returns_overcompletion_and_customer(self):
        rows=[fact('P',100,1000),fact('R',80,None,'issue',job='J'),fact('B',80,None,'issue_return',job='J')]
        lines,closing,_=calculate(rows)
        self.assertEqual(sorted(D(x['amount']) for x in closing),[0,1000])
        complete = fact('C',5,None,'complete',job='J',completion_amount=1100)
        complete.update(stage='semi',material='B')
        customer = fact('X',100,5000)
        customer['owner']='customer'
        lines,closing,warnings=calculate(rows[:2]+[complete,customer])
        self.assertEqual(sorted(D(x['amount']) for x in closing),[-300,200,1100])
        self.assertIn('负在制',[w['message'] for w in warnings])

    def test_transfer_and_cycle(self):
        rows=[fact('P',10,150),fact('T',10,None,'transfer_out',transfer='T'),
              fact('U',10,None,'transfer_in',transfer='T')]
        _,closing,_=calculate(rows)
        self.assertEqual(D(closing[0]['amount']),150)
        fresh=[fact('P',10,150),fact('T',10,None,'transfer_out',transfer='T'),
               fact('U',10,None,'transfer_in',transfer='T',range='W2')]
        _,closing,_=calculate(fresh)
        self.assertEqual(sorted(D(x['amount']) for x in closing),[0,150])
        _,closing,warnings=calculate([fact('I',10,None,'issue',job='X'),fact('C',8,None,'complete',job='X')])
        self.assertTrue(warnings)
        self.assertEqual(sum(D(x['quantity']) for x in closing),-2)

    def test_prices_and_remainders(self):
        for method,amount in [('lot',500),('batch',600),('monthly',600)]:
            rows = [fact('P',100,1000,detail='A'),fact('B',100,1400,detail='B'),fact('C',50,None,'issue',origin='A')]
            for f in rows:
                f.update(method=method,lot='1')
            result,closing,_ = calculate(rows)
            self.assertEqual(next(r['amount'] for r in result if r['key']=='C'),amount)
        result,closing,_ = calculate([fact('P',3,'1'),*[fact(str(i),1,None,'sale') for i in range(3)]])
        self.assertEqual([r['amount'] for r in result[1:]],list(map(D,['0.33','0.34','0.33'])))
        self.assertEqual(closing[0]['amount'],'0.00')

    def test_unknown_and_negative(self):
        _,closing,_ = calculate([fact('P',100,1000),fact('B',100),fact('C',50,None,'issue')])
        self.assertIsNone(closing[0]['price'])
        self.assertEqual(closing[0]['quantity'],'150')
        _,closing,_ = calculate([fact('P',100,1000),fact('C',120,None,'issue')])
        self.assertEqual(closing[0]['amount'],'-200.00')
        _,closing,_ = calculate([fact('B',20,240)],closing)
        self.assertEqual((closing[0]['quantity'],closing[0]['amount']),('0','40.00'))


class ConcurrentMonth(FinanceFixtures,TransactionTestCase):
    @skipUnlessDBFeature('has_select_for_update')
    def test_double_generate(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        from django.db import connections
        from rest_framework.test import APIClient
        from .tests import ROOT
        type(self).setUpTestData()
        self.client=APIClient()
        p=self.period.pk
        self.call('period-end/cost-config/',{'period':p})
        create('StuffStockBook',BookNo=1,BookDate=at(),WareHouseID='W',SheetSeries='P',DetailNo='1',
               BookKind=13,StuffID='A',SupplierID=self.supplier.code,InQty=10,InMoney=100)
        mat=self.partner('material','A')
        mat.source_archive='stuff'
        mat.save()
        self.call('period-end/inventory/',{'period':p,'closed':True,'reason':'截止'})
        r=self.call('period-end/cost-trial/',{'period':p})
        request={'period':p,'run':r['id'],'fingerprint':r['fingerprint']}
        self.call('period-end/cost-confirm/',request)
        preview=self.call('period-end/cost-preview/',request)
        request.update(voucher_word=self.word.pk,digest=preview['digest'],groups=[preview['groups'][0]['key']])
        gate=Barrier(2)
        def submit(_):
            try:
                client=APIClient()
                client.force_authenticate(self.maker)
                gate.wait(timeout=15)
                response=client.post(ROOT+'period-end/cost-generate/',request,format='json')
                return response.status_code
            finally:
                connections.close_all()
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(list(pool.map(submit,range(2))),[200,200])
        self.assertEqual(Voucher.objects.count(),1)


class MonthlyTests(PeriodChainCase):
    def test_retry_and_withdraw_one_group(self):
        from unittest.mock import patch
        from django.core.exceptions import ValidationError
        from . import inventory_vouchers
        self.enable()
        self.receipt(1,1000)
        another=self.receipt(2,1400)
        sup=self.partner('supplier','OTHER')
        another.old_supplier_id=sup.code
        another.save()
        mat=self.partner('material','A')
        mat.source_archive='stuff'
        mat.save()
        run=self.run_month()
        preview=self.end('cost-preview',run=run)
        self.assertEqual(len(preview['groups']),2)
        request=dict(run=run,digest=preview['digest'],groups=[g['key'] for g in preview['groups']])
        save=inventory_vouchers.draft
        def simulate(*args):
            if Voucher.objects.exists():
                raise ValidationError('模拟第二组暂不可生成')
            return save(*args)
        with patch.object(inventory_vouchers,'draft',side_effect=simulate):
            result=self.end('cost-generate',**request)
            self.assertEqual(len(result['failures']),1)
        self.assertEqual(len(self.end('cost-generate',**request)['drafts']),2)
        first,second=Voucher.objects.order_by('pk')
        generation.withdraw(self.book.pk,first.pk,self.maker,'仅重做第一组')
        preview=self.end('cost-preview',run=run)
        self.assertEqual(len(preview['groups']),1)
        self.end('cost-generate',run=run,digest=preview['digest'],groups=[preview['groups'][0]['key']])
        self.assertTrue(second.generation_rows.get().is_active)
        self.assertEqual(Voucher.objects.filter(voided_at=None).count(),2)

    def test_cost_permission_is_not_generation_or_close(self):
        from django.contrib.auth import get_user_model
        from .tests import finance_access
        reader=get_user_model().objects.create(username='cost_reader')
        finance_access(reader,'finance_period_end:cost-lines')
        self.enable()
        self.call('period-end/cost-lines/',{'period':self.period.pk},method='get',user=reader)
        for action in ('cost-config','cost-trial','cost-confirm','cost-generate','close'):
            self.end(action,user=reader,status=403)

    def test_cross_month_dispatch_returns(self):
        from datetime import datetime
        from django.utils import timezone
        self.enable()
        self.end('cost-inputs',reference='O',manual=dict(kind='opening',material='Z',stage='product',
                 unit='kg',amount=600,quantity=20,evidence='期初'))
        create('ProdStockBook',BookNo=20,BookDate=at(),WareHouseID='W',SheetSeries='D',
               DetailNo='D1',BookKind=22,ProdID='Z',OutWeightQty=20)
        self.end('cost-inputs',sync=True)
        ship=StockSource.objects.get(ledger='ProdStockBook')
        self.end('cost-inputs',rows=[dict(id=ship.pk,version=1,values=dict(kind='dispatch',owner='own',evidence='已发'))])
        event=dict(period=self.period.pk,stock_source=ship.pk,version=2,action='sign',day='2026-01-11',
                   quantity=12,reference='signed')
        sign=self.call('period-end/dispatch/',event)
        self.run_month()
        self.end('close',digest=self.end('checks')['digest'],accepted=True,reason='待补')
        feb=AccountingPeriod.objects.get(book=self.book,year=2026,month=2)
        for n,qty in [(1,8),(2,2)]:
            create('ProdStockBook',BookNo=n,BookDate=timezone.make_aware(datetime(2026,2,2)),WareHouseID='W',
                   SheetSeries='R'+str(n),DetailNo='R'+str(n),BookKind=16,ProdID='Z',InWeightQty=qty)
        self.end('cost-inputs',period=feb,sync=True)
        returned=list(StockSource.objects.filter(period=feb).order_by('ledger_pk'))
        self.end('cost-inputs',period=feb,rows=[dict(id=s.pk,version=1,values=dict(owner='own',evidence='验收入库'))
            for s in returned])
        for i,s in enumerate(returned):
            payload={**event,'action':'sold' if i else 'return','reference':'R'+str(i),'day':'2026-02-03',
                    'quantity':s.facts['quantity'],'return_source':s.pk,'period':feb.pk}
            if i:
                payload['original']=sign['event']
            self.call('period-end/dispatch/',payload)
        second=InventoryCostRun.objects.get(pk=self.run_month(feb))
        self.assertEqual(sorted(second.lines.values_list('amount',flat=True)),[60,240])
        self.assertEqual(D(second.snapshot['closing'][0]['amount']),300)

    def test_real_document_cutoff_and_pending(self):
        from plugins.erp_base import source_services as services
        from plugins.erp_base.source_context import SourceDocumentContext
        from plugins.erp_base.source_phase3_operations import model
        from plugins.erp_base.document_services import save_document
        from plugins.erp_base.source_stuff_issue_cost import value_lines
        from django.core.exceptions import ValidationError
        from unittest.mock import patch
        self.enable()
        with patch('plugins.erp_base.source_stuff_issue_cost.balances',side_effect=AssertionError):
            self.assertEqual(value_lines('13',at(),[('D',1)])[0][:2],(None,None))
        with self.captureOnCommitCallbacks(execute=True),patch('plugins.erp_finance.automatic.run') as automatic:
            head = services.write(model('StuffIn'),{'_entry':'StuffIn','old_sheet_kind':13,
                'old_sheet_date':at(),'old_ware_house_id':'13'},actor=self.maker)
            child=model('StuffInDetail')
            line = services.write(child,{'source_parent_1':head,'old_detail_no':'D1','old_stuff_id':'A',
                'old_qty':10,'old_price':None},actor=self.maker)
            automatic.assert_not_called()
        ledger = model('StuffStockBook').objects
        self.assertEqual(ledger.count(),1)
        change={'upsert':[{'instance':line,'data':{'old_qty':None}}],'delete':[]}
        save_document(head,self.maker,{},{child:change})
        self.assertEqual(ledger.get().old_in_qty,10)
        context = SourceDocumentContext.objects.get(entity=head._meta.label,object_id=head.pk)
        self.assertIn('pending_revision',context.effects)
        change['upsert'][0]['data']['old_qty']=12
        save_document(head,self.maker,{},{child:change})
        self.assertEqual(ledger.get().old_in_qty,12)
        context.refresh_from_db()
        self.assertNotIn('pending_revision',context.effects)
        self.end('inventory',closed=True,reason='截止')
        with self.assertRaises(ValidationError):
            services.delete_documents(type(head).objects.filter(pk=head.pk),self.maker)
        self.assertEqual(ledger.get().old_in_qty,12)

    def test_recover_missing_cost_once(self):
        self.enable()
        self.receipt(1,None)
        run=self.run_month()
        line=InventoryCostRun.objects.get(pk=run).lines.get()
        checks=self.end('checks')
        self.end('close',digest=checks['digest'],accepted=True,reason='待补')
        feb=AccountingPeriod.objects.get(book=self.book,year=2026,month=2)
        payload=dict(period=feb,original=line.pk,amount='1250',reason='合同到达',distribution={'inventory':'1250'})
        self.end('cost-adjust',reference='A',**payload)
        self.end('cost-adjust',reference='B',status=400,**payload)
        second=self.run_month(feb)
        closing=InventoryCostRun.objects.get(pk=second).snapshot['closing'][0]
        self.assertEqual((D(closing['quantity']),D(closing['amount'])),(100,1250))
        self.end('reopen',status=400,reason='须先撤销后续期')

    def test_verify_real_coverage_and_reopen(self):
        self.enable()
        row=self.receipt(1,1000)
        self.end('inventory',closed=True,reason='截止')
        trial=self.end('cost-trial')
        type(row).objects.filter(pk=row.pk).update(old_in_qty=90)
        self.end('cost-confirm',run=trial['id'],fingerprint=trial['fingerprint'],status=400)
        new=self.run_month()
        self.end('inventory',closed=False,reason='仍有确认',status=400)
        checks=self.end('checks')
        self.end('close',digest=checks['digest'],accepted=True,reason='待补')
        self.end('reopen',reason='修正')
        self.end('cost-unconfirm',run=new,reason='重算')
        self.end('inventory',closed=False,reason='重新收发')
        self.period.refresh_from_db()
        self.assertFalse(self.period.inventory_closed)

    def test_full_chain(self):
        self.enable()
        self.receipt(1,1000)
        self.receipt(2,1400)
        mat = self.partner('material','A')
        mat.source_archive='stuff'
        mat.save()
        first_job=self.partner('project','J1')
        second_job=self.partner('project','J2')
        for i,(table,kind,fields) in enumerate([
            ('Stuff',21,dict(StuffID='A',OutQty=120)),
            ('Semi',11,dict(ProdID='B',InWeightQty=80,JobSheetNo='J1')),
            ('Semi',21,dict(ProdID='B',OutWeightQty=60,JobSheetNo='J2')),
            ('Prod',11,dict(ProdID='C',InWeightQty=50,JobSheetNo='J2')),
            ('Prod',22,dict(ProdID='C',OutWeightQty=20)),
            ('Prod',22,dict(ProdID='C',OutWeightQty=20))],3):
            create(table+'StockBook',BookNo=i,BookDate=at(3),WareHouseID='W',SheetSeries='L'+str(i),
                   DetailNo=str(i),BookKind=kind,**fields)
        self.end('cost-inputs',sync=True)
        rows = {int(s.facts['detail']):s for s in StockSource.objects.all()}
        invoice = self.call('invoices/',dict(direction='purchase',number='FP1',partner=self.supplier.pk,
                   invoice_date='2026-01-20',net='2000',tax='0'))
        self.call(f"invoices/{invoice['id']}/confirm/",dict(allocations=[
            dict(stock_source=rows[i].pk,version=1,quantity=q,unit='kg',net=value,tax=0)
            for i,q,value in [(1,60,600),(2,100,1400)]]))
        self.end('cost-inputs',rows=[dict(id=rows[i].pk,version=1,
            values=dict(owner='own',evidence='核对工卡',**change)) for i,change in (
            (3,{'job':'J1'}),(4,{}),(5,{}),(6,{}),(7,{'kind':'sale'}),(8,{'kind':'dispatch'}))])
        for job,amount in [('J1',160),('J2',300)]:
            self.end('cost-inputs',reference='费用'+job,manual=dict(kind='expense',job=job,amount=amount,evidence='已审核'))
        event = dict(action='sign',stock_source=rows[8].pk,version=2,reference='S1',day='2026-01-15',quantity=12)
        event.update(period=self.period.pk)
        self.assertEqual(self.call('period-end/dispatch/',event),self.call('period-end/dispatch/',event))
        self.call('period-end/dispatch/',{**event,'reference':'S2'},status=400)
        run = self.run_month()
        batch = InventoryCostRun.objects.get(pk=run)
        self.assertEqual(sorted(D(g['amount']) for g in batch.snapshot['closing']),[0,0,300,400,960])
        self.assertEqual(batch.lines.get(purpose='sign').amount,360)
        self.assertEqual(batch.lines.get(purpose='dispatch').amount,600)
        self.assertEqual(batch.lines.get(purpose='sale').amount,600)
        preview = self.end('cost-preview',run=run)
        self.assertFalse(preview['missing'])
        self.assertFalse(Voucher.objects.exists())
        result = self.end('cost-generate',run=run,digest=preview['digest'],groups=[g['key'] for g in preview['groups']])
        self.assertFalse(result['failures'])
        self.assertTrue(self.end('checks')['blocking'])
        # 两笔财务已确认的工卡投入在总账只登记一次，库存制证不再计提。
        self.call('vouchers/',dict(period=self.period.pk,voucher_word=self.word.pk,voucher_date='2026-01-31',
            summary='已确认人工及费用归集',attachment_count=0,lines=[
                {'account':self.account('500101').pk,'debit':'160','aux_items':[first_job.pk]},
                {'account':self.account('500101').pk,'debit':'300','aux_items':[second_job.pk]},
                {'account':self.account('221101').pk,'credit':'460'}]))
        for v in Voucher.objects.all():
            self.post_voucher({'id':v.pk})
        from .models import AccountPeriodBalance
        def balance(code):
            return sum(r.debit-r.credit for r in AccountPeriodBalance.objects.filter(book=self.book,account__code=code))
        self.assertEqual([balance(c) for c in ['140302','1405','1406','500101','640102','220201','220202']],
                         [960,700,240,0,960,-2000,-400])
        self.assertEqual(D(self.end('checks')['totals']['difference']),0)
        self.post_voucher(self.end('profit'))
        check=self.end('checks')
        self.assertFalse(check['blocking'])
        self.end('close',digest=check['digest'],accepted=True,reason='核对完毕')
        feb=AccountingPeriod.objects.get(book=self.book,year=2026,month=2)
        inv=self.call('invoices/',dict(direction='purchase',number='FP2',partner=self.supplier.pk,
                   invoice_date='2026-02-08',net='480',tax='0'))
        source=batch.lines.get(source=rows[1])
        split={'inventory':'32','inventory:'+str(batch.lines.get(source=rows[4]).pk):'12',
               'inventory:'+str(batch.lines.get(source=rows[6]).pk):'7.20','dispatch':'5.76','sales':'23.04'}
        payload=dict(period=feb,original=source.pk,reference='FP2',invoice=inv['id'],amount='80',
                     reason='实际耗用比例',distribution=split)
        self.assertEqual(self.end('cost-adjust',**payload),self.end('cost-adjust',**payload))
        second=self.run_month(feb)
        costs=InventoryCostRun.objects.get(pk=second).snapshot['closing']
        self.assertEqual(sorted(D(g['amount']) for g in costs),[0,0,D('307.20'),412,992])
        preview=self.end('cost-preview',period=feb,run=second)
        self.assertFalse(preview['missing'])
        self.assertEqual(len(preview['groups']),1)
        self.assertEqual(preview['groups'][0]['debit'],480)
        generated=self.end('cost-generate',period=feb,run=second,digest=preview['digest'],
                           groups=[preview['groups'][0]['key']])
        self.assertFalse(generated['failures'])
        self.post_voucher({'id':Voucher.objects.get(period=feb).pk})
        self.assertEqual(D(self.end('checks',period=feb)['totals']['difference']),0)
        self.assertEqual([balance(c) for c in ['140302','1405','1406','500101','640102','220201','220202']],
                         [992,D('719.20'),D('245.76'),0,D('23.04'),-2480,0])
        self.post_voucher(self.end('profit',period=feb))
        check=self.end('checks',period=feb)
        self.assertFalse(check['blocking'])
        self.end('close',period=feb,digest=check['digest'],accepted=True,reason='二月核对完毕')

    def enable(self):
        self.end('cost-config',settings={'methods':{'semi':'monthly'}})
        self.assertTrue(self.end('status',light='1')['monthly'])

    def receipt(self,n,money):
        return create('StuffStockBook',BookNo=n,BookDate=at(),WareHouseID='W',SheetSeries='P'+str(n),
               DetailNo=str(n),BookKind=13,StuffID='A',SupplierID=self.supplier.code,InQty=100,InMoney=money)

    def run_month(self,period=None):
        self.end('inventory',period=period,closed=True,reason='截止')
        trial = self.end('cost-trial',period=period)
        return self.end('cost-confirm',period=period,run=trial['id'],fingerprint=trial['fingerprint'])['id']

    def test_unpriced_close(self):
        self.enable()
        self.receipt(1,1000)
        self.receipt(2,None)
        self.end('cost-inputs',sync=True)
        rows = self.call('period-end/cost-lines/',{'period':self.period.pk},method='get')
        self.assertEqual(rows['count'],2)
        run = self.run_month()
        self.assertFalse(Voucher.objects.exists())
        self.assertIsNone(InventoryCostRun.objects.get(pk=run).snapshot['closing'][0]['amount'])
        check = self.end('checks')
        self.assertFalse(check['blocking'])
        self.assertTrue(check['warnings'])
        self.end('close',digest=check['digest'],status=400)
        self.end('close',digest='old',accepted=True,reason='复查',status=400)
        self.end('close',digest=check['digest'],accepted=True,reason='待补')
        feb = AccountingPeriod.objects.get(book=self.book,year=2026,month=2)
        next_run = self.run_month(feb)
        opening = InventoryCostRun.objects.get(pk=next_run).snapshot['closing']
        self.assertEqual(D(opening[0]['quantity']),200)
        self.assertIsNone(opening[0]['amount'])

    def test_purchase_generate(self):
        self.enable()
        self.receipt(1,1000)
        mat = self.partner('material','A')
        mat.source_archive='stuff'
        mat.save()
        self.end('cost-inputs',sync=True)
        source = StockSource.objects.get()
        invoice = self.call('invoices/',dict(direction='purchase',number='FP100',partner=self.supplier.pk,
                   invoice_date='2026-01-20',net='600',tax='78'))
        self.assertEqual(self.call('invoices/',{'receipts':invoice['id']},method='get')[0]['id'],source.pk)
        matched = self.call(f"invoices/{invoice['id']}/confirm/",dict(allocations=[
            dict(stock_source=source.pk,version=source.version,quantity=60,unit='kg',net=600,tax=78)]))
        self.assertEqual(matched['vouchers'],[])
        run = self.run_month()
        preview = self.end('cost-preview',run=run)
        self.assertFalse(preview['missing'],preview)
        self.assertEqual(len(preview['groups']),1)
        self.assertFalse(Voucher.objects.exists())
        data = dict(run=run,groups=[preview['groups'][0]['key']],digest=preview['digest'])
        result = self.end('cost-generate',**data)
        self.assertFalse(result['failures'])
        self.assertEqual(result,self.end('cost-generate',**data))
        voucher = Voucher.objects.get()
        self.assertEqual(self.call('invoices/',{},method='get')[0]['vouchers'],[voucher.pk])
        self.assertEqual(set(voucher.generation_rows.values_list('allocated_amount',flat=True)),{678,400})
        self.end('cost-unconfirm',run=run,reason='测试',status=400)
        generation.withdraw(self.book.pk,voucher.pk,self.maker,'测试')
        self.assertEqual(InventoryCostRun.objects.get().status,'confirmed')
        self.end('cost-generate',**data)
        self.post_voucher({'id':Voucher.objects.get(voided_at=None).pk})
        check = self.end('checks')
        self.assertEqual(check['blocking'],[])
        self.assertEqual(D(check['totals']['difference']),0)
