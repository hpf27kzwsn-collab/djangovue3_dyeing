<script setup lang="ts">
import { computed, onActivated, onBeforeUnmount, onDeactivated, onMounted, ref } from 'vue'
import ColorSwatch from '../../components/ColorSwatch.vue'
import StatusBadge from '../../components/StatusBadge.vue'
import MenuIcon from '../../components/MenuIcon.vue'
import WorkshopList from './WorkshopList.vue'
import { api } from '../../api'

const props = defineProps<{ daily?: boolean }>()
type State = 'review' | 'stopped' | 'running' | 'scheduled' | 'idle'
type Kind = 'plan' | 'in' | 'out' | 'wip' | 'review' | 'pause' | 'abnormal'
interface Totals {
  planned: number
  entered: number
  completed: number | null
  wip: number
  weight: string | null
  missing_weight: number
  restricted: boolean
  reports: number
  abnormal: number
  pause: number
  review_count: number
  waiting?: number | null
  unassigned?: number
  past?: number
  uncertain?: number
}
interface Work {
  id: number
  card: string
  card_id: number | null
  at: string
  report?: string
  kind: Kind
  weight: string | null
  customer?: string
  color_number?: string
  color?: string
  color_rgb?: string
  urgent?: boolean
  delivery?: string
  group?: string
  reason?: string
  minutes?: number
}
interface Machine extends Totals {
  machine: string
  name: string
  state?: State
  stopped?: boolean
  approval_pending?: boolean
  current?: Work[]
  details?: Work[]
  queue?: Work[]
  review?: Work[]
}
interface Payload {
  workshop: string
  rows: Machine[]
  summary: Totals
  detail: Machine | null
  today: string
  date: string
  earliest: string
  read_at: string
  history_days: number
  current: boolean
}

const labels: Record<State, string> = {
  review: '待核对', stopped: '已停用', running: '在缸中', scheduled: '待开工', idle: '无在缸记录',
}
const kinds: Record<Kind, string> = { plan: '排程', in: '进缸', out: '出缸', wip: '在制', review: '待核对', pause: '复板暂离', abnormal: '异常离缸' }
const endpoint = '/api/plugins/kanban/' + (props.daily ? 'daily/' : 'board/')
const title = props.daily ? '基础生产日报' : '实时缸位看板'
const data = ref<Payload>()
const date = ref('')
const busy = ref(false)
const failed = ref(false)
const keyword = ref('')
const state = ref<State | ''>('')
const showStopped = ref(false)
const panel = ref<HTMLElement>()
const selection = ref<Machine>()
const list = ref('')
const detail = ref<Machine>()
const detailBusy = ref(false)
const detailFailed = ref(false)
let timer: number | undefined
let request: AbortController | undefined
let detailRequest: AbortController | undefined
let active = false
const running = ref(false)
const canLoad = () => running.value && (props.daily === true || !document.hidden)

const dateTime = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit',
})
const dateOnly = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit',
})
const formatTime = (value?: string) => value ? dateTime.format(new Date(value)) : '—'
const formatDate = (value?: string) => value ? dateOnly.format(new Date(value)) : '—'
const weight = (value: string | null) => value === null ? '未登记' : Number(value).toLocaleString('zh-CN', {maximumFractionDigits: 3}) + ' kg'
const visible = computed(() => {
  const query = keyword.value.trim().toUpperCase()
  return (data.value?.rows ?? []).filter(row =>
    (props.daily || showStopped.value || !row.stopped || row.state === 'review')
    && (!state.value || row.state === state.value)
    && (!query || (row.machine + ' ' + row.name).toUpperCase().includes(query)),
  )
})
const metrics = computed(() => data.value ? [
  {icon: 'tabler:calendar-time', name: '当日计划任务', value: data.value.summary.planned},
  {icon: 'tabler:login', name: '实际进缸', value: data.value.summary.entered},
  {icon: 'tabler:logout', name: '正常出缸', value: data.value.summary.completed ?? '统计受限', open: props.daily ? 'normal' : ''},
  {icon: 'tabler:building-factory-2', name: data.value.current ? '当前在制' : '日终在制', value: data.value.summary.wip},
  {icon: 'tabler:scale', name: '出缸实报重量', value: data.value.summary.restricted && !data.value.summary.reports ? '统计受限' : weight(data.value.summary.weight)},
  ...(props.daily ? [
    {icon: 'tabler:alert-circle', name: '异常离缸（笔）', value: data.value.summary.abnormal, open: 'abnormal'},
    {icon: 'tabler:player-pause', name: '复板暂离（笔）', value: data.value.summary.pause, open: 'pause'},
    {icon: 'tabler:alert-triangle', name: '待核对（笔）', value: data.value.summary.review_count, open: 'review'},
  ] : []),
] : [])

