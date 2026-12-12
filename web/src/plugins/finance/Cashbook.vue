<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { api, download } from '../../api'
import { useAccount } from '../../store'

const root = '/api/plugins/finance/', session = useAccount()
const can = (key: string) => session.can('finance_cashbook:' + key)
const master = ref<any>(), accounts = ref<any[]>([]), entries = ref<any[]>([])
const account = ref<number>(), period = ref<number>(), page = ref(1), total = ref(0)
const action = ref(''), form = ref<any>({})
const voucherTargets = ref<any[]>([])
const purposes: Record<string, string> = {sales_receipt: '客户收款', purchase_payment: '供应商付款',
  customer_refund: '退还客户预收', supplier_refund: '收回供应商预付'}
const isRefund = computed(() => form.value.purpose?.endsWith('_refund'))
const partnerOptions = computed(() => {
  const customer = ['sales_receipt', 'customer_refund'].includes(form.value.purpose)
  const category = master.value?.categories.find((row: any) => row.code === (customer ? 'customer' : 'supplier'))
  return master.value?.items.filter((row: any) => row.category_id === category?.id) ?? []
})
const names: Record<string, string> = { account: '新增资金账户', 'edit-account': '编辑资金账户',
  entry: '手工登账', voucher: '生成凭证', prepay: '预付转抵' }
const bankItems = computed(() => {
  const category = master.value?.categories.find((item: any) => item.code === 'bank')
  return (master.value?.items || []).filter((item: any) => item.category_id === category?.id)
})
const subjects = computed(() => {
  const rows = master.value?.accounts || []
  const parents = new Set(rows.map((a: any) => a.parent_id))
  return rows.filter((a: any) => a.enabled && !parents.has(a.id))
})
const bankAccountForm = computed(() => action.value === 'edit-account' ? form.value.is_bank
  : subjects.value.some((subject: any) => subject.id === form.value.account && subject.is_bank))
const accountLabel = (item: any) => item.code + ' ' + item.name
  + (item.bank_account_tail ? '（尾号 ' + item.bank_account_tail + '）' : '')

async function loadAccounts() { if (can('accounts')) accounts.value = (await api<any[]>(root + 'cash-accounts/')).data }
async function query() {
  if (!can('entries')) return
  const response = await api<any[]>(root + 'cash-journals/', { params: {
    cash_account: account.value || undefined, page: page.value, limit: 30,
  } })
  entries.value = response.data
  total.value = response.total
}
function filter() { page.value = 1; return query() }
function open(kind: string, row?: any) {
  voucherTargets.value = []
  form.value = kind === 'voucher' || kind === 'prepay' ? { id: row.id, voucher_word: master.value.words[0]?.id, aux_items: [],
    purpose: row.purpose || '', partner: row.partner || undefined, allocations: [] }
    : kind === 'entry' ? { cash_account: account.value, ...(row || {}), debit: row?.debit || '', credit: row?.credit || '' } : {}
  action.value = kind
  if (kind === 'prepay') loadTargets()
}
async function editAccount() {
  form.value = (await api(root + 'cash-accounts/' + account.value + '/')).data
  action.value = 'edit-account'
}
function changeAccount() {
  if (bankAccountForm.value) return
  Object.assign(form.value, {bank_item: null, bank_account_number: '', bank_name: '', bank_account_holder: ''})
}
async function loadTargets(search = '') {
  const partner = partnerOptions.value.find((row: any) => row.id === form.value.partner)
  voucherTargets.value = []
  if (!form.value.purpose || !partner) return
  const types: Record<string, string> = {sales_receipt: 'cash-receivable', purchase_payment: 'payable',
    customer_refund: 'customer-advance', supplier_refund: 'supplier-advance'}
  voucherTargets.value = (await api<any[]>(root + 'cash-journals/' + form.value.id + '/targets/', {params: {
    targets: types[form.value.purpose], partner: partner.code, search: search || undefined, limit: 50,
  }})).data
}
async function save() {
  const data = Object.fromEntries(Object.entries(form.value).filter(([key, value]) =>
    value !== '' || !['debit', 'credit'].includes(key)))
  if (action.value === 'account' || action.value === 'edit-account') {
    const editing = action.value === 'edit-account'
    const response = await api(root + 'cash-accounts/' + (editing ? form.value.id + '/' : ''),
      { method: editing ? 'PUT' : 'POST', data })
    await loadAccounts()
    account.value = response.data.id
  } else if (action.value === 'entry') {
    await api(root + 'cash-journals/' + (form.value.id ? form.value.id + '/' : ''), {
      method: form.value.id ? 'PUT' : 'POST', data,
    })
  } else {
    if (!data.purpose) delete data.purpose
    await api(root + 'cash-journals/' + form.value.id + (action.value === 'prepay' ? '/prepay/' : '/generate/'), { method: 'POST', data })
  }
  action.value = ''
  await filter()
}
async function importLedger() {
  const response = await api(root + 'cash-journals/import/', { method: 'POST', data: { cash_account: account.value, period: period.value } })
  ElMessage.success('已引入 ' + response.data.created + ' 条')
  await filter()
}
async function remove(row: any) {
  try { await ElMessageBox.confirm('删除这条未关联凭证的日记账？', '删除手工流水') } catch { return }
  await api(root + 'cash-journals/' + row.id + '/', { method: 'DELETE' })
  await filter()
}
async function withdraw(row: any) {
  let reason: string
  try {
    reason = (await ElMessageBox.prompt('请填写撤销原因', '撤销凭证生成', {
      inputValidator: value => !!value?.trim() || '请输入原因',
    })).value
  } catch { return }
  await api(root + 'cash-journals/' + row.id + '/withdraw/', { method: 'POST', data: { reason } })
  await filter()
}
onMounted(async () => {
  if (session.can('finance_vouchers:reference')) master.value = (await api(root + 'reference/')).data
  period.value = master.value?.periods[0]?.id
  await loadAccounts()
  await query()
})
</script>

