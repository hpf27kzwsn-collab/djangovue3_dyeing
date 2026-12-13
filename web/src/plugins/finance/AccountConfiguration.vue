<script setup lang="ts">
import AuxSelect from "./AuxSelect.vue"
import { computed, onMounted, ref, watch } from 'vue'
import { ElMessage, ElMessageBox, type UploadFile } from 'element-plus'
import { api } from '../../api'
import { useAccount } from '../../store'

defineProps<{accountsOnly?:boolean}>()
const session = useAccount()
const base = '/api/plugins/finance/configuration/'
const allowed = (key: string) => session.can('finance_settings:' + key)
const data = ref<any>()
const period = ref<number>()
const tab = ref('config-accounts')
const approval = ref<any>({ action: 'partner', role: 'supplier', method: 'lot' })
const approving = ref(false)
const candidates = ref<any[]>([])
let lookupId = 0
async function lookup(search = '') {
  const id = ++lookupId
  const action = approval.value.action === 'partner' ? 'find-partner' : 'find-receipt'
  const result = await api<any[]>(base + 'bindings/', {method: 'POST', data: {action, period: period.value, search}})
  if (id === lookupId) candidates.value = result.data
}
watch([period, () => approval.value.action], () => {
  ++lookupId
  candidates.value = []
  approval.value.head = approval.value.master = undefined
})
async function approveBinding() {
  if (approving.value || !period.value) return
  await ElMessageBox.confirm('确认按所选会计期间登记？请核对正式档案、计价范围及依据。', '确认财务关联')
  approving.value = true
  try {
    const {data: saved} = await api<any>(base + 'bindings/', {
      method: 'POST', data: {...approval.value, period: period.value},
    })
    ElMessage.success('已登记，记录编号 ' + saved.id)
    approval.value = {action: approval.value.action, role: 'supplier', method: 'lot'}
    await load()
  } finally { approving.value = false }
}
const filter = ref('')
const record = ref<any>()
const editing = ref<'account' | 'item' | ''>('')
const archive = ref(''), archiveItem = ref<number>(), archiveChoices = ref<any[]>([])
const archiveKind = ref(''), archiveMore = ref(false), archiveSearch = ref(''), archiveOffset = ref(0)
const itemCategory = ref<number>(), itemArchive = ref<string>(), itemKind = ref<string>(), itemState = ref<boolean>()
const stockChoices = ref<any[]>([])
async function findStock(search='') {
  const archive=stockSources[stockKind.value]
  const result=await api<any>(base,{params:{archive,search}})
  if(archive===stockSources[stockKind.value]) stockChoices.value=result.data.rows
}
const rule = ref<number>()
const trade = ref('')
const ruleForm = ref<any>({ aux: {} })
const stockKind = ref('')
const stockForm = ref<any>({ items: {} })
const stockItem = ref<string>()
const costRole = ref('')
const costAccount = ref<number>()
const sales = ref<any>({})
const reportGroup = ref('assets')
const reportKey = ref('')
const reportTerms = ref<any[]>([])
const preview = ref<any[]>()
const busy = ref(false)
const accounts = computed<any[]>(() => data.value?.accounts ?? [])
const leaves = computed(() => accounts.value.filter(row => row.enabled && !accounts.value.some(child => child.parent_id === row.id)))
const categories = computed<any[]>(() => data.value?.categories ?? [])
const materialCategory = computed(() => categories.value.find(row => row.code === 'material')?.id)
const materialArchives = ['fabric', 'stuff', 'article', 'cook']
const archiveCategories = (key?: string) => data.value?.material_categories?.[key ?? ''] ?? []
const materialClass = (row: any) => archiveCategories(row.source_archive)
  .find((option: any) => option.code === row.archive_record?.kind)?.name ?? row.archive_record?.kind ?? ''
const filteredItems = ref<any[]>([]), itemPage = ref(1), itemMore = ref(false)
let itemRequest = 0
async function listItems(page = 1) {
  const id = ++itemRequest
  if (tab.value !== 'config-items') return
  const {data:result} = await api<any>(base,{params:{aux:1,page,category:itemCategory.value,state:itemState.value,
    item_archive:itemArchive.value,item_kind:itemKind.value,search:filter.value}})
  if (id !== itemRequest) return
  filteredItems.value=result.items
  itemPage.value=page
  itemMore.value=result.more
}
watch([tab,filter,itemCategory,itemArchive,itemKind,itemState],()=>listItems())
const stockSources: Record<string, string> = {'stuff-in': 'stuff', 'article-in': 'article', 'fabric-in': 'fabric'}
const editable = computed(() => allowed('configure') && !!period.value &&
  !data.value?.periods.find((row: any) => row.id === period.value)?.is_closed)
