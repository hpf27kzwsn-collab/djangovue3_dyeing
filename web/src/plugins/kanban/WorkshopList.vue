<script setup lang="ts">
import { computed, onBeforeUnmount, reactive, ref, watch } from 'vue'
import ColorSwatch from '../../components/ColorSwatch.vue'
import { api } from '../../api'

const props = defineProps<{
  daily?: boolean
  canLoad: () => boolean
  endpoint: string
  initial: string
  date: string
  asOf: string
  machines: {machine: string; name: string}[]
}>()
defineEmits<{close: []}>()

interface Totals {
  restricted?: boolean
  reports: number
  weight: string | null
  missing_weight: number
}
interface Group extends Totals {
  class_id?: string
  shift?: string
  slot?: string
  count: number
}
interface Result {
  columns: string[]
  total: number
  groups: Group[]
  rows: {paused?: boolean}[]
  summary: Totals & {restricted?: boolean; waiting?: number}
  subtotal?: Totals
}
const results = {normal: '正常出缸', abnormal: '异常离缸', pause: '复板暂离', review: '待核对'}
const subsets = {past: '往日未开', unassigned: '未指定机台', uncertain: '待核对'}
const params = reactive({
  result: props.daily ? props.initial : '', subset: props.daily || props.initial === 'all' ? '' : props.initial,
  machine: '', card: '', class_id: '', shift: '', slot: '',
})
const data = ref<Result>()
const loaded = ref('')
const page = ref(1)
const busy = ref(false)
const failed = ref(false)
const has = (key: string) => data.value?.columns.includes(key)
const uncertain = computed(() => params.subset === 'uncertain')
const dateFormat = new Intl.DateTimeFormat('zh-CN', {timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit'})
const time = new Intl.DateTimeFormat('zh-CN', {timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit'})
const stamp = (value?: string, dateOnly = false) => value ? (dateOnly ? dateFormat : time).format(new Date(value)) : '未登记'
const kg = (value?: string | null) => value == null ? '未登记' : Number(value).toLocaleString('zh-CN', {maximumFractionDigits: 3}) + ' kg'
const totals = (row: Totals) => row.restricted && !row.reports ? '统计受限' : row.reports + ' 笔正常报工 · ' + kg(row.weight) + ' · 缺重 ' + row.missing_weight + ' 笔'
const rowClass = ({row}: {row: {paused?: boolean}}) => row.paused ? 'paused' : ''
let request: AbortController | undefined

function cancel() {
  const previous = request
  request = undefined
  previous?.abort()
  busy.value = false
}

async function load(next = 1, refresh = false) {
  if (!props.canLoad()) return
  cancel()
  const controller = new AbortController()
  request = controller
  busy.value = true
  failed.value = false
  const asOf = props.asOf
  const query = Object.fromEntries(Object.entries(params).filter(([, value]) => value?.trim()))
  try {
    const response = await api<Result>(props.endpoint, {
      signal: controller.signal, localForbidden: true,
      params: {...query, date: props.date, as_of: asOf, view: props.daily ? 'exits' : 'waiting', page: next},
    })
    if (controller !== request || !props.canLoad() || props.asOf !== asOf) return
    if (next > 1 && response.data.total <= (next - 1) * 30) return void load(1)
    page.value = next
    data.value = response.data
    loaded.value = asOf
  } catch {
    if (controller === request && props.canLoad() && props.asOf === asOf) {
      failed.value = true
      if (!refresh) {
        data.value = undefined
        params.class_id = ''
        params.shift = ''
        params.slot = ''
      }
    }
  } finally {
    if (request === controller) {
      request = undefined
      busy.value = false
    }
  }
}

function changeSubset() {
  params.slot = ''
  void load()
}
watch(() => props.canLoad(), allowed => { if (!allowed) cancel() }, {flush: 'sync'})
watch(() => props.asOf, () => void load(page.value, true), {immediate: true})
onBeforeUnmount(cancel)
</script>

<template>
  <el-drawer :model-value="true" :teleported="false" :size="'min(1320px, 100vw)'"
    :title="date + (daily ? ' · 出缸明细' : ' · 全车间到期待开工')" @close="$emit('close')">
    <p v-if="failed" role="alert">读取失败 <el-button link type="primary" @click="load()">重试</el-button></p>
    <small v-if="loaded">最近成功读取 {{ stamp(loaded) }}</small>
    <form v-if="daily" class="filters" @submit.prevent="load()">
      <el-select :teleported="false" v-model="params.result" clearable placeholder="全部结果" aria-label="结果" @change="load()">
        <el-option v-for="(label,key) in results" :key="key" :label="label" :value="key" />
      </el-select>
      <el-select :teleported="false" v-model="params.machine" clearable filterable placeholder="全部机台" aria-label="机台" @change="load()">
        <el-option v-for="m in machines.filter(item => item.machine !== 'unplanned')" :key="m.machine"
          :label="m.machine === 'unregistered' ? m.name : m.machine" :value="m.machine" />
      </el-select>
      <el-input v-if="has('class_id')" v-model="params.class_id" clearable placeholder="班别" aria-label="班别" />
      <el-input v-if="has('shift')" v-model="params.shift" clearable placeholder="班组" aria-label="班组" />
      <el-input v-model="params.card" clearable placeholder="工卡" aria-label="工卡" />
      <el-button type="primary" native-type="submit">查询</el-button>
    </form>
    <div v-else class="filters">
      <el-select :teleported="false" v-model="params.subset" placeholder="全部待开工" aria-label="任务范围" clearable @change="changeSubset">
        <el-option v-for="(label,key) in subsets" :key="key" :label="label" :value="key" />
      </el-select>
      <el-button v-if="has('slot') && !uncertain" :type="!params.slot ? 'primary' : 'default'" @click="params.slot = ''; load()">全部缸位</el-button>
      <el-button v-for="g in data?.groups.filter(g => g.slot)" :key="g.slot" :type="params.slot === g.slot ? 'primary' : 'default'"
        @click="params.slot = g.slot || ''; load()">{{ g.slot }} · {{ g.count }}</el-button>
    </div>
    <p v-if="busy">正在读取明细…</p>
    <template v-if="data">
      <template v-if="daily && data.subtotal">
        <p v-if="data.summary.restricted" class="warning">统计受限，以下仅汇总可核实报工。</p>
        <p>车间全天 {{ totals(data.summary) }}</p>
        <p><b>当前筛选 {{ data.total }} 条</b> · {{ totals(data.subtotal) }} · 历时含复板暂离</p>
        <div class="groups">
          <span v-for="(g,i) in data.groups" :key="i">
            {{ g.class_id ? '班别 ' + g.class_id : '' }} {{ g.shift ? '班组 ' + g.shift : '' }} · {{ g.count }} 条 · {{ totals(g) }}
          </span>
        </div>
      </template>
      <p v-else>全车间到期待开工 {{ data.summary.waiting ?? '统计受限' }} · 当前筛选 {{ data.total }} 条
        {{ uncertain ? '（待核对任务不计入等待）' : ' · 往日未开按计划日计算' }}</p>
      <el-table :data="data.rows" :row-class-name="rowClass" max-height="55vh" empty-text="没有匹配记录">
        <el-table-column v-if="daily && has('class_id')" label="班别" width="80">
          <template #default="{row}">{{ row.class_id || '未登记' }}</template>
        </el-table-column>
        <el-table-column v-if="daily && has('shift')" label="班组" width="86">
          <template #default="{row}">{{ row.shift || '未登记' }}</template>
        </el-table-column>
        <el-table-column v-if="!daily" label="计划日" width="125">
          <template #default="{row}">{{ stamp(row.at, true) }}<small v-if="row.past">往日未开</small></template>
        </el-table-column>
        <el-table-column v-if="has('slot') && !uncertain" label="计划缸位" prop="slot" width="98" />
        <el-table-column :label="daily ? '实际机台' : '指定机台'" width="94">
          <template #default="{row}">{{ row.machine || (daily ? '未登记' : '未指定') }}</template>
        </el-table-column>
        <el-table-column label="工卡" min-width="146">
          <template #default="{row}">
            <router-link v-if="row.card_id" :to="{path:'/system/erp_production_sourcedyejobsheet',query:{id:row.card_id}}">{{ row.card }}</router-link>
            <span v-else>{{ row.card || '未登记' }}</span>
            <small v-if="row.inserted || row.urgent || row.paused">
              {{ row.inserted ? '插队' : '' }} {{ row.urgent ? '急单' : '' }} {{ row.paused ? '暂停' : '' }}
            </small>
          </template>
        </el-table-column>
        <el-table-column v-if="has('delivery')" label="交期" width="125">
          <template #default="{row}">{{ stamp(row.delivery, true) }}</template>
        </el-table-column>
        <el-table-column v-if="has('color_number')" label="色号" prop="color_number" min-width="112">
          <template #default="{row}">
            <ColorSwatch v-if="row.color_rgb" :code="row.color_number" :rgb="row.color_rgb" size="sm"/>
            <span v-else>{{ row.color_number }}</span>
          </template>
        </el-table-column>
        <el-table-column v-if="has('color')" label="颜色" prop="color" />
        <el-table-column v-if="daily" label="进缸 / 离缸 · 历时" width="156">
          <template #default="{row}">
            {{ stamp(row.entered_at) }}<br>{{ stamp(row.at) }}
            <small v-if="row.minutes != null">{{ row.minutes }} 分钟</small>
          </template>
        </el-table-column>
        <el-table-column v-if="daily || (has('weight') && !uncertain)" :label="daily ? '正常实报' : '计划重量'" width="118" align="right">
          <template #default="{row}">
            {{ daily && row.kind !== 'out' ? '—' : kg(row.weight) }}
            <small v-if="row.from_card">来源于工卡</small>
          </template>
        </el-table-column>
        <el-table-column v-if="has('rolls')" label="粒数" prop="rolls" width="72" />
        <el-table-column v-if="daily || uncertain" label="结果与说明" min-width="164">
          <template #default="{row}">
            {{ row.result }} <small v-if="row.reason" class="warning">{{ row.reason }}</small>
            <small v-if="row.group">同缸 {{ row.group }}</small>
            <small v-if="row.vat">合缸实重 {{ kg(row.vat.total) }}
              <template v-if="row.vat.total != null"> · 已分 {{ kg(row.vat.allocated) }} · 未分 {{ kg(row.vat.remaining) }}</template>
            </small>
          </template>
        </el-table-column>
        <el-table-column :label="daily ? '报工流水' : '原排程'" min-width="150">
          <template #default="{row}">
            <router-link :to="{path:'/system/erp_production_' + (daily ? 'sourcedyewprocess' : 'sourcedyeprocessschedule'),query:{id:row.id}}">
              {{ row.report || row.id }}
            </router-link>
          </template>
        </el-table-column>
      </el-table>
      <el-pagination :current-page="page" :page-size="30" :total="data.total" layout="total, prev, pager, next"
        @current-change="load($event)" />
    </template>
  </el-drawer>
</template>

<style scoped>
.filters, .groups { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin: 12px 0; }
.filters :deep(.el-select), .filters :deep(.el-input) { width: 146px; }
.filters :deep(.el-button) { margin: 0; }
.groups { max-height: 110px; overflow: auto; }
.groups span {
  padding: 6px 10px;
  background: var(--dye-selected-bg);
  color: var(--dye-selected-text);
  border-radius: 6px;
  font-variant-numeric: tabular-nums;
}
small { display: block; }
.warning { color: var(--el-color-danger); }
:deep(.paused) {
  color: var(--dye-state-warning-text);
  --el-table-tr-bg-color: var(--dye-state-warning-bg);
}
.el-pagination { margin-top: 14px; }
</style>
