<script setup lang="ts">
import {computed,onMounted,ref,watch} from 'vue'
import {ElMessage,ElMessageBox} from 'element-plus'
import {oa} from './client'
import './oa.css'

const kindNames:Record<string,string>={loan:'借款',expense:'费用报销',payment:'付款申请'}
const status=ref('unpaid'), kind=ref(''), book=ref<number>(), search=ref(''), page=ref(1), total=ref(0)
const result=ref<any>({rows:[],books:[]})
const selected=ref<any>()
const chosen=ref<any[]>([])
const batch=ref<any>()
const groups=ref<any[]>([])
const checked=computed(()=>batch.value?.items.filter((row:any)=>row.success) || [])
const totals=(rows:any[])=>['amount','approved_amount','offset_total','payable_amount'].map(key=>
  (rows.reduce((sum,row)=>sum+Math.round(Number(row[key])*100),0)/100).toFixed(2))
const selectable=(row:any)=>['loan','expense'].includes(row.finance_kind)
const selectedTotals=computed(()=>totals(chosen.value))
const selectedPeople=computed(()=>new Set(chosen.value.map(row=>row.initiator_id)).size)
async function openBatch(zero:boolean){
  const rows=chosen.value
  if(rows.some(r=>r.book_id!==rows[0].book_id || (Number(r.payable_amount)===0)!==zero)){
    ElMessage.warning('请按同一账套选择，零实付单请单独批量制证')
    return
  }
  settings.value=(await oa('payments/'+rows[0].id+'/options/')).data
  groups.value=[]
  batch.value={mode:zero?'offset':'aggregate',date:new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai'}).format(new Date()),
    voucher_word:settings.value.words[0]?.id,summary:'员工批量付款',batch_no:'',
    items:rows.map(r=>({...r,success:true,receipt:''}))}
}
watch(batch,()=>{groups.value=[]},{deep:true})
async function submitBatch(confirm:boolean){
  const data={...batch.value,items:checked.value.map((r:any)=>({id:r.id,amount:r.payable_amount,receipt:r.receipt}))}
  busy.value=true
  try{
    const r=await oa('payments/batch/'+(confirm?'confirm':'preview')+'/',{method:'POST',data})
    if(!confirm){groups.value=r.data;return}
    batch.value=undefined
    ElMessage.success('已办理 '+r.data.length+' 张凭证')
    await load()
  }finally{busy.value=false}
}
const settings=ref<any>()
const dialog=ref(false), repay=ref(false), busy=ref(false)
const preview=ref<any>()
const form=ref<any>({})
const needsCash=computed(()=>repay.value || Number(settings.value?.finance.approved_amount || 0) >
  (settings.value?.finance.offsets || []).reduce((sum:number,row:any)=>sum+Number(row.amount),0))

async function load(reset=false){
  if(reset)page.value=1
  const response=await oa('payments/',{params:{status:status.value,kind:kind.value,book:book.value,search:search.value,page:page.value}})
  result.value=response.data
  total.value=response.data.total
}

async function open(item:any, refund=false){
  selected.value=item
  repay.value=refund
  settings.value=(await oa('payments/'+item.id+'/options/')).data
  form.value={date:new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai'}).format(new Date()),
    voucher_word:settings.value.words[0]?.id,cash_account:undefined,advance:false,allocations:[]}
  const f=settings.value.finance
  if(f.equipment_order){
    form.value.allocations=f.allocations
    form.value.advance=f.prepayment
  }
  preview.value=undefined
  dialog.value=true
}

function input(){
  return {...form.value,allocations:form.value.allocations.filter((row:any)=>row.match && row.amount)}
}

async function showPreview(){
  preview.value=(await oa('payments/'+selected.value.id+'/preview/',{method:'POST',data:input()})).data
}

async function process(){
  if(busy.value)return
  busy.value=true
  try{
    await oa('payments/'+selected.value.id+(repay.value?'/repay/':'/pay/'),{method:'POST',data:input()})
    ElMessage.success(repay.value?'还款已登记':'已办理')
    dialog.value=false
    await load()
  }finally{busy.value=false}
}

async function returnPlan(){
  await ElMessageBox.confirm(settings.value.plan_error, '退回申请人重新办理')
  await oa('payments/'+selected.value.id+'/replan/',{method:'POST'})
  dialog.value=false
  await load()
}

async function withdraw(row:any){
  const {value}=await ElMessageBox.prompt('同一凭证的申请将整组撤销，请填写原因','撤销付款或制证',{inputPattern:/\S/,inputErrorMessage:'请填写原因'})
  await oa('payments/'+row.payment.id+'/withdraw/',{method:'POST',data:{reason:value}})
  await load()
  ElMessage.success('已撤销')
}

watch(form,()=>{preview.value=undefined},{deep:true})
onMounted(()=>load())
</script>