function scheduleRefresh() {
  window.clearTimeout(timer)
  if (!props.daily && canLoad()) timer = window.setTimeout(() => void load(), 30000)
}

async function load(replace = false) {
  if (!canLoad() || (request && !replace)) return
  const previous = request
  const controller = new AbortController()
  request = controller
  previous?.abort()
  busy.value = true
  try {
    const response = await api<Payload>(endpoint, {
      params: props.daily && date.value ? {date: date.value} : {},
      signal: controller.signal, localForbidden: true,
    })
    if (request !== controller || !canLoad()) return
    data.value = response.data
    date.value = response.data.date
    failed.value = false
    if (selection.value) await showDetail(selection.value)
  } catch {
    if (request === controller) failed.value = true
  } finally {
    if (request === controller) {
      request = undefined
      busy.value = false
      scheduleRefresh()
    }
  }
}

async function showDetail(row: Machine) {
  if (!canLoad()) return
  if (selection.value?.machine !== row.machine || data.value?.date !== date.value) detail.value = undefined
  selection.value = row
  cancelDetail()
  const controller = new AbortController()
  detailRequest = controller
  detailBusy.value = true
  detailFailed.value = false
  try {
    const response = await api<Payload>(endpoint, {
      params: {machine: row.machine, as_of: data.value?.read_at, ...(props.daily ? {date: data.value?.date} : {})},
      signal: controller.signal, localForbidden: true,
    })
    if (detailRequest === controller && canLoad()) detail.value = response.data.detail ?? undefined
  } catch {
    if (detailRequest === controller) detailFailed.value = true
  } finally {
    if (detailRequest === controller) {
      detailRequest = undefined
      detailBusy.value = false
    }
  }
}

function cancelDetail() {
  const previous = detailRequest
  detailRequest = undefined
  previous?.abort()
  detailBusy.value = false
}

function closeDetail() {
  cancelDetail()
  detail.value = undefined
  selection.value = undefined
}

const drawerOpen = computed({
  get: () => !!selection.value,
  set: (open: boolean) => { if (!open) closeDetail() },
})

function changeDate() {
  list.value = ''
  closeDetail()
  void load(true)
}

function pause() {
  running.value = false
  window.clearTimeout(timer)
  const previous = request
  request = undefined
  previous?.abort()
  busy.value = false
  cancelDetail()
}

function visibilityChanged() {
  // 日报由用户选日查询，切换页签时保留在途请求。
  const next = props.daily === true || (active && !document.hidden)
  if (running.value === next) return
  if (!next) return pause()
  running.value = true
  void load()
}

function activate() {
  active = true
  visibilityChanged()
}

async function fullscreen() {
  if (document.fullscreenElement) await document.exitFullscreen()
  else await panel.value?.requestFullscreen()
}

function duration(minutes?: number) {
  if (minutes === undefined) return '—'
  return minutes < 60 ? minutes + ' 分钟' : Math.floor(minutes / 60) + ' 小时 ' + minutes % 60 + ' 分'
}

onMounted(() => {
  document.addEventListener('visibilitychange', visibilityChanged)
  activate()
})
onActivated(activate)
onDeactivated(() => {
  active = false
  if (!props.daily) pause()
})
onBeforeUnmount(() => {
  document.removeEventListener('visibilitychange', visibilityChanged)
  pause()
})
</script>

