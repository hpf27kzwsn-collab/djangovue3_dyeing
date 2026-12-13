<script setup lang="ts">
import AuxSelect from "./AuxSelect.vue"
import { computed, onMounted, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { useRoute } from 'vue-router'
import { api, download } from '../../api'
import { useAccount } from '../../store'
import InventoryMonth from './InventoryMonth.vue'

const root = '/api/plugins/finance/'
const end = root + 'period-end/'
const account = useAccount(), route = useRoute()
const can = (action: string) => account.can('finance_period_end:' + action)
const references = ref<any>(), period = ref<number>(), word = ref<number>(), status = ref<any>()
const tab = ref('closing'), busy = ref(false)
const checkingPeriod = ref(false), checkPage = ref(1)
let statusRequest = 0, optionsRequest = 0
const needsChoices = () => !['closing', 'differences', 'monthly'].includes(tab.value)
const archiving = ref(false)
const xlsx = ref<File>(), opening = ref<any>(), pending = ref<any[]>([]), search = ref('')
const verifiedProfit = ref(false)
const module = ref('inventory'), differences = ref<any>(), checking = ref(false)
const issueKind = ref('unposted'), issues = ref<any[]>([]), issuePage = ref(1), issueTotal = ref(0)
const page = ref(1), total = ref(0), kind = ref('stuff-cost')
const material = ref<number>(), dept = ref<number>()
const sources = ref<{ kind: string; id: number; number: string; material: string;
  mixed_location?: string; mixed_evidence?: string;
  lots?: {lot?:number; origin:string; quantity:string; evidence:string}[]; basic_quantity?: string; measure_reference?: string }[]>([])
const valuationForm = ref<any>({action: 'list'})
const valuationResult = ref<any>()
const dispatch = ref<any>({action:'sign'})
const outstanding = ref<any[]>([])
const signedSales = ref<any[]>([])
async function transit(action: string) {
  const result = await run('dispatch', action.endsWith('list') ? {action} : {...dispatch.value, action})
  if (!result) return
  if (action === 'list') outstanding.value = result
  else if (action === 'signed-list') signedSales.value = result
  else {
    ElMessage.success(result.voucher ? '已生成草稿 ' + result.voucher : '已处理该退库')
    dispatch.value = {action:'sign'}
    outstanding.value = []
    signedSales.value = []
  }
}
async function calculate() {
  const input = valuationForm.value
  if (input.action === 'confirm') await ElMessageBox.confirm('复核已冻结的收发数据并生成领用草稿？', '确认计价')
  const result = await run('valuation', {...input, department: dept.value})
  if (result) {
    valuationResult.value = result
    if (input.action === 'trial') input.run = result.id
    ElMessage.success(result.voucher ? '已生成领用草稿 ' + result.vouchers.join('、') : '处理完成')
  }
}
const originalIssue = ref<number>(), issued = ref<any[]>([]), issueSearch = ref('')
const returning = computed(() => kind.value.endsWith('-return'))
const adjustment = ref('payroll'), adjustmentDept = ref<number>(), reference = ref('')
const sourceId = ref<number>(), salaryKind = ref('work-qty')
const completion = ref<number>(), processing = ref<number>()
const origin = ref<number>(), destination = ref<number>(), amount = ref('')
const project = ref<number>(), costMaterial = ref<number>()
const expenseJob = ref('')
const activeAccounts = computed(() => references.value?.accounts?.filter((item: any) => item.enabled) ?? [])
const sourcesOfCost = [
  { code: 'fabric-cost', name: '自购坯布投产' },
  { code: 'stuff-cost', name: '染化料领用' },
  { code: 'dye-cost', name: '染料领用' },
  { code: 'article-cost', name: '机物料领用' },
  ...(can('issue-return') ? [{code:'fabric-return', name:'自购坯布退回'}, {code: 'stuff-return', name: '染化料领用退回'}, {code: 'article-return', name: '机物料领用退回'}] : []),
]
const modules = [['inventory', '库存'], ['receivable', '应收'], ['payable', '应付']]
const issueTypes = [['unposted', '未过账凭证'], ['profit', '损益未结平'], ['estimates', '未完成暂估']]
const selectedPeriod = computed(() => references.value?.periods.find((p: any) => p.id === period.value))

async function archivePeriod() {
  const current = selectedPeriod.value
  archiving.value = true
  try {
    const label = current.year + '-' + String(current.month).padStart(2, '0')
    await download(end + 'archive/', label + '-期间归档.zip', { period: current.id })
  } finally { archiving.value = false }
}

async function loadOptions(full: boolean) {
  const request = ++optionsRequest
  const { data } = await api(end + 'status/', { params: { options: 1, light: full ? undefined : 1 } })
  if (request !== optionsRequest) return
  references.value = data
}
watch(tab, () => {
  if (references.value && needsChoices() && !references.value.items) void loadOptions(true)
})
async function refresh() {
  const request = ++statusRequest
  status.value = undefined
  checkPage.value = 1
  await loadOptions(needsChoices())
  if (request !== statusRequest) return
  const openingPeriod = references.value.periods.find((p: any) => !p.is_closed)
  const closedPeriod = references.value.periods.find((p: any) => p.is_closed)
  period.value ??= (can('reopen') && !can('close') ? closedPeriod?.id : openingPeriod?.id) ?? references.value.periods[0]?.id
  word.value ??= references.value.words.find((p: any) => p.name === '转')?.id ?? references.value.words[0]?.id
  if (!period.value) return
  const { data } = await api(end + 'status/', { params: { period: period.value, light: 1 } })
  if (request === statusRequest) {
    status.value = data
    if (data.monthly && ['cost','valuation'].includes(tab.value)) tab.value = 'monthly'
    if (data.monthly && adjustment.value === 'production-transfer') adjustment.value = 'overhead'
  }
}
async function checkPeriod() {
  if (checkingPeriod.value || busy.value) return
  const request = ++statusRequest
  checkingPeriod.value = true
  checkPage.value = 1
  status.value.issues = null
  status.value.needs_check = true
  try {
    const { data } = await api(end + 'status/', { params: { period: period.value, check: 1 } })
    if (request === statusRequest) status.value = data
  } finally {
    checkingPeriod.value = false
  }
}
async function selectPeriod() {
  sources.value = []
  material.value = dept.value = adjustmentDept.value = originalIssue.value = undefined
  project.value = costMaterial.value = undefined
  expenseJob.value = ''
  valuationResult.value = undefined
  valuationForm.value = {action:'list'}
  dispatch.value = {action:'sign'}
  outstanding.value = signedSales.value = issued.value = []
  opening.value = undefined
  verifiedProfit.value = false
  differences.value = undefined
  issues.value = []
  issueTotal.value = 0
  await refresh()
}
async function checkDifferences() {
  checking.value = true
  try { differences.value = (await api(end + 'differences/', { params: { period: period.value, module: module.value } })).data }
  finally { checking.value = false }
}
async function loadIssues() {
  const current = period.value, kind = issueKind.value, page = issuePage.value
  const result = await api<any[]>(end + 'issues/', { params: { period: period.value, kind: issueKind.value, page: issuePage.value, limit: 25 } })
  if (current !== period.value || kind !== issueKind.value || page !== issuePage.value) return
  issues.value = result.data
  issueTotal.value = result.total
}
async function run(action: string, payload: Record<string, unknown> = {}) {
  if (busy.value) return
  busy.value = true
  try {
    const { data } = await api(end + action + '/', {
      method: 'POST', data: { period: period.value, voucher_word: word.value, ...payload },
    })
    await refresh()
    return data
  } finally {
    busy.value = false
  }
}
async function submitOpening(trial: boolean) {
  if (!xlsx.value || busy.value) return
  if (!trial) {
    try { await ElMessageBox.confirm('导入后将启用此会计期间。', '确认启用期初') } catch { return }
  }
  busy.value = true
  try {
    const data = new FormData()
    data.append('period', String(period.value))
    data.append('voucher_word', String(word.value))
    data.append('trial', String(trial))
    data.append('ytd_profit_verified', String(verifiedProfit.value))
    data.append('file', xlsx.value)
    opening.value = (await api(end + 'opening/', { method: 'POST', data })).data
    if (!trial) ElMessage.success('期初已导入')
    await refresh()
  } finally {
    busy.value = false
  }
}
function fileChanged(event: Event) {
  xlsx.value = (event.target as HTMLInputElement).files?.[0]
  opening.value = undefined
}
async function loadSources() {
  const result = await api<any[]>(root + 'pending-documents/', { params: {
    rule: kind.value, period: period.value, search: search.value || undefined, page: page.value, limit: 25,
  } })
  pending.value = result.data
  total.value = result.total
}
async function chooseSource(row: any) {
  if (returning.value) {
    sources.value = []
    originalIssue.value = undefined
  }
  if (!sources.value.some(item => item.kind === kind.value && item.id === row.id)) {
    if (!sources.value.length) {
      const {data} = await api<any>(end+'status/',{params:{options:1,aux:1,family:'material',item_archive:references.value.material_archives_by_rule[kind.value],legacy:1,search:row.stock.material}})
      const matches = data.items.filter((item: any) => item.code.trim() === row.stock.material?.trim())
      material.value = matches.find((item: any) => item.source_archive)?.id ?? (matches.length === 1 ? matches[0].id : undefined)
    }
    sources.value.push({ kind: kind.value, id: row.id, number: row.stock.detail_no, material: row.stock.material })
  }
}
async function findOriginalIssue() {
  issued.value = (await api<any[]>(root + 'generation-links/', {
    params: {targets: 'issue', search: issueSearch.value || undefined, limit: 50},
  })).data
}
async function returnIssue() {
  const selected = sources.value[0]
  const result = await run('issue-return', {kind: kind.value, source: selected?.id, issue: originalIssue.value, lots: selected?.lots,
    basic_quantity: selected?.basic_quantity || undefined, measure_reference: selected?.measure_reference || undefined})
  if (!result) return
  ElMessage.success('已生成领用退回凭证')
  sources.value = []
  originalIssue.value = undefined
  await loadSources()
}
async function cost() {
  const result = await run('cost', {
    sources: sources.value.map(({ kind, id, lots, mixed_location, mixed_evidence, basic_quantity, measure_reference }) => ({kind, id, lots,
      mixed_location: mixed_location || undefined, mixed_evidence: mixed_evidence || undefined,
      basic_quantity: basic_quantity || undefined, measure_reference: measure_reference || undefined})),
    material_item: material.value, department: dept.value,
  })
  if (!result) return
  ElMessage.success('已按库存流水生成领用凭证，数量 ' + result.issue_quantity + result.issue_unit +
    '，金额 ' + result.issue_amount + ' 元')
  sources.value = []
  await loadSources()
}
async function inventoryClose() {
  const closed = !status.value.inventory_closed
  const {value} = await ElMessageBox.prompt('请填写本期库存' + (closed ? '关账' : '反关账') + '依据', '库存截止控制')
  await run('inventory', {closed, reason:value})
}
async function adjust() {
  const result = await run('adjustment', {
    kind: adjustment.value, department: adjustmentDept.value, reference: reference.value,
    job: status.value.monthly ? expenseJob.value.trim() || undefined : undefined,
    ...(adjustment.value === 'payroll' ? { salary_kind: salaryKind.value, source_id: sourceId.value } :
      { source_account: origin.value, destination: destination.value, amount: amount.value,
        ...(adjustment.value === 'production-transfer' ? {completion: completion.value || undefined, processing: processing.value || undefined} : {}),
        project: project.value, material_item: costMaterial.value }),
  })
  if (result) {
    expenseJob.value = ''
    ElMessage.success('已生成凭证 ' + result.draft_no)
  }
}
async function profit(action = 'profit') {
  const result = await run(action)
  ElMessage.success(result ? '结转凭证 ' + result.draft_no : '无待结转余额')
}
async function close() {
  if (status.value?.issues?.length !== 0 || checkingPeriod.value) return
  status.value.issues = null
  status.value.needs_check = true
  const result = await run('close')
  if (result) ElMessage.success('已月结，下期 ' + result.year + '-' + result.month)
}
async function reopen() {
  let reason: string
  try {
    reason = (await ElMessageBox.prompt('凭证保持当前状态，请在凭证页单独执行反过账。', '反月结', {
      inputValidator: value => !!value?.trim() || '请输入原因',
    })).value
  } catch { return }
  const result = await run('reopen', { reason })
  if (result) ElMessage.success('已重开期间')
}
onMounted(async () => {
  period.value = Number(route.query.period) || undefined
  const source = sourcesOfCost.find(row => row.code === route.query.rule)
  if (source && can('cost')) {
    kind.value = source.code
    tab.value = 'cost'
  }
  await refresh()
})
</script>

<template>
  <section class="period-end">
    <h2>财务期末处理</h2>
    <el-form inline>
      <el-form-item label="期间">
        <el-select filterable v-model="period" style="width: 160px" :disabled="busy" @change="selectPeriod">
          <el-option v-for="p in references?.periods" :key="p.id" :value="p.id" :label="p.year + '-' + p.month + (p.is_closed ? '（已结）' : '')"/>
        </el-select>
      </el-form-item>
      <el-form-item v-if="references?.words.length" label="凭证字">
        <el-select filterable v-model="word" style="width: 95px"><el-option v-for="w in references?.words" :key="w.id" :value="w.id" :label="w.name"/></el-select>
      </el-form-item>
      <el-button :disabled="busy" @click="refresh">刷新状态</el-button>
      <el-button v-if="can('archive')" :disabled="!selectedPeriod?.is_closed" :loading="archiving"
        @click="archivePeriod">导出期间归档 ZIP</el-button>
    </el-form>
    <el-tabs v-model="tab" v-if="status">
      <el-tab-pane label="结账" name="closing">
        <p v-if="!status.applicable">期初基准期间</p>
        <p v-else-if="status.is_closed">已结账</p>
        <template v-else>
          <p>库存状态 {{ status.inventory_closed ? '已关账' : '允许收发' }}
            <el-button v-if="can('inventory')" :disabled="busy" @click="inventoryClose">{{ status.inventory_closed ? '库存反关账' : '库存关账' }}</el-button>
          </p>
          <p v-if="status.monthly">本期使用月末统一计价。请在库存核算页复核提示并办理月结。
            <el-button v-if="can('cost-lines')" @click="tab = 'monthly'">进入库存核算</el-button>
          </p>
          <template v-else-if="can('status') || can('close')">
            <el-button type="primary" plain :loading="checkingPeriod" :disabled="busy" @click="checkPeriod">执行月结检查</el-button>
            <p v-if="checkingPeriod">正在检查本期凭证、往来及库存，请稍候。</p>
            <p v-else-if="status.needs_check">
              <span v-if="status.last_check">上次检查 {{ new Date(status.last_check.at).toLocaleString() }}，发现 {{ status.last_check.count }} 项问题。</span>
              请在月结前执行检查。
            </p>
            <p v-else-if="status.issues?.length === 0">本次检查通过，月结时将再次核验。</p>
            <template v-else-if="status.issues?.length">
              <ul><li v-for="(issue, i) in status.issues.slice((checkPage - 1) * 25, checkPage * 25)" :key="i">{{ issue }}</li></ul>
              <el-pagination v-if="status.issues.length > 25" v-model:current-page="checkPage"
                :page-size="25" :total="status.issues.length" layout="prev, pager, next, total" />
            </template>
          </template>
        </template>
        <el-button v-if="can('profit') && status.applicable && !status.is_closed" :disabled="busy" @click="profit()">生成损益结转凭证</el-button>
        <el-button v-if="can('year-profit') && status.month === 12 && status.applicable && !status.is_closed" :disabled="busy" @click="profit('year-profit')">年末本年利润结转</el-button>
        <el-button v-if="!status.monthly && can('close') && status.applicable && !status.is_closed" type="primary" :disabled="busy || checkingPeriod || status.issues?.length !== 0" @click="close">月结</el-button>
        <el-button v-if="can('reopen') && status.applicable && status.is_closed" :disabled="busy" @click="reopen">反月结</el-button>
        <div class="controls">
          <router-link v-if="account.can('finance_trial-balance:query')" :to="{ path: '/finance/reports/trial-balance', query: { period } }">试算平衡表</router-link>
          <router-link v-if="account.can('finance_generation:pending')" :to="{ path: '/finance/generation', query: { period } }">待生成来源</router-link>
          <router-link v-if="account.can('finance_cash-reconcile:query')" :to="{ path: '/finance/reports/cash-reconcile', query: { period } }">资金对账</router-link>
        </div>
        <template v-if="can('issues')">
          <div class="controls">
            <el-select v-model="issueKind" style="width: 155px" @change="issues = []; issueTotal = 0">
              <el-option v-for="[value, title] in issueTypes" :key="value" :value="value" :label="title"/>
            </el-select>
            <el-button @click="issuePage = 1; loadIssues()">查看期末异常明细</el-button>
          </div>
          <el-table v-if="issues.length" :data="issues" border>
            <template v-if="issueKind === 'unposted'">
              <el-table-column prop="draft_no" label="凭证号"/>
              <el-table-column prop="voucher_date" label="日期"/>
              <el-table-column prop="summary" label="摘要"/>
            </template>
            <template v-else-if="issueKind === 'profit'">
              <el-table-column prop="account__code" label="科目编码"/>
              <el-table-column prop="account__name" label="科目名称"/>
              <el-table-column prop="currency" label="币别"/>
              <el-table-column align="right" prop="debit" label="借方"/><el-table-column align="right" prop="credit" label="贷方"/>
            </template>
            <template v-else>
              <el-table-column prop="business_reference" label="源单号"/>
              <el-table-column align="right" prop="allocated_amount" label="金额"/>
            </template>
            <el-table-column label="联查">
              <template #default="{ row }">
                <router-link v-if="issueKind === 'profit' && account.can('finance_account-details:query')"
                  :to="{ path: '/finance/reports/account-details', query: { period, account: row.account_id, currency: row.currency } }">明细账</router-link>
                <router-link v-else-if="issueKind !== 'profit' && account.can('finance_vouchers:detail')"
                  :to="{ path: '/finance/vouchers', query: { voucher: row.voucher_id || row.id } }">凭证</router-link>
              </template>
            </el-table-column>
          </el-table>
          <el-pagination v-if="issueTotal" v-model:current-page="issuePage" :page-size="25" :total="issueTotal" layout="prev, pager, next, total" @current-change="loadIssues"/>
        </template>
      </el-tab-pane>
      <el-tab-pane v-if="can('cost-lines') && status.applicable" label="库存核算" name="monthly">
        <InventoryMonth v-if="tab==='monthly' && period" :key="period" :period="period" :word="word" :status="status"
          @refresh="refresh" @inventory="inventoryClose"/>
      </el-tab-pane>
      <el-tab-pane v-if="can('differences')" label="核对差异" name="differences">
        <div class="controls">
          <el-select v-model="module" style="width: 130px" @change="differences = undefined">
            <el-option v-for="[value, title] in modules" :key="value" :value="value" :label="title"/>
          </el-select>
          <el-button type="primary" :loading="checking" @click="checkDifferences">核对差异</el-button>
        </div>
        <template v-if="differences">
          <p>{{differences.start ? differences.start+' 至 ' : '截止 '}}{{ differences.cutoff }}。已确认业务与总账发生额核对，期初金额单独保留。</p>
          <el-table :data="differences.rows" border>
            <el-table-column prop="account_code" label="科目编码"/><el-table-column prop="account_name" label="科目名称"/>
            <el-table-column align="right" prop="business_amount" label="已确认业务金额"/><el-table-column align="right" prop="ledger_amount" label="已过账金额"/>
            <el-table-column align="right" prop="difference" label="差额"/>
            <el-table-column v-if="account.can('finance_account-details:query')" label="联查">
              <template #default="{ row }"><router-link :to="{ path: '/finance/reports/account-details', query: { period, account: row.account_id } }">本期明细账</router-link></template>
            </el-table-column>
          </el-table>
          <el-table v-if="differences.materials?.length" :data="differences.materials" border>
            <el-table-column prop="material" label="物料"/>
            <el-table-column prop="method" label="计价方式" min-width="150"/>
            <el-table-column align="right" prop="quantity" label="计价结存量"/>
            <el-table-column prop="amount" label="计价结存额"/>
            <el-table-column align="right" prop="ledger_quantity" label="总账数量"/>
            <el-table-column align="right" prop="ledger_amount" label="总账金额"/>
            <el-table-column label="核对结果" min-width="200">
              <template #default="{row}">{{ row.problem || (row.checked ? '相符' : '本月无确认计价结果') }}</template>
            </el-table-column>
          </el-table>
          <el-table v-if="differences.finished_goods?.length" :data="differences.finished_goods" border>
            <el-table-column prop="account_code" label="库存及发出商品"/>
            <el-table-column prop="aux_key" label="核算组合"/>
            <el-table-column prop="quantity" label="确认净流转量（kg）"/>
            <el-table-column align="right" prop="opening_amount" label="期初金额"/>
            <el-table-column align="right" prop="business_amount" label="期初加已确认金额"/>
            <el-table-column align="right" prop="ledger_amount" label="期初加已过账金额"/>
            <el-table-column align="right" prop="difference" label="差额"/>
          </el-table>
          <template v-if="differences.finished_pending_count">
            <p>本期成品成本待确认 {{ differences.finished_pending_count }} 条，显示最近 {{ differences.finished_pending.length }} 条。</p>
            <el-table :data="differences.finished_pending" border>
              <el-table-column prop="number" label="出库单号"/>
              <el-table-column prop="line" label="出库明细号"/>
              <el-table-column prop="reason" label="待确认原因"/>
            </el-table>
          </template>
          <el-table v-if="differences.unconfirmed.length" :data="differences.unconfirmed" border>
            <el-table-column label="本期待确认来源">
              <template #default="{ row }">
                <el-button v-if="can('cost') && sourcesOfCost.some(source => source.code === row.source)" link type="primary"
                  @click="kind = row.source; page = 1; tab = 'cost'; loadSources()">{{ row.source_name }}</el-button>
                <router-link v-else-if="account.can('finance_generation:pending') && !sourcesOfCost.some(source => source.code === row.source)"
                  :to="{ path: '/finance/generation', query: { period, rule: row.source } }">{{ row.source_name }}</router-link>
                <span v-else>{{ row.source_name }}</span>
              </template>
            </el-table-column>
            <el-table-column prop="count" label="行数"/>
          </el-table>
        </template>
      </el-tab-pane>
      <el-tab-pane v-if="can('opening')" label="期初导入" name="opening">
        <p v-if="status.opening_date">账套启用日期 {{ status.opening_date }}</p>
        <template v-else>
          <p>使用 Excel 模板，填写上年年末余额和切换前本年累计发生额。多个核算项目 ID 用逗号分隔。</p>
          <el-checkbox v-if="status.month > 1" v-model="verifiedProfit" @change="opening = undefined">
            已核对切换前本年实际损益，累计中已剔除损益结转
          </el-checkbox>
          <div class="controls">
            <el-button v-if="can('opening-template')" @click="download(end + 'opening-template/', '财务期初导入模板.xlsx')">下载模板</el-button>
            <input type="file" accept=".xlsx" @change="fileChanged">
            <el-button :disabled="!xlsx || busy || status.is_closed" @click="submitOpening(true)">试算</el-button>
            <el-button type="primary" :disabled="!opening?.trial || busy" @click="submitOpening(false)">导入并启用</el-button>
          </div>
          <p v-if="opening">上年年末借贷各 {{ opening.prior.debit }} 元，切换前本年累计借贷各 {{ opening.ytd.debit }} 元</p>
        </template>
      </el-tab-pane>
      <el-tab-pane v-if="!status.monthly && (can('cost') || can('issue-return')) && status.applicable && !status.is_closed" label="领用成本" name="cost">
        <el-form inline>
          <el-form-item label="来源">
            <el-select v-model="kind" style="width: 160px" @change="page = 1; sources = []; originalIssue = undefined; loadSources()">
              <el-option v-for="row in sourcesOfCost" :key="row.code" :label="row.name" :value="row.code"/>
            </el-select>
          </el-form-item>
          <el-form-item label="源单号"><el-input v-model="search" @keyup.enter="page = 1; loadSources()"/></el-form-item>
          <el-button @click="page = 1; loadSources()">查询领用流水</el-button>
        </el-form>
        <el-table :data="pending">
          <el-table-column prop="fin_number" label="源单号"/>
          <el-table-column prop="stock.detail_no" label="明细号"/>
          <el-table-column prop="stock.job" label="工卡或项目"/>
          <el-table-column prop="stock.material" label="物料" width="90"/>
          <el-table-column prop="stock.stock_book" label="库存流水号" width="115"/>
          <el-table-column align="right" prop="stock.quantity" label="数量" width="105"/>
          <el-table-column align="right" prop="stock.price" label="流水单价" width="110"/>
          <el-table-column align="right" prop="stock.amount" label="流水金额" width="110"/>
          <el-table-column prop="pending_reason" label="待核事项" min-width="185"/>
          <el-table-column label="操作" width="80"><template #default="{ row }">
            <el-button link :disabled="!!row.stock?.reason || (!returning && sources.length > 0 && sources[0].material !== row.stock.material)"
              @click="chooseSource(row)">选取</el-button>
          </template></el-table-column>
        </el-table>
        <el-pagination v-if="total" v-model:current-page="page" :page-size="25" :total="total" layout="prev, pager, next" @current-change="loadSources"/>
        <el-form v-for="(item, index) in sources" :key="item.kind + item.id" inline>
          <el-form-item label="已选明细">
            <el-tag closable @close="sources.splice(index, 1)">{{ item.number }} / {{ item.id }}</el-tag>
          </el-form-item>
          <template v-if="item.kind.startsWith('article') || item.kind.startsWith('stuff')">
            <el-form-item label="实测基本单位数量">
              <el-input v-model="item.basic_quantity" inputmode="decimal" placeholder="可按批次换算时留空"/>
            </el-form-item>
            <el-form-item v-if="item.basic_quantity" label="实测依据"><el-input v-model="item.measure_reference"/></el-form-item>
          </template>
          <template v-if="!returning && !item.lots?.length">
            <el-form-item label="合匹按余量分摊"><el-input v-model="item.mixed_location" placeholder="仅已批准混合时填合匹号"/></el-form-item>
            <el-form-item v-if="item.mixed_location" label="批准依据"><el-input v-model="item.mixed_evidence" maxlength="240"/></el-form-item>
          </template>
          <template v-if="!item.mixed_location">
            <el-button @click="(item.lots ??= []).push({origin:'',quantity:'',evidence:''})">{{ returning ? '指定实退批次' : '指定取用批次' }}</el-button>
            <div v-for="(lot,i) in item.lots" :key="i">
              <el-input-number v-model="lot.lot" :min="1" :precision="0" placeholder="批次 ID"/>
              <el-input v-model="lot.origin" style="width:150px" placeholder="仓位或匹号"/>
              <el-input v-model="lot.quantity" style="width:120px" :placeholder="returning ? '退料数量' : '取用数量'"/>
              <el-input v-model="lot.evidence" style="width:180px" placeholder="本厂货权及领用依据"/>
              <el-button link @click="item.lots?.splice(i,1)">移除</el-button>
            </div>
          </template>
        </el-form>
        <el-form v-if="returning" inline>
          <el-form-item label="原领用凭据编号"><el-input v-model="issueSearch" @keyup.enter="findOriginalIssue" /></el-form-item>
          <el-button @click="findOriginalIssue">查找原领用</el-button>
          <el-form-item label="原已过账领用">
            <el-select v-model="originalIssue" filterable style="width: 255px">
              <el-option v-for="row in issued" :key="row.id" :label="row.reference + ' · ' + row.quantity" :value="row.id"/>
            </el-select>
          </el-form-item>
          <el-button type="primary" :disabled="!sources.length || !originalIssue || busy" @click="returnIssue">生成领用退回凭证</el-button>
        </el-form>
        <el-form v-else inline>
          <el-form-item label="存货项目"><AuxSelect v-model="material" :endpoint="end+'status/'" clearable style="width:185px" family="material" :archive="references?.material_archives_by_rule[kind]" /></el-form-item>
          <el-form-item label="部门"><AuxSelect v-model="dept" :endpoint="end+'status/'" clearable style="width:185px" family="department" /></el-form-item>
          <el-button v-if="can('cost')" type="primary" :disabled="!sources.length || !material || busy" @click="cost">生成领用凭证</el-button>
        </el-form>
      </el-tab-pane>
      <el-tab-pane v-if="!status.monthly && can('dispatch') && status.applicable && !status.is_closed" name="dispatch" label="发出商品">
        <el-form inline>
          <el-radio-group v-model="dispatch.action" @change="dispatch = {action:$event}">
            <el-radio value="sign">签收确认</el-radio><el-radio value="return">未售实退</el-radio>
            <el-radio value="sold">已售实退</el-radio>
          </el-radio-group>
          <template v-if="dispatch.action === 'sold'">
            <el-button :loading="busy" @click="transit('signed-list')">查询已签收</el-button>
            <el-form-item label="签收明细"><el-select v-model="dispatch.sale" filterable style="width:320px"
              @change="dispatch.dispatch = signedSales.find(s => s.id === $event)?.dispatch">
              <el-option v-for="s in signedSales" :key="s.id" :value="s.id" :label="s.reference + ' / 发出 ' + s.dispatch + ' / 已售未退 ' + s.remaining + ' ' + s.unit"/>
            </el-select></el-form-item>
          </template>
          <template v-else>
            <el-button :loading="busy" @click="transit('list')">查询未签收</el-button>
            <el-form-item label="发出明细"><el-select v-model="dispatch.dispatch" filterable style="width:320px">
              <el-option v-for="d in outstanding" :key="d.id" :value="d.id" :label="d.reference + ' / 明细 ' + d.line + ' / 待签收 ' + d.remaining + ' kg'"/>
            </el-select></el-form-item>
          </template>
        </el-form>
        <el-form inline>
          <template v-if="dispatch.action === 'sign'">
            <el-form-item label="签收凭据行号"><el-input v-model="dispatch.reference"/></el-form-item>
            <el-form-item label="签收日期"><el-date-picker v-model="dispatch.day" value-format="YYYY-MM-DD"/></el-form-item>
            <el-form-item label="签收量 kg"><el-input v-model="dispatch.quantity"/></el-form-item>
            <el-form-item label="合同计费单位"><el-select v-model="dispatch.billing_unit" placeholder="kg" style="width:110px" @change="dispatch.billing_quantity = undefined">
              <el-option v-for="u in ['kg','吨','米','条']" :key="u" :label="u" :value="u"/>
            </el-select></el-form-item>
            <el-form-item v-if="['米','条'].includes(dispatch.billing_unit)" label="签收计费量"><el-input v-model="dispatch.billing_quantity"/></el-form-item>
            <el-form-item label="不含税金额"><el-input v-model="dispatch.net"/></el-form-item>
            <el-form-item label="税额"><el-input v-model="dispatch.tax"/></el-form-item>
          </template>
          <el-form-item v-else label="实退入库单 ID"><el-input-number v-model="dispatch.return_id" :min="1"/></el-form-item>
          <el-button type="primary" :loading="busy" :disabled="!dispatch.dispatch" @click="transit(dispatch.action)">生成草稿</el-button>
        </el-form>
      </el-tab-pane>
      <el-tab-pane v-if="!status.monthly && can('valuation') && status.applicable && !status.is_closed" label="材料计价与批次" name="valuation">
        <el-form inline>
          <el-form-item label="存货项目"><AuxSelect v-model="valuationForm.material_item" :endpoint="end+'status/'" clearable style="width:185px" family="material" @change="valuationResult = undefined; valuationForm.run = undefined" /></el-form-item>
          <el-form-item label="操作"><el-select v-model="valuationForm.action" style="width:200px"
            @change="valuationForm = {action:$event,material_item:valuationForm.material_item,run:valuationForm.run}">
            <el-option v-for="r in [['list','查询批次'],['receipt','登记采购批次'],['move','移仓或拆合匹'],['reverse','撤销流转'],['trial','月末试算'],['confirm','确认并生成草稿']]" :key="r[0]" :label="r[1]" :value="r[0]"/>
          </el-select></el-form-item>
          <template v-if="valuationForm.action==='trial'">
            <el-button @click="(valuationForm.pairs ??= []).push({kind:'stuff-cost'})">配对同月退料</el-button>
            <div v-for="(pair,i) in valuationForm.pairs" :key="i">
              <el-select v-model="pair.kind" style="width:180px">
                <el-option label="染化料领用" value="stuff-cost"/><el-option label="称料" value="dye-cost"/><el-option label="机物料领用" value="article-cost"/>
              </el-select>
              <el-input-number v-model="pair.issue_id" placeholder="领用明细 ID" :min="1"/>
              <el-input-number v-model="pair.return_id" placeholder="退料明细 ID" :min="1"/>
              <el-button link @click="valuationForm.pairs.splice(i,1)">移除</el-button>
            </div>
          </template>
          <el-form-item v-if="valuationForm.action==='confirm'" label="试算编号"><el-input-number v-model="valuationForm.run" :min="1"/></el-form-item>
          <el-form-item v-if="valuationForm.action==='receipt'" label="原入库制证记录 ID"><el-input-number v-model="valuationForm.receipt" :min="1"/></el-form-item>
          <template v-if="['move','reverse'].includes(valuationForm.action)">
            <el-form-item label="财务批次 ID"><el-input-number v-model="valuationForm.lot" :min="1"/></el-form-item>
            <el-form-item label="日期"><el-date-picker v-model="valuationForm.day" value-format="YYYY-MM-DD"/></el-form-item>
            <el-form-item label="流转行唯一编号"><el-input v-model="valuationForm.reference"/></el-form-item>
          </template>
          <template v-if="valuationForm.action==='move'">
            <el-form-item label="原仓位或匹号"><el-input v-model="valuationForm.origin"/></el-form-item>
            <el-form-item label="流转数量"><el-input v-model="valuationForm.quantity"/></el-form-item>
          </template>
          <el-form-item v-if="['receipt','move'].includes(valuationForm.action)" label="目标仓位或匹号"><el-input v-model="valuationForm.destination"/></el-form-item>
          <el-form-item v-if="['receipt','move','reverse'].includes(valuationForm.action)" label="业务依据"><el-input v-model="valuationForm.evidence"/></el-form-item>
          <el-button type="primary" :loading="busy" :disabled="!valuationForm.material_item" @click="calculate()">执行</el-button>
        </el-form>
        <template v-if="valuationResult?.lots">
          <p>计价方法 {{ valuationResult.method === 'lot' ? '批次计价' : '月末一次加权平均' }}</p>
          <el-table :data="valuationResult.lots">
            <el-table-column prop="id" label="财务批次 ID"/><el-table-column prop="source" label="原始来源" min-width="220"/>
            <el-table-column prop="origin" label="截止日仓位"/><el-table-column align="right" prop="quantity" label="批次结存量"/><el-table-column align="right" prop="amount" label="批次余额"/>
          </el-table>
          <el-pagination v-if="valuationResult.total > 100" :page-size="100" :current-page="valuationResult.page"
            :total="valuationResult.total" layout="total, prev, pager, next" @current-change="calculate"/>
        </template>
        <el-descriptions v-else-if="valuationResult?.unit_price" border :column="3">
          <el-descriptions-item v-for="r in [['id','试算编号'],['count','流水数'],['rounding_rows','分币尾差行数'],['unit_price','单价'],['quantity','领用量'],['amount','领用金额'],['balance','结存金额']]" :key="r[0]" :label="r[1]">{{ valuationResult[r[0]] }}</el-descriptions-item>
          <el-descriptions-item v-if="valuationResult.vouchers?.length" label="凭证 ID" :span="3">{{ valuationResult.vouchers.join('、') }}。如需重算，请逐张撤销本次凭证。</el-descriptions-item>
        </el-descriptions>
        <p v-else-if="valuationResult">记录编号 {{ valuationResult.id }}</p>
      </el-tab-pane>
      <el-tab-pane v-if="can('adjustment') && status.applicable && !status.is_closed" label="成本费用" name="adjustment">
        <el-form inline>
          <el-form-item label="处理类型"><el-select v-model="adjustment" style="width: 170px" @change="expenseJob = ''">
            <el-option label="工资计提" value="payroll"/><el-option label="制造费用分配" value="overhead"/><el-option v-if="!status.monthly" label="生产成本结转" value="production-transfer"/>
          </el-select></el-form-item>
          <el-form-item label="确认单号"><el-input v-model="reference"/></el-form-item>
          <el-form-item label="部门"><AuxSelect v-model="adjustmentDept" :endpoint="end+'status/'" clearable style="width:185px" family="department" /></el-form-item>
          <el-form-item v-if="status.monthly" label="工卡分配"><el-input v-model="expenseJob" type="textarea" :autosize="{minRows:1}" style="width:305px" placeholder="单卡填卡号，多卡每行填 卡号=金额 或 卡号=比例%"/></el-form-item>
          <template v-if="adjustment === 'payroll'">
            <el-form-item label="工资来源"><el-select v-model="salaryKind" style="width: 150px">
              <el-option label="计件工资" value="work-qty"/><el-option label="轮班工资" value="work-shift"/><el-option label="工资调整" value="changes"/>
            </el-select></el-form-item>
            <el-form-item label="来源记录 ID"><el-input-number v-model="sourceId" :min="1" :precision="0"/></el-form-item>
          </template>
          <template v-else>
            <template v-if="adjustment === 'production-transfer'">
              <el-form-item label="完工入库 ID"><el-input-number v-model="completion" :min="1" :precision="0" :disabled="!!processing"/></el-form-item>
              <el-form-item label="加工收入制证记录 ID"><el-input-number v-model="processing" :min="1" :precision="0" :disabled="!!completion"/></el-form-item>
            </template>
            <el-form-item v-if="!status.monthly || references?.families?.includes('project')" :label="status.monthly ? '专项项目' : '缸号／项目'"><AuxSelect v-model="project" :endpoint="end+'status/'" clearable style="width:185px" family="project" /></el-form-item>
            <el-form-item v-if="!status.monthly || references?.families?.includes('material')" label="存货项目"><AuxSelect v-model="costMaterial" :endpoint="end+'status/'" clearable style="width:185px" family="material" /></el-form-item>
            <el-form-item label="转出科目"><el-select v-model="origin" filterable style="width: 195px">
              <el-option v-for="a in activeAccounts" :key="a.id" :label="a.code + ' ' + a.name" :value="a.id"/>
            </el-select></el-form-item>
            <el-form-item label="转入科目"><el-select v-model="destination" filterable style="width: 195px">
              <el-option v-for="a in activeAccounts" :key="a.id" :label="a.code + ' ' + a.name" :value="a.id"/>
            </el-select></el-form-item>
            <el-form-item label="金额"><el-input v-model="amount" placeholder="0.00"/></el-form-item>
          </template>
          <el-button type="primary" :disabled="busy || !reference" @click="adjust">生成成本费用凭证</el-button>
        </el-form>
      </el-tab-pane>
    </el-tabs>
  </section>
</template>

<style scoped>
.period-end { padding: 18px; }
.controls { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; margin: 12px 0; }
</style>
