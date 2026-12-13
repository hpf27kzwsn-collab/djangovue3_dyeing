<script setup lang="ts">
import AuxSelect from "./AuxSelect.vue"
import RecordPicker from './RecordPicker.vue'
import { computed, ref } from 'vue'
import { ElMessageBox } from 'element-plus'
import { api } from '../../api'
import { useAccount } from '../../store'

const props = defineProps<{reference?: any}>()
const session = useAccount()
const can = (action: string) => session.can('finance_generation:' + action)
const root = '/api/plugins/finance/'
const rows = ref<any[]>([])
const page=ref(1),total=ref(0),selectedBlue=ref<any>(),details=ref<any[]>(),refreshing=ref(false)
const inventory = ref(false), probing=ref(false)
let probeId=0
const saving = ref(false)
let searchRequest = 0
const search = ref('')
const show = ref(false)
const mode = ref('')
const invoice = ref<any>()
const form = ref<any>({})
const allocations = ref<any[]>([])
const tax = ref('')
const names: Record<string, string> = { pending: '待匹配', confirmed: '已确认', voided: '已作废' }

async function read(n=1) {
  const ticket=++searchRequest
  const result=await api<any[]>(root+'invoices/',{params:{ledger_search:search.value||undefined,page:n,limit:30}})
  if(ticket!==searchRequest)return
  rows.value=result.data;page.value=n;total.value=result.total
}
let detailRequest=0
async function history(id:number){
  const ticket=++detailRequest
  const rows=(await api<any[]>(root+'invoices/',{params:{detail:id}})).data[0]?.allocations
  if(ticket===detailRequest)details.value=rows
}
function clearBlue(){
  selectedBlue.value=undefined
  form.value.original=undefined
}
function add() {
  selectedBlue.value=undefined
  form.value = {direction: 'purchase'}
  mode.value = 'add'
}
async function confirm(row: any) {
  const seq=++probeId
  probing.value=false
  invoice.value = row
  inventory.value = !!row.original_stock
  allocations.value = [{}]
  tax.value = ''
  mode.value='confirm'
  if(row.direction==='purchase'&&!row.original){
    probing.value=true
    try{
      const result=await api(root+'invoices/',{params:{receipts:row.id,probe:1}})
      if(seq===probeId && mode.value==='confirm' && result.data.available)inventory.value=true
    }finally{if(seq===probeId)probing.value=false}
  }
}
async function refresh(){
  const id=invoice.value.id,originalRows=allocations.value
  refreshing.value=true
  try{
    const result=await api<any[]>(root+'invoices/'+id+'/confirm/',{method:'POST',data:{receipts:true,selected:allocations.value.map(a=>a.source).filter(Boolean)}})
    if(id===invoice.value.id&&originalRows===allocations.value&&inventory.value){
      for(const line of allocations.value){
        if(!line.source)continue
        const latest=result.data.find(r=>r.id===line.source)
        line.stale=!latest||latest.version!==line.version
        if(latest&&!line.stale)line.selected.open_quantity=latest.open_quantity
      }
    }
  }finally{refreshing.value=false}
}
function choose(line:any,row:any){
  Object.assign(line,{selected:row,source:row.id,unit:row.unit,version:row.version,stale:false})
}
async function save() {
  const path = mode.value === 'add' ? 'invoices/' : 'invoices/' + invoice.value.id + '/confirm/'
  const data = mode.value==='add'?form.value:{allocations:allocations.value.map(({source,selected,stale,...row})=>
    inventory.value?{...row,stock_source:source}:{...row,source}),tax_treatment:tax.value||undefined}
  if (saving.value || probing.value || refreshing.value) return
  saving.value = true
  try { await api(root + path, {method: 'POST', data}) } finally { saving.value = false }
  mode.value = ''
  await read()
}
async function cancel(row: any) {
  try { await ElMessageBox.confirm('作废这张发票登记？', '作废发票') } catch { return }
  await api(root + 'invoices/' + row.id + '/void/', {method: 'POST'})
  await read()
}
</script>

