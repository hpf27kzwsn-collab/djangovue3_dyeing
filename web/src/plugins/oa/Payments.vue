<script setup lang="ts">
import {computed,onMounted,ref,watch} from 'vue'
import {ElMessage,ElMessageBox} from 'element-plus'
import {oa,onOaReturn} from './client'
import RecordPicker from '../finance/RecordPicker.vue'
import AllocationHistory from '../finance/AllocationHistory.vue'
import './oa.css'

const kindNames:Record<string,string>={loan:'借款',expense:'费用报销',payment:'付款申请'}
const status=ref('unpaid'), kind=ref(''), book=ref<number>(), search=ref(''), page=ref(1), total=ref(0)
const result=ref<any>({rows:[],books:[]})
const selected=ref<any>()
const settings=ref<any>()
const dialog=ref(false), repay=ref(false), busy=ref(false)
const preview=ref<any>()
const form=ref<any>({})
const needsCash=computed(()=>repay.value || Number(settings.value?.finance.approved_amount || 0) >
  (settings.value?.finance.offsets || []).reduce((sum:number,row:any)=>sum+Number(row.amount),0))

let sequence=0
async function load(reset=false){
  const current=++sequence
  if(reset)page.value=1
  const response=await oa('payments/',{params:{status:status.value,kind:kind.value,book:book.value,search:search.value,page:page.value}})
  if(current!==sequence)return
  result.value=response.data
  total.value=response.data.total
}

let openRequest=0
async function open(item:any, refund=false){
  const ticket=++openRequest
  const details=(await oa('payments/'+item.id+'/options/',{params:{part:'form'}})).data
  if(ticket!==openRequest)return
  selected.value=item
  repay.value=refund
  settings.value=details
  form.value={date:new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai'}).format(new Date()),
    voucher_word:settings.value.words[0]?.id,cash_account:undefined,advance:false,allocations:[]}
  preview.value=undefined
  dialog.value=true
}

function input(){
  return {...form.value,allocations:form.value.allocations.filter((row:any)=>row.match && row.amount).map(({match,amount}:any)=>({match,amount}))}
}

async function showPreview(){
  const id=selected.value.id, payload=input()
  const before=JSON.stringify(payload)
  const {data}=await oa('payments/'+id+'/preview/',{method:'POST',data:payload})
  if(selected.value.id===id && before===JSON.stringify(input())) preview.value=data
}

async function process(){
  if(busy.value)return
  busy.value=true
  try{
    const {data}=await oa('payments/'+selected.value.id+(repay.value?'/repay/':'/pay/'),{method:'POST',data:input()})
    const result = repay.value ? data : data.voucher
    ElMessage.success((repay.value ? '已还款 '+form.value.amount : Number(data.amount) ? '已实付 '+data.amount : '已全额冲借款，无资金流水')+'，'+result.number+' · '+result.status)
    dialog.value=false
    await load()
  }finally{busy.value=false}
}

async function withdraw(row:any){
  const {value}=await ElMessageBox.prompt('填写撤销原因','撤销付款或制证',{inputPattern:/\S/,inputErrorMessage:'请填写原因'})
  await oa('payments/'+row.payment.id+'/withdraw/',{method:'POST',data:{reason:value}})
  await load()
  ElMessage.success('已撤销')
}

watch(form,()=>{preview.value=undefined},{deep:true})
onMounted(()=>load())
onOaReturn(()=>load())
</script>

