<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { api, download } from '../../api'
import { useAccount } from '../../store'

type Allocation = { project: string; amount: string }
const root = '/api/plugins/finance/cash-flow/'
const session = useAccount(), can = (name: string) => session.can('finance_cash-flow:' + name)
const options = ref<any>(), period = ref<number>(), span = ref('month')
const tab = ref('main'), report = ref<any>(), rows = ref<any[]>([]), total = ref(0), page = ref(1)
const active = ref<{ period: number; span: string }>()
const editing = ref<any>(), allocations = ref<Allocation[]>([]), saving = ref(false)
const scopeOpen = ref(false), include = ref<number[]>([]), exclude = ref<number[]>([])
const statuses: Record<string, string> = { review: '待核对', confirmed: '已确认', automatic: '系统建议' }
const spans = [['month', '单月'], ['quarter', '季度'], ['ytd', '本年累计'], ['year', '全年']]
const equivalents = computed(() => options.value?.accounts.filter((item: any) => !options.value.default_accounts.includes(item.id)))
const existingCash = computed(() => options.value?.accounts.filter((item: any) => options.value.default_accounts.includes(item.id)))

async function loadOptions() {
  options.value = (await api(root, { params: { options: 1 } })).data
}
async function loadCheck() {
  if (!active.value) return
  const result = await api<any[]>(root + 'check/', { params: { ...active.value, page: page.value, limit: 30 } })
  rows.value = result.data
  total.value = result.total
}
async function query() {
  if (!period.value) return
  active.value = { period: period.value, span: span.value }
  if (tab.value === 'check') {
    page.value = 1
    await loadCheck()
  } else {
    report.value = (await api(root, { params: active.value })).data
  }
}
function clear() { report.value = active.value = undefined; rows.value = []; total.value = 0 }
function assign(row: any) {
  editing.value = row
  allocations.value = row.allocations.length
    ? row.allocations.map((item: Allocation) => ({ ...item }))
    : [{ project: '', amount: row.amount }]
}
async function saveAllocation() {
  saving.value = true
  try {
    await api(root + 'lines/' + editing.value.id + '/', { method: 'PUT', data: { allocations: allocations.value } })
    editing.value = undefined
    report.value = undefined
    ElMessage.success('现金流量已确认')
    await loadCheck()
  } finally { saving.value = false }
}
function openScope() {
  include.value = [...options.value.scope.include]
  exclude.value = [...options.value.scope.exclude]
  scopeOpen.value = true
}
async function saveScope() {
  saving.value = true
  try {
    options.value.scope = (await api(root + 'scope/', { method: 'PUT', data: { include: include.value, exclude: exclude.value } })).data
    scopeOpen.value = false
    clear()
    await query()
  } finally { saving.value = false }
}
onMounted(async () => {
  await loadOptions()
  period.value = options.value.periods[0]?.id
  await query()
})
</script>

