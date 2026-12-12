<script setup lang="ts">
import Invoices from './Invoices.vue'
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { api } from '../../api'
import { useAccount } from '../../store'

const root = '/api/plugins/finance/', account = useAccount(), route = useRoute()
const linkedVoucher = computed(() => Number(route.query.voucher) || undefined)
const sourcePeriod = computed(() => Number(route.query.period) || undefined)
const source = ref<any>(), showSource = ref(false)
const can = (action: string) => account.can('finance_generation:' + action)
const rules = ref<any[]>([]), references = ref<any>(), active = ref('delivery')
const search = ref(''), pending = ref<any[]>([]), links = ref<any[]>([]), items = ref<any[]>([])
const target = ref(''), targetRows = ref<any[]>([])
const page = ref(1), total = ref(0), linkPage = ref(1), linkTotal = ref(0)
const previews = ref<any[]>()
const includeUnclassified = ref(false)
const period = ref<number>(), word = ref<number>(), date = ref(''), grouping = ref('per_doc')
const manualRules = ['invoice', 'bank-receipt', 'cash-receipt', 'advance-apply']
const isManual = computed(() => manualRules.includes(active.value))
const isReceipt = computed(() => ['bank-receipt', 'cash-receipt'].includes(active.value))
const needsMatch = computed(() => ['invoice', 'advance-apply', 'allowance', 'claim', 'deduction'].includes(active.value))
const supplier = computed(() => ['invoice', 'article-in', 'stuff-in', 'fabric-in', 'repair-service', 'outwork', 'semi-outwork'].includes(active.value))
const tracksStock = computed(() => ['article-in', 'stuff-in', 'fabric-in'].includes(active.value))
const materials = computed(() => {
  const category = references.value?.categories.find((item: any) => item.code === 'material')
  const archive = references.value?.material_archives_by_rule[active.value]
  return references.value?.items.filter((item: any) => item.category_id === category?.id &&
    (!item.source_archive || item.source_archive === archive)) ?? []
})
const trades = computed(() => rules.value.find(rule => rule.code === active.value)?.trade_types ?? {})
const partners = computed(() => {
  const name = supplier.value ? '供应商' : '客户'
  const category = references.value?.categories.find((item: any) => item.name === name)
  return references.value?.items.filter((item: any) => item.category_id === category?.id) ?? []
})
function beneficiaries(code: string) {
  const category = references.value?.categories.find((item: any) => item.code === code)
  return references.value?.items.filter((item: any) => item.category_id === category?.id) ?? []
}
function selectPeriod() {
  const item = references.value?.periods.find((p: any) => p.id === period.value)
  date.value = item ? item.year + '-' + String(item.month).padStart(2, '0') + '-01' : ''
}
async function loadPending() {
  if (isManual.value || !can('pending')) { pending.value = []; total.value = 0; return }
  const rows = await api<any[]>(root + 'pending-documents/', { params: {
    rule: active.value, search: search.value || undefined, period: sourcePeriod.value, page: page.value, limit: 25,
    include_unclassified: active.value === 'repair-service' && includeUnclassified.value,
  } })
  pending.value = rows.data
  total.value = rows.total
}
async function loadLinks() {
  if (!can('links')) return
  const rows = await api<any[]>(root + 'generation-links/', { params: { page: linkPage.value, limit: 25, voucher: linkedVoucher.value } })
  links.value = rows.data
  linkTotal.value = rows.total
}
async function openSource(row: any) {
  source.value = (await api('/api/system/' + row.source_entity + '/' + row.source_head + '/', { localForbidden: true })).data
  showSource.value = true
}
async function loadTargets() {
  targetRows.value = target.value && can('links') ? (await api<any[]>(root + 'generation-links/', {
    params: { targets: target.value, limit: 200 },
  })).data : []
}
async function changeRule() {
  items.value = []
  search.value = ''
  page.value = 1
  if (isManual.value) append()
  await loadPending()
}
function append(row?: any) {
  if (row && items.value.some(item => item.source_id === row.id)) return
  const accepted = row?.acceptance
  if (accepted && !items.value.length) {
    const selected = references.value?.periods.find((p: any) =>
      p.year + '-' + String(p.month).padStart(2, '0') === accepted.date.slice(0, 7))
    if (selected) period.value = selected.id
    date.value = accepted.date
  }
  items.value.push({
    source_id: row?.id, source_label: row?.line_number ? row.fin_number + ' / ' + row.line_number : row?.fin_number,
    partner_item: partners.value.find((item: any) => item.code === row?.fin_partner)?.id,
    material_item: undefined, reference: '', net: '', tax: '', quantity: '', unit: undefined,
    match: undefined, variance_account: undefined, advance: undefined, allocations: [],
    ...(accepted ? {reference: accepted.reference, net: accepted.net, unit: accepted.unit,
      quantity: accepted.quantity, department: accepted.department, project: accepted.project} : {}),
  })
}
async function generate(preview = false, acceptanceOnly = false) {
  const payload = items.value.map(({ source_label, ...item }) => Object.fromEntries(
    Object.entries(item).filter(([, value]) => value !== '' && value !== undefined),
  ))
  const { data } = await api<any[]>(root + 'generate-vouchers/' + (preview ? 'preview/' : ''), { method: 'POST', data: {
    period: period.value, voucher_word: word.value, voucher_date: date.value, rule: active.value,
    group_by: grouping.value, items: payload, acceptance_only: acceptanceOnly,
  } })
  if (preview) { previews.value = data; return }
  ElMessage.success(acceptanceOnly ? '已保存实际验收' : '已生成 ' + data.length + ' 张只读草稿')
  items.value = []
  if (isManual.value) append()
  await Promise.all([loadPending(), loadLinks()])
}
async function withdraw(voucher: number, afterRed: boolean) {
  const action = afterRed ? 'release-reversed-source' : 'withdraw-generation'
  let reason
  try {
    reason = (await ElMessageBox.prompt('请填写原因', afterRed ? '全额冲销后重办' : '撤销生成', {
      inputValidator: value => !!value?.trim() || '请输入原因',
    })).value
  } catch { return }
  await api(root + 'vouchers/' + voucher + '/' + action + '/', { method: 'POST', data: { reason } })
  await Promise.all([loadPending(), loadLinks()])
}
onMounted(async () => {
  if (account.can('finance_vouchers:reference')) references.value = (await api(root + 'reference/')).data
  if (can('pending')) rules.value = (await api<any[]>(root + 'pending-documents/')).data
  active.value = rules.value.find(rule => rule.code === route.query.rule)?.code || rules.value[0]?.code || 'delivery'
  period.value = sourcePeriod.value || references.value?.periods.find((item: any) => !item.is_closed)?.id
  word.value = references.value?.words[0]?.id
  selectPeriod()
  await Promise.all([changeRule(), loadLinks()])
})
watch(linkedVoucher, () => { if (route.path === '/finance/generation') { linkPage.value = 1; loadLinks() } })
</script>