const selectedRule = computed(() => data.value?.rules.find((row: any) => row.id === rule.value))
const derivedAccount = computed(() => {
  const row = selectedRule.value
  return row && (row.side === 'D' && stockNames[row.rule__code] ? '按物料科目设置取值' :
    row.rule__code === 'invoice' && row.component === 'estimate' ? '按已匹配的原暂估凭证取值' :
    ['allowance','deduction','claim','advance-apply'].includes(row.rule__code) && row.side === 'C'
      ? '按已匹配的原应收凭证取值' : '')
})
const reportRows = computed<any[]>(() => data.value?.report_rows[reportGroup.value] ?? [])
const categoryName = (id: number) => categories.value.find(row => row.id === id)?.name
const accountName = (id: number) => {
  const account = accounts.value.find(row => row.id === id)
  return account ? account.code + ' ' + account.name : ''
}
const periodName = (row: any) => `${row.year}-${String(row.month).padStart(2, '0')}${row.is_closed ? '（已结账）' : ''}`
const search = (row: any) => !filter.value || `${row.code} ${row.name}`.toLowerCase().includes(filter.value.toLowerCase())
const accountRows = computed(() => {
  if (filter.value.trim()) return accounts.value.filter(search)
  const map = new Map(accounts.value.map(row => [row.id, {...row, children: [] as any[]}]))
  const roots: any[] = []
  for (const row of map.values()) {
    const parent = map.get(row.parent_id)
    if (parent) parent.children.push(row)
    else roots.push(row)
  }
  return roots
})
const sourceNames: Record<string, string> = {
  'confirmed-project': '验收确认的工卡',
  partner: '单据或对应往来单位', material: '已确认存货项目', 'source-material': '原单明细物料',
  project: '原工卡成本项目', department: '来源部门', bank: '资金账户', original: '对应原凭证',
}
const areas: Record<string, string> = {assets: '资产负债表 · 资产', liabilities: '资产负债表 · 负债与权益',
  income: '利润表', reclassification: '资产负债表 · 余额重分类'}
const costNames: Record<string, string> = {
  'stuff-cost': '染化料领用成本', 'dye-cost': '染料领用成本', 'article-cost': '机物料领用成本',
  payroll: '工资计提成本', 'payroll-payable': '工资计提应付', overhead: '制造费用分配转入',
  'production-transfer': '生产成本结转转入', profit: '本年利润', retained: '未分配利润',
}
const stockNames: Record<string, string> = {'stuff-in': '染化料', 'article-in': '机物料', 'fabric-in': '自购坯料'}
const components: Record<string, string> = {gross: '价税合计', net: '不含税金额', tax: '税额',
  estimate: '暂估回冲额', applied: '核销金额', advance: '预收金额'}

async function load() {
  const response = await api(base, {params: {period: period.value}})
  data.value = response.data
  await listItems()
  period.value = data.value.period ?? undefined
  if (rule.value === undefined) rule.value = data.value.rules[0]?.id
  if (!stockKind.value) stockKind.value = 'stuff-in'
  if (!costRole.value) costRole.value = 'stuff-cost'
  if (!reportKey.value) reportKey.value = reportRows.value[0]?.[0] ?? ''
  syncRule()
  syncStock()
  syncCost()
  sales.value = {...data.value.values.sales}
  syncReport()
}
onMounted(load)

function syncRule() {
  if (!selectedRule.value) return
  const row = selectedRule.value
  const common = data.value.values.rules?.[row.id]
  const saved = trade.value ? data.value.values.rules?.[row.id + '.' + trade.value] ?? common : common
  const partner = /^(stuff-in|fabric-in|article-in|invoice|outwork|semi-outwork)$/.test(row.rule__code) ? 'supplier' : 'customer'
  const aux: Record<string, string> = row.with_auxiliary ? {[partner]: 'partner'} : {}
  if (row.side === 'D' && stockNames[row.rule__code]) aux.material = 'material'
  ruleForm.value = {account: saved?.account ?? row.account_id, aux: {...(saved?.aux ?? aux)}}
}
function ruleSources(category: string) {
  return data.value?.dimension_sources[selectedRule.value?.rule__code]?.[category] ?? []
}
function syncStock() {
  const saved = data.value?.values.materials?.[stockKind.value]
  stockForm.value = {account: saved?.account ?? accounts.value.find(row => row.code === data.value?.stock_roles[stockKind.value])?.id,
    by_code: {...saved?.by_code}}
  stockItem.value = undefined
  stockChoices.value = []
}
function syncCost() {
  costAccount.value = data.value?.values.cost?.[costRole.value] ??
    accounts.value.find(row => row.code === data.value?.cost_roles[costRole.value])?.id
}
function syncReport() {
  preview.value = undefined
  const saved = data.value?.values.reports?.[reportGroup.value]?.[reportKey.value]
  const defaults: string[] = reportRows.value.find(row => row[0] === reportKey.value)?.[2] ?? []
  const terms = defaults.flatMap(code => {
    const account = accounts.value.find(row => row.code === code)
    return account ? [{account: account.id, children: true, sign: 1, mode: 'net'}] : []
  })
  if (reportGroup.value === 'income' && reportKey.value === 'research') {
    const account = accounts.value.find(row => row.code === '530101')
    if (account) terms.push({account: account.id, children: true, sign: 1, mode: 'net'})
  }
  if (reportGroup.value === 'income' && reportKey.value === 'administration') {
    const account = accounts.value.find(row => row.code === '660219')
    if (account) terms.push({account: account.id, children: true, sign: -1, mode: 'net'})
  }
  reportTerms.value = (saved ?? terms).map((term: any) => ({...term}))
}
watch(reportGroup, () => { reportKey.value = reportRows.value[0]?.[0] ?? ''; syncReport() })