<template>
  <section ref="panel" class="production-panel">
    <header class="heading">
      <div>
        <h1>{{ title }}</h1>
        <p v-if="data">
          {{ data.workshop }} · {{ data.date }} ·
          {{ daily && !data.current ? '按当前有效业务数据计算' : '状态来源：ERP 报工' }}
        </p>
      </div>
      <div class="controls">
        <label v-if="daily && data">生产日期
          <input v-model="date" type="date" :min="data.earliest" :max="data.today" @change="changeDate">
        </label>
        <el-input v-model="keyword" clearable placeholder="搜索机台" aria-label="搜索机台" />
        <el-select v-if="!daily" v-model="state" aria-label="筛选状态" class="state-filter" :teleported="false">
          <el-option label="全部状态" value="" />
          <el-option v-for="(label, key) in labels" :key="key" :label="label" :value="key" />
        </el-select>
        <el-checkbox v-if="!daily" v-model="showStopped">显示停用</el-checkbox>
        <el-button :loading="busy" @click="load(true)">刷新</el-button>
        <el-button v-if="!daily && panel?.requestFullscreen" @click="fullscreen">全屏</el-button>
      </div>
    </header>

    <div class="read-status" role="status">
      <span v-if="data">最近成功读取 {{ formatTime(data.read_at) }} · 在制回溯 {{ data.history_days }} 天</span>
      <span v-if="failed" class="failure">刷新失败{{ data ? '，保留上次结果' : '' }}</span>
      <span v-else-if="!data && busy">正在读取生产记录</span>
    </div>

    <template v-if="data">
      <div class="metrics">
        <section v-for="metric in metrics" :key="metric.name">
          <button v-if="metric.open" type="button" class="metric-link" @click="list = metric.open">
            <span class="metric-name"><MenuIcon :name="metric.icon"/> {{ metric.name }} ›</span><strong>{{ metric.value }}</strong>
          </button>
          <template v-else><span class="metric-name"><MenuIcon :name="metric.icon"/> {{ metric.name }}</span><strong>{{ metric.value }}</strong></template>
        </section>
      </div>
      <p v-if="data.summary.restricted" class="weight-warning">统计受限，部分完工时间不可见。以下仅汇总可核实报工。</p>
      <p v-if="daily">全车间 · 正常成员报工 {{ data.summary.reports }} 笔 · 按最后一张卡正常退出计整缸，重量按各卡实际退出日汇总</p>
      <div v-else class="queue-bar">
        <strong v-if="data.summary.waiting == null">到期待开工统计受限</strong>
        <template v-else>
          <el-button type="primary" @click="list = 'all'">全车间到期待开工 {{ data.summary.waiting }} ›</el-button>
          <el-button text @click="list = 'past'">往日未开 {{ data.summary.past }}</el-button>
          <el-button text @click="list = 'unassigned'">未指定机台 {{ data.summary.unassigned }}</el-button>
          <small>两项可重叠</small>
          <el-button v-if="data.summary.uncertain" text type="warning" @click="list = 'uncertain'">另有待核对 {{ data.summary.uncertain }} 条</el-button>
        </template>
      </div>
      <WorkshopList v-if="list" :can-load="canLoad" :endpoint="endpoint" :daily="daily" :initial="list" :date="data.date"
        :as-of="data.read_at" :machines="data.rows" @close="list = ''" />
      <p v-if="data.summary.missing_weight" class="weight-warning">{{ data.summary.missing_weight }} 笔未登记出缸重量</p>

      <el-table v-if="daily" :data="visible" row-key="machine" empty-text="没有匹配机台">
        <el-table-column label="机台" min-width="170">
          <template #default="{row}">
            <el-button link type="primary" @click="showDetail(row)">{{ row.name }}{{ row.name !== row.machine && !row.machine.startsWith('un') ? ' · ' + row.machine : '' }}</el-button>
          </template>
        </el-table-column>
        <el-table-column prop="planned" label="计划" min-width="86" align="right" />
        <el-table-column prop="entered" label="进缸" min-width="86" align="right" />
        <el-table-column label="出缸" min-width="86" align="right">
          <template #default="{row}">{{ row.completed ?? '统计受限' }}</template>
        </el-table-column>
        <el-table-column prop="wip" :label="data.current ? '当前在制' : '日终在制'" min-width="104" align="right" />
        <el-table-column label="实报重量" min-width="145" align="right">
          <template #default="{row}">{{ row.restricted && !row.reports ? '统计受限' : weight(row.weight) }} <small v-if="row.missing_weight">缺 {{ row.missing_weight }} 笔</small></template>
        </el-table-column>
      </el-table>

      <div v-else class="vat-grid">
        <button v-for="row in visible" :key="row.machine" type="button" class="vat"
          :data-state="row.state" :data-machine="row.machine" @click="showDetail(row)">
          <span class="vat-heading">
            <strong>{{ row.machine }}</strong>
            <StatusBadge v-if="row.state" class="stamp" domain="machine" :status="row.state" :label="labels[row.state]"/>
          </span>
          <span v-if="row.name !== row.machine" class="machine-name">{{ row.name }}</span>
          <strong v-if="row.state === 'running' && row.current?.[0]?.group">同缸 {{ row.current.length }} 卡在缸</strong>
          <span v-if="row.approval_pending" class="urgent">复板待审核 · 原卡可申请返回，其他工卡暂不可用</span>
          <template v-if="row.current?.length">
            <span v-for="work in row.current" :key="work.id" class="card-summary">
              <span><strong>{{ work.card }}</strong><b v-if="work.urgent" class="urgent"><MenuIcon name="tabler:flame"/>急</b><span v-if="work.customer">{{ work.customer }}</span></span>
              <span v-if="work.color_number || work.color || work.color_rgb">
                <ColorSwatch :rgb="work.color_rgb" :code="work.color_number" :name="work.color"/>
              </span>
              <span>进缸 {{ formatTime(work.at) }} · {{ duration(work.minutes) }}</span>
              <span v-if="work.delivery">交期 {{ formatDate(work.delivery) }}</span>
            </span>
          </template>
          <span class="waiting">已到期待开工 {{ row.waiting ?? '统计受限' }}</span>
        </button>
        <p v-if="!visible.length">没有匹配机台</p>
      </div>
    </template>

    <el-drawer v-model="drawerOpen" :title="selection?.name || '缸位明细'" :size="'min(780px, 100vw)'" :teleported="false">
      <p v-if="detailBusy">正在读取缸位明细</p>
      <p v-if="detailFailed" class="failure">明细读取失败</p>
      <template v-if="detail">
        <p v-if="detail.state" class="drawer-status">
          <StatusBadge class="stamp" domain="machine" :status="detail.state" :label="labels[detail.state]"/>
          已到期待开工 {{ detail.waiting ?? '统计受限' }}
        </p>
        <p v-if="detail.approval_pending" class="urgent">复板待审核 · 原卡可申请返回，其他工卡暂不可用</p>
        <template v-for="section in [
          {name: '当前在缸', rows: detail.current},
          {name: '当日排程与实绩', rows: detail.details},
          {name: '已到期待开工', rows: detail.queue},
          {name: '待核对报工', rows: detail.review},
        ]" :key="section.name">
          <template v-if="section.rows?.length">
            <h2>{{ section.name }}</h2>
            <el-table :data="section.rows">
              <el-table-column label="工卡" min-width="160">
                <template #default="{row}">
                  <router-link v-if="row.card_id" :to="{path:'/system/erp_production_sourcedyejobsheet', query:{id:row.card_id}}">{{ row.card }}</router-link>
                  <span v-else>{{ row.card || '未登记' }}</span>
                  <small v-if="row.color_number || row.color || row.color_rgb">
                    <ColorSwatch :rgb="row.color_rgb" :code="row.color_number" :name="row.color" size="sm"/>
                  </small>
                </template>
              </el-table-column>
              <el-table-column label="记录" min-width="106">
                <template #default="{row}">
                  <StatusBadge v-if="['abnormal','pause','review'].includes(row.kind)" domain="event"
                    :status="row.kind" :label="row.result || kinds[row.kind as Kind]"/>
                  <template v-else>{{ row.result || kinds[row.kind as Kind] }}</template>
                  <small v-if="row.group">同缸 {{ row.group }}</small>
                  <small v-if="row.reason" class="urgent">{{ row.reason }}</small>
                  <small v-if="row.paused">暂停</small>
                  <small v-if="row.inserted">插队</small></template>
              </el-table-column>
              <el-table-column label="业务时间" min-width="118">
                <template #default="{row}">{{ formatTime(row.at) }}</template>
              </el-table-column>
              <el-table-column label="原单据" min-width="175">
                <template #default="{row}">
                  <router-link v-if="row.kind !== 'plan'" :to="{path:'/system/erp_production_sourcedyewprocess', query:{id:row.id}}">{{ row.report || row.id }}</router-link>
                  <router-link v-else :to="{path:'/system/erp_production_sourcedyeprocessschedule', query:{id:row.id}}">排程 {{ row.id }}</router-link>
                </template>
              </el-table-column>
              <el-table-column label="出缸重量" min-width="106" align="right">
                <template #default="{row}">
                  {{ row.kind === 'out' ? weight(row.weight) : '—' }}
                  <small v-if="row.vat">合缸实重 {{ weight(row.vat.total ?? null) }}
                    <template v-if="row.vat.total != null"> · 已分 {{ weight(row.vat.allocated) }} · 未分 {{ weight(row.vat.remaining) }}</template>
                  </small>
                </template>
              </el-table-column>
            </el-table>
          </template>
        </template>
        <p v-if="!detail.details?.length && !detail.current?.length && !detail.queue?.length && !detail.review?.length">该机台暂无相关记录</p>
      </template>
    </el-drawer>
  </section>
