<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { api, download } from '../../api'
import { useAccount } from '../../store'

const account = useAccount(), route = useRoute(), base = '/api/plugins/finance/'
const reference = ref<any>(), title = ref('财务账簿'), columns = ref<any[]>([]), rows = ref<any[]>([])
const meta = ref<any>(), cashAccounts = ref<any[]>([])
const report = computed(() => String(route.path.split('/').at(-1)))
const cash = computed(() => ['cash-journal', 'bank-journal', 'cash-reconcile'].includes(report.value))
const statement = computed(() => report.value.endsWith('-2019'))
const trial = computed(() => report.value === 'trial-balance')
const income = computed(() => report.value === 'income-statement-2019')
const cashOptions = computed(() => cashAccounts.value.filter(row =>
  report.value === 'cash-reconcile' || row.account__is_bank === (report.value === 'bank-journal'),
))
const period = ref<number>(), subject = ref<number>(), auxiliary = ref<number>(), dates = ref<string[]>([])
const cashAccount = ref<number>(), comparison = ref<number>(), category = ref<number>(), axis = ref('account'), expand = ref(false)
const span = ref('month'), level = ref<number>(), auxiliaryCategory = ref<number>(), split = ref(false)
const includeUnposted = ref(false)
const currency = ref(''), auxiliaryKey = ref<string>(), includeChildren = ref(false)
const page = ref(1), total = ref(0), loading = ref(false)
const supportsDates = computed(() => !statement.value && !trial.value
  && !['general-ledger', 'account-balances', 'aux-balances', 'quantity-ledger'].includes(report.value))
const supportsExpand = computed(() => ['general-ledger', 'account-balances', 'quantity-details', 'quantity-ledger'].includes(report.value))
const supportsLevel = computed(() => ['general-ledger', 'account-balances', 'aux-balances'].includes(report.value))
const supportsAux = computed(() => ['account-balances', 'aux-balances', 'aux-details'].includes(report.value))
const supportsCategory = computed(() => supportsAux.value || report.value === 'account-details')
const canDetail = computed(() => account.can('finance_account-details:query'))
const canVoucher = computed(() => account.can('finance_vouchers:detail'))
const params = computed(() => ({
  period: period.value, current: page.value, size: 50,
  account: !statement.value && !cash.value && !trial.value ? subject.value || undefined : undefined,
  aux_item: !statement.value ? auxiliary.value || undefined : undefined,
  cash_account: cash.value ? cashAccount.value || undefined : undefined,
  comparison_period: income.value && span.value === 'month' ? comparison.value || undefined : undefined,
  include_unposted: statement.value && includeUnposted.value ? true : undefined,
  span: income.value ? span.value : undefined,
  account_level: supportsLevel.value ? level.value : undefined,
  descendants: subject.value && includeChildren.value ? true : undefined,
  currency: currency.value || undefined,
  aux_key: auxiliaryKey.value,
  aux_category: supportsCategory.value ? auxiliaryCategory.value : undefined,
  split_aux: supportsAux.value ? split.value : undefined,
  expand_aux: supportsExpand.value ? expand.value : undefined,
  axis: report.value === 'multi-column' ? axis.value : undefined,
  axis_category: report.value === 'multi-column' && axis.value === 'aux' ? category.value : undefined,
  ...(supportsDates.value && dates.value?.length ? { start: dates.value[0], end: dates.value[1] } : {}),
}))
const applied = ref<typeof params.value>()
async function load() {
  if (!period.value) return
  loading.value = true
  try {
    const filters = params.value
    const { data } = await api(base + 'reports/' + report.value + '/', { params: filters })
    applied.value = filters
    title.value = data.title
    columns.value = data.columns
    rows.value = data.rows
    total.value = data.count
    meta.value = data
  } finally { loading.value = false }
}
function query() { page.value = 1; return load() }
watch(() => [report.value, route.query], async () => {
  if (!route.path.startsWith('/finance/reports/') || !account.can('finance_' + report.value + ':query')) return
  reference.value = (await api(base + 'reports/' + report.value + '/', { params: { options: 1 } })).data
  period.value = Number(route.query.period) || reference.value.periods[0]?.id
  subject.value = Number(route.query.account) || undefined
  auxiliary.value = Number(route.query.aux_item) || undefined
  auxiliaryKey.value = typeof route.query.aux_key === 'string' ? route.query.aux_key : undefined
  currency.value = String(route.query.currency || '')
  includeChildren.value = route.query.descendants === 'true'
  auxiliaryCategory.value = Number(route.query.aux_category) || undefined
  cashAccount.value = undefined
  cashAccounts.value = reference.value.cash_accounts || []
  dates.value = []
  includeUnposted.value = false
  await query()
}, { immediate: true })
function detailLink(row: any) {
  const filters = applied.value
  let accountId = row.account_id
  let descendants = row.has_children && !!filters?.account_level
  const subjects = reference.value?.accounts ?? []
  let subjectId = filters?.account
  while (subjectId && subjectId !== row.account_id) {
    subjectId = subjects.find((item: any) => item.id === subjectId)?.parent_id
  }
  if (subjectId === row.account_id && filters?.account) {
    accountId = filters.account
    descendants = !!filters.descendants
  }
  return { path: '/finance/reports/account-details', query: {
    period: filters?.period, account: accountId, descendants: descendants ? 'true' : undefined,
    currency: row.currency, aux_item: row.aux_id || filters?.aux_item, aux_category: filters?.aux_category,
    aux_key: row.aux_key,
  } }
}
function rowClass({ row }: { row: any }) {
  if (row.row_type === '差额' && [row.opening, row.debit, row.credit, row.closing, row.missing_journal, row.missing_ledger]
    .some(value => Number(value))) return 'difference'
  return ''
}
</script>