async function setValue(area: string, key: string | number, value: any, method = 'PUT') {
  busy.value = true
  try {
    const reply = await api(base, {method, data: {period: period.value, area, key: String(key), value}})
    if (method === 'POST') preview.value = reply.data
    else {
      data.value.values = reply.data
      ElMessage.success('会计配置已启用')
    }
  } finally { busy.value = false }
}
const accountHeaders = ['科目编码','科目名称','上级科目编码','余额方向（借/贷）','启用（是/否）','数量单位','必填核算类别（逗号分隔）']
async function templateAccounts() {
  const xlsx = await import('xlsx')
  const book = xlsx.utils.book_new()
  const sheet = xlsx.utils.aoa_to_sheet([accountHeaders])
  sheet['!cols'] = accountHeaders.map(title=>({wch:title.length*2+6}))
  xlsx.utils.book_append_sheet(book,sheet,'新增科目')
  xlsx.writeFile(book,'会计科目.xlsx')
}
async function importAccounts(file:File) {
  const xlsx = await import('xlsx')
  const book = xlsx.read(await file.arrayBuffer())
  const rows = xlsx.utils.sheet_to_json<string[]>(book.Sheets[book.SheetNames[0]],{header:1,raw:false,defval:''})
  if (!rows.length || accountHeaders.some((label,i)=>rows[0][i]!==label)) return ElMessage.error('请使用会计科目模板')
  const payload = []
  for (const [index,row] of rows.slice(1).entries()) {
    if (!row.some(v=>v.trim())) continue
    const [code,name,parent_code,side,state,unit,aux] = row.map(v=>v.trim())
    const aux_category_ids = aux.split(/[,，]/).filter(Boolean).map(key=>categories.value.find(c=>c.name===key.trim() || c.code===key.trim())?.id)
    if(!['借','贷'].includes(side) || !['是','否',''].includes(state) || aux_category_ids.includes(undefined))
      return ElMessage.error('第'+(index+2)+'行的方向、启用状态或核算类别不正确')
    payload.push({code,name,parent_code,direction:side==='借'?'D':'C',enabled:state!=='否',unit,is_quantity:!!unit,aux_category_ids})
  }
  if(!payload.length)return ElMessage.warning('表内没有科目')
  await ElMessageBox.confirm('新增 '+payload.length+' 个会计科目？')
  await api(base+'accounts/',{method:'POST',data:payload})
  await load()
  ElMessage.success('已导入 '+payload.length+' 个科目')
}
function edit(kind: 'account' | 'item', row?: any) {
  const fallback = kind === 'account' ? {code: '', name: '', enabled: true, direction: 'D',
    unit: '', is_quantity: false, parent_id: null, aux_category_ids: []} : {code: '', name: '', enabled: true}
  record.value = {...(row ?? fallback)}
  editing.value = kind
  archive.value = row?.source_archive ?? ''
  archiveKind.value = ''
  archiveItem.value = row?.archive_record?.id
  archiveChoices.value = row?.archive_record ? [{ ...row.archive_record, code: row.code, name: row.name }] : []
  if (archive.value) void loadArchives()
}
const archiveKinds = computed(() => {
  const category = categories.value.find(row => row.id === record.value?.category_id)?.code
  const byCategory: Record<string, string[]> = {customer: ['partners'], supplier: ['partners'],
    department: ['department'], material: materialArchives}
  return byCategory[category ?? ''] ?? []
})
function resetArchive() {
  archiveItem.value = undefined
  archiveChoices.value = []
  archiveMore.value = false
}
async function loadArchives(search = '', append = false) {
  if (!archive.value) return
  const source = archive.value, kind = archiveKind.value
  archiveSearch.value = search
  archiveOffset.value = append ? archiveOffset.value + 50 : 0
  const offset = archiveOffset.value
  const result = (await api(base, {params: {archive: source, search, kind, offset}})).data
  if (archive.value !== source || archiveKind.value !== kind || archiveSearch.value !== search) return
  const rows = Array.isArray(result) ? result : result.rows
  const keep = archiveChoices.value.filter(row => append || row.id === archiveItem.value)
  archiveChoices.value = [...new Map([...keep, ...rows].map(row => [row.id, row])).values()]
  archiveMore.value = result.more === true
}
function fillArchive() {
  const source = archiveChoices.value.find(row => row.id === archiveItem.value)
  if (source && !record.value.id) Object.assign(record.value, {code: source.code, name: source.name})
}
async function saveRecord() {
  const kind = editing.value
  const id = record.value.id
  await api(base + (kind === 'account' ? 'accounts/' : 'items/') + (id ? id + '/' : ''),
    {method: id ? 'PUT' : 'POST', data: kind === 'item' && record.value.category_id === materialCategory.value
      ? {...record.value, source_archive: archive.value, archive_id: archiveItem.value}
      : record.value})
  editing.value = ''
  await load()
  ElMessage.success('已保存')
}
async function deleteRecord(kind: 'account' | 'item', row: any) {
  await ElMessageBox.confirm(`删除 ${row.code} ${row.name}？`, '删除')
  await api(base + (kind === 'account' ? 'accounts/' : 'items/') + row.id + '/', {method: 'DELETE'})
  editing.value = ''
  await load()
}
function editDimensions(row: any) {
  const existing = data.value.values.dimensions?.[row.id]
  record.value = {...row, dimensionSettings: {...(existing ?? Object.fromEntries(row.aux_category_ids.map((id: number) =>
    [categories.value.find(category => category.id === id)?.code, 'required'])))}}
  editing.value = 'account'
}
function activeDimensions() {
  return Object.fromEntries(Object.entries(record.value.dimensionSettings ?? {}).filter(([, value]) => value))
}
const settingAccountRefs = computed(() => {
  const id = record.value?.id
  if (!id) return []
  const names = new Set<string>()
  for (const row of data.value.rules)
    if ((data.value.values.rules?.[row.id]?.account ?? row.account_id) === id) names.add(row.rule__name)
  for (const [key, entry] of Object.entries<any>(data.value.values.materials ?? {}))
    if (entry.account === id || Object.values(entry.by_code ?? entry.items ?? {}).includes(id)) names.add(stockNames[key])
  for (const [group, rows] of Object.entries<any[]>(data.value.report_rows))
    for (const [key, label, defaults] of rows) {
      const configured = data.value.values.reports?.[group]?.[key]
      if (configured ? configured.some((term: any) => term.account === id || term.children && parentHas(record.value, term.account)) :
        defaults.some((code: string) => record.value.code.startsWith(code))) names.add(label)
    }
  return [...names]
})
function parentHas(row: any, parentId: number): boolean {
  const parent = accounts.value.find(item => item.id === row.parent_id)
  return !!parent && (parent.id === parentId || parentHas(parent, parentId))
}
</script>

