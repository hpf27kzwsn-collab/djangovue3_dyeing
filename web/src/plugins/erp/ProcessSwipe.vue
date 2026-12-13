<script setup lang="ts">
import { computed, nextTick, onActivated, onBeforeUnmount, onDeactivated, onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { api } from '../../api'
import { validationMessage } from '../../validation-message'
import { useAccount } from '../../store'
import ProcessSwipeOperations from './ProcessSwipeOperations.vue'
import { namedMaterial } from './source-form'
import ProcessSwipeQueries from './ProcessSwipeQueries.vue'
import ProcessSwipeField from './ProcessSwipeField.vue'
import { swipeApi as base, swipeError, swipeOperations, useSwipeSubmission } from './process-swipe-submission'

type Action = 'partial' | 'resume' | 'pause' | 'handover' | 'scrap' | 'recolor' | 'once' | 'start' | 'finish' | 'repeat'
interface Station { old_code: string; old_name: string }
interface Employee { id: number; code: string; name: string }
interface Shift { id: number; old_shift_id: string; old_name: string; old_class_id: string }
interface Member { id: number; code: string; name: string; post: string; rate: number | null }
interface Card { id: number; number: string; customer: string; customer_name?:string; color_number: string; color: string; spec: string; rolls: number; weight: number; material_code?: string; material_name?: string }
interface Process { id: number; sequence: number; code: string; name: string; station: string; status: string; action: Action | null; machine: string | null; pending_confirmation: boolean; weight_required: boolean }
interface Machine { code: string; name: string }
interface Work { id: number; number: string; job: string; process: string; sequence: number; machine: string; shift: string; employee: string; start: string; end: string | null; rolls: string | null; weight: string | null; revision: string; adjustable: boolean; field_work: boolean }
interface Context { card: Card; processes: Process[]; history: Work[] }
interface History { rows: Work[]; finished: number; total: number; totals: { rolls: number | null; weight: number | null }; actions: Record<'correction' | 'withdrawal' | 'inspection' | 'shift-transfer', boolean> }
const stations = ref<Station[]>([])
const { pending, working, checked, confirmation, submit, check, retry } = useSwipeSubmission(useAccount().user.id)
const station = ref(pending.value?.body.station ?? '')
const mode = ref<'card' | 'code'>('card')
const employeeInput = ref('')
const employee = ref<Employee>()
const employeeField = ref<{ focus: () => void }>()
const cardField = ref<{ focus: () => void }>()
const shifts = ref<Shift[]>([])
const shift = ref<number>()
const members = ref<Member[]>([])
const confirmed = ref<number[]>()
const operations = ref<InstanceType<typeof ProcessSwipeOperations>>()
const fieldOperations = ref<InstanceType<typeof ProcessSwipeField>>()
const queryPanel = ref<InstanceType<typeof ProcessSwipeQueries>>()
const queryKind = ref<'history' | 'plan' | 'batch' | 'vehicle'>('history')
const fieldMode = ref(false)
const cardInput = ref('')
const cards = ref<Card[]>([])
const context = ref<Context>()
const processId = ref<number>()
const machines = ref<Machine[]>([])
const current = computed(() => context.value?.processes.find(process => process.id === processId.value))
const machine = ref<string>()
const machineRequired = ref(false)
const rolls = ref('')
const weight = ref('')
const vatScan = ref('')
const totalWeight = ref('')
const companions = ref<{ job:number; process:number; number:string; weight:string }[]>([])

function clearVat() {
  companions.value = []
  totalWeight.value = vatScan.value = ''
}

async function scanVat() {
  if (!vatScan.value) return
  await run(async () => {
    const result = await lookup<Context | { cards:Card[] }>('card', { ...location(), value:vatScan.value })
    if (!('card' in result)) return void ElMessage.warning('请扫描可唯一识别的工卡条码')
    const options = result.processes.filter(p => p.action === current.value?.action && p.code === 'GX07')
    if (options.length !== 1 || (options[0].machine && options[0].machine !== machine.value))
      return void ElMessage.warning('同缸工序或机台不符')
    if (result.card.id === context.value?.card.id || companions.value.some(c => c.job === result.card.id))
      return void ElMessage.warning('已选过该工卡')
    companions.value.push({job:result.card.id,process:options[0].id,number:result.card.number,weight:''})
    vatScan.value = ''
  })
}
const busy = ref(false)
const historyOpen = ref(false)
const historyCard = ref(true)
const historyShift = ref(false)
const historyRange = ref<[Date, Date] | null>(null)
const historyResult = ref<History>()
const notice = ref('')
const noticeType = ref<'success' | 'warning' | 'info'>('info')
const dyeAction = ref<Action>("finish")
const actionNames = { partial:"本批完成，后续继续", pause:"复板出缸", resume:"复板进缸", handover:"交接班", scrap:"报废出缸", recolor:"改色出缸", once: '完工报工', start: '染色开工', finish: '染色完工', repeat: '再次报工' }
const focusAfterRequest = ref<'employee' | 'card'>()
const canSave = computed(() => !pending.value && !!(
  station.value && employee.value && shift.value && current.value?.action && (!machineRequired.value || machine.value)))
const receiptNumber = computed(() => {
  const result = confirmation.value?.result
  return result?.number ?? result?.work?.number ?? result?.record?.number
})

function lookup<T>(name: string, params: Record<string, unknown> = {}) {
  return api<T>(base + 'workstation/', { method: 'post', data: { lookup: name, ...params } }).then(result => result.data)
}

function location() {
  return { station: station.value, employee: employee.value?.id, shift: shift.value }
}

function clearProcess() {
  clearVat()
  dyeAction.value = 'finish'
  processId.value = undefined
  machines.value = []
  machine.value = undefined
  machineRequired.value = false
  rolls.value = ''
  weight.value = ''
}

function clearCard() {
  notice.value = ''
  cardInput.value = ''
  context.value = undefined
  cards.value = []
  clearProcess()
}

function resetEmployee() {
  employeeInput.value = ''
  employee.value = undefined
  shifts.value = []
  shift.value = undefined
  members.value = []
  confirmed.value = undefined
  clearCard()
  if (!busy.value) void nextTick(() => employeeField.value?.focus())
}

async function run(task: () => Promise<void>) {
  if (busy.value) return
  busy.value = true
  try {
    await task()
  } catch {
    // The shared API displays request errors.
  } finally {
    busy.value = false
    if (focusAfterRequest.value) {
      const field = focusAfterRequest.value === 'card' ? cardField : employeeField
      focusAfterRequest.value = undefined
      void nextTick(() => field.value?.focus())
    }
  }
}

async function identifyEmployee() {
  if (!station.value || !employeeInput.value) return
  await run(async () => {
    const code = employeeInput.value
    resetEmployee()
    focusAfterRequest.value = 'employee'
    const data = await lookup<{ employee: Employee; shifts: Shift[] }>('employee', { station: station.value, mode: mode.value, value: code })
    employee.value = data.employee
    shifts.value = data.shifts
    if (data.shifts.length === 1) {
      shift.value = data.shifts[0].id
      await loadTeam()
    } else if (!data.shifts.length) {
      ElMessage.warning('该员工在本站没有有效班组')
    }
  })
}

async function loadTeam() {
  members.value = []
  confirmed.value = undefined
  clearCard()
  if (!shift.value) return
  members.value = (await lookup<{ members: Member[] }>('team', location())).members
  focusAfterRequest.value = 'card'
}

async function setProcess(id: number) {
  clearProcess()
  const line = context.value?.processes.find(row => row.id === id)
  if (!line?.action) return
  if (line.action === 'finish') {
    processId.value = id
    machineRequired.value = true
    machine.value = line.machine ?? undefined
    machines.value = line.machine ? [{ code: line.machine, name: '开工机台' }] : []
    return
  }
  const data = await lookup<{ machines: Machine[]; machine_required: boolean }>('machines',
    { ...location(), job: context.value?.card.id, process: id })
  processId.value = id
  machines.value = data.machines
  machineRequired.value = data.machine_required
  if (data.machines.length === 1) machine.value = data.machines[0].code
  if (data.machine_required && !data.machines.length) ElMessage.warning('没有符合本工序条件的可用机台')
}

async function loadCard(job?: number) {
  if (!shift.value || (!job && !cardInput.value)) return
  await run(async () => {
    const value = cardInput.value
    clearCard()
    const data = await lookup<Context | { cards: Card[] }>('card', { ...location(), ...(job ? { job } : { value }) })
    if ('cards' in data) {
      cards.value = data.cards
      if (!data.cards.length) ElMessage.warning('未找到可办理的工卡')
      return
    }
    context.value = data
    const available = data.processes.filter(row => row.action)
    if (available.length === 1 && available[0].action !== 'repeat') await setProcess(available[0].id)
    if (!available.length) ElMessage.info('这张工卡在本站没有可办理工序')
  })
}

async function save() {
  if (!canSave.value || historyOpen.value || operations.value?.isOpen() || fieldOperations.value?.isOpen()) return
  await run(async () => {
    const payload = {
      station: station.value, employee: employee.value!.id, shift: shift.value!,
      job: context.value!.card.id, process: current.value!.id, action: current.value!.action === 'finish' ? dyeAction.value : current.value!.action!,
      machine: machine.value ?? null, rolls: rolls.value || null, weight: weight.value || null,
      companions: companions.value.length ? companions.value.map(c => ({ job:c.job, process:c.process, weight:c.weight || null })) : undefined,
      total_weight: companions.value.length && totalWeight.value ? totalWeight.value : undefined,
      members: current.value!.action === 'finish' ? undefined : confirmed.value,
    }
    try {
      const data = await submit<{ work: Work; action: Action; remaining?:string }>('submit', payload)
      noticeType.value = 'success'
      notice.value = actionNames[data.action] + '已保存 · ' + data.work.number + (Number(data.remaining) ? ' · 待分 ' + data.remaining + ' kg' : '')
      cardInput.value = ''
      clearProcess()
      focusAfterRequest.value = 'card'
      if (context.value) {
        context.value.history = [...context.value.history.filter(work => work.id !== data.work.id), data.work]
      }
    } catch (error) {
      noticeType.value = 'warning'
      notice.value = pending.value ? '' : validationMessage(swipeError(error).body) || '保存失败，请核对当前操作。'
      throw error
    }
    context.value = await lookup<Context>('card', { ...location(), job: payload.job })
  })
}

async function resolveSubmission(retryOriginal = false) {
  await run(async () => {
    await (retryOriginal ? retry() : check())
    if (confirmation.value) {
      notice.value = ''
      if (context.value) {
        clearProcess()
        context.value = await lookup<Context>('card', { ...location(), job: context.value.card.id })
      }
    }
  })
}

function openRecoveredPrint() {
  const receipt = confirmation.value
  const result = receipt?.result
  if (receipt && result?.label && result.number && result.copies) {
    operations.value?.openRecoveredPrint({ request_id: receipt.requestId, label: result.label, number: result.number, copies: result.copies })
  }
}

async function queryHistory() {
  if (!station.value) return
  await run(async () => {
    historyOpen.value = true
    await readHistory()
  })
}

function openQuery(field = false) {
  if (!station.value || busy.value) return
  if (!field && historyOpen.value && !fieldMode.value && queryKind.value !== 'history') {
    void queryPanel.value?.search()
    return
  }
  fieldMode.value = field
  queryKind.value = 'history'
  void queryHistory()
}

async function readHistory() {
  historyResult.value = undefined
  const { data } = await api<History>(base + 'history/', {
    params: {
      station: station.value, job: historyCard.value ? context.value?.card.id : undefined,
      shift: historyShift.value ? shift.value : undefined, start: historyRange.value?.[0].toISOString(),
      end: historyRange.value?.[1].toISOString(),
    },
  })
  historyResult.value = data
}

async function refreshAfterChange() {
  await run(async () => {
    await readHistory()
    if (context.value) {
      const job = context.value.card.id
      clearProcess()
      context.value = await lookup<Context>('card', { ...location(), job })
    }
  })
}

function operationNotice(message: string) {
  noticeType.value = 'success'
  notice.value = message
}

function cancel() {
  if (busy.value) return
  if (fieldOperations.value?.close() || operations.value?.close()) return
  if (historyOpen.value) {
    historyOpen.value = false
    return
  }
  clearCard()
  noticeType.value = 'info'
  notice.value = pending.value ? '已清空当前工卡，原提交仍可核对。' : '已取消本次未保存操作'
  void nextTick(() => cardField.value?.focus())
}

function keydown(event: KeyboardEvent) {
  if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey || event.isComposing) return
  if (!['F1', 'F4', 'F5', 'F7', 'F8'].includes(event.key)) return
  event.preventDefault()
  if (event.repeat) return
  if (event.key === 'F4') void save()
  if (event.key === 'F7') cancel()
  if (operations.value?.isOpen() || fieldOperations.value?.isOpen()) return
  if (event.key === 'F1') openQuery(true)
  if (event.key === 'F5') openQuery()
  if (event.key === 'F8' && !historyOpen.value) operations.value?.openAttendance()
}

