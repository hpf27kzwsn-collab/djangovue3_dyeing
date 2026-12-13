<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { api, download } from '../../api'
import { useAccount } from '../../store'

const root = '/api/plugins/finance/', session = useAccount()
const can = (name: string) => session.can('finance_bank-reconciliation:' + name)
const options = ref<any>(), account = ref<number>(), period = ref<number>()
const statement = ref<any>(), lines = ref<any[]>([]), page = ref(1), total = ref(0)
const upload = ref<File>(), importing = ref(false)
const candidateFor = ref<any>(), candidates = ref<any[]>([]), matchPage = ref(1), matchTotal = ref(0)
const recommended = ref<number>(), matched = ref<number>(), search = ref('')
const matchBasis = ref<'reference' | 'date_amount' | null>(null)
const cutoff = ref(''), side = ref('enterprise'), adjustment = ref<any>(), columns = ref<string[]>([])
const details = ref<any[][]>([]), detailPage = ref(1), detailTotal = ref(0), tab = ref('statement')
const labels: Record<string, string> = { unmatched: '未勾对', matched: '已勾对', review: '待复核' }
const selection = () => ({ cash_account: account.value, period: period.value })
const adjustmentParams = () => ({ cash_account: account.value, cutoff: cutoff.value, side: side.value })

async function statements() {
  if (!account.value || !period.value) return
  const result = await api<any[]>(root + 'bank-statements/', {
    params: { ...selection(), page: page.value, limit: 30 },
  }) as any
  statement.value = result.statement
  lines.value = result.data
  total.value = result.total
}
async function refreshSelection() {
  page.value = 1
  adjustment.value = undefined
  const chosen = options.value?.periods.find((row: any) => row.id === period.value)
  if (chosen) {
    const month = new Date(Date.UTC(2000 + chosen.year % 400, chosen.month, 0)).getUTCDate()
    cutoff.value = String(chosen.year).padStart(4, '0') + '-' + String(chosen.month).padStart(2, '0') + '-' + month
  }
  await statements()
}
async function importFile() {
  if (!upload.value) return
  importing.value = true
  const data = new FormData()
  data.append('cash_account', String(account.value))
  data.append('period', String(period.value))
  data.append('file', upload.value)
  try {
    try {
      await api(root + 'bank-statements/', { method: 'POST', data })
    } catch (error: any) {
      if (error.response?.status !== 409) return
      try { await ElMessageBox.confirm('用选中的文件替换本期银行对账单？', '确认替换') } catch { return }
      data.append('replace', 'true')
      await api(root + 'bank-statements/', { method: 'POST', data })
    }
    ElMessage.success('对账单已导入')
    await refreshSelection()
  } finally { importing.value = false }
}
async function loadCandidates() {
  const result = await api<any[]>(root + 'bank-statement-lines/' + candidateFor.value.id + '/candidates/', {
    params: { page: matchPage.value, limit: 20, search: search.value || undefined },
  }) as any
  candidates.value = result.data
  matchTotal.value = result.total
  recommended.value = result.recommended
  matchBasis.value = result.match_basis
  matched.value = result.matched
}
async function startMatch(row: any) {
  matchPage.value = 1
  search.value = ''
  candidateFor.value = row
  await loadCandidates()
}
async function registerJournal(row: any) {
  try { await ElMessageBox.confirm('将这笔银行实际收付登记到出纳日记账？', '登记银行流水') } catch { return }
  await api(root + 'bank-statement-lines/' + row.id + '/register-journal/', {method: 'POST'})
  ElMessage.success('日记账已登记，可在出纳工作台填写用途并制证')
}
async function match(line: number, journal?: number) {
  await api(root + 'bank-statement-lines/' + line + (journal ? '/match/' : '/unmatch/'), {
    method: 'POST', data: journal ? { journal } : {},
  })
  candidateFor.value = undefined
  adjustment.value = undefined
  await statements()
}
async function adjust() {
  const result = await api<any[][]>(root + 'bank-adjustment/', {
    params: { ...adjustmentParams(), page: detailPage.value, limit: 30 },
  }) as any
  adjustment.value = result.adjustment
  columns.value = result.columns
  details.value = result.data
  detailTotal.value = result.total
}

onMounted(async () => {
  options.value = (await api(root + 'bank-statements/', { params: { options: 1 } })).data
  account.value = options.value.accounts[0]?.id
  period.value = options.value.periods[0]?.id
  await refreshSelection()
})
</script>

