<script setup lang="ts">
import AuxSelect from "./AuxSelect.vue"
import { namedMaterial } from '../erp/source-form'
import { computed, ref } from 'vue'
import { ElMessageBox } from 'element-plus'
import { api } from '../../api'
import { useAccount } from '../../store'

const props = defineProps<{reference?: any}>()
const session = useAccount()
const can = (action: string) => session.can('finance_generation:' + action)
const root = '/api/plugins/finance/'
const rows = ref<any[]>([])
const sources = ref<any[]>([])
const inventory = ref(false)
const saving = ref(false)
let searchRequest = 0
const search = ref('')
const show = ref(false)
const mode = ref('')
const invoice = ref<any>()
const form = ref<any>({})
const allocations = ref<any[]>([])
const tax = ref('')
const originals = computed(() => rows.value.filter(row => row.status === 'confirmed' && !row.original &&
  row.direction === form.value.direction && row.partner === form.value.partner))
const names: Record<string, string> = { pending: '待匹配', confirmed: '已确认', voided: '已作废' }

async function read() {
  rows.value = (await api<any[]>(root + 'invoices/', {params: {number: search.value || undefined}})).data
}
function add() {
  form.value = {direction: 'purchase'}
  mode.value = 'add'
}
async function confirm(row: any) {
  invoice.value = row
  inventory.value = !!row.original_stock
  allocations.value = [{}]
  tax.value = ''
  sources.value = []
  mode.value = 'confirm'
  if (row.direction === 'purchase' && !row.original) {
    const receipt = await api<any[]>(root + 'invoices/', {params:{receipts:row.id}})
    if (invoice.value !== row || !mode.value) return
    if (receipt.data.length) {
      inventory.value = true
      sources.value = receipt.data
      return
    }
  }
  await loadSources('')
}
async function loadSources(search: string, refresh=false) {
  const row = invoice.value
  const ticket = ++searchRequest
  const response = inventory.value
    ? refresh ? await api<any[]>(root + 'invoices/' + row.id + '/confirm/', {method:'POST',data:{receipts:true}})
      : await api<any[]>(root + 'invoices/', {params:{receipts: row.id,search}})
    : await api<any[]>(root + 'generation-links/', { params: {
    targets: row.direction === 'purchase' ? 'invoice-purchase' : 'invoice-sale',
    partner_item: row.partner, invoice: row.id, search: search || undefined, limit: 50,
  }})
  if (ticket===searchRequest) sources.value=response.data
}
function useSource(line: any) {
  const source = sources.value.find(row => row.id === line.source)
  line.unit = source?.unit || ''
  if (inventory.value) line.version=source?.version
}
async function save() {
  const path = mode.value === 'add' ? 'invoices/' : 'invoices/' + invoice.value.id + '/confirm/'
  const data = mode.value === 'add' ? form.value : {allocations: inventory.value
    ? allocations.value.map(({source,...row}) => ({...row,stock_source:source})) : allocations.value, tax_treatment: tax.value || undefined}
  if (saving.value) return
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
      <el-input v-model="search" clearable placeholder="发票号码" style="width: 220px" @keyup.enter="read"/>
      <el-button @click="read">查询</el-button>
      <el-button v-if="can('invoice-add')" type="primary" @click="add">登记发票</el-button>
    </el-form>
    <el-table :data="rows" border>
      <el-table-column prop="number" label="号码"/>
      <el-table-column prop="invoice_date" label="开票日期"/>
      <el-table-column prop="partner_code" label="往来编码"/>
      <el-table-column align="right" prop="net" label="净额"/>
      <el-table-column align="right" prop="tax" label="税额"/>
      <el-table-column label="状态"><template #default="{row}">{{ names[row.status] }}</template></el-table-column>
      <el-table-column label="凭证"><template #default="{row}">
        <span v-if="row.status==='confirmed' && row.allocations[0]?.stock_source && !row.vouchers.length">已匹配，按月制证</span>
        <router-link v-for="id in row.vouchers" :key="id" :to="{path: '/finance/generation', query: {voucher: id}}"
          @click="show = false">{{ id }} </router-link>
      </template></el-table-column>
      <el-table-column label="操作" width="146"><template #default="{row}">
        <el-button v-if="row.status === 'pending' && can('invoice-confirm')" link @click="confirm(row)">匹配</el-button>
        <el-button v-if="row.status !== 'voided' && can('invoice-void')" link @click="cancel(row)">作废</el-button>
      </template></el-table-column>
    </el-table>
  </el-dialog>
  <el-dialog :model-value="!!mode" :title="mode === 'add' ? '登记发票' : '匹配 ' + invoice?.number"
    width="min(920px, 95vw)" @close="mode = ''">
    <el-form v-if="mode === 'add'" label-width="110px">
      <el-form-item label="方向"><el-select v-model="form.direction" @change="form.partner = form.original = undefined">
        <el-option label="采购发票" value="purchase"/><el-option label="销售发票" value="sale"/>
      </el-select></el-form-item>
      <el-form-item label="往来单位"><AuxSelect v-model="form.partner" :family="form.direction==='purchase'?'supplier':'customer'" @change="form.original = undefined"  /></el-form-item>
      <el-form-item label="发票号码"><el-input v-model="form.number"/></el-form-item>
      <el-form-item label="发票代码"><el-input v-model="form.invoice_code" placeholder="票面有代码时填写"/></el-form-item>
      <el-form-item label="开票日期"><el-date-picker v-model="form.invoice_date" value-format="YYYY-MM-DD"/></el-form-item>
      <el-form-item label="发票种类"><el-input v-model="form.kind"/></el-form-item>
      <el-form-item label="票据载体"><el-select v-model="form.medium" clearable>
        <el-option label="电子" value="electronic"/><el-option label="纸质" value="paper"/>
      </el-select></el-form-item>
      <el-form-item label="不含税金额"><el-input v-model="form.net"/></el-form-item>
      <el-form-item label="票面税额"><el-input v-model="form.tax"/></el-form-item>
      <el-form-item label="红票对应蓝票"><el-select v-model="form.original" clearable filterable>
        <el-option v-for="item in originals" :key="item.id" :label="item.number" :value="item.id"/>
      </el-select></el-form-item>
    </el-form>
    <template v-else-if="mode === 'confirm'">
      <p>票面净额 {{ invoice.net }}　税额 {{ invoice.tax }}</p>
      <el-checkbox v-if="invoice.direction==='purchase' && !invoice.original" v-model="inventory" @change="allocations=[{}]; sources=[]; tax=''; loadSources('',inventory)">按本月收货明细匹配</el-checkbox>
      <p v-if="invoice.direction==='purchase'">{{inventory ? '仅匹配收货，按月制证。' : '核销原暂估或外修凭证，确认时生成差额或应付草稿。'}}
        {{invoice.original ? '红票沿用原蓝票来源。' : '上期收货请在库存核算办理跨期到票。'}}</p>
      <p v-if="invoice.original">红票请填负金额和负税额，冲回数量填{{ inventory ? '正数' : '负数' }}。</p>
      <el-select v-if="invoice.direction === 'purchase' && Number(invoice.tax) && !invoice.original" v-model="tax" placeholder="进项税处理">
        <el-option label="可抵扣" value="deductible"/><el-option label="待确定用途" value="pending"/>
        <el-option label="计入成本" value="cost"/>
      </el-select>
      <el-table :data="allocations">
        <el-table-column label="原单明细" min-width="260"><template #default="{row}">
          <el-select v-model="row.source" filterable remote :remote-method="loadSources" @change="useSource(row)">
            <el-option v-for="item in sources" :key="item.id"
              :label="[item.reference, item.source || (inventory ? item.source_id : ''), item.voucher_date].filter(Boolean).join(' / ') + (item.material_name ? ' · ' + namedMaterial(item.material_code,item.material_name) : '') + ' · 原 ' + item.quantity + item.unit + ' · 可匹配 ' + item.open_quantity + item.unit"
              :value="item.id"/>
          </el-select>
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
    <template #footer><el-button type="primary" :loading="saving" @click="save">{{ mode === 'add' ? '登记' : '确认匹配' }}</el-button></template>
  </el-dialog>
</template>