function dateText(value: string | null) {
  return value ? new Date(value).toLocaleString('zh-CN', { hour12: false }) : '—'
}

const enableShortcuts = () => window.addEventListener('keydown', keydown)
const disableShortcuts = () => window.removeEventListener('keydown', keydown)
onMounted(() => {
  enableShortcuts()
  void run(async () => {
    stations.value = (await lookup<{ stations: Station[] }>('stations')).stations
    if (stations.value.length === 1) station.value = stations.value[0].old_code
  }).then(() => { if (pending.value) void resolveSubmission() })
})
onActivated(enableShortcuts)
onDeactivated(disableShortcuts)
onBeforeUnmount(disableShortcuts)
</script>

<template>
  <section class="swipe-workspace">
    <header class="swipe-header">
      <h1>工序刷卡系统</h1>
      <div class="swipe-actions">
        <el-button :disabled="!station || busy" @click="openQuery(true)">F1 现场处理</el-button>
        <el-button type="primary" :disabled="!canSave || historyOpen" :loading="busy" @click="save">
          F4 保存
        </el-button>
        <el-button :disabled="!station || busy" @click="openQuery()">F5 查询</el-button>
        <el-button :disabled="busy" @click="cancel">F7 取消</el-button>
        <ProcessSwipeOperations ref="operations" :location="location()" :card="context?.card"
          :operator-code="employee?.code" :members="members" :confirmed="confirmed" :disabled="busy || !!pending"
          :submit="submit" @team="confirmed = $event" @notice="operationNotice" @changed="refreshAfterChange" />
      </div>
    </header>

    <el-alert v-if="pending && working" :title="swipeOperations[pending.operation] + '处理中，请稍候'" type="info" :closable="false" show-icon />
    <el-alert class="submission-pending" v-else-if="pending" :title="swipeOperations[pending.operation] + '结果待核对'" type="warning" :closable="false" show-icon>
      <p v-if="checked">暂未查到回执。可用原请求号重试同一次操作。</p>
      <el-button :loading="working" :disabled="busy" @click="resolveSubmission()">核对提交结果</el-button>
      <el-button v-if="checked" :disabled="busy || working" @click="resolveSubmission(true)">按原请求重试</el-button>
    </el-alert>
    <el-alert class="submission-confirmed" v-if="confirmation" :title="'上次' + swipeOperations[confirmation.operation] + '已确认保存' + (receiptNumber ? ' · ' + receiptNumber : '')"
              type="success" :closable="confirmation.operation !== 'label'" show-icon @close="confirmation = undefined">
      <el-button v-if="confirmation.operation === 'label'" @click="openRecoveredPrint">查看本次打印请求</el-button>
    </el-alert>
    <el-alert v-if="notice" :title="notice" :type="noticeType" :closable="false" show-icon />
    <el-form label-position="top" class="scan-form" :disabled="busy" @submit.prevent>
      <el-form-item label="站别">
        <el-select filterable v-model="station" placeholder="选择站别" @change="resetEmployee">
          <el-option v-for="item in stations" :key="item.old_code" :value="item.old_code" :label="item.old_code + ' ' + item.old_name" />
        </el-select>
      </el-form-item>
      <el-form-item label="员工">
        <el-input class="employee-identify" ref="employeeField" v-model="employeeInput" :disabled="!station"
                  :placeholder="employee ? employee.code + ' ' + employee.name : '刷员工卡或输入工号'"
                  @keyup.enter.prevent="identifyEmployee">
          <template #prepend>
            <el-select v-model="mode" aria-label="员工识别方式" style="width: 110px">
              <el-option value="card" label="员工卡" />
              <el-option value="code" label="工号" />
            </el-select>
          </template>
          <template #append><el-button :disabled="!station || !employeeInput" @click="identifyEmployee">识别</el-button></template>
        </el-input>
      </el-form-item>
      <el-form-item label="班组">
        <el-select filterable v-model="shift" :disabled="!employee" placeholder="选择班组" @change="run(loadTeam)">
          <el-option v-for="item in shifts" :key="item.id" :value="item.id" :label="item.old_name || item.old_shift_id" />
        </el-select>
      </el-form-item>
      <el-form-item label="生产缸号">
        <el-input ref="cardField" v-model="cardInput" :disabled="!shift"
                  :placeholder="context?.card.number || '扫描条码或输入工卡号'" @keyup.enter.prevent="loadCard()">
          <template #append><el-button :disabled="!shift || !cardInput" @click="loadCard()">识别</el-button></template>
        </el-input>
      </el-form-item>
    </el-form>

    <el-card v-if="cards.length" shadow="never">
      <template #header>选择匹配的工卡</template>
      <el-table :data="cards" row-key="id">
        <el-table-column prop="number" label="工卡号" />
        <el-table-column label="客户" min-width="140"><template #default="{row}">{{[row.customer_name,row.customer].filter(Boolean).join(' · ')}}</template></el-table-column>
        <el-table-column prop="color_number" label="色号" />
        <el-table-column label="本厂规格"><template #default="{row}">{{ namedMaterial(row.material_code,row.material_name) }}</template></el-table-column>
        <el-table-column label="操作" width="100">
          <template #default="{ row }"><el-button link type="primary" @click="loadCard(row.id)">选择</el-button></template>
        </el-table-column>
      </el-table>
    </el-card>

    <div class="swipe-details">
      <div class="process-area">
        <el-card shadow="never">
          <template #header>工卡工序</template>
          <el-descriptions v-if="context" :column="3" size="small" border>
            <el-descriptions-item label="缸号"><strong class="swipe-number">{{ context.card.number }}</strong></el-descriptions-item>
            <el-descriptions-item label="客户">{{ [context.card.customer_name,context.card.customer].filter(Boolean).join(' · ') || '—' }}</el-descriptions-item>
            <el-descriptions-item label="色号">{{ context.card.color_number || '—' }}</el-descriptions-item>
            <el-descriptions-item label="本厂规格">{{ namedMaterial(context.card.material_code,context.card.material_name) || '—' }}</el-descriptions-item>
            <el-descriptions-item v-if="context.card.spec" label="附加规格">{{ context.card.spec }}</el-descriptions-item>
            <el-descriptions-item label="预配粒数">{{ context.card.rolls ?? '—' }}</el-descriptions-item>
            <el-descriptions-item label="预配重量">{{ context.card.weight ?? '—' }}</el-descriptions-item>
          </el-descriptions>
          <el-table :data="context?.processes || []" row-key="id" empty-text="扫描工卡后查看工序">
            <el-table-column prop="sequence" label="序号" width="64" />
            <el-table-column prop="code" label="工序码" width="82" />
            <el-table-column prop="name" label="工序" />
            <el-table-column prop="station" label="站别" width="75" />
            <el-table-column label="状态" min-width="110">
              <template #default="{ row }">
                {{ row.action && row.action !== 'repeat' ? actionNames[row.action as Action] : ({ '1': '已完工', '4': '进行中', '5': '进行中' }[row.status as string] || '待处理') }}
              </template>
            </el-table-column>
            <el-table-column label="操作" width="152">
              <template #default="{ row }">
                <el-button v-if="row.action" link type="primary" :disabled="busy || !!pending"
                           @click="run(() => setProcess(row.id))">{{ processId === row.id ? '已选' : row.action === 'repeat' ? '再次报工' : '选择' }}</el-button>
                <span v-else-if="row.pending_confirmation">状态规则待现场确认</span>
              </template>
            </el-table-column>
          </el-table>
          <el-form v-if="current?.action" label-position="top" class="report-form" :disabled="busy || !!pending" @submit.prevent>
            <el-form-item v-if="machineRequired" label="机台">
              <el-select filterable v-model="machine" :disabled="current.action === 'finish'" placeholder="选择机台">
                <el-option v-for="item in machines" :key="item.code" :value="item.code" :label="item.code + ' ' + (item.name || '')" />
              </el-select>
            </el-form-item>
            <el-form-item v-if="current.action === 'finish'" label="本次操作">
              <el-select v-model="dyeAction" @change="rolls='';weight='';clearVat()">
                <el-option v-for="key in (['finish','partial','handover','pause','recolor','scrap'] as const)" :key="key" :label="actionNames[key]" :value="key" />
              </el-select>
            </el-form-item>
            <template v-if="current.code==='GX07' && (current.action==='start' || (current.action==='finish' && dyeAction==='finish'))">
              <el-form-item label="同缸工卡（选填）">
                <el-input v-model="vatScan" placeholder="扫码后回车" @keyup.enter.stop.prevent="scanVat" />
              </el-form-item>
              <el-form-item v-if="companions.length && current.action==='finish'" label="本次合缸总重（kg）">
                <el-input v-model="totalWeight" type="number" min="0" />
              </el-form-item>
              <el-form-item v-for="(member,index) in companions" :key="member.job">
                <el-tag closable @close="companions.splice(index,1)">{{ member.number }}</el-tag>
                <el-input v-if="current.action==='finish'" v-model="member.weight" type="number" placeholder="此卡实重（kg）" />
              </el-form-item>
            </template>
            <template v-if="!['start','resume'].includes(current.action) && ['partial','finish'].includes(dyeAction)">
              <el-form-item label="实际粒数">
                <el-input v-model="rolls" type="number" inputmode="decimal" min="0" step="0.001" />
              </el-form-item>
              <el-form-item label="实际重量（kg）" :required="current.weight_required">
                <el-input v-model="weight" type="number" inputmode="decimal" min="0" step="0.001" />
              </el-form-item>
            </template>
          </el-form>
        </el-card>

        <el-card shadow="never">
          <template #header>刷卡进度</template>
          <el-table :data="context?.history || []" row-key="id" empty-text="暂无本卡报工">
            <el-table-column prop="number" label="报工流水" min-width="145" />
            <el-table-column prop="process" label="工序" width="85" />
            <el-table-column label="开始时间" min-width="155"><template #default="{ row }">{{ dateText(row.start) }}</template></el-table-column>
            <el-table-column label="结束时间" min-width="155"><template #default="{ row }">{{ dateText(row.end) }}</template></el-table-column>
            <el-table-column prop="weight" label="重量" width="85" />
          </el-table>
        </el-card>
      </div>
      <el-card shadow="never">
        <template #header>班组员工 <el-tag v-if="confirmed" size="small" type="success">已确认 {{ confirmed.length }} 人</el-tag></template>
        <el-table :data="members" row-key="id" empty-text="识别员工并选择班组">
          <el-table-column label="员工" min-width="125">
            <template #default="{ row }">{{ row.code }} {{ row.name }}</template>
          </el-table-column>
          <el-table-column prop="post" label="岗位" min-width="88" />
          <el-table-column prop="rate" label="效率比例" width="90" />
        </el-table>
      </el-card>
    </div>

    <el-dialog class="swipe-dialog" v-model="historyOpen" :title="fieldMode ? '现场处理' : '报工查询'" width="min(1080px, 94vw)" destroy-on-close>
      <el-radio-group v-if="!fieldMode" v-model="queryKind" class="query-tabs" aria-label="查询类型"
                      @change="queryKind === 'history' && queryHistory()">
        <el-radio-button value="history">产量查询</el-radio-button>
        <el-radio-button value="plan">计划查询</el-radio-button>
        <el-radio-button value="batch">同批查询</el-radio-button>
        <el-radio-button value="vehicle">车号查询</el-radio-button>
      </el-radio-group>
      <ProcessSwipeQueries v-if="queryKind !== 'history'" ref="queryPanel" :kind="queryKind"
                           :station="station" :card="context?.card" />
      <template v-else>
      <div class="history-tools">
        <el-checkbox v-if="context" v-model="historyCard" @change="queryHistory">仅本卡</el-checkbox>
        <el-checkbox v-if="shift" v-model="historyShift" @change="queryHistory">仅当前班组</el-checkbox>
        <el-date-picker v-model="historyRange" type="datetimerange" start-placeholder="开始时间"
                        end-placeholder="结束时间" @change="queryHistory" />
        <span>{{ historyCard && context ? context.card.number : historyRange ? '本站' : '本站今日' }}</span>
        <span v-if="historyResult">已完工 {{ historyResult.finished }} 笔 · {{ historyResult.totals.rolls ?? 0 }} 粒 · {{ historyResult.totals.weight ?? 0 }} kg</span>
      </div>
      <el-table :data="historyResult?.rows || []" v-loading="busy" row-key="id" empty-text="暂无报工" max-height="420">
        <el-table-column prop="job" label="工卡号" min-width="112" />
        <el-table-column prop="number" label="报工流水" min-width="152" />
        <el-table-column prop="process" label="工序" width="78" />
        <el-table-column prop="machine" label="机台" width="85" />
        <el-table-column v-if="fieldMode" prop="shift" label="班组" width="90" />
        <el-table-column prop="rolls" label="粒数" width="73" />
        <el-table-column prop="weight" label="重量" width="82" />
        <el-table-column label="结束时间" min-width="156"><template #default="{ row }">{{ dateText(row.end) }}</template></el-table-column>
        <el-table-column v-if="historyResult && (fieldMode ? historyResult.actions.inspection || historyResult.actions['shift-transfer']
          : historyResult.actions.correction || historyResult.actions.withdrawal)" label="操作" width="126" fixed="right">
          <template #default="{ row }">
            <template v-if="fieldMode && row.field_work && row.revision">
              <el-button v-if="historyResult?.actions.inspection" link type="primary" :disabled="!!pending"
                         @click="fieldOperations?.open('inspection', row)">异常处理</el-button>
              <el-button v-if="historyResult?.actions['shift-transfer']" link type="primary" :disabled="!!pending"
                         @click="fieldOperations?.open('shift', row)">调班</el-button>
            </template>
            <template v-else-if="!fieldMode && row.adjustable && row.revision">
              <span v-if="historyResult?.actions.correction && row.quantity_locked">按规则计零</span>
              <el-button v-else-if="historyResult?.actions.correction" link type="primary" :disabled="!!pending"
                         @click="operations?.openReportAction('correction', row)">更正</el-button>
              <el-button v-if="historyResult?.actions.withdrawal" link type="danger" :disabled="!!pending"
                         @click="operations?.openReportAction('withdrawal', row)">撤回</el-button>
            </template>
          </template>
        </el-table-column>
      </el-table>
      <p v-if="historyResult && historyResult.total > historyResult.rows.length">显示最近 {{ historyResult.rows.length }} 条，共 {{ historyResult.total }} 条。</p>
      </template>
    </el-dialog>
    <ProcessSwipeField ref="fieldOperations" :station="station" :submit="submit" :submission-pending="!!pending"
                       @notice="operationNotice" @changed="refreshAfterChange" />
  </section>