<template>
  <section class="generation">
    <h2>业务凭证生成</h2>
    <Invoices v-if="can('invoices')" :reference="references"/>
    <el-form inline>
      <el-form-item label="业务类型">
        <el-select v-model="active" style="width: 230px" @change="changeRule">
          <el-option v-for="rule in rules" :key="rule.code" :label="rule.name" :value="rule.code"/>
        </el-select>
      </el-form-item>
      <el-form-item v-if="!isManual" label="源单号">
        <el-input v-model="search" clearable @keyup.enter="page = 1; loadPending()"/>
      </el-form-item>
      <el-checkbox v-if="active === 'repair-service'" v-model="includeUnclassified" @change="page = 1; loadPending()">
        含分类待核实
      </el-checkbox>
      <el-button v-if="!isManual" @click="page = 1; loadPending()">查询待生成单据</el-button>
      <el-button v-else-if="can('generate')" @click="append()">新增确认项</el-button>
    </el-form>
    <template v-if="!isManual">
      <el-table :data="pending" border>
        <el-table-column prop="fin_number" label="源单号"/>
        <el-table-column v-if="active === 'repair-service'" prop="line_number" label="采购明细"/>
        <el-table-column v-if="active === 'repair-service'" prop="material_code" label="采购项目编码"/>
        <el-table-column prop="id" label="来源记录 ID"/>
        <el-table-column prop="fin_partner" label="往来编码"/>
        <el-table-column prop="fin_day" :label="active === 'repair-service' ? '采购日期' : '业务日期'"/>
        <el-table-column v-if="active === 'repair-service'" prop="acceptance.date" label="实际验收日期"/>
        <el-table-column prop="pending_reason" label="待核事项" min-width="220"/>
        <el-table-column v-if="can('generate')" label="操作">
          <template #default="{ row }"><el-button link type="primary" @click="append(row)">加入制单</el-button></template>
        </el-table-column>
      </el-table>
      <el-pagination v-model:current-page="page" :page-size="25" :total="total" layout="prev, pager, next, total" @current-change="loadPending"/>
    </template>

    <template v-if="can('generate') && items.length">
      <h3>确认入账</h3>
      <el-form inline>
        <el-form-item label="会计期间">
          <el-select v-model="period" style="width: 145px" @change="selectPeriod">
            <el-option v-for="p in references?.periods" :key="p.id" :value="p.id" :label="p.year + '-' + p.month" :disabled="p.is_closed"/>
          </el-select>
        </el-form-item>
        <el-form-item label="凭证字">
          <el-select v-model="word" style="width: 95px"><el-option v-for="w in references?.words" :key="w.id" :label="w.name" :value="w.id"/></el-select>
        </el-form-item>
        <el-form-item :label="active === 'repair-service' ? '实际验收日期' : '凭证日期'"><el-date-picker v-model="date" value-format="YYYY-MM-DD"/></el-form-item>
        <el-form-item label="生成方式">
          <el-select v-model="grouping" style="width: 145px">
            <el-option label="按单" value="per_doc"/><el-option label="按日" value="by_day"/><el-option label="按往来" value="by_partner"/>
          </el-select>
        </el-form-item>
      </el-form>
      <div v-for="(item, index) in items" :key="index" class="confirmation">
        <el-form inline>
          <el-form-item v-if="item.source_label" label="来源">{{ item.source_label }} / {{ item.source_id }}</el-form-item>
          <el-form-item label="证据编号"><el-input v-model="item.reference" maxlength="100"/></el-form-item>
          <el-form-item label="往来项目">
            <el-select v-model="item.partner_item" filterable style="width: 170px">
              <el-option v-for="p in partners" :key="p.id" :label="p.code + ' ' + p.name" :value="p.id"/>
            </el-select>
          </el-form-item>
          <el-form-item v-if="tracksStock" label="存货项目">
            <el-select v-model="item.material_item" clearable filterable style="width: 170px">
              <el-option v-for="m in materials" :key="m.id" :label="m.code + ' ' + m.name" :value="m.id"/>
            </el-select>
          </el-form-item>
          <el-form-item :label="isReceipt ? '实收金额' : '确认不含税金额'"><el-input v-model="item.net" placeholder="0.00"/></el-form-item>
          <el-form-item v-if="active === 'delivery'" label="交付结算类型">
            <el-select v-model="item.trade" clearable placeholder="按默认规则" style="width: 175px">
              <el-option v-for="(label, key) in trades" :key="key" :label="label" :value="key" />
            </el-select>
          </el-form-item>
          <el-form-item v-if="!isReceipt && !['stuff-in','article-in','fabric-in','repair-service','advance-apply','claim','claim-payment'].includes(active)" label="税额">
            <el-input v-model="item.tax" placeholder="0.00"/>
          </el-form-item>
          <template v-if="active === 'repair-service'">
            <el-form-item label="验收数量"><el-input v-model="item.quantity"/></el-form-item>
            <el-form-item label="验收单位"><el-input v-model="item.unit" placeholder="如次或项"/></el-form-item>
            <el-form-item v-for="[field, label] in [['department','受益部门'], ['project','受益工卡']]" :key="field" :label="label">
              <el-select v-model="item[field]" filterable clearable style="width: 170px">
                <el-option v-for="entry in beneficiaries(field)" :key="entry.id"
                  :label="entry.code + ' ' + entry.name" :value="entry.id"/>
              </el-select>
            </el-form-item>
          </template>
          <el-form-item v-if="needsMatch" label="匹配记录 ID"><el-input-number v-model="item.match" :min="1" :precision="0"/></el-form-item>
          <el-form-item v-if="active === 'advance-apply'" label="预收记录 ID"><el-input-number v-model="item.advance" :min="1" :precision="0"/></el-form-item>
          <template v-if="active === 'invoice'">
            <el-form-item label="到票数量"><el-input v-model="item.quantity"/></el-form-item>
            <el-form-item label="价差科目">
              <el-select v-model="item.variance_account" filterable clearable style="width: 220px">
                <el-option v-for="a in references?.accounts" :key="a.id" :label="a.code + ' ' + a.name" :value="a.id"/>
              </el-select>
            </el-form-item>
          </template>
          <el-button link type="danger" @click="items.splice(index, 1)">移除</el-button>
        </el-form>
        <template v-if="isReceipt">
          <el-form v-for="(allocation, i) in item.allocations" :key="i" inline>
            <el-form-item label="应收记录 ID"><el-input-number v-model="allocation.match" :min="1" :precision="0"/></el-form-item>
            <el-form-item label="核销金额"><el-input v-model="allocation.amount" placeholder="0.00"/></el-form-item>
            <el-button link type="danger" @click="item.allocations.splice(i, 1)">移除核销</el-button>
          </el-form>
          <el-button link type="primary" @click="item.allocations.push({ amount: '' })">添加应收核销</el-button>
        </template>
      </div>
      <el-button v-if="can('preview')" @click="generate(true)">预览凭证</el-button>
      <el-button v-if="active === 'repair-service'" @click="generate(false, true)">保存验收</el-button>
      <el-button type="primary" @click="generate()">生成凭证</el-button>
    </template>

    <el-dialog :model-value="!!previews" title="凭证分录预览" width="min(900px, 94vw)" @close="previews = undefined">
      <div v-for="entry in previews" :key="entry.source">
        <p>{{ entry.source }}</p>
        <el-table :data="entry.lines">
          <el-table-column prop="account" label="科目" /><el-table-column prop="debit" label="借方" />
          <el-table-column prop="credit" label="贷方" /><el-table-column prop="auxiliary" label="核算项目" />
          <el-table-column v-if="tracksStock" prop="quantity" label="入账数量" />
          <el-table-column v-if="tracksStock" prop="unit" label="基本单位" />
          <el-table-column v-if="tracksStock" prop="unit_price" label="入账单价" />
        </el-table>
      </div>
    </el-dialog>
    <h3>生成关联</h3>
    <p v-if="linkedVoucher">当前凭证 {{ linkedVoucher }} · <router-link to="/finance/generation">查看全部关联</router-link></p>
    <el-form inline>
      <el-form-item label="查看可匹配来源">
        <el-select v-model="target" clearable style="width: 170px" @change="loadTargets">
          <el-option label="应收" value="receivable"/><el-option label="实收或预收" value="receipt"/><el-option label="暂估入库" value="inventory"/>
        </el-select>
      </el-form-item>
    </el-form>
    <el-table :data="target ? targetRows : links" border>
      <el-table-column prop="id" label="记录 ID" width="95"/>
      <el-table-column label="源单号">
        <template #default="{ row }">
          <el-button v-if="row.source_head && row.source_entity && account.can(row.source_entity + ':detail')" link type="primary" @click="openSource(row)">{{ row.source || '查看源单' }}</el-button>
          <span v-else>{{ row.source }}</span>
        </template>
      </el-table-column>
      <el-table-column prop="reference" label="凭据编号"/>
      <el-table-column label="计价批次 / 成本行"><template #default="{row}">
        <span v-if="row.inventory_run">{{row.inventory_run}} / {{row.inventory_line}}（按整张草稿撤销）</span>
      </template></el-table-column>
      <el-table-column prop="partner" label="往来编码"/>
      <el-table-column prop="amount" label="金额"/>
      <el-table-column prop="quantity" label="匹配数量"/>
      <el-table-column label="凭证">
        <template #default="{ row }">
          <router-link v-if="account.can('finance_vouchers:detail')" :to="{ path: '/finance/vouchers', query: { voucher: row.voucher } }">查看 {{ row.voucher }}</router-link>
          <span v-else>{{ row.voucher }}</span>
        </template>
      </el-table-column>
      <el-table-column label="关联">
        <template #default="{ row }">{{ row.active ? '有效' : '已释放' }}</template>
      </el-table-column>
      <el-table-column v-if="!target" label="操作" min-width="150">
        <template #default="{ row }">
          <el-button v-if="row.active && row.status === 'draft' && can('withdraw')" link type="primary" @click="withdraw(row.voucher, false)">撤销生成</el-button>
          <el-button v-if="row.active && row.status === 'posted' && can('release')" link type="primary" @click="withdraw(row.voucher, true)">全额冲销后重办</el-button>
        </template>
      </el-table-column>
    </el-table>
    <el-pagination v-if="!target" v-model:current-page="linkPage" :page-size="25" :total="linkTotal" layout="prev, pager, next, total" @current-change="loadLinks"/>
    <el-dialog v-model="showSource" title="业务源单" width="min(650px, 90vw)">
      <el-descriptions v-if="source" border :column="1">
        <el-descriptions-item label="单据编号">{{ source.old_sheet_no || source.number || source.old_sheet_series || source.id }}</el-descriptions-item>
        <el-descriptions-item v-if="source.old_sheet_date" label="业务日期">{{ source.old_sheet_date }}</el-descriptions-item>
        <el-descriptions-item v-if="source.old_customer_id" label="客户">{{ source.old_customer_id }}</el-descriptions-item>
        <el-descriptions-item v-if="source.old_supplier_id" label="供应商">{{ source.old_supplier_id }}</el-descriptions-item>
        <el-descriptions-item v-if="source.old_job_sheet_no" label="订单">{{ source.old_job_sheet_no }}</el-descriptions-item>
        <el-descriptions-item v-if="source.old_amount != null" label="来源金额">{{ source.old_amount }}</el-descriptions-item>
      </el-descriptions>
    </el-dialog>
  </section>
</template>

<style scoped>
.generation { padding: 16px; }
.confirmation { border: 1px solid var(--el-border-color); padding: 12px; margin-bottom: 12px; }
.el-pagination { margin-top: 12px; }
</style>
