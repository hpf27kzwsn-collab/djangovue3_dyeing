<script setup lang="ts">
import {ref} from 'vue'
import {ElMessage,ElMessageBox} from 'element-plus'
import Invoices from '../finance/Invoices.vue'
import {oa} from './client'
import OaFileUpload from './OaFileUpload.vue'
import RemoteSelect from '../../components/RemoteSelect.vue'
import {download} from '../../api'
const props=defineProps<{order:any}>()
const emit=defineEmits(['change'])
const dialog=ref<any>()
const options=ref<any>({})
const busy=ref(false)
const labels:Record<string,string>={submitted:'待财务确认',confirmed:'已确认',canceled:'已取消',returned:'已退回',withdrawn:'已撤销'}
const titles:Record<string,string>={receive:'提交验收',confirm:'财务确认制证',identify:'补录设备编号'}
function receive(){
  dialog.value={action:'receive',pk:props.order.instance,files:[],day:new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai'}).format(new Date()),
    lines:props.order.lines.filter((l:any)=>l.remaining>0).map((l:any)=>({...l,line:l.id,quantity:l.remaining,received:l.remaining,selected:true}))}
}
async function confirm(r:any){
  options.value=(await oa('equipment/options/',{params:{book:props.order.book,mode:'confirm'}})).data
  const words=options.value.words
  dialog.value={action:'confirm',pk:r.id,voucher_word:(words.length===1?words[0]:words.find((w:any)=>w.name==='记'))?.id,lines:r.lines.map((line:any)=>({...line,selected:true,
    account:options.value.accounts.find((a:any)=>a.code===(line.installation?'160403':'1601'))?.id}))}
}
async function operate(pk:number,action:string,data:any){
  busy.value=true
  try{
    await oa('equipment/'+pk+'/'+action+'/',{method:'POST',data})
    dialog.value=undefined
    ElMessage.success('已办理')
    emit('change')
  }finally{busy.value=false}
}
async function reason(pk:number,action:string){
  const {value}=await ElMessageBox.prompt('请填写办理原因','设备验收',{inputPattern:/\S/})
  await operate(pk,action,{reason:value})
}
function send(){
  const {pk,action,day,files,lines,voucher_word}=dialog.value
  return operate(pk,action,action==='identify'?lines[0]:{day,files,voucher_word,lines:lines.filter((l:any)=>l.selected)})
}
function accounts(row:any){
  return options.value.accounts.filter((a:any)=>a.code.startsWith(row.installation?'1604':'1601'))
}
function items(row:any){
  const required=options.value.accounts.find((a:any)=>a.id===row.account)?.aux_category_ids || []
  return options.value.items.filter((i:any)=>required.includes(i.category_id))
}
</script>
<template>
  <el-card shadow="never" style="margin-bottom:14px">
    <template #header>
      <div class="page-heading"><strong>设备采购 {{order.number}}</strong>
        <el-button v-if="order.receive && order.lines.some((l:any)=>l.remaining)" type="primary" @click="receive">提交验收</el-button>
      </div>
      <p>{{order.book_name}} · {{order.supplier_name}} · {{order.department_name}} · 合同 {{order.contract || '—'}} · 预计到货 {{order.expected || '—'}}</p>
    </template>
    <el-table :data="order.lines">
      <el-table-column prop="number" label="行号" width="60"/>
      <el-table-column label="设备" min-width="150"><template #default="{row}">{{row.name}} {{row.spec}} · {{row.installation?'需安装':'直接投用'}}</template></el-table-column>
      <el-table-column label="订购"><template #default="{row}">{{row.quantity}}{{row.unit}}</template></el-table-column>
      <el-table-column prop="price" label="净单价" width="112"/><el-table-column prop="tax" label="税额" width="106"/>
      <el-table-column prop="waiting" label="待确认"/><el-table-column prop="confirmed" label="已确认"/><el-table-column prop="remaining" label="可验"/>
    </el-table>
    <div v-if="order.number" class="oa-actions">
      <Invoices v-if="order.invoice_actions?.includes('invoices')" :equipment="order" @change="emit('change')"/>
      <router-link v-if="order.payment_template" :to="{path:'/oa/apply/'+order.payment_template,query:{equipment:order.id}}">申请付款或预付</router-link>
    </div>
    <el-table v-if="order.invoices" :data="order.lines">
      <el-table-column prop="number" label="行号" width="60"/>
      <el-table-column prop="name" label="设备"/><el-table-column prop="invoiced" label="已匹配量"/>
      <el-table-column prop="estimate" label="暂估未清"/><el-table-column prop="payable" label="未付（含草稿）" width="140"/>
      <el-table-column prop="posted_payable" label="过账未付"/>
    </el-table>
    <div v-for="a in order.advances" :key="a.number">
      {{a.number}} · 预付 {{a.amount}} · 未转抵 {{a.remaining}}
      <router-link v-if="a.voucher" :to="{path:'/oa/vouchers',query:{book:order.book,voucher:a.voucher.id}}">{{a.voucher.number}} · {{a.voucher.status}}</router-link>
    </div>
    <section v-for="inv in order.invoices" :key="inv.id">
      <p>{{inv.receipt}} · 第 {{inv.line}} 行 {{inv.name}} · 发票 {{inv.number}} · 应付 {{inv.amount}} · 未付 {{inv.remaining}}
        <router-link v-if="inv.voucher" :to="{path:'/oa/vouchers',query:{book:order.book,voucher:inv.voucher.id}}">{{inv.voucher.number}} · {{inv.voucher.status}}</router-link>
      </p>
      <div v-for="p in inv.payments" :key="p.voucher?.id">{{p.purpose}} {{p.amount}} <router-link v-if="p.application" :to="'/oa/detail/'+p.application.id">{{p.application.number}}</router-link> <span v-if="p.journal">日记账 #{{p.journal}}</span>
        <router-link v-if="p.voucher" :to="{path:'/oa/vouchers',query:{book:order.book,voucher:p.voucher.id}}">{{p.voucher.number}} · {{p.voucher.status}}</router-link>
      </div>
    </section>
    <div v-for="r in order.receipts" :key="r.id">
      <el-divider/>
      <div class="oa-actions">
        <strong>{{r.number}} · {{r.day}} · {{r.actor}}</strong><el-tag>{{labels[r.status]}}</el-tag>
        <span>{{r.handler}} {{r.reason}}</span>
        <router-link v-if="r.voucher" :to="{path:'/oa/vouchers',query:{voucher:r.voucher.id,book:order.book}}">{{r.voucher.number}} · {{r.voucher.status}}</router-link>
        <template v-if="r.status==='submitted'">
          <el-button v-if="order.receive" link @click="reason(r.id,'cancel')">取消验收</el-button>
          <el-button v-if="order.confirm" link @click="reason(r.id,'return')">退回修改</el-button>
          <el-button v-if="order.confirm" type="primary" @click="confirm(r)">财务确认</el-button>
        </template>
        <el-button v-if="r.undo" link @click="reason(r.id,'withdraw')">{{r.undo==='release'?'冲销后释放':'撤销验收'}}</el-button>
      </div>
      <p v-for="line in r.lines" :key="line.id">{{line.name}} · 实收 {{line.received}} · 合格 {{line.quantity}} · 暂估 {{line.amount}} · {{line.serial}}
        <el-button v-if="order.receive && r.status==='confirmed'" link @click="dialog={pk:r.id,action:'identify',lines:[{...line}]}">补录编号</el-button>
      </p>
      <el-button v-for="f in r.files" :key="f.file_id" link @click="download('/api/plugins/oa/equipment/'+order.id+'/files/'+f.file_id+'/',f.file__name)">{{f.file__name}}</el-button>
    </div>
    <el-dialog v-if="dialog" :model-value="true" append-to-body :title="titles[dialog.action]" width="min(760px,96vw)" @close="dialog=undefined">
      <el-form label-position="top">
        <template v-if="dialog.action==='receive'">
          <el-form-item label="验收日期"><el-date-picker v-model="dialog.day" value-format="YYYY-MM-DD"/></el-form-item>
          <el-form-item label="验收附件"><OaFileUpload v-model="dialog.files"/></el-form-item>
        </template>
        <el-form-item v-if="dialog.action==='confirm'" label="凭证字" required>
          <el-select v-model="dialog.voucher_word" no-data-text="请先配置本账套凭证字">
            <el-option v-for="word in options.words" :key="word.id" :value="word.id" :label="word.name"/>
          </el-select>
        </el-form-item>
        <div v-for="row in dialog.lines" :key="row.id">
          <el-checkbox v-if="dialog.action==='receive'" v-model="row.selected">第 {{row.number}} 行 {{row.name}} · 剩余 {{row.remaining}}{{row.unit}}</el-checkbox>
          <strong v-else>{{row.name}} · 合格 {{row.quantity}} · 暂估 {{row.amount}}</strong>
          <div v-if="dialog.action==='confirm'">
            <el-form-item label="入账明细科目" required><el-select v-model="row.account" filterable @change="row.aux=[]">
              <el-option v-for="a in accounts(row)" :key="a.id" :value="a.id" :label="a.code+' '+a.name"/>
            </el-select></el-form-item>
            <el-form-item v-if="items(row).length" label="辅助核算"><el-select v-model="row.aux" multiple filterable>
              <el-option v-for="a in items(row)" :key="a.id" :value="a.id" :label="a.category__name+' '+a.code+' '+a.name"/>
            </el-select></el-form-item>
          </div>
          <div v-else-if="row.selected || dialog.action==='identify'" class="oa-grid">
            <template v-if="dialog.action==='receive'">
              <el-form-item label="实收数量"><el-input-number v-model="row.received" :min="1" :precision="0"/></el-form-item>
              <el-form-item label="合格数量"><el-input-number v-model="row.quantity" :min="1" :precision="0" :max="row.remaining"/></el-form-item>
            </template>
            <el-form-item label="设备编号或序列号"><el-input v-model="row.serial"/></el-form-item>
            <template v-if="dialog.action==='identify'">
              <el-form-item label="机台档案"><RemoteSelect v-model="row.machine" entity="erp_base_sourcedyepmachine" label="old_name"/></el-form-item>
              <el-form-item label="IT 设备档案"><RemoteSelect v-model="row.computer" entity="erp_base_sourcedyeitmanage" label="old_name"/></el-form-item>
            </template>
          </div>
        </div>
      </el-form>
      <template #footer><el-button type="primary" :loading="busy" @click="send">{{titles[dialog.action]}}</el-button></template>
    </el-dialog>
  </el-card>
</template>
