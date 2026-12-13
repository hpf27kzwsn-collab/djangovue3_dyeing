<script setup lang="ts">
import AuxSelect from "./AuxSelect.vue"
import RecordPicker from './RecordPicker.vue'
import SourceSelect from './SourceSelect.vue'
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
const busy = ref(false)
const page = ref(1), total = ref(0), linkPage = ref(1), linkTotal = ref(0)
const previews = ref<any[]>()
const includeUnclassified = ref(false)
const sourceMonth = ref<number>()
const period = ref<number>(), word = ref<number>(), date = ref(''), grouping = ref('per_doc')
const manualRules = ['invoice', 'bank-receipt', 'cash-receipt', 'advance-apply']
const isManual = computed(() => manualRules.includes(active.value))
const isReceipt = computed(() => ['bank-receipt', 'cash-receipt'].includes(active.value))
const needsMatch = computed(() => ['invoice', 'advance-apply', 'allowance', 'claim', 'deduction'].includes(active.value))
const supplier = computed(() => ['invoice', 'article-in', 'stuff-in', 'fabric-in', 'repair-service', 'outwork', 'semi-outwork'].includes(active.value))
const tracksStock = computed(() => ['article-in', 'stuff-in', 'fabric-in'].includes(active.value))
const trades = computed(() => rules.value.find(rule => rule.code === active.value)?.trade_types ?? {})
const sourceDates = computed(() => rules.value.find(rule => rule.code === active.value)?.source_dates)
const selectedPeriod = computed(() => references.value?.periods.find((p: any) => p.id === period.value))
const defaultDay = computed(() => {
  const item = selectedPeriod.value
  if (!item) return ''
  const now = new Date()
  const day = now.getFullYear() === item.year && now.getMonth() + 1 === item.month
    ? now.getDate() : new Date(item.year,item.month,0).getDate()
  return [item.year,String(item.month).padStart(2,'0'),String(day).padStart(2,'0')].join('-')
})
async function selectPeriod(requested = active.value) {
  if (can('pending')) {
    rules.value = (await api<any[]>(root + 'pending-documents/', {params: {period: period.value}})).data
    active.value = rules.value.find(rule => rule.code === requested)?.code || rules.value[0]?.code || 'delivery'
  }
  sourceMonth.value = period.value
  await changeRule()
}
let pendingTicket=0, linkTicket=0
const linkSearch=ref('')
async function loadPending() {
  const ticket=++pendingTicket
  if (isManual.value || !can('pending')) { pending.value = []; total.value = 0; return }
  const rows = await api<any[]>(root + 'pending-documents/', { params: {
    rule: active.value, search: search.value || undefined, period: sourcePeriod.value || (['delivery','delivery-return'].includes(active.value) ? sourceMonth.value : undefined), page: page.value, limit: 25,
    include_unclassified: active.value === 'repair-service' && includeUnclassified.value,
  } })
  if(ticket!==pendingTicket)return
  pending.value = rows.data
  total.value = rows.total
}
async function loadLinks() {
  const ticket=++linkTicket
  if (!can('links')) return
  const rows = await api<any[]>(root + 'generation-links/', { params: { page: linkPage.value, limit: 25, search:linkSearch.value.trim()||undefined, voucher: linkedVoucher.value } })
  if(ticket!==linkTicket)return
  links.value = rows.data
  linkTotal.value = rows.total
}
async function openSource(row: any) {
  source.value = (await api('/api/system/' + row.source_entity + '/' + row.source_head + '/', { localForbidden: true })).data
  showSource.value = true
}
async function changeRule() {
  date.value = sourceDates.value ? '' : defaultDay.value
  items.value = []
  search.value = ''
  page.value = 1
  if (isManual.value) append()
  await loadPending()
}
let nextKey=0
function append(row?: any) {
  if (row && items.value.some(item => item.source_id === row.id)) return
  if (active.value==='delivery-return') {
    items.value.push({uiKey:++nextKey,source_id:row.id,source_label:row.fin_number+' · '+row.pending_reason})
    return
  }
  const accepted = row?.acceptance
  if (accepted && !items.value.length) {
    const selected = references.value?.periods.find((p: any) =>
      p.year + '-' + String(p.month).padStart(2, '0') === accepted.date.slice(0, 7))
    if (selected) period.value = selected.id
    date.value = accepted.date
  }
  items.value.push({
    uiKey:++nextKey, businessDay:row?.business_day, source_id: row?.id, source_label: row?.line_number ? row.fin_number + ' / ' + row.line_number : row?.fin_number,
    partner_item: row?.partner_item,
    material_item: undefined, reference: '', net: '', tax: '', quantity: '', unit: undefined,
    match: undefined, variance_account: undefined, advance: undefined, allocations: [],
    ...row?.suggestion,
    ...(accepted ? {reference: accepted.reference, net: accepted.net, unit: accepted.unit,
      quantity: accepted.quantity, department: accepted.department, project: accepted.project} : {}),
  })
}
async function generate(preview = false, acceptanceOnly = false) {
  if (busy.value) return
  if (['delivery','outwork','semi-outwork','invoice'].includes(active.value) &&
      items.value.some(item => item.tax == null || String(item.tax).trim() === '')) {
    ElMessage.warning('请填写已确认的税额，无税请明确填 0。')
    return
  }
  busy.value = true
  try { await submit(preview, acceptanceOnly) } finally { busy.value = false }
}
async function submit(preview: boolean, acceptanceOnly: boolean) {
  const payload = items.value.map(({ uiKey, businessDay, source_label, choose_weight, confirmed, ...item }) => Object.fromEntries(
    Object.entries({...item, allocations:item.allocations?.map(({match,amount}:any)=>({match,amount}))}).filter(([, value]) => value !== '' && value !== undefined),
  ))
  const { data } = await api<any[]>(root + 'generate-vouchers/' + (preview ? 'preview/' : ''), { method: 'POST', data: {
    period: period.value, voucher_word: word.value, voucher_date: date.value || (sourceDates.value ? defaultDay.value : undefined),
    source_dates: !!sourceDates.value && !date.value, rule: active.value,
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
  period.value = sourcePeriod.value || references.value?.periods.find((item: any) => !item.is_closed)?.id
  word.value = references.value?.words[0]?.id
  await Promise.all([selectPeriod(String(route.query.rule || active.value)), loadLinks()])
})
watch([items,period,word,date,grouping,active], () => { previews.value = undefined }, {deep:true})
watch(linkedVoucher, () => { if (route.path === '/finance/generation') { linkPage.value = 1; loadLinks() } })
</script>

<template>
  <section class="generation">
    <h2>业务凭证生成</h2>
    <Invoices v-if="can('invoices')" :reference="references"/>
    <el-form inline>
      <el-form-item v-if="references" label="会计期间">
        <el-select filterable v-model="period" style="width:145px" @change="selectPeriod()">
          <el-option v-for="p in references.periods" :key="p.id" :value="p.id" :label="p.year+'-'+p.month"/>
        </el-select>
      </el-form-item>
      <el-form-item label="业务类型">
        <el-select filterable v-model="active" style="width: 230px" @change="changeRule">
          <el-option v-for="rule in rules" :key="rule.code" :label="rule.code === 'invoice' ? '旧暂估补录（未登记票）' : rule.name" :value="rule.code"/>
        </el-select>
      </el-form-item>
      <el-form-item v-if="['delivery','delivery-return'].includes(active) && !sourcePeriod" label="来源期间">
        <el-select filterable v-model="sourceMonth" clearable placeholder="全部期间" style="width:145px" @change="page=1;loadPending()">
          <el-option v-for="p in references?.periods" :key="p.id" :value="p.id" :label="p.year+'-'+p.month"/>
        </el-select>
      </el-form-item>
      <el-form-item v-if="!isManual" :label="active==='delivery-return'?'源单号':'源单号或往来单位'">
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
        <el-table-column label="往来单位" min-width="160"><template #default="{row}">{{[row.partner_name,row.fin_partner].filter(Boolean).join(' · ')}}</template></el-table-column>
        <el-table-column prop="fin_day" :label="active === 'repair-service' ? '采购日期' : '业务日期'"/>
        <el-table-column v-if="active === 'repair-service'" prop="acceptance.date" label="实际验收日期"/>
        <el-table-column prop="pending_reason" label="待核事项" min-width="220"/>
        <el-table-column v-if="can('generate')" label="操作">
          <template #default="{ row }"><el-button link type="primary" :disabled="row.ready===false" @click="append(row)">加入制单</el-button></template>
        </el-table-column>
      </el-table>
      <el-pagination v-model:current-page="page" :page-size="25" :total="total" layout="prev, pager, next, total" @current-change="loadPending"/>
    </template>

    <template v-if="can('generate') && items.length">
      <h3>确认入账</h3>
      <p v-if="isReceipt">已登账的收款请从出纳工作台生成。此处直录后，过账再从总账引入流水。</p>
      <p v-if="active==='invoice'">新票请先登记发票。此处只处理未登记的旧暂估。</p>
      <el-form inline>
        <el-form-item label="凭证字">
          <el-select filterable v-model="word" style="width: 95px"><el-option v-for="w in references?.words" :key="w.id" :label="w.name" :value="w.id"/></el-select>
        </el-form-item>
        <el-form-item :label="active === 'repair-service' ? '实际验收日期' : '凭证日期'"><el-date-picker v-model="date" :placeholder="sourceDates ? '按来源确认日' : '请选择日期'" value-format="YYYY-MM-DD"/></el-form-item>
        <el-form-item label="生成方式">
          <el-select v-model="grouping" style="width: 145px">
            <el-option label="按单" value="per_doc"/><el-option label="按日" value="by_day"/><el-option label="按往来" value="by_partner"/>
          </el-select>
        </el-form-item>
      </el-form>
      <div v-for="(item, index) in items" :key="item.uiKey" class="confirmation">
        <el-form inline>
          <el-form-item v-if="item.source_label" label="来源">{{ item.source_label }}</el-form-item>
          <template v-if="active!=='delivery-return'"><el-form-item label="证据编号"><el-input v-model="item.reference" :disabled="item.confirmed" maxlength="100"/></el-form-item>
          <el-form-item label="往来项目">
            <AuxSelect :day="date||item.businessDay" v-model="item.partner_item" @change="item.match=undefined;item.advance=undefined;item.allocations=[]" :family="supplier?'supplier':'customer'" style="width:170px"  />
          </el-form-item>
          <el-form-item v-if="tracksStock" label="存货项目">
            <AuxSelect v-model="item.material_item" family="material" :archive="references?.material_archives_by_rule[active]" clearable style="width:170px"  />
          </el-form-item>
          <el-form-item :label="isReceipt ? '实收金额' : '确认不含税金额'"><el-input v-model="item.net" :disabled="item.confirmed" placeholder="0.00"/></el-form-item>
          <el-form-item v-if="item.choose_weight" label="计费重量">
            <el-radio-group v-model="item.billing_basis"><el-radio value="net">净重</el-radio><el-radio value="gross">毛重</el-radio></el-radio-group>
          </el-form-item>
          <el-form-item v-if="active === 'delivery'" label="交付结算类型">
            <el-select filterable v-model="item.trade" :disabled="item.confirmed" clearable placeholder="按默认规则" style="width: 175px">
              <el-option v-for="(label, key) in trades" :key="key" :label="label" :value="key" />
            </el-select>
          </el-form-item>
          <el-form-item v-if="!isReceipt && !['stuff-in','article-in','fabric-in','repair-service','advance-apply','claim','claim-payment'].includes(active)" label="税额">
            <el-input v-model="item.tax" :disabled="item.confirmed" placeholder="无税填 0"/>
          </el-form-item>
          <template v-if="active === 'repair-service'">
            <el-form-item label="验收数量"><el-input v-model="item.quantity"/></el-form-item>
            <el-form-item label="验收单位"><el-input v-model="item.unit" placeholder="如次或项"/></el-form-item>
            <el-form-item v-for="[field, label] in [['department','受益部门'], ['project','受益工卡']]" :key="field" :label="label">
              <AuxSelect v-model="item[field]" :family="field" clearable style="width:170px" />
            </el-form-item>
          </template>
          <el-form-item v-if="needsMatch" :label="active==='invoice' ? '原暂估' : '原应收'">
            <SourceSelect v-model="item.match" :partner="item.partner_item" :kind="active==='invoice' ? 'inventory' : 'receivable'"/>
          </el-form-item>
          <el-form-item v-if="active === 'advance-apply'" label="预收款">
            <SourceSelect v-model="item.advance" :partner="item.partner_item" kind="customer-advance"/>
          </el-form-item>
          <template v-if="active === 'invoice'">
            <el-form-item label="到票数量"><el-input v-model="item.quantity"/></el-form-item>
            <el-form-item label="价差科目">
              <el-select v-model="item.variance_account" filterable clearable style="width: 220px">
                <el-option v-for="a in references?.accounts" :key="a.id" :label="a.code + ' ' + a.name" :value="a.id"/>
              </el-select>
            </el-form-item>
          </template>
          </template>
          <el-button link type="danger" @click="items.splice(index, 1)">移除</el-button>
        </el-form>
        <template v-if="isReceipt">
          <RecordPicker title="选择应收明细" :reserved="items.filter(i=>i!==item).flatMap(i=>i.allocations||[])" multi v-model:allocations="item.allocations"
            :disabled="!item.partner_item||!can('links')" :amount="item.net" :path="root+'generation-links/'" kind="receivable"
            :params="{targets:'receivable',partner_item:item.partner_item}"/>
        </template>
      </div>
      <el-button v-if="can('preview')" :loading="busy" @click="generate(true)">预览凭证</el-button>
      <el-button v-if="active === 'repair-service'" :loading="busy" @click="generate(false, true)">保存验收</el-button>
      <el-button type="primary" :loading="busy" @click="generate()">生成凭证</el-button>
    </template>

    <el-dialog :model-value="!!previews" title="凭证分录预览" width="min(900px, 94vw)" @close="previews = undefined">
      <div v-for="entry in previews" :key="entry.source">
        <p>{{ entry.voucher_date }}　{{ entry.source }}</p>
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
    <el-input v-if="can('links')" v-model="linkSearch" clearable maxlength="80" style="width:min(360px,100%)"
      placeholder="源单号、凭据编号或往来单位" @clear="linkPage=1;loadLinks()"
      @keydown.enter.stop="!$event.isComposing&&($event.preventDefault(),linkPage=1,loadLinks())">
      <template #append><el-button @click="linkPage=1;loadLinks()">查询</el-button></template>
    </el-input>
    <p v-if="linkedVoucher">当前凭证 {{ linkedVoucher }} · <router-link to="/finance/generation">查看全部关联</router-link></p>
    <el-table :data="links" border>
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
      <el-table-column label="往来单位" min-width="160"><template #default="{row}">{{[row.partner_name,row.partner].filter(Boolean).join(' · ')}}</template></el-table-column>
      <el-table-column prop="amount" label="金额"/>
      <el-table-column prop="quantity" label="匹配数量"/>
      <el-table-column label="凭证">
        <template #default="{ row }">
          <router-link v-if="account.can('finance_vouchers:detail')" :to="{ path: '/finance/vouchers', query: { voucher: row.voucher } }">查看 {{ row.voucher_label || row.voucher }}</router-link>
          <span v-else>{{ row.voucher_label || row.voucher }}</span>
        </template>
      </el-table-column>
      <el-table-column label="关联">
        <template #default="{ row }">{{ row.active ? '有效' : '已释放' }}</template>
      </el-table-column>
      <el-table-column label="操作" min-width="150">
        <template #default="{ row }">
          <el-button v-if="row.active && row.status === 'draft' && can('withdraw')" link type="primary" @click="withdraw(row.voucher, false)">撤销生成</el-button>
          <el-button v-if="row.active && row.status === 'posted' && can('release')" link type="primary" @click="withdraw(row.voucher, true)">全额冲销后重办</el-button>
        </template>
      </el-table-column>
    </el-table>
    <el-pagination v-model:current-page="linkPage" :page-size="25" :total="linkTotal" layout="prev, pager, next, total" @current-change="loadLinks"/>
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