<template>
  <section class="reconciliation">
    <h2>银行对账</h2>
    <el-form inline>
      <el-form-item label="银行账户">
        <el-select filterable v-model="account" style="width: 220px" @change="refreshSelection">
          <el-option v-for="item in options?.accounts" :key="item.id" :value="item.id"
            :label="item.code + ' ' + item.name + (item.bank_account_tail ? '（尾号 ' + item.bank_account_tail + '）' : '')"/>
        </el-select>
      </el-form-item>
      <el-form-item label="会计期间">
        <el-select filterable v-model="period" style="width: 140px" @change="refreshSelection">
          <el-option v-for="item in options?.periods" :key="item.id" :value="item.id" :label="item.year + '-' + item.month"/>
        </el-select>
      </el-form-item>
    </el-form>
    <el-tabs v-model="tab">
      <el-tab-pane label="对账单与勾对" name="statement">
        <div class="controls">
          <el-button v-if="can('template')" :disabled="!account || !period"
            @click="download(root + 'bank-statements/template/', '银行对账单导入模板.xlsx', selection())">下载 XLSX 模板</el-button>
          <template v-if="can('import')">
            <input type="file" accept=".xlsx" aria-label="选择银行对账单" @change="upload = ($event.target as HTMLInputElement).files?.[0]">
            <el-button type="primary" :disabled="!upload || !account || !period" :loading="importing"
              @click="importFile">导入对账单</el-button>
          </template>
        </div>
        <p v-if="statement">银行期初 {{ statement.opening }}　银行期末 {{ statement.closing }}　{{ statement.currency }}　共 {{ statement.rows }} 笔</p>
        <el-table :data="lines" border empty-text="所选期间暂无银行流水">
          <el-table-column prop="row_number" label="原行号" width="75"/>
          <el-table-column prop="entry_date" label="交易日期" width="120"/>
          <el-table-column prop="number" label="银行流水号" min-width="120"/>
          <el-table-column prop="document_no" label="业务单据号" min-width="120"/>
          <el-table-column prop="summary" label="摘要" min-width="135"/>
          <el-table-column prop="counterparty" label="对方" min-width="120"/>
          <el-table-column prop="debit" label="收入" width="110"/>
          <el-table-column prop="credit" label="支出" width="110"/>
          <el-table-column label="勾对状态" min-width="145">
            <template #default="{ row }">{{ labels[row.status] }} {{ row.matched_date || '' }}</template>
          </el-table-column>
          <el-table-column label="操作" width="210">
            <template #default="{ row }">
              <el-button v-if="can('candidates')" link type="primary" @click="startMatch(row)">{{ row.status === 'matched' ? '查看' : '选择日记账' }}</el-button>
              <el-button v-if="row.status !== 'unmatched' && can('unmatch')" link @click="match(row.id)">取消勾对</el-button>
              <el-button v-if="row.status === 'unmatched' && can('register-journal')" link
                @click="registerJournal(row)">登记日记账</el-button>
            </template>
          </el-table-column>
        </el-table>
        <el-pagination v-model:current-page="page" :page-size="30" :total="total" layout="prev, pager, next, total" @current-change="statements"/>
      </el-tab-pane>
      <el-tab-pane v-if="can('adjustment')" label="余额调节表" name="adjustment">
        <div class="controls">
          <el-date-picker v-model="cutoff" type="date" value-format="YYYY-MM-DD" placeholder="截止日期" @change="adjustment = undefined"/>
          <el-button type="primary" :disabled="!cutoff || !account" @click="detailPage = 1; adjust()">查询</el-button>
          <el-button v-if="can('export')" :disabled="!adjustment"
            @click="download(root + 'bank-adjustment/export/', '银行存款余额调节表.xlsx', adjustmentParams())">导出 Excel</el-button>
        </div>
        <template v-if="adjustment">
          <p v-if="adjustment.balanced">两侧调节后余额一致</p>
          <p v-else>待核对　调节差额 {{ adjustment.difference ?? '待取得银行余额' }}</p>
          <ul v-if="adjustment.warnings.length"><li v-for="message in adjustment.warnings" :key="message">{{ message }}</li></ul>
          <el-table :data="adjustment.rows" border>
            <el-table-column prop="0" label="项目"/><el-table-column prop="1" label="银行侧"/><el-table-column prop="2" label="企业侧"/>
          </el-table>
          <div class="controls">
            <el-radio-group v-model="side" @change="detailPage = 1; adjust()">
              <el-radio-button value="enterprise">企业侧未达项</el-radio-button>
              <el-radio-button value="bank">银行侧未达项</el-radio-button>
            </el-radio-group>
          </div>
          <el-table :data="details" border>
            <el-table-column v-for="(column,index) in columns" :key="column" :prop="String(index)" :label="column"/>
          </el-table>
          <el-pagination v-model:current-page="detailPage" :page-size="30" :total="detailTotal" layout="prev, pager, next, total"
            @current-change="adjust"/>
        </template>
      </el-tab-pane>
    </el-tabs>
    <el-dialog :model-value="!!candidateFor" title="可勾对日记账" width="min(840px, 94vw)" @close="candidateFor = undefined">
      <el-input v-model="search" placeholder="按单据号或摘要筛选" clearable @change="matchPage = 1; loadCandidates()"/>
      <el-table :data="candidates" border>
        <el-table-column prop="entry_date" label="记账日期" width="120"/>
        <el-table-column prop="document_no" label="业务单据号" min-width="120"/>
        <el-table-column prop="summary" label="摘要" min-width="140"/>
        <el-table-column prop="debit" label="借方" width="110"/>
        <el-table-column prop="credit" label="贷方" width="110"/>
        <el-table-column label="操作" width="200">
          <template #default="{ row }">
            <span v-if="matched === row.id">已勾对</span>
            <span v-else-if="recommended === row.id">{{ matchBasis === 'reference' ? '按编号推荐' : '同日同额候选' }}　</span>
            <el-button v-if="can('match') && candidateFor?.status !== 'matched'" link type="primary"
              @click="match(candidateFor.id, row.id)">确认勾对</el-button>
          </template>
        </el-table-column>
      </el-table>
      <el-pagination v-model:current-page="matchPage" :page-size="20" :total="matchTotal" layout="prev, pager, next, total"
        @current-change="loadCandidates"/>
    </el-dialog>
  </section>
</template>

<style scoped>
.reconciliation { padding: 16px; }
.controls { display: flex; flex-wrap: wrap; gap: 12px; align-items: center; margin: 12px 0; }
.el-pagination { margin-top: 12px; }
</style>
