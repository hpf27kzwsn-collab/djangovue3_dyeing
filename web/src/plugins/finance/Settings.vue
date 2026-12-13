<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { api } from '../../api'
import { useAccount } from '../../store'
import AccountConfiguration from './AccountConfiguration.vue'

const session = useAccount()
const settings = ref<any>()
const tab = ref('rules')
const saving = ref(false)
const rules = [
  ['凭证编号', '按会计期间和凭证字编号，重过账沿用原号。'],
  ['凭证审核', '先审核再过账，制单人和审核人分离。业务生成凭证只读。'],
  ['反过账与反月结', '分别授权。反月结只重开期间。后续已有过账或已结账时，沿用现行拦截。'],
  ['月结', '检查业务来源、资金对账和损益结转。结转保留红字，外币损益按现行流程手工处理。'],
]
const resources = [
  ['erp_finance_voucherword', '凭证字'],
  ['erp_finance_account', '会计科目'],
  ['erp_finance_auxcategory', '核算类别'],
  ['erp_finance_auxitem', '核算项目'],
]
function categories(ids: number[]) {
  return ids.map(id => settings.value?.categories.find((item: any) => item.id === id)?.name).filter(Boolean).join('、')
}
onMounted(async () => { settings.value = (await api('/api/plugins/finance/settings/')).data })
async function setAutoVoucher(value: boolean) {
  saving.value = true
  try {
    const {data} = await api('/api/plugins/finance/settings/', {method: 'PUT', data: {auto_voucher: value}})
    settings.value.book.auto_voucher = data.auto_voucher
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <section class="finance-settings" v-if="settings">
    <h2>会计设置</h2>
    <el-descriptions border :column="2">
      <el-descriptions-item label="账套">{{ settings.book.name }}</el-descriptions-item>
      <el-descriptions-item label="本位币">{{ settings.book.currency }}</el-descriptions-item>
      <el-descriptions-item label="启用期间">{{ settings.book.opening_date?.slice(0, 7) || '未启用期初' }}</el-descriptions-item>
      <el-descriptions-item label="金额小数位">2</el-descriptions-item>
      <el-descriptions-item label="已确认业务自动生成草稿">
        <p>月核算期间，明确确认交付结算或外协加工费时可自动制证。出纳手工登账可勾选同时生成草稿。普通出入库不触发，库存成本由财务在期末生成。关闭后仍可主动制证和办理 OA 付款。</p>
        <el-switch v-if="session.can('finance_settings:auto-voucher')"
          :model-value="settings.book.auto_voucher" :loading="saving"
          @change="setAutoVoucher($event === true)" />
        <span v-else>{{ settings.book.auto_voucher ? '开启' : '关闭' }}</span>
      </el-descriptions-item>
    </el-descriptions>
    <el-tabs v-model="tab">
      <el-tab-pane label="会计规则" name="rules">
        <el-descriptions border :column="1">
          <el-descriptions-item v-for="[label, value] in rules" :key="label" :label="label">{{ value }}</el-descriptions-item>
        </el-descriptions>
      </el-tab-pane>
      <el-tab-pane v-if="session.can('finance_settings:configuration')" label="科目、制证与报表" name="configuration" lazy>
        <AccountConfiguration />
      </el-tab-pane>
      <el-tab-pane v-else label="科目与核算" name="accounts">
        <div class="links">
          <template v-for="[entity, label] in resources" :key="entity">
            <router-link v-if="session.can(entity + ':list')" :to="'/system/' + entity">{{ label }}</router-link>
          </template>
          <span v-if="settings.words.length">凭证字 {{ settings.words.map((row: any) => row.name).join('、') }}</span>
        </div>
        <el-table :data="settings.accounts" max-height="540">
          <el-table-column prop="code" label="科目编码" width="120"/>
          <el-table-column prop="name" label="科目名称"/>
          <el-table-column label="必填核算项目">
            <template #default="{ row }">{{ categories(row.aux_category_ids) || '—' }}</template>
          </el-table-column>
        </el-table>
      </el-tab-pane>
      <el-tab-pane label="资金、期间与模板" name="other">
        <div class="links">
          <router-link v-if="session.can('finance_cashbook:accounts')" to="/finance/cashbook">出纳工作台</router-link>
          <router-link v-if="session.can('finance_vouchers:period')" to="/finance/vouchers">会计期间</router-link>
          <router-link v-if="session.can('finance_generation:pending')" to="/finance/generation">业务凭证生成</router-link>
        </div>
        <h3>资金账户</h3>
        <el-table :data="settings.cash_accounts" size="small"><el-table-column prop="code" label="编码"/><el-table-column prop="name" label="名称"/></el-table>
        <h3>会计期间</h3>
        <el-table :data="settings.periods" size="small" max-height="240">
          <el-table-column prop="year" label="年"/><el-table-column prop="month" label="月"/>
          <el-table-column label="状态"><template #default="{ row }">{{ row.is_closed ? '已结账' : '开放' }}</template></el-table-column>
        </el-table>
        <template v-if="settings.rules.length">
          <h3>已启用凭证规则</h3>
          <el-table :data="settings.rules" size="small" max-height="240"><el-table-column prop="name" label="规则"/></el-table>
        </template>
      </el-tab-pane>
    </el-tabs>
  </section>
</template>

<style scoped>
.finance-settings { padding: 16px; font-variant-numeric: tabular-nums; }
.links { display: flex; flex-wrap: wrap; gap: 16px; margin-bottom: 12px; }
</style>
