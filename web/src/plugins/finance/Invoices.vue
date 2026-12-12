<script setup lang="ts">
import { namedMaterial } from '../erp/source-form'
import { computed, ref } from 'vue'
import { ElMessageBox } from 'element-plus'
import { api } from '../../api'
import { useAccount } from '../../store'

const props = defineProps<{reference?: any; equipment?:any}>()
const emit=defineEmits(['change'])
const ownReference=ref<any>()
const reference=computed(()=>props.reference || ownReference.value)
const scope=computed(()=>props.equipment?{book:props.equipment.book}:{})
const thisOrder=ref(true)
const session = useAccount()
const can = (action: string) => props.equipment ? props.equipment.invoice_actions.includes(action) : session.can('finance_generation:' + action)
const root = '/api/plugins/finance/'
const rows = ref<any[]>([])
const sources = ref<any[]>([])
const search = ref('')
const show = ref(false)
const mode = ref('')
const invoice = ref<any>()
const form = ref<any>({})
const allocations = ref<any[]>([])
const tax = ref('')
const category = computed(() => reference.value?.categories.find((row: any) =>
  row.code === (form.value.direction === 'purchase' ? 'supplier' : 'customer')))
const partners = computed(() => reference.value?.items.filter((row: any) => row.category_id === category.value?.id) ?? [])
const originals = computed(() => rows.value.filter(row => row.status === 'confirmed' && !row.original &&
  row.direction === form.value.direction && row.partner === form.value.partner))
const names: Record<string, string> = { pending: '待匹配', confirmed: '已确认', voided: '已作废' }

async function openLedger(){
  if(props.equipment)ownReference.value=(await api(root+'reference/',{params:scope.value})).data
  await read()
  show.value=true
}
async function read() {
  rows.value = (await api<any[]>(root + 'invoices/', {params: {...scope.value,partner:props.equipment?.supplier,number: search.value || undefined}})).data
}
function add() {
  form.value = {direction: 'purchase',partner:props.equipment?.supplier}
  mode.value = 'add'
}
async function confirm(row: any) {
  invoice.value = row
  const words = reference.value?.words ?? []
  form.value = {voucher_word: (words.length === 1 ? words[0] : words.find((w:any) => w.name === '记'))?.id}
  allocations.value = [{}]
  tax.value = ''
  sources.value = []
  mode.value = 'confirm'
  await loadSources('')
}
async function loadSources(search: string) {
  const row = invoice.value
  sources.value = (await api<any[]>(root + 'generation-links/', { params: {
    ...scope.value, equipment_order:thisOrder.value ? props.equipment?.id : undefined,
    targets: row.direction === 'purchase' ? 'invoice-purchase' : 'invoice-sale',
    partner: row.partner_code, invoice: row.id, search: search || undefined, limit: 50,
  }})).data.filter(item=>Number(item.open_quantity)>0)
}
function useSource(line: any) {
  line.unit = sources.value.find(row => row.id === line.source)?.unit || ''
}
async function save() {
  const path = mode.value === 'add' ? 'invoices/' : 'invoices/' + invoice.value.id + '/confirm/'
  const data = mode.value === 'add' ? form.value : {allocations: allocations.value, voucher_word: form.value.voucher_word, tax_treatment: tax.value || undefined}
  await api(root + path, {method: 'POST', data, params:scope.value})
  mode.value = ''
  await read()
}
async function cancel(row: any) {
  try { await ElMessageBox.confirm('作废这张发票登记？', '作废发票') } catch { return }
  await api(root + 'invoices/' + row.id + '/void/', {method: 'POST',params:scope.value})
  await read()
}
</script>

