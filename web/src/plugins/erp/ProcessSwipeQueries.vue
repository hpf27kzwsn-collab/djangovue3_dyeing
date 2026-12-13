<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { api } from '../../api'

type QueryKind = 'plan' | 'batch' | 'vehicle'
type PlanMode = 'process' | 'card' | 'main'
interface Column { prop: string; title: string; date?: boolean }
type QueryResult = { rows: Record<string, string | number | boolean | null>[]; total: number; order?: string; customer?: string }
const props = defineProps<{ kind: QueryKind; station: string; card?: { id: number; number: string } }>()
const mode = ref<PlanMode>('process')
const dates = ref<[string, string] | null>(null)
const useCard = ref(false)
const process = ref('')
const machine = ref('')
const order = ref('')
const vehicle = ref('')
const place = ref('')
const busy = ref(false)
const result = ref<QueryResult>()
const jobColumn = { prop: 'job', title: '工卡号' }
const processColumn = { prop: 'process', title: '工序' }
const startColumn = { prop: 'start', title: '开始时间', date: true }
const endColumn = { prop: 'finish', title: '结束时间', date: true }
const quantityColumns = [{ prop: 'rolls', title: '粒数' }, { prop: 'weight', title: '重量（kg）' }]
const columns = computed<Column[]>(() => {
  switch (props.kind) {
    case 'batch':
      return [jobColumn, { prop: 'lot', title: '原料批号' }, { prop: 'product', title: '品种' },
        { prop: 'color', title: '色号' }, ...quantityColumns, { prop: 'status', title: '工卡状态' }]
    case 'vehicle':
      return [jobColumn, processColumn, { prop: 'vehicle', title: '车号' }, { prop: 'place', title: '区号' },
        { prop: 'machine', title: '机台' }, startColumn, endColumn, { prop: 'status', title: '工序状态' }]
    case 'plan':
      if (mode.value === 'main') return [{ prop: 'plan', title: '主计划号' }, { prop: 'order', title: '订单号' },
        { prop: 'sequence', title: '顺序' }, startColumn, endColumn, ...quantityColumns]
      return [jobColumn, processColumn, { prop: 'sequence', title: '顺序' }, { prop: 'shift', title: '班组' },
        ...(mode.value === 'process' ? [{ prop: 'machine', title: '机台' }, ...quantityColumns] : []),
        startColumn, endColumn, { prop: 'status', title: '状态' }]
  }
})
const canQuery = computed(() => props.kind === 'batch' ? !!(props.card || order.value.trim()) :
  props.kind !== 'vehicle' || !!(vehicle.value.trim() || place.value.trim()))
let requestCount = 0

async function search() {
  const sequence = ++requestCount
  result.value = undefined
  if (!canQuery.value) {
    busy.value = false
    return
  }
  busy.value = true
  try {
    const params: Record<string, unknown> = { station: props.station, kind: props.kind }
    if (props.kind === 'batch') {
      if (order.value.trim()) params.order = order.value.trim()
      else params.job = props.card?.id
    } else {
      if (dates.value) [params.start, params.end] = dates.value
      if (props.kind === 'vehicle') {
        params.vehicle = vehicle.value.trim() || undefined
        params.place = place.value.trim() || undefined
      } else {
        params.mode = mode.value
        params.job = useCard.value ? props.card?.id : undefined
        if (mode.value === 'process') {
          params.process = process.value.trim() || undefined
          params.machine = machine.value.trim() || undefined
        }
      }
    }
    const response = await api<QueryResult>('/api/plugins/erp/process-swipe/queries/', { params, localForbidden: true })
    if (sequence === requestCount) result.value = response.data
  } catch {
    // The shared API shows the validation or permission error.
  } finally {
    if (sequence === requestCount) busy.value = false
  }
}

function display(value: string | number | boolean | null, column: Column) {
  if (value === null || value === undefined || value === '') return '—'
  if (column.date) return new Date(String(value)).toLocaleString('zh-CN', { hour12: false })
  return value
}

watch(() => [props.kind, props.station, props.card?.id], search, { immediate: true })
defineExpose({ search })
</script>

<template>
  <div class="swipe-query">
    <el-form label-position="top" class="query-fields" @submit.prevent="search">
      <el-form-item v-if="kind === 'batch'" label="订单号">
        <el-input v-model="order" maxlength="20" :placeholder="card ? '默认查当前工卡订单' : '输入订单号'" @keyup.enter="search" />
      </el-form-item>
      <el-form-item v-if="kind === 'plan'" label="计划类型">
        <el-select v-model="mode" @change="search">
          <el-option value="process" label="工序计划" />
          <el-option value="card" label="流程卡计划" />
          <el-option value="main" label="主计划" />
        </el-select>
      </el-form-item>
      <template v-if="kind === 'vehicle'">
        <el-form-item label="车号"><el-input v-model="vehicle" maxlength="100" @keyup.enter="search" /></el-form-item>
        <el-form-item label="区号"><el-input v-model="place" maxlength="100" @keyup.enter="search" /></el-form-item>
      </template>
      <template v-else-if="kind === 'plan' && mode === 'process'">
        <el-form-item label="工序"><el-input v-model="process" maxlength="10" @keyup.enter="search" /></el-form-item>
        <el-form-item label="机台"><el-input v-model="machine" maxlength="20" @keyup.enter="search" /></el-form-item>
      </template>
      <el-form-item v-if="kind !== 'batch'" label="日期">
        <el-date-picker v-model="dates" type="daterange" value-format="YYYY-MM-DD"
                        start-placeholder="开始日期" end-placeholder="结束日期" />
      </el-form-item>
      <el-form-item v-if="kind === 'plan' && card">
        <el-checkbox v-model="useCard" @change="search">仅当前工卡关联</el-checkbox>
      </el-form-item>
      <el-form-item>
        <el-button type="primary" :disabled="!canQuery" :loading="busy" @click="search">查询</el-button>
      </el-form-item>
    </el-form>
    <el-alert v-if="!canQuery" :title="kind === 'batch' ? '输入订单号或扫描工卡后查询。' : '请填写车号或区号。'"
              type="info" :closable="false" />
    <p v-if="result?.order">订单 {{ result.order }}<span v-if="result.customer"> · 客户 {{ result.customer }}</span></p>
    <el-table v-if="canQuery" :data="result?.rows || []" v-loading="busy" row-key="id" max-height="420" empty-text="未找到匹配记录">
      <el-table-column v-for="column in columns" :key="column.prop" :label="column.title"
                       :min-width="column.date ? 156 : 95">
        <template #default="{ row }">{{ display(row[column.prop], column) }}</template>
      </el-table-column>
    </el-table>
    <p v-if="result && result.total > result.rows.length">共 {{ result.total }} 条，显示前 {{ result.rows.length }} 条。可缩小查询范围。</p>
  </div>
</template>

<style scoped>
.swipe-query {
  display: grid;
  gap: 12px;
  min-width: 0;
}
.query-fields { display: flex; flex-wrap: wrap; gap: 12px; align-items: end; }
.query-fields :deep(.el-input), .query-fields :deep(.el-select) { width: 126px; }
.query-fields p { margin: 0; }
</style>
