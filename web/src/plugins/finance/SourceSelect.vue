<script setup lang="ts">
import { ref, watch } from 'vue'
import { api } from '../../api'
import { useAccount } from '../../store'

const props = defineProps<{ partner?: number, kind: string, journal?: number, cash?: number, cashbook?: boolean }>()
const value = defineModel<number>()
const can = useAccount().can(props.cashbook ? 'finance_cashbook:targets' : 'finance_generation:links')
const page = ref(1), total = ref(0)
let query = ''
const rows = ref<any[]>([])
let request = 0
watch(() => [props.partner,props.kind,props.cash,props.journal], () => {
  request++
  rows.value = []
  total.value = 0
})
async function load(search = '', next = 1) {
  if (props.cashbook && !props.journal && !props.cash) return
  if (!props.partner || !can) return
  const current = ++request
  const path = props.cashbook
    ? 'cash-journals/' + (props.journal ? props.journal + '/targets/' : '')
    : 'generation-links/'
  const reply = await api<any[]>('/api/plugins/finance/' + path, {params: {
    cash_account: props.cash, page: next,
    partner_item: props.partner, targets: props.kind, search: search || undefined, limit: 50,
  }})
  if (current !== request) return
  query = search
  rows.value = reply.data
  page.value = next
  total.value = reply.total
}
</script>

<template>
  <el-select v-model="value" remote filterable clearable :remote-method="load" :disabled="!partner || !can"
    :placeholder="!can ? '无来源查询权限' : partner ? '按业务编号搜索' : '先选择往来单位'"
    style="width:280px" @visible-change="(open:boolean) => open && load()">
    <template v-if="total>50" #footer>
      <el-pagination small layout="prev, pager, next" :total="total" :page-size="50" :current-page="page"
        @current-change="(n:number) => load(query,n)"/>
    </template>
    <el-option v-for="r in rows" :key="r.id" :value="r.id" :disabled="Number(r.open_quantity ?? r.open_amount) <= 0"
      :label="[r.reference,r.source,r.partner,r.voucher_date,kind==='inventory' ? '剩余 '+r.open_quantity+r.unit : '余额 '+r.open_amount].filter(Boolean).join(' ')"/>
  </el-select>
</template>