<template>
  <div class="page oa-page">
    <h2>出纳付款</h2>
    <el-tabs v-model="status" @tab-change="load(true)">
      <el-tab-pane label="待付款" name="unpaid"/><el-tab-pane label="已付款 / 制证" name="paid"/><el-tab-pane label="已撤销" name="withdrawn"/>
    </el-tabs>
    <div class="oa-actions">
      <el-select v-model="book" placeholder="全部账套" clearable style="width:155px" @change="load(true)">
        <el-option v-for="item in result.books" :key="item.id" :value="item.id" :label="item.name"/>
      </el-select>
      <el-select v-model="kind" placeholder="全部类型" clearable style="width:135px" @change="load(true)">
        <el-option v-for="(label,key) in kindNames" :key="key" :value="key" :label="label"/>
      </el-select>
      <el-input v-model="search" placeholder="单号、员工、批次或流水号" clearable style="width:230px" @keyup.enter="load(true)"/>
      <el-button @click="load(true)">查询</el-button>
    </div>
    <div class="oa-actions" v-if="status==='unpaid'">
      <el-button type="primary" :disabled="!chosen.length" @click="openBatch(false)">批量付款</el-button>
      <el-button :disabled="!chosen.length" @click="openBatch(true)">批量制证</el-button>
      <span v-if="chosen.length">已选 {{chosen.length}} 单 · {{selectedPeople}} 人 · 申报 {{selectedTotals[0]}} · 核定 {{selectedTotals[1]}} · 冲借款 {{selectedTotals[2]}} · 实付 {{selectedTotals[3]}}</span>
    </div>
    <el-table :data="result.rows" empty-text="暂无办理记录" @selection-change="chosen=$event">
      <el-table-column v-if="status==='unpaid'" type="selection" :selectable="selectable" width="45"/>
      <el-table-column v-else label="批次 / 流水" min-width="125">
        <template #default="{row}">{{row.payment?.batch}}<div v-if="row.payment?.receipt!==row.payment?.batch" class="muted">{{row.payment?.receipt}}</div>
          <div v-if="row.payment?.journal" class="muted">日记账 #{{row.payment.journal}}</div></template>
      </el-table-column>
      <el-table-column label="申请" min-width="200"><template #default="{row}"><strong>{{row.title}}</strong><div class="muted">{{row.number}} · {{row.initiator}}</div></template></el-table-column>
      <el-table-column prop="book" label="账套" min-width="120"/>
      <el-table-column label="类型" width="103"><template #default="{row}">{{kindNames[row.finance_kind]}}</template></el-table-column>
      <el-table-column prop="amount" label="申报金额" width="105"/>
      <el-table-column prop="approved_amount" label="核定金额" width="105"/>
      <el-table-column prop="offset_total" label="冲借款" width="100"/>
      <el-table-column :label="status==='unpaid' ? '预计实付额' : '实际付款额'" width="115">
        <template #default="{row}">{{status==='unpaid' ? row.payable_amount : (row.payment?.amount ?? '—')}}</template>
      </el-table-column>
      <el-table-column label="凭证" min-width="124"><template #default="{row}"><span v-if="row.payment">
        <router-link v-if="row.payment.can_view" :to="{path:'/oa/vouchers',query:{voucher:row.payment.voucher.id,book:row.payment.voucher.book}}">{{row.payment.voucher.number}} · </router-link> {{row.payment.voucher.status}}
      </span></template></el-table-column>
      <el-table-column label="操作" min-width="140"><template #default="{row}">
        <el-button v-if="status==='unpaid'" link type="primary" @click="open(row)">办理</el-button>
        <el-button v-if="status==='paid' && (row.payment?.voucher.status==='草稿'||row.payment?.voucher.reversed)" link @click="withdraw(row)">{{row.payment.voucher.reversed?'冲销后释放':'撤销'}}</el-button>
        <el-button v-if="status==='paid' && Number(row.loan_balance)>0" link type="primary" @click="open(row,true)">登记还款</el-button>
      </template></el-table-column>
    </el-table>
    <el-pagination v-model:current-page="page" :total="total" layout="prev,pager,next,total" @current-change="load()"/>
    <el-dialog v-if="batch" :model-value="true" @close="batch=undefined" width="min(950px,96vw)"
               :title="batch.mode==='offset'?'全额冲借款批量制证':'员工批量付款'">
      <el-form label-position="top" class="oa-grid">
        <template v-if="batch.mode!=='offset'">
          <el-form-item label="扣款方式">
            <el-radio-group v-model="batch.mode"><el-radio value="aggregate">汇总扣款</el-radio><el-radio value="individual">逐笔扣款</el-radio></el-radio-group>
          </el-form-item>
          <el-form-item label="资金账户" required><el-select v-model="batch.cash_account">
            <el-option v-for="a in settings.accounts" :key="a.id" :value="a.id" :label="a.name"/>
          </el-select></el-form-item>
          <el-form-item label="银行批次号或汇总流水号" :required="batch.mode==='aggregate'"><el-input v-model="batch.batch_no"/></el-form-item>
          <el-form-item label="摘要"><el-input v-model="batch.summary"/></el-form-item>
        </template>
        <el-form-item label="办理日期" required><el-date-picker v-model="batch.date" type="date" value-format="YYYY-MM-DD"/></el-form-item>
        <el-form-item label="凭证字" required><el-select v-model="batch.voucher_word">
          <el-option v-for="w in settings.words" :key="w.id" :value="w.id" :label="w.name"/>
        </el-select></el-form-item>
      </el-form>
      <p v-if="batch.mode!=='offset'">请只勾选银行付款成功的明细。共享凭证须整组撤销，借款已冲抵或还款时须先处理对应业务。</p>
      <el-table :data="batch.items">
        <el-table-column :label="batch.mode==='offset'?'制证':'成功'" width="68"><template #default="{row}"><el-checkbox v-model="row.success" :aria-label="row.number"/></template></el-table-column>
        <el-table-column prop="number" label="单号" min-width="150"/><el-table-column prop="initiator" label="员工"/>
        <el-table-column prop="approved_amount" label="核定"/><el-table-column prop="offset_total" label="冲借款"/>
        <el-table-column prop="payable_amount" label="实付"/>
        <el-table-column v-if="batch.mode==='individual'" label="流水号" min-width="150"><template #default="{row}"><el-input v-model="row.receipt" :disabled="!row.success"/></template></el-table-column>
      </el-table>
      <p>本次 {{checked.length}} 单 · 实付 {{totals(checked)[3]}} · 凭证 {{groups.length}} 张 · 日记账 {{batch.mode==='offset'?0:groups.length}} 条</p>
      <section v-for="g in groups" :key="g.receipt">
        <strong>{{g.receipt}} · 实付 {{g.total}}</strong>
        <div v-for="m in g.members" :key="m.number">{{m.number}} · {{m.name}} · {{m.amount}}</div>
        <el-table :data="g.lines">
          <el-table-column prop="summary" label="摘要" min-width="200"/><el-table-column prop="code" label="科目编码"/>
          <el-table-column prop="name" label="科目"/><el-table-column prop="debit" label="借方"/><el-table-column prop="credit" label="贷方"/>
        </el-table>
      </section>
      <template #footer>
        <el-button :disabled="!checked.length || busy" @click="submitBatch(false)">预览分录</el-button>
        <el-button type="primary" :loading="busy" :disabled="!groups.length" @click="submitBatch(true)">确认{{batch.mode==='offset'?'制证':'付款'}}</el-button>
      </template>
    </el-dialog>
    <el-dialog v-model="dialog" :title="repay?'员工还款':selected?.title" width="min(720px,96vw)" destroy-on-close>
      <el-form v-if="settings" label-position="top">
        <div class="oa-grid">
          <el-form-item v-if="needsCash" label="资金账户" required><el-select v-model="form.cash_account">
            <el-option v-for="account in settings.accounts" :key="account.id" :value="account.id" :label="account.name"/>
          </el-select></el-form-item>
          <el-form-item label="办理日期" required><el-date-picker v-model="form.date" type="date" value-format="YYYY-MM-DD"/></el-form-item>
          <el-form-item label="凭证字" required><el-select v-model="form.voucher_word">
            <el-option v-for="word in settings.words" :key="word.id" :value="word.id" :label="word.name"/>
          </el-select></el-form-item>
          <template v-if="repay">
            <el-form-item label="还款金额" required><el-input v-model="form.amount" inputmode="decimal"/></el-form-item>
            <el-form-item label="收款依据" required><el-input v-model="form.reference"/></el-form-item>
          </template>
        </div>
        <div v-if="settings.finance.equipment_order">
          {{settings.finance.order_number}} · {{settings.finance.prepayment?'合同预付款':'按审批明细核销'}}
          <p v-for="p in form.allocations" :key="p.match">{{p.number}} · {{p.source}} · 可核 {{p.available}} · 已批 {{p.amount}}</p>
        </div>
        <div v-else-if="!repay && settings.finance.partner">
          <div v-for="(row,index) in form.allocations" :key="index" class="oa-actions">
            <el-select v-model="row.match" placeholder="应付来源" filterable style="width:240px">
              <el-option v-for="target in settings.targets" :key="target.id" :value="target.id" :label="target.label+' · 可核 '+target.available"/>
            </el-select>
            <el-input v-model="row.amount" inputmode="decimal" placeholder="核销金额" style="width:120px"/>
            <el-button text @click="form.allocations.splice(index,1)">移除</el-button>
          </div>
          <el-button @click="form.allocations.push({})">添加核销来源</el-button>
          <el-checkbox v-model="form.advance">未分配款项记预付</el-checkbox>
        </div>
        <el-table v-if="preview" :data="preview.lines">
          <el-table-column prop="code" label="科目编码"/><el-table-column prop="name" label="科目"/>
          <el-table-column prop="debit" label="借方"/><el-table-column prop="credit" label="贷方"/>
        </el-table>
        <p v-if="preview">本次实付 {{preview.actual}}</p>
      </el-form>
      <template #footer>
        <el-button v-if="settings?.plan_error" type="warning" @click="returnPlan">退回失效计划</el-button>
        <el-button v-else-if="!repay" @click="showPreview">预览分录</el-button>
        <el-button v-if="!settings?.plan_error" type="primary" :loading="busy" :disabled="!repay&&!preview" @click="process">{{repay?'确认还款':needsCash?'确认付款':'确认制证'}}</el-button>
      </template>
    </el-dialog>
  </div>
</template>