<template>
  <section class="ledger">
    <h2>{{ title }}</h2>
    <el-form inline>
      <el-form-item label="期间">
        <el-select v-model="period" style="width: 145px" @change="dates = []">
          <el-option v-for="p in reference?.periods" :key="p.id" :value="p.id" :label="p.year + '-' + p.month"/>
        </el-select>
      </el-form-item>
      <el-form-item v-if="income" label="取数范围">
        <el-select v-model="span" style="width: 145px">
          <el-option label="单月" value="month"/><el-option label="季度" value="quarter"/>
          <el-option label="本年累计" value="ytd"/><el-option label="全年" value="year"/>
        </el-select>
      </el-form-item>
      <el-form-item v-if="income && span === 'month'" label="上期">
        <el-select v-model="comparison" clearable style="width: 145px" placeholder="默认上月">
          <el-option v-for="p in reference?.periods" :key="p.id" :value="p.id" :label="p.year + '-' + p.month"/>
        </el-select>
      </el-form-item>
      <el-form-item v-if="cash" label="资金账户">
        <el-select v-model="cashAccount" filterable clearable style="width: 205px">
          <el-option v-for="a in cashOptions" :key="a.id" :value="a.id" :label="a.code + ' ' + a.name"/>
        </el-select>
      </el-form-item>
      <el-form-item v-if="!cash && !statement && !trial" label="科目">
        <el-select v-model="subject" filterable clearable style="width: 205px" @change="includeChildren = false">
          <el-option v-for="a in reference?.accounts" :key="a.id" :value="a.id" :label="a.code + ' ' + a.name"/>
        </el-select>
      </el-form-item>
      <el-form-item v-if="subject && !cash && !statement && !trial">
        <el-checkbox v-model="includeChildren">含下级科目</el-checkbox>
      </el-form-item>
      <el-form-item v-if="supportsLevel" label="科目级次">
        <el-select v-model="level" clearable placeholder="明细科目" style="width: 120px">
          <el-option v-for="number in 5" :key="number" :value="number" :label="'第 ' + number + ' 级'"/>
        </el-select>
      </el-form-item>
      <el-form-item v-if="!statement && !cash && !trial" label="币别">
        <el-input v-model="currency" maxlength="3" clearable placeholder="如 CNY" style="width: 100px"/>
      </el-form-item>
      <el-form-item v-if="supportsCategory" label="核算类别">
        <el-select v-model="auxiliaryCategory" clearable style="width: 140px" @change="auxiliary = undefined">
          <el-option v-for="item in reference?.categories" :key="item.id" :value="item.id" :label="item.name"/>
        </el-select>
      </el-form-item>
      <el-form-item v-if="!statement && !trial" label="核算项目">
        <el-select v-model="auxiliary" filterable clearable style="width: 180px">
          <el-option v-for="a in reference?.items?.filter((item: any) => !auxiliaryCategory || item.category_id === auxiliaryCategory)" :key="a.id" :value="a.id" :label="a.code + ' ' + a.name"/>
        </el-select>
      </el-form-item>
      <el-form-item v-if="auxiliaryKey !== undefined">
        <el-tag closable @close="auxiliaryKey = undefined; query()">{{ auxiliaryKey ? '已按来源核算组合过滤' : '仅无核算项目' }}</el-tag>
      </el-form-item>
      <el-form-item v-if="supportsExpand">
        <el-checkbox v-model="expand">展开核算项目</el-checkbox>
      </el-form-item>
      <el-form-item v-if="supportsAux">
        <el-checkbox v-model="split">核算项目分列</el-checkbox>
      </el-form-item>
      <template v-if="report === 'multi-column'">
        <el-form-item label="分栏">
          <el-select v-model="axis" style="width: 135px">
            <el-option label="按科目" value="account"/><el-option label="按核算类别" value="aux"/>
          </el-select>
        </el-form-item>
        <el-form-item v-if="axis === 'aux'" label="核算类别">
          <el-select v-model="category" style="width: 135px">
            <el-option v-for="item in reference?.categories" :key="item.id" :value="item.id" :label="item.name"/>
          </el-select>
        </el-form-item>
      </template>
      <el-form-item v-if="supportsDates" label="日期">
        <el-date-picker v-model="dates" type="daterange" value-format="YYYY-MM-DD" start-placeholder="起日" end-placeholder="止日"/>
      </el-form-item>
      <el-checkbox v-if="statement" v-model="includeUnposted" @change="query">含未过账凭证试算</el-checkbox>
      <el-button type="primary" @click="query">查询</el-button>
      <el-button v-if="account.can('finance_' + report + ':export')" :disabled="!applied || meta?.provisional_opening || meta?.include_unposted"
        @click="download(base + 'reports/' + report + '/export/', title + '.xlsx', applied)">导出 Excel</el-button>
      <el-button v-if="account.can('finance_' + report + ':export')" :disabled="!applied || meta?.provisional_opening"
        @click="download(base + 'reports/' + report + '/export/', title + '.pdf', {...applied, file:'pdf'})">导出 PDF</el-button>
    </el-form>
    <el-alert v-if="meta?.provisional_opening" type="warning" :closable="false" title="前期已反月结，期初为暂算金额。重新月结后可导出。"/>
    <p v-if="statement && meta?.period_label">{{ meta.company }} · {{ meta.period_label }} · {{ meta.amount_unit }}
      <span v-if="meta.comparison_label">（比较期间 {{ meta.comparison_label }}）</span>
    </p>
    <el-alert v-for="message in meta?.warnings" :key="message" type="warning" :closable="false" :title="message"/>
    <el-table v-loading="loading" :data="rows" :row-class-name="rowClass" border>
      <el-table-column v-for="column in columns" :key="column.key" :prop="column.key" :label="column.title"
        :min-width="['asset', 'liability', 'item'].includes(column.key) ? 220 : 125"/>
      <el-table-column v-if="(supportsLevel && canDetail) || (canVoucher && rows.some(row => row.voucher_id))" label="联查" width="105" fixed="right">
        <template #default="{ row }">
          <router-link v-if="supportsLevel && canDetail && row.account_id" :to="detailLink(row)">明细账</router-link>
          <router-link v-else-if="canVoucher && row.voucher_id" :to="{ path: '/finance/vouchers', query: { voucher: row.voucher_id } }">凭证</router-link>
        </template>
      </el-table-column>
    </el-table>
    <el-pagination v-model:current-page="page" :page-size="50" :total="total" layout="prev, pager, next, total"
      @current-change="load"/>
  </section>
</template>

<style scoped>
.ledger { padding: 16px; }
.el-pagination { margin-top: 16px; }
.el-alert { margin-bottom: 10px; }
:deep(.difference) { --el-table-tr-bg-color: var(--el-color-warning-light-9); }
</style>