<template>
  <section class="cashbook">
    <h2>出纳工作台</h2>
    <el-form inline>
      <el-form-item label="资金账户">
        <el-select v-model="account" clearable style="width: 195px" @change="filter">
          <el-option v-for="item in accounts" :key="item.id" :value="item.id" :label="accountLabel(item)"/>
        </el-select>
      </el-form-item>
      <el-form-item label="引入期间">
        <el-select v-model="period" style="width: 140px">
          <el-option v-for="item in master?.periods" :key="item.id" :value="item.id" :label="item.year + '-' + item.month" :disabled="item.is_closed"/>
        </el-select>
      </el-form-item>
      <el-button v-if="can('add-entry')" type="primary" @click="open('entry')">手工登账</el-button>
      <el-button v-if="can('import')" :disabled="!account || !period" @click="importLedger">从总账引入</el-button>
      <el-button v-if="can('add-account')" @click="open('account')">新增资金账户</el-button>
      <el-button v-if="can('edit-account')" :disabled="!account" @click="editAccount">编辑所选账户</el-button>
    </el-form>
    <el-table :data="entries" border>
      <el-table-column prop="entry_date" label="记账日期" width="130"/>
      <el-table-column prop="cash_name" label="资金账户" min-width="130"/>
      <el-table-column prop="summary" label="摘要" min-width="180"/>
      <el-table-column prop="document_no" label="单据编号" min-width="130"/>
      <el-table-column prop="debit" label="借方金额" width="120"/>
      <el-table-column prop="credit" label="贷方金额" width="120"/>
      <el-table-column label="凭证">
        <template #default="{ row }">
          <router-link v-if="row.voucher" :to="{ path: '/finance/vouchers', query: { voucher: row.voucher } }">查看</router-link>
        </template>
      </el-table-column>
      <el-table-column label="操作" min-width="220">
        <template #default="{ row }">
          <el-button v-if="row.voucher_status === 'posted' && can('entry-pdf')" link type="primary"
            @click="download(root + 'cash-journals/' + row.id + '/pdf/', '收付款凭据-' + (row.document_no || row.id) + '.pdf')">导出 PDF</el-button>
          <template v-if="row.origin === 'manual' && !row.linked">
            <el-button v-if="can('edit-entry')" link type="primary" @click="open('entry', row)">修改</el-button>
            <el-button v-if="can('generate')" link type="primary" @click="open('voucher', row)">生成凭证</el-button>
            <el-button v-if="can('delete-entry')" link type="danger" @click="remove(row)">删除</el-button>
          </template>
          <el-button v-if="row.origin === 'manual' && row.voucher_status === 'draft' && can('withdraw')"
            link type="primary" @click="withdraw(row)">撤销生成</el-button>
          <el-button v-if="row.purpose === 'purchase_payment' && row.voucher_status === 'posted' && can('prepay') &&
            can('targets')" link @click="open('prepay', row)">预付转抵</el-button>
        </template>
      </el-table-column>
    </el-table>
    <el-pagination v-model:current-page="page" :page-size="30" :total="total" layout="prev, pager, next, total" @current-change="query"/>

    <el-dialog :model-value="!!action" :title="names[action]" width="520px" @close="action = ''">
      <el-form label-position="top">
        <template v-if="action === 'account' || action === 'edit-account'">
          <el-form-item label="账户编码"><el-input v-model="form.code" :disabled="action === 'edit-account'"/></el-form-item>
          <el-form-item label="名称"><el-input v-model="form.name"/></el-form-item>
          <el-form-item label="资金科目">
            <el-select v-model="form.account" filterable :disabled="action === 'edit-account'" @change="changeAccount">
              <el-option v-for="a in subjects.filter((x: any) => x.is_cash || x.is_bank)" :key="a.id" :value="a.id" :label="a.code + ' ' + a.name"/>
            </el-select>
          </el-form-item>
          <template v-if="bankAccountForm">
            <el-form-item label="银行核算项目">
              <el-select v-model="form.bank_item" clearable filterable :disabled="action === 'edit-account'">
                <el-option v-for="a in bankItems" :key="a.id" :value="a.id" :label="a.code + ' ' + a.name"/>
              </el-select>
            </el-form-item>
            <el-form-item label="实际银行账号" required><el-input v-model="form.bank_account_number" maxlength="64"/></el-form-item>
            <el-form-item label="开户行" required><el-input v-model="form.bank_name" maxlength="160"/></el-form-item>
            <el-form-item label="户名" required><el-input v-model="form.bank_account_holder" maxlength="160"/></el-form-item>
          </template>
        </template>
        <template v-else-if="action === 'entry'">
          <el-form-item label="资金账户">
            <el-select v-model="form.cash_account" filterable>
              <el-option v-for="a in accounts" :key="a.id" :value="a.id" :label="a.code + ' ' + a.name"/>
            </el-select>
          </el-form-item>
          <el-form-item label="记账日期"><el-date-picker v-model="form.entry_date" value-format="YYYY-MM-DD"/></el-form-item>
          <el-form-item label="单据编号"><el-input v-model="form.document_no"/></el-form-item>
          <el-form-item label="摘要"><el-input v-model="form.summary"/></el-form-item>
          <el-form-item label="借方金额"><el-input v-model="form.debit" placeholder="0.00"/></el-form-item>
          <el-form-item label="贷方金额"><el-input v-model="form.credit" placeholder="0.00"/></el-form-item>
        </template>
        <template v-else-if="action === 'voucher' || action === 'prepay'">
          <el-form-item label="凭证字">
            <el-select v-model="form.voucher_word">
              <el-option v-for="a in master?.words" :key="a.id" :value="a.id" :label="a.name"/>
            </el-select>
          </el-form-item>
          <template v-if="action === 'prepay'">
            <el-form-item label="转抵日期"><el-date-picker v-model="form.date" value-format="YYYY-MM-DD"/></el-form-item>
            <el-form-item label="转抵单号"><el-input v-model="form.reference"/></el-form-item>
          </template>
          <el-form-item v-if="action === 'voucher' && can('targets')" label="收付用途">
            <el-select v-model="form.purpose" @change="form.partner = undefined; form.allocations = []; form.advance = false; loadTargets()">
              <el-option value="" label="其他收支"/>
              <el-option v-for="(label, value) in purposes" :key="value" :value="value" :label="label"/>
            </el-select>
          </el-form-item>
          <template v-if="form.purpose">
            <el-form-item v-if="action === 'voucher'" label="往来单位"><el-select v-model="form.partner" filterable
              @change="form.allocations = []; loadTargets()">
              <el-option v-for="a in partnerOptions" :key="a.id" :value="a.id" :label="a.code + ' ' + a.name"/>
            </el-select></el-form-item>
            <el-form-item v-for="(line, index) in form.allocations" :key="index" label="核销分配">
              <el-select v-model="line.match" filterable remote :remote-method="loadTargets" style="width: 235px">
                <el-option v-for="a in voucherTargets" :key="a.id" :value="a.id"
                  :label="a.reference + '　余额 ' + a.open_amount"/>
              </el-select>
              <el-input v-model="line.amount" placeholder="核销金额" style="width: 108px"/>
              <el-button link @click="form.allocations.splice(index, 1)">移除</el-button>
            </el-form-item>
            <el-form-item>
              <el-button @click="form.allocations.push({})">添加核销分配</el-button>
              <p>采购收货匹配只登记到票依据。请按同一供应商的应付未清项核销，确属预付的款项再登记预付。</p>
              <el-checkbox v-if="action === 'voucher' && !isRefund" v-model="form.advance">剩余款记为预收或预付</el-checkbox>
            </el-form-item>
          </template>
          <el-form-item v-if="!form.purpose" label="对方科目">
            <el-select v-model="form.account" filterable>
              <el-option v-for="a in subjects.filter((x: any) => !x.is_cash && !x.is_bank)" :key="a.id" :value="a.id" :label="a.code + ' ' + a.name"/>
            </el-select>
          </el-form-item>
          <el-form-item v-if="!form.purpose" label="对方核算项目">
            <el-select v-model="form.aux_items" multiple filterable>
              <el-option v-for="a in master?.items" :key="a.id" :value="a.id" :label="a.code + ' ' + a.name"/>
            </el-select>
          </el-form-item>
        </template>
      </el-form>
      <template #footer><el-button type="primary" @click="save">{{ action === 'voucher' ? '生成草稿' : '保存' }}</el-button></template>
    </el-dialog>
  </section>
</template>

<style scoped>
.cashbook { padding: 16px; }
.el-pagination { margin-top: 12px; }
</style>