</template>

<style scoped>
.swipe-workspace { display: grid; gap: 16px; min-width: 0; }
.swipe-header, .swipe-actions, .history-tools { display: flex; align-items: center; flex-wrap: wrap; gap: 10px; }
.swipe-header { justify-content: space-between; }
.swipe-header h1 { margin: 0; color: var(--el-text-color-primary); font-size: 23px; font-weight: 650; }
.swipe-actions :deep(.el-button) { margin-left: 0; min-height: var(--dye-touch-min); }
.scan-form { display: grid; grid-template-columns: minmax(98px, .65fr) minmax(267px, 1.5fr) minmax(112px, .8fr) minmax(180px, 1.2fr); gap: 14px; padding: 15px 16px 0; background: var(--el-bg-color); border: 1px solid var(--el-border-color-light); border-radius: 8px; }
.swipe-details { display: grid; grid-template-columns: minmax(0, 2.25fr) minmax(0, 1fr); gap: 16px; align-items: start; }
.process-area { display: grid; gap: 16px; min-width: 0; }
.report-form { display: flex; align-items: end; gap: 14px; flex-wrap: wrap; padding-top: 14px; }
.report-form :deep(.el-select) { width: 175px; }
.report-form :deep(.el-input) { width: 145px; }
.history-tools { justify-content: space-between; padding-bottom: 10px; }
.query-tabs { margin-bottom: 14px; }
@media (max-width: 1060px) {
  .scan-form, .swipe-details { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .swipe-details { grid-template-columns: minmax(0, 1fr); }
}
@media (max-width: 760px) {
  .employee-identify :deep(.el-input__inner) {
    text-overflow: ellipsis;
  }
}
@media (max-width: 700px) { .scan-form { grid-template-columns: minmax(0, 1fr); } }
</style>