<template>
  <div v-if="data" class="account-configuration">
    <div v-if="!accountsOnly" class="config-period">
      <span>配置生效期间</span>
      <el-select filterable v-model="period" @change="load">
        <el-option v-for="row in data.periods" :key="row.id" :value="row.id" :label="periodName(row)" />
      </el-select>
    </div>
    <el-tabs v-model="tab">
      <el-tab-pane label="会计科目" name="config-accounts">
        <div class="toolbar">
          <el-input v-model="filter" placeholder="科目编码或名称" clearable />
          <el-button v-if="allowed('account-add')" type="primary" @click="edit('account')">新增科目</el-button>
          <template v-if="allowed('account-add')">
            <el-button @click="templateAccounts">科目模板</el-button>
            <el-upload :show-file-list="false" :auto-upload="false" accept=".xlsx" @change="(file:UploadFile)=>file.raw && importAccounts(file.raw)"><el-button>导入科目</el-button></el-upload>
          </template>
        </div>
        <el-table :data="accountRows" row-key="id" max-height="480">
          <el-table-column prop="code" label="科目编码" width="120" />
          <el-table-column prop="name" label="科目名称" />
          <el-table-column label="上级科目"><template #default="{row}">{{ accountName(row.parent_id) }}</template></el-table-column>
          <el-table-column label="状态" width="90"><template #default="{row}">{{ row.enabled ? '启用' : '停用' }}</template></el-table-column>
          <el-table-column label="操作" width="180"><template #default="{row}">
            <el-button link type="primary" @click="editDimensions(row)">{{ allowed('account-edit') ? '查看与配置' : '查看' }}</el-button>
            <el-button v-if="allowed('account-delete')" link type="danger" @click="deleteRecord('account', row)">删除</el-button>
          </template></el-table-column>
        </el-table>
      </el-tab-pane>
      <template v-if="!accountsOnly">
      <el-tab-pane label="核算项目" name="config-items" lazy>
        <div class="toolbar">
          <el-input v-model="filter" placeholder="项目编码或名称" clearable />
          <el-select filterable v-model="itemCategory" aria-label="核算类别" placeholder="全部核算类别" clearable
            @change="itemArchive = undefined; itemKind = undefined">
            <el-option v-for="category in categories" :key="category.id" :label="category.name" :value="category.id" />
          </el-select>
          <template v-if="itemCategory && itemCategory === materialCategory">
            <el-select filterable v-model="itemArchive" aria-label="所属档案" placeholder="全部档案" clearable
              @change="itemKind = undefined">
              <el-option v-for="key in materialArchives" :key="key" :label="data.archives[key]" :value="key" />
              <el-option label="待确认档案" value="unbound" />
            </el-select>
            <el-select filterable v-if="itemArchive" v-model="itemKind" aria-label="原业务分类" placeholder="全部原业务分类" clearable>
              <el-option v-for="option in archiveCategories(itemArchive)" :key="option.code" :label="option.name" :value="option.code" />
            </el-select>
          </template>
          <el-select v-model="itemState" aria-label="项目状态" placeholder="全部状态" clearable>
            <el-option label="启用" :value="true" /><el-option label="停用" :value="false" />
          </el-select>
          <el-button v-if="allowed('item-add')" type="primary" @click="edit('item')">新增核算项目</el-button>
        </div>
        <el-table :data="filteredItems" max-height="480">
          <el-table-column prop="code" label="项目编码" width="140" />
          <el-table-column prop="name" label="项目名称" />
          <el-table-column label="类别"><template #default="{row}">{{ categoryName(row.category_id) }}</template></el-table-column>
          <el-table-column label="所属档案"><template #default="{row}">{{ row.category_id === materialCategory
            ? (data.archives[row.source_archive] || '待确认档案') + (row.archive_issue ? ' · ' + row.archive_issue : '')
            : '' }}</template></el-table-column>
          <el-table-column label="原业务分类"><template #default="{row}">{{ materialClass(row) }}</template></el-table-column>
          <el-table-column label="状态" width="90"><template #default="{row}">{{ row.enabled ? '启用' : '停用' }}</template></el-table-column>
          <el-table-column label="操作" width="150"><template #default="{row}">
            <el-button v-if="allowed('item-edit')" link type="primary" @click="edit('item', row)">编辑</el-button>
            <el-button v-if="allowed('item-delete')" link type="danger" @click="deleteRecord('item', row)">删除</el-button>
          </template></el-table-column>
        </el-table>
        <el-pagination v-if="itemMore || itemPage>1" layout="prev, pager, next" :page-count="itemPage+(itemMore?1:0)" :current-page="itemPage" @current-change="listItems"/>
      </el-tab-pane>
      <el-tab-pane v-if="allowed('binding')" label="往来与计价政策" name="bindings">
        <el-form label-width="150px" style="max-width:680px">
          <el-form-item label="登记业务">
            <el-radio-group v-model="approval.action" @change="approval = {action: $event, role: 'supplier', method:'lot'}">
              <el-radio-button value="partner">往来关联</el-radio-button>
              <el-radio-button value="policy">材料计价</el-radio-button>
              <el-radio-button value="opening">期初未清明细</el-radio-button>
              <el-radio-button value="receipt-type">染化料入库性质</el-radio-button>
            </el-radio-group>
          </el-form-item>
          <template v-if="approval.action === 'partner'">
            <el-form-item label="角色"><el-radio-group v-model="approval.role" @change="approval.item = undefined">
              <el-radio value="supplier">供应商</el-radio><el-radio value="customer">客户</el-radio>
            </el-radio-group></el-form-item>
            <el-form-item label="业务主档"><el-select v-model="approval.master" filterable remote :remote-method="lookup"
              @visible-change="$event && lookup()" placeholder="按往来编码或名称搜索，最多显示 60 条">
              <el-option v-for="row in candidates" :key="row.id" :value="row.id" :label="row.label"/>
            </el-select></el-form-item>
            <el-form-item label="旧编码"><el-input v-model="approval.alias" placeholder="留空使用正式编码"/></el-form-item>
          </template>
          <template v-if="approval.action === 'opening'">
            <el-form-item label="来源"><el-select filterable v-model="approval.rule" @change="approval = {action:'opening', rule:$event}">
              <el-option v-for="r in [['fabric-in','坯布暂估'],['stuff-in','染化料暂估'],['article-in','机物料暂估'],['delivery','应收'],['production-transfer','完工库存'],['delivery-dispatch','发出未签收'],['inventory-lot','独立期初存货批次'],['bank-receipt','未拆税预收'],['bank-payment','预付'],['invoice','已到票应付']]" :key="r[0]" :label="r[1]" :value="r[0]"/>
            </el-select></el-form-item>
            <el-form-item label="期初分录 ID"><el-input-number v-model="approval.line" :min="1" :precision="0"/></el-form-item>
            <el-form-item label="原始行唯一编号"><el-input v-model="approval.reference"/></el-form-item>
            <el-form-item v-if="['production-transfer','delivery-dispatch'].includes(approval.rule)" :label="approval.rule === 'production-transfer' ? '原完工入库 ID' : '原发出明细 ID'"><el-input-number v-model="approval.origin_id" :min="1"/></el-form-item>
            <el-form-item v-if="approval.rule === 'inventory-lot'" label="实存仓位或匹号"><el-input v-model="approval.location"/></el-form-item>
            <el-form-item v-if="!['bank-payment','bank-receipt','invoice'].includes(approval.rule)" label="未清数量"><el-input v-model="approval.quantity"/></el-form-item>
            <el-form-item label="未清金额"><el-input v-model="approval.amount"/></el-form-item>
            <template v-if="approval.rule?.endsWith('-in')">
              <el-form-item label="原净实收数量"><el-input v-model="approval.original_qty" placeholder="批次计价时填写，含切换前已领用数量"/></el-form-item>
              <el-form-item label="盘点结存数量"><el-input v-model="approval.balance_qty"/></el-form-item>
              <el-form-item label="盘点结存成本"><el-input v-model="approval.balance_cost"/></el-form-item>
              <el-form-item label="期初存货分录 ID"><el-input-number v-model="approval.stock_line" :min="1" :precision="0"/></el-form-item>
              <el-form-item label="实存仓位或匹号"><el-input v-model="approval.location"/></el-form-item>
            </template>
          </template>
          <template v-if="approval.action === 'receipt-type'">
            <el-form-item label="本期待判定入库"><el-select v-model="approval.head" filterable remote :remote-method="lookup"
              @visible-change="$event && lookup()" placeholder="搜索入库单号或供应商编码，最多显示 60 条">
              <el-option v-for="row in candidates" :key="row.id" :value="row.id" :label="row.label"/>
            </el-select></el-form-item>
            <el-form-item label="核实性质"><el-radio-group v-model="approval.nature">
              <el-radio value="purchase">自购入库</el-radio><el-radio value="opening">期初承接</el-radio>
              <el-radio value="transfer">同货权调拨</el-radio>
            </el-radio-group></el-form-item>
          </template>
          <el-form-item v-else-if="approval.action !== 'opening' || approval.rule?.endsWith('-in')" label="核算项目">
            <AuxSelect v-model="approval.item" :endpoint="base" :family="approval.action==='partner'?approval.role:'material'" clearable :placeholder="approval.action==='partner'?'留空按正式编码复用或新建':'选择存货项目'"  />
          </el-form-item>
          <template v-if="approval.action === 'policy'">
            <el-form-item label="计价方法"><el-radio-group v-model="approval.method" @change="approval.cost_by_batch=false">
              <el-radio value="lot">按来源批次</el-radio><el-radio value="monthly">月末一次加权平均</el-radio>
            </el-radio-group></el-form-item>
            <el-form-item v-if="approval.method==='monthly'" label="分组">
              <el-checkbox v-model="approval.cost_by_batch">每个批号分别计算月均价（统一计价月份）</el-checkbox>
            </el-form-item>
            <el-form-item label="发出价差科目"><el-select v-model="approval.variance_account" clearable filterable>
              <el-option v-for="row in leaves.filter(r => /^6[46]/.test(r.code))" :key="row.id" :value="row.id" :label="accountName(row.id)"/>
            </el-select></el-form-item>
          </template>
          <el-form-item label="批准依据"><el-input v-model="approval.evidence" maxlength="255"/></el-form-item>
          <el-form-item><el-button type="primary" :loading="approving" :disabled="!approval.evidence" @click="approveBinding">确认登记</el-button></el-form-item>
        </el-form>
      </el-tab-pane>
      <el-tab-pane label="业务制证" name="config-rules">
        <h3>销售交付计价</h3>
        <el-form inline :disabled="!editable">
          <el-form-item label="确认时点"><el-select v-model="sales.confirm_on" style="width: 145px"
            @change="setValue('sales', 'confirm_on', sales.confirm_on)">
            <el-option label="按出库" value="outbound"/><el-option label="按签收" value="signed"/>
          </el-select></el-form-item>
          <el-form-item label="发货后仍属本厂"><el-switch v-model="sales.use_dispatch" :disabled="sales.confirm_on !== 'signed'"
            active-text="签收前转发出商品" @change="setValue('sales','use_dispatch',sales.use_dispatch)"/></el-form-item>
          <el-form-item label="适用税率"><el-input v-model="sales.tax_rate" placeholder="如 0.13" style="width: 115px"
              @change="setValue('sales', 'tax_rate', sales.tax_rate)"/></el-form-item>
          <el-form-item label="预收价税分列"><el-switch v-model="sales.split_advance"
            active-text="按适用税率分列待转销项税" @change="setValue('sales','split_advance',sales.split_advance)"/></el-form-item>
          <el-form-item label="订单单价">
            <el-select v-model="sales.price_includes_tax" style="width: 125px"
              @change="setValue('sales', 'price_includes_tax', sales.price_includes_tax)">
              <el-option label="不含税" :value="false"/><el-option label="含税" :value="true"/>
            </el-select>
          </el-form-item>
          <el-form-item label="交付时纳税义务">
            <el-select v-model="sales.tax_at_delivery" style="width: 125px"
              @change="setValue('sales', 'tax_at_delivery', sales.tax_at_delivery)">
              <el-option label="已发生" :value="true"/><el-option label="尚未发生" :value="false"/>
            </el-select>
          </el-form-item>
        </el-form>
        <el-form v-if="selectedRule" label-position="top" :disabled="!editable">
          <el-form-item label="业务与分录">
            <el-select v-model="rule" filterable @change="trade = ''; syncRule()" :disabled="false">
              <el-option v-for="row in data.rules" :key="row.id" :value="row.id"
                :label="row.rule__name + ' · ' + (row.side === 'D' ? '借' : '贷') + ' · ' + (components[row.component] ?? row.component)" />
            </el-select>
          </el-form-item>
          <el-form-item v-if="selectedRule.rule__code === 'delivery'" label="交付结算类型">
            <el-select filterable v-model="trade" @change="syncRule" :disabled="false">
              <el-option value="" label="默认" />
              <el-option v-for="(label, key) in data.delivery_types" :key="key" :value="key" :label="label" />
            </el-select>
          </el-form-item>
          <el-form-item label="入账科目">
            <span v-if="derivedAccount">{{ derivedAccount }}</span>
            <el-select v-else v-model="ruleForm.account" filterable>
              <el-option v-for="row in leaves" :key="row.id" :value="row.id" :label="accountName(row.id)" />
            </el-select>
          </el-form-item>
          <template v-for="category in categories" :key="category.id">
            <el-form-item v-if="ruleSources(category.code).length" :label="category.name + '取值来源'">
              <el-select filterable v-model="ruleForm.aux[category.code]" clearable>
                <el-option v-for="key in ruleSources(category.code)" :key="key" :value="key" :label="sourceNames[key]" />
              </el-select>
            </el-form-item>
          </template>
          <el-button v-if="editable" type="primary" :loading="busy" @click="setValue('rules', trade ? rule + '.' + trade : rule!, {account: ruleForm.account, aux: Object.fromEntries(Object.entries(ruleForm.aux).filter(([, value]) => value))})">启用分录配置</el-button>
        </el-form>
        <h3>成本与期末业务</h3>
        <div class="toolbar">
          <el-select v-model="costRole" @change="syncCost"><el-option v-for="(_, key) in data.cost_roles" :key="key" :label="costNames[key as string]" :value="key" /></el-select>
          <el-select v-model="costAccount" :disabled="!editable" filterable><el-option v-for="row in leaves" :key="row.id" :value="row.id" :label="accountName(row.id)" /></el-select>
          <el-button v-if="editable" :loading="busy" @click="setValue('cost', costRole, costAccount)">启用成本／期末科目</el-button>
        </div>
      </el-tab-pane>
      <el-tab-pane label="物料科目" name="config-materials">
        <el-form label-position="top">
          <el-form-item label="物料类别"><el-select filterable v-model="stockKind" @change="syncStock">
            <el-option v-for="(label, key) in stockNames" :key="key" :value="key" :label="label" />
          </el-select></el-form-item>
          <el-form-item label="库存科目">
            <el-select v-model="stockForm.account" :disabled="!editable" filterable>
              <el-option v-for="row in leaves.filter(item => item.is_quantity)" :key="row.id" :value="row.id" :label="accountName(row.id)" />
            </el-select>
          </el-form-item>
          <el-form-item label="指定存货的例外科目">
            <div v-for="(account, id) in stockForm.by_code" :key="id" class="toolbar">
              <span>{{ id }}</span>
              <el-select v-model="stockForm.by_code[id]" :disabled="!editable" filterable>
                <el-option v-for="row in leaves.filter(item => item.is_quantity)" :key="row.id" :value="row.id" :label="accountName(row.id)" />
              </el-select>
              <el-button v-if="editable" link type="danger" @click="delete stockForm.by_code[id]">移除</el-button>
            </div>
            <div v-if="editable" class="toolbar">
              <el-select v-model="stockItem" remote filterable :remote-method="findStock" @visible-change="(open:boolean) => open && findStock()" placeholder="按物料编码或名称搜索">
                <el-option v-for="row in stockChoices" :key="row.id" :value="row.code" :label="row.code+' '+row.name"/></el-select><el-button :disabled="!stockItem" @click="stockForm.by_code[stockItem!] ??= stockForm.account">添加例外</el-button>
            </div>
          </el-form-item>
          <el-button v-if="editable" type="primary" :loading="busy" @click="setValue('materials', stockKind, stockForm)">启用物料科目</el-button>
        </el-form>
      </el-tab-pane>
      <el-tab-pane label="报表取数" name="config-reports">
        <div class="toolbar">
          <el-select v-model="reportGroup"><el-option v-for="(label, key) in areas" :key="key" :value="key" :label="label" /></el-select>
          <el-select v-model="reportKey" filterable @change="syncReport"><el-option v-for="row in reportRows" :key="row[0]" :value="row[0]" :label="row[1]" /></el-select>
        </div>
        <el-table :data="reportTerms">
          <el-table-column label="科目"><template #default="{row}">
            <el-select v-model="row.account" :disabled="!editable" filterable>
              <el-option v-for="item in accounts" :key="item.id" :value="item.id" :label="accountName(item.id)" />
            </el-select>
          </template></el-table-column>
          <el-table-column label="含下级" width="90"><template #default="{row}"><el-checkbox v-model="row.children" :disabled="!editable" /></template></el-table-column>
          <el-table-column v-if="reportGroup !== 'reclassification'" label="取数口径" width="180"><template #default="{row}"><el-select v-model="row.mode" :disabled="!editable">
            <el-option value="net" :label="reportGroup === 'income' ? '项目方向净发生额' : '项目方向期末净额'" />
            <el-option value="debit" label="借方净额" /><el-option value="credit" label="贷方净额" />
          </el-select></template></el-table-column>
          <el-table-column v-if="reportGroup !== 'reclassification'" label="加减" width="100"><template #default="{row}"><el-select v-model="row.sign" :disabled="!editable">
            <el-option :value="1" label="加" /><el-option :value="-1" label="减" />
          </el-select></template></el-table-column>
          <el-table-column v-if="editable" width="90"><template #default="{$index}"><el-button link type="danger" @click="reportTerms.splice($index, 1)">移除</el-button></template></el-table-column>
        </el-table>
        <div v-if="editable" class="toolbar">
          <el-button @click="reportTerms.push({children: false, sign: 1, mode: 'net'})">添加取数科目</el-button>
          <el-button v-if="allowed('preview')" :loading="busy" @click="setValue('reports', reportGroup + '.' + reportKey, reportTerms, 'POST')">预览取数</el-button>
          <el-button type="primary" :loading="busy" @click="setValue('reports', reportGroup + '.' + reportKey, reportTerms)">启用报表取数</el-button>
        </div>
        <el-table v-if="preview" :data="preview"><el-table-column prop="row" label="受影响项目" />
          <el-table-column prop="before" label="修改前" /><el-table-column prop="after" label="修改后" /></el-table>
      </el-tab-pane>
      </template>
    </el-tabs>
    <el-dialog :model-value="!!editing" :title="editing === 'account' ? '会计科目' : '核算项目'" width="560px" @close="editing = ''">
      <el-form v-if="record && editing" :model="record" label-width="110px">
        <el-form-item v-if="editing === 'item'" label="核算类别"><el-select filterable v-model="record.category_id"
          @change="archive = ''; archiveKind = ''; resetArchive()">
          <el-option v-for="category in categories" :key="category.id" :value="category.id" :label="category.name" />
        </el-select></el-form-item>
        <template v-if="editing === 'item' && archiveKinds.length && (!record.id || record.category_id === materialCategory)">
          <el-form-item label="选用业务档案"><el-select filterable v-model="archive" clearable
            @change="archiveKind = ''; resetArchive(); loadArchives()">
            <el-option v-for="kind in archiveKinds" :key="kind" :value="kind" :label="data.archives[kind]" />
          </el-select></el-form-item>
          <el-form-item v-if="archiveCategories(archive).length" label="原业务分类">
            <el-select filterable v-model="archiveKind" clearable @change="loadArchives(archiveSearch)">
              <el-option v-for="option in archiveCategories(archive)" :key="option.code" :label="option.name" :value="option.code" />
            </el-select>
          </el-form-item>
          <el-form-item v-if="archive" label="档案记录"><el-select v-model="archiveItem" filterable remote
            :remote-method="loadArchives" @change="fillArchive">
            <el-option v-for="row in archiveChoices" :key="row.id" :value="row.id"
              :label="row.code + ' ' + row.name + (row.stopped ? '（停用）' : '')" />
          </el-select></el-form-item>
          <el-button v-if="archiveMore" text @click="loadArchives(archiveSearch, true)">加载更多档案</el-button>
        </template>
        <el-form-item label="编码"><el-input v-model="record.code" /></el-form-item>
        <el-form-item label="名称"><el-input v-model="record.name" /></el-form-item>
        <template v-if="editing === 'account'">
          <el-form-item label="上级科目"><el-select v-model="record.parent_id" clearable :value-on-clear="null" filterable>
            <el-option v-for="row in accounts.filter(item => item.id !== record.id)" :key="row.id" :value="row.id" :label="accountName(row.id)" />
          </el-select></el-form-item>
          <el-form-item label="余额方向"><el-radio-group v-model="record.direction"><el-radio value="D">借</el-radio><el-radio value="C">贷</el-radio></el-radio-group></el-form-item>
          <el-form-item label="数量核算"><el-switch v-model="record.is_quantity" /></el-form-item>
          <el-form-item v-if="record.is_quantity" label="计量单位"><el-input v-model="record.unit" /></el-form-item>
          <el-form-item v-if="!record.id" label="必填核算类别"><el-select filterable v-model="record.aux_category_ids" multiple clearable>
            <el-option v-for="category in categories" :key="category.id" :value="category.id" :label="category.name" />
          </el-select></el-form-item>
          <template v-if="record.dimensionSettings">
            <el-form-item v-for="category in categories" :key="category.id" :label="category.name">
              <el-select v-model="record.dimensionSettings[category.code]" clearable :disabled="!editable" placeholder="不适用">
                <el-option value="required" label="必填" /><el-option value="optional" label="选填" />
              </el-select>
            </el-form-item>
            <el-form-item v-if="settingAccountRefs.length" label="当前引用">{{ settingAccountRefs.join('、') }}</el-form-item>
            <el-form-item v-if="editable"><el-button :loading="busy" @click="setValue('dimensions', record.id, activeDimensions())">启用核算要求</el-button></el-form-item>
          </template>
        </template>
        <el-form-item label="启用"><el-switch v-model="record.enabled" /></el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="editing = ''">关闭</el-button>
        <el-button v-if="editing && allowed(editing + (record?.id ? '-edit' : '-add'))" type="primary" @click="saveRecord">保存资料</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.config-period, .toolbar { display: flex; align-items: center; gap: 8px; margin: 8px 0; flex-wrap: wrap; }
.account-configuration :deep(.el-select), .toolbar :deep(.el-input) { width: min(300px, 100%); }
</style>