<template>
  <section class="cash-flow">
    <h2>现金流量表</h2>
    <el-form inline>
      <el-form-item label="会计期间">
        <el-select filterable v-model="period" style="width: 145px" @change="clear">
          <el-option v-for="item in options?.periods" :key="item.id" :value="item.id" :label="item.year + '-' + item.month"/>
        </el-select>
      </el-form-item>
      <el-form-item label="取数范围">
        <el-select v-model="span" style="width: 130px" @change="clear">
          <el-option v-for="[code, title] in spans" :key="code" :label="title" :value="code"/>
        </el-select>
      </el-form-item>
      <el-button type="primary" :disabled="!period" @click="query">查询</el-button>
      <el-button v-if="can('scope')" :disabled="!options" @click="openScope">设置现金范围</el-button>
    </el-form>
    <el-tabs v-model="tab" @tab-change="query">
      <el-tab-pane label="主表" name="main">
        <template v-if="report">
          <div class="controls">
            <span>本期 {{ report.current }}　上年同期 {{ report.prior || '缺少期间' }}　{{ options.currency }}</span>
            <el-button v-if="can('export')" :disabled="report.provisional_opening"
              @click="download(root + 'export/', '现金流量表.xlsx', active)">导出 Excel</el-button>
          </div>
          <p v-if="report.effective && report.effective !== report.current">实际取数 {{ report.effective }}</p>
          <p>{{ report.current_check?.balanced ? '本期勾稽一致' : '本期待核对' }}
            <span v-if="report.current_check">　勾稽差额 {{ report.current_check.difference }}</span>
          </p>
          <ul v-if="report.warnings.length"><li v-for="warning in report.warnings" :key="warning">{{ warning }}</li></ul>
          <el-table :data="report.rows" border>
            <el-table-column prop="1" label="项目" min-width="490"/>
            <el-table-column prop="2" label="本期金额" align="right" width="150"/>
            <el-table-column prop="3" label="上年同期金额" align="right" width="150"/>
          </el-table>
        </template>
      </el-tab-pane>
      <el-tab-pane v-if="can('check')" label="流量检查" name="check">
        <el-table :data="rows" border>
          <el-table-column prop="date" label="记账日期" width="115"/>
          <el-table-column label="凭证字号" width="120">
            <template #default="{ row }">
              <router-link v-if="row.voucher" :to="{ path: '/finance/vouchers', query: { voucher: row.voucher } }">{{ row.number }}</router-link>
              <span v-else>{{ row.number }}</span>
            </template>
          </el-table-column>
          <el-table-column prop="account" label="资金科目" min-width="145"/>
          <el-table-column prop="summary" label="摘要" min-width="140"/>
          <el-table-column prop="amount" label="本位币净额" width="120" align="right"/>
          <el-table-column label="流量项目" min-width="220">
            <template #default="{ row }">
              <div v-for="item in row.allocations" :key="item.project">{{ options.projects[item.project] }}　{{ item.amount }}</div>
            </template>
          </el-table-column>
          <el-table-column label="状态" min-width="175">
            <template #default="{ row }">{{ statuses[row.status] }}<div v-if="row.reason">{{ row.reason }}</div></template>
          </el-table-column>
          <el-table-column v-if="can('confirm')" label="操作" width="105">
            <template #default="{ row }"><el-button link type="primary" @click="assign(row)">分配</el-button></template>
          </el-table-column>
        </el-table>
        <el-pagination v-model:current-page="page" :page-size="30" :total="total" layout="prev, pager, next, total"
          @current-change="loadCheck"/>
      </el-tab-pane>
    </el-tabs>
    <el-dialog :model-value="!!editing" title="确认现金流量项目" width="min(780px, 94vw)" @close="editing = undefined">
      <p>分录净额 {{ editing?.amount }}。收入填正数，支出填负数，红字用相反符号。</p>
      <div v-for="(row, index) in allocations" :key="index" class="controls">
        <el-select v-model="row.project" placeholder="现金流量项目" filterable style="width: 390px">
          <el-option v-for="(title, key) in options?.projects" :key="key" :label="title" :value="key"/>
        </el-select>
        <el-input v-model="row.amount" aria-label="分配金额" placeholder="0.00" style="width: 145px"/>
        <el-button link :disabled="allocations.length === 1" @click="allocations.splice(index, 1)">移除</el-button>
      </div>
      <el-button @click="allocations.push({ project: '', amount: '' })">添加项目</el-button>
      <template #footer><el-button type="primary" :loading="saving" @click="saveAllocation">确认分配</el-button></template>
    </el-dialog>
    <el-dialog v-model="scopeOpen" title="现金及现金等价物范围" width="min(640px, 94vw)">
      <el-form label-position="top">
        <el-form-item label="纳入的现金等价物科目">
          <el-select v-model="include" multiple filterable>
            <el-option v-for="item in equivalents" :key="item.id" :value="item.id" :label="item.code + ' ' + item.name"/>
          </el-select>
        </el-form-item>
        <el-form-item label="排除的受限资金科目">
          <el-select v-model="exclude" multiple filterable>
            <el-option v-for="item in existingCash" :key="item.id" :value="item.id" :label="item.code + ' ' + item.name"/>
          </el-select>
        </el-form-item>
      </el-form>
      <template #footer><el-button type="primary" :loading="saving" @click="saveScope">保存取数范围</el-button></template>
    </el-dialog>
  </section>
</template>

<style scoped>
.cash-flow { padding: 16px; }
.controls { display: flex; flex-wrap: wrap; gap: 12px; align-items: center; margin: 12px 0; }
.el-pagination { margin-top: 12px; }
</style>