<template>
  <el-button @click="show = true; read()">发票台账</el-button>
  <el-dialog v-model="show" title="发票台账" width="min(1050px, 95vw)">
    <el-form inline>
      <el-input v-model="search" clearable placeholder="发票代码、号码或往来单位" style="width: 260px" @keyup.enter="read()"/>
      <el-button @click="read()">查询</el-button>
      <el-button v-if="can('invoice-add')" type="primary" @click="add">登记发票</el-button>
    </el-form>
    <el-table :data="rows" border>
      <el-table-column prop="invoice_code" label="发票代码"/>
      <el-table-column prop="number" label="号码"/>
      <el-table-column v-if="rows.some(r=>r.original)" prop="original_label" label="对应蓝票" min-width="135"/>
      <el-table-column prop="invoice_date" label="开票日期"/>
      <el-table-column prop="partner_name" label="往来单位" min-width="135"/><el-table-column prop="partner_code" label="往来编码"/>
      <el-table-column align="right" prop="net" label="净额"/>
      <el-table-column align="right" prop="tax" label="税额"/>
      <el-table-column label="状态"><template #default="{row}">{{ names[row.status] }}</template></el-table-column>
      <el-table-column label="凭证"><template #default="{row}">
        <span v-if="row.status==='confirmed' && row.matched_stock && !row.vouchers.length">已匹配，按月制证</span>
        <router-link v-for="id in row.vouchers" :key="id" :to="{path: '/finance/generation', query: {voucher: id}}"
          @click="show = false">{{ row.voucher_labels?.[id] || id }} </router-link>
      </template></el-table-column>
      <el-table-column label="操作" width="146"><template #default="{row}">
        <el-button v-if="row.match_count" link @click="history(row.id)">明细 ({{row.match_count}})</el-button>
        <el-button v-if="row.status === 'pending' && can('invoice-confirm')" link @click="confirm(row)">匹配</el-button>
        <el-button v-if="row.status !== 'voided' && can('invoice-void')" link @click="cancel(row)">作废</el-button>
      </template></el-table-column>
    </el-table>
    <el-pagination :current-page="page" :page-size="30" :total="total" layout="total,prev,pager,next" @current-change="read"/>
  </el-dialog>
  <el-dialog title="发票匹配明细" :model-value="!!details" @close="details=undefined">
    <el-table :data="details">
      <el-table-column label="来源类型" prop="source_kind" min-width="105"/>
      <el-table-column label="来源与明细" prop="source" min-width="180"/>
      <el-table-column label="数量" prop="quantity"/><el-table-column label="单位" prop="unit"/>
      <el-table-column label="净额" prop="net"/><el-table-column label="税额" prop="tax"/>
    </el-table>
  </el-dialog>
  <el-dialog :model-value="!!mode" :title="mode === 'add' ? '登记发票' : '匹配 ' + invoice?.number"
    width="min(920px, 95vw)" @close="mode = ''">
    <el-form v-if="mode === 'add'" label-width="110px">
      <el-form-item label="方向"><el-select v-model="form.direction" @change="form.partner = undefined;clearBlue()">
        <el-option label="采购发票" value="purchase"/><el-option label="销售发票" value="sale"/>
      </el-select></el-form-item>
      <el-form-item label="往来单位"><AuxSelect v-model="form.partner" :family="form.direction==='purchase'?'supplier':'customer'" :day="form.invoice_date" @change="clearBlue"  /></el-form-item>
      <el-form-item label="发票号码"><el-input v-model="form.number"/></el-form-item>
      <el-form-item label="发票代码"><el-input v-model="form.invoice_code" placeholder="票面有代码时填写"/></el-form-item>
      <el-form-item label="开票日期"><el-date-picker v-model="form.invoice_date" @change="clearBlue" value-format="YYYY-MM-DD"/></el-form-item>
      <el-form-item label="发票种类"><el-input v-model="form.kind"/></el-form-item>
      <el-form-item label="票据载体"><el-select v-model="form.medium" clearable>
        <el-option label="电子" value="electronic"/><el-option label="纸质" value="paper"/>
      </el-select></el-form-item>
      <el-form-item label="不含税金额"><el-input v-model="form.net"/></el-form-item>
      <el-form-item label="票面税额"><el-input v-model="form.tax"/></el-form-item>
      <el-form-item label="红票对应蓝票"><RecordPicker kind="blue" title="选择原蓝票" :disabled="!form.partner"
        :path="root+'invoices/'" :params="{blue:1,red_date:form.invoice_date||undefined,direction:form.direction,partner:form.partner}"
        :selected="selectedBlue" clearable @clear="clearBlue" @select="r=>{form.original=r.id;selectedBlue=r}"/></el-form-item>
    </el-form>
    <template v-else-if="mode === 'confirm'">
      <p>票面净额 {{ invoice.net }}　税额 {{ invoice.tax }}</p>
      <el-checkbox v-if="invoice.direction==='purchase' && !invoice.original" :disabled="probing||refreshing" v-model="inventory" @change="allocations=[{}]; tax=''">按本月收货明细匹配</el-checkbox>
      <el-button v-if="inventory && !invoice.original" :loading="refreshing" @click="refresh">刷新收货</el-button>
      <p v-if="invoice.direction==='purchase'">{{inventory ? '仅匹配收货，按月制证。' : '核销原暂估或外修凭证，确认时生成差额或应付草稿。'}}
        {{invoice.original ? '红票沿用原蓝票来源。' : '上期收货请在库存核算办理跨期到票。'}}</p>
      <p v-if="invoice.original">红票请填负金额和负税额，冲回数量填{{ inventory ? '正数' : '负数' }}。</p>
      <el-select v-if="invoice.direction === 'purchase' && Number(invoice.tax) && !invoice.original" v-model="tax" placeholder="进项税处理">
        <el-option label="可抵扣" value="deductible"/><el-option label="待确定用途" value="pending"/>
        <el-option label="计入成本" value="cost"/>
      </el-select>
      <el-table :data="allocations">
        <el-table-column label="原单明细" min-width="260"><template #default="{row}">
          <RecordPicker :disabled="probing||refreshing" :kind="inventory?'stock':invoice.direction==='purchase'?'invoice-purchase':'invoice-sale'"
            :title="inventory?'选择收货明细':invoice.direction==='purchase'?'选择原暂估':'选择送货明细'"
            :path="root+(inventory?'invoices/':'generation-links/')"
            :params="inventory?{receipts:invoice.id}:{invoice:invoice.id,targets:invoice.direction==='purchase'?'invoice-purchase':'invoice-sale',partner_item:invoice.partner}"
            :selected="row.selected" @select="r=>choose(row,r)"/>
          <div v-if="row.stale">请重新核对收货版本</div>
          <div v-else-if="row.selected">可匹配 {{row.selected.open_quantity}}{{row.unit}}</div>
        </template></el-table-column>
        <el-table-column v-for="[key, label] in [['quantity', '数量'], ['unit', '单位'], ['net', '净额'], ['tax', '税额']]"
          :key="key" :label="label" :align="key==='unit'?'left':'right'"><template #default="{row}"><el-input v-model="row[key]" :input-style="{textAlign:key==='unit'?'left':'right'}" /></template></el-table-column>
        <el-table-column v-if="invoice.direction === 'purchase' && !inventory" label="价差科目" min-width="155"><template #default="{row}">
          <el-select v-model="row.variance_account" clearable filterable placeholder="沿用原价差或入账科目">
            <el-option v-for="item in reference?.accounts" :key="item.id" :value="item.id" :label="item.code + ' ' + item.name"/>
          </el-select>
        </template></el-table-column>
        <el-table-column label="操作" width="66"><template #default="{$index}">
          <el-button link @click="allocations.splice($index, 1)">移除</el-button>
        </template></el-table-column>
      </el-table>
      <el-button @click="allocations.push({})">添加匹配行</el-button>
    </template>
    <template #footer><el-button type="primary" :loading="saving" :disabled="probing || refreshing || (mode==='confirm' && allocations.some(a=>a.stale))" @click="save">{{ mode === 'add' ? '登记' : '确认匹配' }}</el-button></template>
  </el-dialog>
</template>
