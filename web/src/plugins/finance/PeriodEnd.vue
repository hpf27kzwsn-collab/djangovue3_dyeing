<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { useRoute } from 'vue-router'
import { api, download } from '../../api'
import { useAccount } from '../../store'

const root = '/api/plugins/finance/'
const end = root + 'period-end/'
const account = useAccount(), route = useRoute()
const can = (action: string) => account.can('finance_period_end:' + action)
const references = ref<any>(), period = ref<number>(), word = ref<number>(), status = ref<any>()
const tab = ref('closing'), busy = ref(false)
const archiving = ref(false)
const xlsx = ref<File>(), opening = ref<any>(), pending = ref<any[]>([]), search = ref('')
const verifiedProfit = ref(false)
const module = ref('inventory'), differences = ref<any>(), checking = ref(false)
const issueKind = ref('unposted'), issues = ref<any[]>([]), issuePage = ref(1), issueTotal = ref(0)
const page = ref(1), total = ref(0), kind = ref('stuff-cost')
const material = ref<number>(), dept = ref<number>()
const sources = ref<{ kind: string; id: number; number: string; material: string;
  basic_quantity?: string; measure_reference?: string }[]>([])
const originalIssue = ref<number>(), issued = ref<any[]>([]), issueSearch = ref('')
const returning = computed(() => kind.value.endsWith('-return'))
const receipts = ref<any[]>([]), receiptSearch = ref(''), receipt = ref<number>()
const adjustment = ref('payroll'), adjustmentDept = ref<number>(), reference = ref('')
const sourceId = ref<number>(), salaryKind = ref('work-qty')
const origin = ref<number>(), destination = ref<number>(), amount = ref('')
const project = ref<number>(), costMaterial = ref<number>()
const materials = computed(() => auxiliary('material'))
const issueMaterials = computed(() => {
  const archive = references.value?.material_archives_by_rule[kind.value]
  return materials.value.filter((item: any) => !item.source_archive || item.source_archive === archive)
})
const departments = computed(() => auxiliary('department'))
const projects = computed(() => auxiliary('project'))
const activeAccounts = computed(() => references.value?.accounts.filter((item: any) => item.enabled) ?? [])
const sourcesOfCost = [
  { code: 'stuff-cost', name: '染化料领用' },
  { code: 'dye-cost', name: '染料领用' },
  { code: 'article-cost', name: '机物料领用' },
  ...(can('issue-return') ? [{code: 'stuff-return', name: '染化料领用退回'}, {code: 'article-return', name: '机物料领用退回'}] : []),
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

function auxiliary(code: string) {
  const category = references.value?.categories.find((item: any) => item.code === code)
  return references.value?.items.filter((item: any) => item.category_id === category?.id) ?? []
}
async function refresh() {
  references.value = (await api(end + 'status/', { params: { options: 1 } })).data
  const openingPeriod = references.value.periods.find((p: any) => !p.is_closed)
  const closedPeriod = references.value.periods.find((p: any) => p.is_closed)
  period.value ??= (can('reopen') && !can('close') ? closedPeriod?.id : openingPeriod?.id) ?? references.value.periods[0]?.id
  word.value ??= references.value.words.find((p: any) => p.name === '转')?.id ?? references.value.words[0]?.id
  if (period.value) status.value = (await api(end + 'status/', { params: { period: period.value } })).data
}
async function selectPeriod() {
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
  const result = await api<any[]>(end + 'issues/', { params: { period: period.value, kind: issueKind.value, page: issuePage.value, limit: 25 } })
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
function chooseSource(row: any) {
  if (returning.value) {
    sources.value = []
    originalIssue.value = undefined
  }
  if (!sources.value.some(item => item.kind === kind.value && item.id === row.id)) {
    if (!sources.value.length) {
      const matches = issueMaterials.value.filter((item: any) => item.code.trim() === row.stock.material?.trim())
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
  const result = await run('issue-return', {kind: kind.value, source: selected?.id, issue: originalIssue.value,
    basic_quantity: selected?.basic_quantity || undefined, measure_reference: selected?.measure_reference || undefined})
  if (!result) return
  ElMessage.success('已生成领用退回凭证')
  sources.value = []
  originalIssue.value = undefined
  await loadSources()
}
async function cost() {
  const result = await run('cost', {
    sources: sources.value.map(({ kind, id, basic_quantity, measure_reference }) => ({kind, id,
      basic_quantity: basic_quantity || undefined, measure_reference: measure_reference || undefined})),
    material_item: material.value, department: dept.value,
  })
  if (!result) return
  ElMessage.success('已按库存流水生成领用凭证，数量 ' + result.issue_quantity + result.issue_unit +
    '，金额 ' + result.issue_amount + ' 元')
  sources.value = []
  await loadSources()
}
async function loadReceipts() {
  receipts.value = (await api<any[]>(root + 'generation-links/', { params: {
    targets: 'inventory', search: receiptSearch.value || undefined, limit: 100,
  } })).data
}
async function estimate() {
  const result = await run('estimate', { receipt: receipt.value })
  if (result) ElMessage.success(result.length ? '回冲及重估凭证：' + result.map((row: any) => row.draft_no).join('、') : '该批次没有剩余暂估')
}
async function adjust() {
  const result = await run('adjustment', {
    kind: adjustment.value, department: adjustmentDept.value, reference: reference.value,
    ...(adjustment.value === 'payroll' ? { salary_kind: salaryKind.value, source_id: sourceId.value } :
      { source_account: origin.value, destination: destination.value, amount: amount.value,
        project: project.value, material_item: costMaterial.value }),
  })
  if (result) ElMessage.success('已生成凭证 ' + result.draft_no)
}
async function profit(action = 'profit') {
  const result = await run(action)
  ElMessage.success(result ? '结转凭证 ' + result.draft_no : '无待结转余额')
}
async function close() {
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
        <el-select v-model="period" style="width: 160px" @change="selectPeriod">
          <el-option v-for="p in references?.periods" :key="p.id" :value="p.id" :label="p.year + '-' + p.month + (p.is_closed ? '（已结）' : '')"/>
        </el-select>
      </el-form-item>
      <el-form-item v-if="references?.words.length" label="凭证字">
        <el-select v-model="word" style="width: 95px"><el-option v-for="w in references?.words" :key="w.id" :value="w.id" :label="w.name"/></el-select>
      </el-form-item>
      <el-button @click="refresh">刷新检查</el-button>
      <el-button v-if="can('archive')" :disabled="!selectedPeriod?.is_closed" :loading="archiving"
        @click="archivePeriod">导出期间归档 ZIP</el-button>
    </el-form>
    <el-tabs v-model="tab" v-if="status">
      <el-tab-pane label="结账" name="closing">
        <p v-if="!status.applicable">期初基准期间</p>
        <p v-else-if="status.is_closed">已结账</p>
        <template v-else>
          <template v-if="status.issues">
            <p v-if="!status.issues.length">当前期间检查通过</p>
            <ul v-else><li v-for="issue in status.issues" :key="issue">{{ issue }}</li></ul>
          </template>
        </template>
        <el-button v-if="can('profit') && status.applicable && !status.is_closed" :disabled="busy" @click="profit()">生成损益结转凭证</el-button>
        <el-button v-if="can('year-profit') && status.month === 12 && status.applicable && !status.is_closed" :disabled="busy" @click="profit('year-profit')">年末本年利润结转</el-button>
        <el-button v-if="can('close') && status.applicable && !status.is_closed" type="primary" :disabled="busy || !!status.issues?.length" @click="close">月结</el-button>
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
              <el-table-column prop="debit" label="借方"/><el-table-column prop="credit" label="贷方"/>
            </template>
            <template v-else>
              <el-table-column prop="business_reference" label="源单号"/>
              <el-table-column prop="allocated_amount" label="金额"/>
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
      <el-tab-pane v-if="can('differences')" label="核对差异" name="differences">
        <div class="controls">
          <el-select v-model="module" style="width: 130px" @change="differences = undefined">
            <el-option v-for="[value, title] in modules" :key="value" :value="value" :label="title"/>
          </el-select>
          <el-button type="primary" :loading="checking" @click="checkDifferences">核对差异</el-button>
        </div>
        <template v-if="differences">
          <p>截止 {{ differences.cutoff }}。按已验收来源的已确认金额与总账发生额核对，期初金额单独保留。</p>
          <el-table :data="differences.rows" border>
            <el-table-column prop="account_code" label="科目编码"/><el-table-column prop="account_name" label="科目名称"/>
            <el-table-column prop="business_amount" label="已确认业务金额"/><el-table-column prop="ledger_amount" label="已过账金额"/>
            <el-table-column prop="difference" label="差额"/>
            <el-table-column v-if="account.can('finance_account-details:query')" label="联查">
              <template #default="{ row }"><router-link :to="{ path: '/finance/reports/account-details', query: { period, account: row.account_id } }">本期明细账</router-link></template>
            </el-table-column>
          </el-table>
          <el-table v-if="differences.finished_goods?.length" :data="differences.finished_goods" border>
            <el-table-column prop="account_code" label="完工存货科目"/>
            <el-table-column prop="aux_key" label="核算组合"/>
            <el-table-column prop="quantity" label="确认净流转量（kg）"/>
            <el-table-column prop="opening_amount" label="期初金额"/>
            <el-table-column prop="business_amount" label="期初加已确认金额"/>
            <el-table-column prop="ledger_amount" label="期初加已过账金额"/>
            <el-table-column prop="difference" label="差额"/>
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
      <el-tab-pane v-if="(can('cost') || can('issue-return')) && status.applicable && !status.is_closed" label="领用成本" name="cost">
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
          <el-table-column prop="stock.quantity" label="数量" width="105"/>
          <el-table-column prop="stock.price" label="流水单价" width="110"/>
          <el-table-column prop="stock.amount" label="流水金额" width="110"/>
          <el-table-column prop="pending_reason" label="待核事项" min-width="185"/>
          <el-table-column label="操作" width="80"><template #default="{ row }">
            <el-button link :disabled="!!row.pending_reason || (!returning && sources.length > 0 && sources[0].material !== row.stock.material)"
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
          <el-form-item label="存货项目"><el-select v-model="material" filterable style="width: 190px">
            <el-option v-for="m in issueMaterials" :key="m.id" :label="m.code + ' ' + m.name" :value="m.id"/>
          </el-select></el-form-item>
          <el-form-item label="部门"><el-select v-model="dept" clearable filterable style="width: 150px">
            <el-option v-for="d in departments" :key="d.id" :label="d.name" :value="d.id"/>
          </el-select></el-form-item>
          <el-button v-if="can('cost')" type="primary" :disabled="!sources.length || !material || busy" @click="cost">生成领用凭证</el-button>
        </el-form>
      </el-tab-pane>
      <el-tab-pane v-if="can('estimate') && status.applicable && !status.is_closed" label="暂估回冲" name="estimate">
        <el-form inline>
          <el-form-item label="来源或证据编号"><el-input v-model="receiptSearch" @keyup.enter="loadReceipts"/></el-form-item>
          <el-button @click="loadReceipts">查询已过账暂估入库</el-button>
          <el-form-item label="暂估记录">
            <el-select v-model="receipt" filterable style="width: 300px">
              <el-option v-for="r in receipts" :key="r.id" :label="r.source + ' / ' + r.reference + ' / ' + r.amount" :value="r.id"/>
            </el-select>
          </el-form-item>
          <el-button type="primary" :disabled="!receipt || busy" @click="estimate">生成月初红冲和重估</el-button>
        </el-form>
      </el-tab-pane>
      <el-tab-pane v-if="can('adjustment') && status.applicable && !status.is_closed" label="成本费用" name="adjustment">
        <el-form inline>
          <el-form-item label="处理类型"><el-select v-model="adjustment" style="width: 170px">
            <el-option label="工资计提" value="payroll"/><el-option label="制造费用分配" value="overhead"/><el-option label="生产成本结转" value="production-transfer"/>
          </el-select></el-form-item>
          <el-form-item label="确认单号"><el-input v-model="reference"/></el-form-item>
          <el-form-item label="部门"><el-select v-model="adjustmentDept" clearable filterable style="width: 150px">
            <el-option v-for="d in departments" :key="d.id" :label="d.name" :value="d.id"/>
          </el-select></el-form-item>
          <template v-if="adjustment === 'payroll'">
            <el-form-item label="工资来源"><el-select v-model="salaryKind" style="width: 150px">
              <el-option label="计件工资" value="work-qty"/><el-option label="轮班工资" value="work-shift"/><el-option label="工资调整" value="changes"/>
            </el-select></el-form-item>
            <el-form-item label="来源记录 ID"><el-input-number v-model="sourceId" :min="1" :precision="0"/></el-form-item>
          </template>
          <template v-else>
            <el-form-item label="缸号／项目"><el-select v-model="project" clearable filterable style="width: 150px">
              <el-option v-for="p in projects" :key="p.id" :label="p.code + ' ' + p.name" :value="p.id"/>
            </el-select></el-form-item>
            <el-form-item label="存货项目"><el-select v-model="costMaterial" clearable filterable style="width: 150px">
              <el-option v-for="m in materials" :key="m.id" :label="m.code + ' ' + m.name" :value="m.id"/>
            </el-select></el-form-item>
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