</template>

<style scoped>
.production-panel { color: var(--el-text-color-primary); background: var(--el-bg-color-page); padding: 0; min-height: 100%; overflow: auto; box-sizing: border-box; }
.heading, .controls, .vat-heading { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.heading { flex-wrap: wrap; }
.heading h1 { margin: 0; font-size: 22px; }
.heading p, .read-status { color: var(--el-text-color-secondary); margin: 6px 0; }
.controls { flex-wrap: wrap; justify-content: flex-start; }
.controls label { display: flex; align-items: center; gap: 8px; white-space: nowrap; }
.controls input[type=date] { color: var(--el-text-color-primary); background: var(--el-bg-color); border: 1px solid var(--el-border-color); border-radius: 4px; padding: 6px; }
.controls :deep(.el-input), .state-filter { width: 132px; }
.read-status { min-height: 22px; margin-bottom: 12px; }
.failure, .weight-warning { color: var(--el-color-danger); margin-inline-start: 8px; }
.metrics, .vat-grid { display: grid; gap: 12px; }
.metrics { grid-template-columns: repeat(auto-fit, minmax(min(100%, 135px), 1fr)); margin-bottom: 18px; }
.metrics section, .vat { border: 1px solid var(--el-border-color); background: var(--el-bg-color); border-radius: 10px; padding: 14px; }
.metrics section { display: grid; gap: 4px; }
.metric-link { border: 0; background: transparent; color: var(--el-color-primary); text-align: left; display: grid; gap: 4px; font: inherit; cursor: pointer; padding: 0; }
.metric-link:hover { text-decoration: underline; }
.queue-bar { display: flex; align-items: center; flex-wrap: wrap; gap: 6px; margin-bottom: 16px; }
small { display: block; }
.metrics strong { font-size: 25px; }
.vat-grid { grid-template-columns: repeat(auto-fill, minmax(215px, 1fr)); }
.vat { color: inherit; text-align: left; cursor: pointer; display: flex; flex-direction: column; gap: 8px; }
.vat:hover, .vat:focus-visible { border-color: var(--el-color-primary); }
.vat-heading { width: 100%; }
.vat-heading strong { font-size: 28px; }
.machine-name, .waiting { color: var(--el-text-color-secondary); }
.waiting { margin-top: auto; }
.card-summary, .card-summary > span { display: flex; gap: 5px; }
.card-summary { flex-direction: column; max-width: 100%; }
.card-summary > span { flex-wrap: wrap; align-items: center; overflow-wrap: anywhere; }
.drawer-status { display: flex; gap: 10px; align-items: center; }
h2 { font-size: 17px; margin: 18px 0 4px; }
.production-panel:fullscreen { min-height: 100vh; padding: 22px; }
.production-panel:fullscreen .stamp { font-size: 19px; }
.production-panel:fullscreen .vat-heading strong { font-size: 34px; }


.metrics section, .vat {
  background: var(--dye-surface);
  border-color: var(--dye-cloth-line);
  box-shadow: var(--dye-shadow-card);
  font-variant-numeric: tabular-nums;
  min-width: 0;
  overflow-wrap: anywhere;
}
.metric-name {
  display: flex;
  gap: 6px;
  align-items: center;
  font-size: 14px;
  line-height: 1.5;
}
.metric-name svg {
  color: var(--dye-primary-text);
  font-size: 18px;
}
.metric-link {
  color: var(--dye-primary-text);
}
.vat {
  font-size: 14px;
  line-height: 1.5;
  border-top: 5px solid var(--vat-band, var(--dye-cloth-line));
}
.vat[data-state=running] {
  --vat-band: var(--dye-state-run-bg);
}
.vat[data-state=scheduled] {
  --vat-band: var(--dye-state-queue-bg);
}
.vat[data-state=review] {
  --vat-band: var(--dye-state-danger-bg);
}
.vat[data-state=idle] {
  --vat-band: var(--dye-state-neutral-bg);
}
.vat[data-state=stopped] {
  --vat-band: var(--dye-state-muted-bg);
}
.vat:hover, .vat:focus-visible {
  border-top-color: var(--vat-band);
  outline: 2px solid var(--dye-primary-text);
  outline-offset: -2px;
}
.vat-heading {
  flex-wrap: wrap;
}
.card-summary {
  width: 100%;
  padding-top: 8px;
  border-top: 1px dashed var(--dye-cloth-line);
}
.card-summary strong {
  font-size: 1.1em;
}
.queue-bar {
  background: var(--dye-surface);
  border-radius: var(--dye-radius);
  padding: 10px;
}
.urgent, .failure, .weight-warning {
  color: var(--dye-alert-text);
  font-weight: 600;
}
.production-panel:fullscreen {
  --dye-alert-text: #fca5a5;
  --dye-surface: #111a2b;
  --dye-cloth-line: #344155;
  --dye-ink: #f1f5f9;
  --dye-ink-2: #cbd5e1;
  --dye-ink-3: #adbdd4;
  --dye-primary-text: #93c5fd;
  --dye-selected-bg: #20365a;
  --dye-selected-text: #dbeafe;
  --el-bg-color-page: #0b1220;
  --el-bg-color: var(--dye-surface);
  --el-bg-color-overlay: #1b293f;
  --el-fill-color-blank: var(--dye-surface);
  --el-fill-color-light: #20324e;
  --el-text-color-primary: var(--dye-ink);
  --el-text-color-regular: var(--dye-ink-2);
  --el-text-color-secondary: var(--dye-ink-3);
  --el-text-color-placeholder: var(--dye-ink-3);
  --el-border-color: #64748b;
  --el-border-color-light: var(--dye-cloth-line);
  --el-border-color-lighter: var(--dye-cloth-line);
  --el-mask-color: rgb(0 0 0 / 58%);
  color-scheme: dark;
}
.production-panel:fullscreen .vat-grid {
  grid-template-columns: repeat(auto-fill,minmax(min(100%, 292px),1fr));
}
.production-panel:fullscreen :is(.vat,.metric-name) {
  font-size: 18px;
}
.production-panel:fullscreen .metrics strong {
  font-size: 30px;
}
.production-panel:fullscreen .vat[data-state=running] {
  --vat-band: #86b9ff;
}
.production-panel:fullscreen .vat[data-state=review] {
  --vat-band: #ff8686;
}

</style>