<template>
  <div class="page oa-page">
    <h2>出纳付款</h2>
    <el-tabs v-model="status" @tab-change="load(true)">
      <el-tab-pane label="待付款" name="unpaid"/><el-tab-pane label="已付款 / 制证" name="paid"/><el-tab-pane label="已撤销" name="withdrawn"/>
    </el-tabs>
    <div class="oa-actions">
      <el-select filterable v-model="book" placeholder="全部账套" clearable style="width:155px" @change="load(true)">
        <el-option v-for="item in result.books" :key="item.id" :value="item.id" :label="item.name"/>
      </el-select>
      <el-select v-model="kind" placeholder="全部类型" clearable style="width:135px" @change="load(true)">
        <el-option v-for="(label,key) in kindNames" :key="key" :value="key" :label="label"/>
      </el-select>
      <el-input v-model="search" placeholder="单号、标题或发起人" clearable style="width:230px" @keyup.enter="load(true)"/>
      <el-button @click="load(true)">查询</el-button>
    </div>
    <el-table :data="result.rows" empty-text="暂无办理记录">
      <el-table-column label="申请" min-width="200"><template #default="{row}"><strong>{{row.title}}</strong><div class="muted">{{row.number}} · {{row.initiator}}</div></template></el-table-column>
      <el-table-column prop="book" label="账套" min-width="120"/>
      <el-table-column label="类型" width="103"><template #default="{row}">{{kindNames[row.finance_kind]}}</template></el-table-column>
      <el-table-column align="right" prop="amount" label="申报金额" width="105"/>
      <el-table-column align="right" prop="approved_amount" label="核定金额" width="105"/>
      <el-table-column v-if="status==='unpaid'" align="right" prop="offset_total" label="冲借款" width="100"/>
      <el-table-column align="right" :label="status==='unpaid' ? '预计实付额' : '实际付款额'" width="115">
        <template #default="{row}">{{status==='unpaid' ? row.payable_amount : (row.payment?.amount ?? '—')}}</template>
      </el-table-column>
      <el-table-column label="凭证" min-width="124"><template #default="{row}"><span v-if="row.payment">
        <router-link :to="{path:'/oa/vouchers',query:{voucher:row.payment.voucher.id,book:row.payment.voucher.book}}">{{row.payment.voucher.number}}</router-link> · {{row.payment.voucher.status}}
      </span></template></el-table-column>
      <el-table-column label="操作" min-width="140"><template #default="{row}">
        <div v-for="p in row.history" :key="p.id">
          <span v-if="row.history.length>1">{{p.date}} · {{p.amount}}</span>
          <AllocationHistory path="/api/plugins/oa/payments/" :id="p.id"/>
        </div>
        <el-button v-if="status==='unpaid'" link type="primary" @click="open(row)">办理</el-button>
        <el-button v-if="status==='paid' && row.payment?.voucher.status==='草稿'" link @click="withdraw(row)">撤销</el-button>
        <el-button v-if="status==='paid' && Number(row.loan_balance)>0" link type="primary" @click="open(row,true)">登记还款</el-button>
      </template></el-table-column>
    </el-table>
    <el-pagination v-model:current-page="page" :total="total" layout="prev,pager,next,total" @current-change="load()"/>
    <el-dialog v-model="dialog" :title="repay?'员工还款':selected?.title" width="min(720px,96vw)" destroy-on-close>
      <el-form v-if="settings" label-position="top">
        <div class="oa-grid">
          <el-form-item v-if="needsCash" label="资金账户" required><el-select v-model="form.cash_account" filterable @change="form.allocations=[];preview=undefined">
            <el-option v-for="account in settings.accounts" :key="account.id" :value="account.id" :label="[account.name,account.code,account.tail?'尾号 '+account.tail:''].filter(Boolean).join(' · ')"/>
          </el-select></el-form-item>
          <el-form-item label="办理日期" required><el-date-picker v-model="form.date" type="date" value-format="YYYY-MM-DD"/></el-form-item>
          <el-form-item label="凭证字" required><el-select filterable v-model="form.voucher_word">
            <el-option v-for="word in settings.words" :key="word.id" :value="word.id" :label="word.name"/>
          </el-select></el-form-item>
          <template v-if="repay">
            <el-form-item label="还款金额" required><el-input v-model="form.amount" inputmode="decimal"/></el-form-item>
            <el-form-item label="收款依据" required><el-input v-model="form.reference"/></el-form-item>
          </template>
        </div>
        <div v-if="!repay && settings.finance.partner">
          <RecordPicker title="选择应付明细" multi kind="payable" v-model:allocations="form.allocations"
            :context="settings.finance.partner_name+' · '+selected.number" :amount="settings.finance.approved_amount"
            :disabled="!form.cash_account" :path="'/api/plugins/oa/payments/'+selected.id+'/options/'"
            :params="{part:'targets',cash_account:form.cash_account}" @update:allocations="preview=undefined"/>
          <el-checkbox v-model="form.advance">未分配款项记预付</el-checkbox>
        </div>
        <el-table v-if="preview" :data="preview.lines">
          <el-table-column prop="code" label="科目编码"/><el-table-column prop="name" label="科目"/>
          <el-table-column align="right" prop="debit" label="借方"/><el-table-column align="right" prop="credit" label="贷方"/>
        </el-table>
        <p v-if="preview">本次实付 {{preview.actual}}</p>
      </el-form>
      <template #footer>
        <el-button v-if="!repay" @click="showPreview">预览分录</el-button>
        <el-button type="primary" :loading="busy" :disabled="!repay&&!preview" @click="process">{{repay?'确认还款':needsCash?'确认付款':'确认制证'}}</el-button>
      </template>
    </el-dialog>
  </div>
</template>