<template>
  <el-button @click="openLedger">发票台账</el-button>
  <el-dialog v-model="show" append-to-body @closed="emit('change')" title="发票台账" width="min(1050px, 95vw)">
    <el-form inline>
      <el-input v-model="search" clearable placeholder="发票号码" style="width: 220px" @keyup.enter="read"/>
      <el-button @click="read">查询</el-button>
      <el-button v-if="can('invoice-add')" type="primary" @click="add">登记发票</el-button>
    </el-form>
    <el-table :data="rows" border>
      <el-table-column prop="number" label="号码"/>
      <el-table-column prop="invoice_date" label="开票日期"/>
      <el-table-column prop="partner_code" label="往来编码"/>
      <el-table-column prop="net" label="净额"/>
      <el-table-column prop="tax" label="税额"/>
      <el-table-column label="状态"><template #default="{row}">{{ names[row.status] }}</template></el-table-column>
      <el-table-column label="凭证"><template #default="{row}">
        <template v-if="!equipment || equipment.can_view_voucher">
          <router-link v-for="id in row.vouchers" :key="id" :to="{path: equipment?'/oa/vouchers':'/finance/generation', query: {voucher: id,...scope}}"
            @click="show = false">{{ id }} </router-link>
        </template>
      </template></el-table-column>
      <el-table-column label="操作" width="146"><template #default="{row}">
        <el-button v-if="row.status === 'pending' && can('invoice-confirm')" link @click="confirm(row)">匹配</el-button>
        <el-button v-if="row.status !== 'voided' && can('invoice-void')" link @click="cancel(row)">作废</el-button>
      </template></el-table-column>
    </el-table>
  </el-dialog>
  <el-dialog append-to-body :model-value="!!mode" :title="mode === 'confirm' ? '匹配 ' + invoice.number : '登记发票'"
    width="min(920px, 95vw)" @close="mode = ''">
    <el-form v-if="mode === 'add'" label-width="110px">
      <el-form-item label="方向"><el-select v-model="form.direction" :disabled="!!equipment" @change="form.partner = form.original = undefined">
        <el-option label="采购发票" value="purchase"/><el-option label="销售发票" value="sale"/>
      </el-select></el-form-item>
      <el-form-item label="往来单位"><el-select v-model="form.partner" :disabled="!!equipment" filterable @change="form.original = undefined">
        <el-option v-for="item in partners" :key="item.id" :label="item.code + ' ' + item.name" :value="item.id"/>
      </el-select></el-form-item>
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
      <el-form-item v-if="reference" label="凭证字" required>
        <el-select v-model="form.voucher_word" no-data-text="请先配置本账套凭证字">
          <el-option v-for="word in reference.words" :key="word.id" :value="word.id" :label="word.name"/>
        </el-select>
      </el-form-item>
      <p>票面净额 {{ invoice.net }}　税额 {{ invoice.tax }}</p>
      <el-select v-if="invoice.direction === 'purchase' && Number(invoice.tax) && !invoice.original" v-model="tax" placeholder="进项税处理">
        <el-option label="可抵扣" value="deductible"/><el-option label="待确定用途" value="pending"/>
        <el-option label="计入成本" value="cost"/>
      </el-select>
      <el-checkbox v-if="equipment" v-model="thisOrder" @change="loadSources('')">只看本采购单 {{equipment.number}}</el-checkbox>
      <el-table :data="allocations">
        <el-table-column label="原单明细" min-width="260"><template #default="{row}">
          <el-select v-model="row.source" filterable remote :remote-method="loadSources" @change="useSource(row)">
            <el-option v-for="item in sources" :key="item.id"
              :label="item.reference + ' / ' + item.source_id + (item.material_name ? ' · ' + namedMaterial(item.material_code,item.material_name) : '') + ' · 原 ' + item.quantity + item.unit + ' · 可匹配 ' + item.open_quantity + item.unit"
              :value="item.id"/>
          </el-select>
        </template></el-table-column>
        <el-table-column v-for="[key, label] in [['quantity', '数量'], ['unit', '单位'], ['net', '净额'], ['tax', '税额']]"
          :key="key" :label="label"><template #default="{row}"><el-input v-model="row[key]"/></template></el-table-column>
        <el-table-column v-if="invoice.direction === 'purchase'" label="价差科目" min-width="155"><template #default="{row}">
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
    <template #footer><el-button type="primary" @click="save">{{ mode === 'add' ? '登记' : '确认匹配' }}</el-button></template>
  </el-dialog>
</template>
