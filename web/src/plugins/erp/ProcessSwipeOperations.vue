<script setup lang="ts">
import { computed, nextTick, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { api } from '../../api'
import { validationMessage } from '../../validation-message'
import PdfActions from '../../components/PdfActions.vue'
import { swipeApi as base, swipeError, type PrintResult, type SwipeLabel, type SwipeSubmit } from './process-swipe-submission'

type Section = 'attendance' | 'team' | 'registration' | 'label' | 'correction' | 'withdrawal'
interface Member { id: number; code: string; name: string; post: string; rate: number | null }
interface SelectedWork { id: number; number: string; revision: string; rolls: string | null; weight: string | null }
interface ClockRecord { id: number; number: string; shift: string; start: string | null; end: string | null; hours: string | null; remarks: string }
interface LabelTemplate { id: string; title: string; copies: number; printing: boolean }

const props = defineProps<{
  location: { station: string; employee?: number; shift?: number }
  card?: { id: number; number: string }
  operatorCode?: string
  members: Member[]
  confirmed?: number[]
  disabled: boolean
  submit: SwipeSubmit
}>()
const emit = defineEmits<{ team: [number[]]; changed: []; notice: [string] }>()
const titles = {
  attendance: '上下班考勤', team: '班组成员确认', registration: '染色登记', label: '刷卡打印标签',
  correction: '更正报工产量', withdrawal: '撤回报工',
}
const panel = ref<Section>()
const visible = ref(false)
const busy = ref(false)
const resultText = ref('')
const errorText = ref('')
const selectedMembers = ref<number[]>([])
const attendance = ref<{ employee: string; shift: string | null; record: ClockRecord | null }>()
const clockingOut = computed(() => !!attendance.value?.record?.start && !attendance.value.record.end)
const rolls = ref('')
const weight = ref('')
const reason = ref('')
const work = ref<SelectedWork>()
const templates = ref<LabelTemplate[]>([])
const template = ref('H121')
const grade = ref('')
const copies = ref<number>(3)
const preview = ref<SwipeLabel>()
const issue = ref<PrintResult>()
const labelOutput = ref<InstanceType<typeof PdfActions>>()
const selectedTemplate = computed(() => templates.value.find(item => item.id === template.value))
const labelParams = computed(() => issue.value ? {pdf: true, request_id: issue.value.request_id} : {
  pdf: true, ...props.location, job: props.card?.id, template: template.value, grade: grade.value, copies: copies.value,
})
const hasEmployee = computed(() => !!(props.location.station && props.location.employee && props.location.shift))
const formDisabled = computed(() => busy.value || props.disabled || !!resultText.value)

function open(section: Section) {
  resultText.value = ''
  errorText.value = ''
  reason.value = ''
  rolls.value = ''
  weight.value = ''
  panel.value = section
  visible.value = true
}

function close() {
  if (!visible.value) return false
  if (!busy.value) visible.value = false
  return true
}

async function read<T>(action: string, params: Record<string, unknown>, apply: (data: T) => void) {
  if (busy.value) return
  busy.value = true
  errorText.value = ''
  try {
    apply((await api<T>(base + action + '/', { params, localForbidden: true })).data)
  } catch (error) {
    errorText.value = validationMessage(swipeError(error).body) || '读取失败，请核对当前工位和操作权限。'
  } finally {
    busy.value = false
  }
}

async function writeAction<T>(action: Parameters<SwipeSubmit>[0], values: Record<string, unknown>, done: (data: T) => void) {
  if (formDisabled.value) return
  busy.value = true
  errorText.value = ''
  try {
    done(await props.submit<T>(action, { ...values, station: props.location.station }))
  } catch (error) {
    errorText.value = props.disabled ? '结果待核对，可关闭窗口后在工作台查看。'
      : validationMessage(swipeError(error).body) || '办理失败，请核对输入或重新查询。'
  } finally {
    busy.value = false
  }
}

function openAttendance() {
  if (visible.value || props.disabled) return
  if (!props.location.station || !props.location.employee) {
    ElMessage.warning('先选择站别并识别员工，再办理考勤')
    return
  }
  attendance.value = undefined
  open('attendance')
  void read<typeof attendance.value>('attendance', props.location, data => { attendance.value = data })
}

function clock() {
  const direction = clockingOut.value ? 'out' : 'in'
  return writeAction<{ record: ClockRecord }>('attendance', { ...props.location, direction }, ({ record }) => {
    if (attendance.value) attendance.value.record = record
    resultText.value = record.remarks + ' · ' + record.number
    emit('notice', resultText.value)
  })
}

function openTeam() {
  open('team')
  selectedMembers.value = [...(props.confirmed ?? props.members.map(member => member.id))]
}

function confirmTeam() {
  emit('team', selectedMembers.value)
  emit('notice', '已确认本次班组成员 ' + selectedMembers.value.length + ' 人')
  visible.value = false
}

function register() {
  return writeAction<{ number: string }>('registration', {
    ...props.location, job: props.card?.id, rolls: rolls.value || null, weight: weight.value || null, remarks: reason.value,
  }, data => {
    resultText.value = '染色登记已保存 · ' + data.number
    emit('notice', resultText.value)
  })
}

function loadLabel() {
  preview.value = undefined
  return read<{ label: SwipeLabel | null; templates: LabelTemplate[] }>('label',
    { ...props.location, job: props.card?.id, template: template.value, grade: grade.value }, data => {
      templates.value = data.templates
      preview.value = data.label ?? undefined
      if (data.label && data.label.template !== template.value) {
        template.value = data.label.template
        copies.value = data.label.columns
      }
    })
}

function openLabel() {
  open('label')
  template.value = 'H121'
  grade.value = ''
  copies.value = 3
  issue.value = undefined
  void loadLabel()
}

function openRecoveredPrint(data: PrintResult) {
  open('label')
  issue.value = data
  preview.value = data.label
  resultText.value = '打印请求已记录 · ' + data.number
}

function selectTemplate() {
  copies.value = templates.value.find(item => item.id === template.value)?.copies ?? 1
  void loadLabel()
}

async function openPrintDialog() {
  await nextTick()
  labelOutput.value?.previewPrint()
}

function issueLabel() {
  return writeAction<PrintResult>('label', {
    ...props.location, job: props.card?.id, template: template.value, grade: grade.value, copies: copies.value,
  }, data => {
    issue.value = data
    resultText.value = '打印请求已记录 · ' + data.number
    emit('notice', resultText.value)
    void openPrintDialog()
  })
}

function openReportAction(action: 'correction' | 'withdrawal', target: SelectedWork) {
  open(action)
  work.value = target
  rolls.value = target.rolls ?? ''
  weight.value = target.weight ?? ''
}

function changeReport() {
  if (!work.value || (panel.value !== 'correction' && panel.value !== 'withdrawal')) return
  const action = panel.value
  return writeAction<{ work?: SelectedWork; number?: string }>(action, {
    station: props.location.station, work: work.value.id, revision: work.value.revision, reason: reason.value,
    ...(action === 'correction' ? { rolls: rolls.value || null, weight: weight.value || null } : {}),
  }, data => {
    resultText.value = (action === 'correction' ? '已更正 · ' : '已撤回 · ') + (data.work?.number ?? data.number)
    emit('notice', resultText.value)
    emit('changed')
  })
}

function dateText(value: string | null) {
  return value ? new Date(value).toLocaleString('zh-CN', { hour12: false }) : '—'
}

defineExpose({ openAttendance, openReportAction, openRecoveredPrint, close, isOpen: () => visible.value })
</script>

<template>
  <div class="operation-buttons">
    <el-button :disabled="disabled" @click="openAttendance">F8 考勤</el-button>
    <el-button :disabled="disabled || !members.length" @click="openTeam">确认班组成员</el-button>
    <el-button :disabled="disabled || !card || !hasEmployee" @click="open('registration')">登记</el-button>
    <el-button :disabled="disabled || !card || !hasEmployee" @click="openLabel">打印</el-button>
  </div>
  <el-dialog class="swipe-dialog" v-model="visible" :title="panel ? titles[panel] : ''" width="min(640px, 94vw)"
             :close-on-click-modal="false" :close-on-press-escape="!busy" :show-close="!busy">
    <el-alert v-if="resultText" :title="resultText" type="success" :closable="false" show-icon />
    <el-alert v-if="errorText" :title="errorText" type="warning" :closable="false" show-icon />
    <template v-if="panel === 'attendance' && attendance">
      <el-descriptions :column="2" border>
        <el-descriptions-item label="员工">{{ attendance.employee || operatorCode }}</el-descriptions-item>
        <el-descriptions-item label="当前班组">{{ attendance.shift || '未选择' }}</el-descriptions-item>
        <el-descriptions-item v-if="attendance.record" label="签到班组">{{ attendance.record.shift }}</el-descriptions-item>
        <el-descriptions-item label="签到">{{ dateText(attendance.record?.start || null) }}</el-descriptions-item>
        <el-descriptions-item label="签退">{{ dateText(attendance.record?.end || null) }}</el-descriptions-item>
        <el-descriptions-item v-if="attendance.record?.end" label="工时（小时）">{{ attendance.record.hours }}</el-descriptions-item>
      </el-descriptions>
    </template>
    <el-alert v-if="panel === 'attendance' && attendance && !clockingOut && !location.shift && !resultText"
              title="请选择有效班组后签到。" type="info" :closable="false" />
    <el-checkbox-group v-if="panel === 'team'" v-model="selectedMembers" class="team-list">
      <el-checkbox v-for="member in members" :key="member.id" :value="member.id" :disabled="member.code === operatorCode">
        {{ member.code }} {{ member.name }} <span v-if="member.post">· {{ member.post }}</span>
      </el-checkbox>
    </el-checkbox-group>
    <el-form v-else-if="panel === 'registration' || panel === 'correction' || panel === 'withdrawal'"
             label-position="top" :disabled="formDisabled" @submit.prevent>
      <p v-if="panel === 'registration'">工卡 {{ card?.number }}</p>
      <p v-else>报工流水 {{ work?.number }}</p>
      <div v-if="panel !== 'withdrawal'" class="quantity-inputs">
        <el-form-item label="实际粒数">
          <el-input v-model="rolls" type="number" inputmode="decimal" min="0" :step="panel === 'registration' ? '0.01' : '0.001'" />
        </el-form-item>
        <el-form-item label="实际重量（kg）">
          <el-input v-model="weight" type="number" inputmode="decimal" min="0" :step="panel === 'registration' ? '0.01' : '0.001'" />
        </el-form-item>
      </div>
      <el-form-item :label="panel === 'registration' ? '备注' : '办理原因'" :required="panel !== 'registration'">
        <el-input v-model="reason" type="textarea" :maxlength="panel === 'registration' ? 512 : 500" />
      </el-form-item>
      <el-alert v-if="panel === 'withdrawal' && !resultText" title="撤回后会重算该工序进度及产量。" type="warning" :closable="false" />
    </el-form>
    <template v-else-if="panel === 'label'">
      <el-form v-if="!resultText" label-position="top" class="label-options" :disabled="formDisabled" @submit.prevent>
        <el-form-item label="版式">
          <el-select filterable v-model="template" aria-label="标签版式" @change="selectTemplate">
            <el-option v-for="item in templates" :key="item.id" :label="item.id + ' · ' + item.title" :value="item.id" />
          </el-select>
        </el-form-item>
        <el-form-item label="等级／捻向"><el-input v-model="grade" aria-label="等级／捻向" maxlength="20" @change="loadLabel" /></el-form-item>
        <el-form-item label="份数">
          <el-input v-model.number="copies" aria-label="标签份数" type="number" inputmode="numeric" step="1" min="1" max="500" />
        </el-form-item>
      </el-form>
      <div v-if="preview" class="label-preview" aria-label="标签预览">
        <dl>
          <div v-for="field in preview.fields" :key="field.name"><dt>{{ field.name }}</dt><dd>{{ field.value || '—' }}</dd></div>
        </dl>
        <img v-if="preview.qr" :src="preview.qr" alt="工卡二维码" />
      </div>
      <el-empty v-else-if="!busy && !errorText && !templates.length" description="暂无已启用的刷卡标签" />
    </template>
    <template #footer>
      <el-button :disabled="busy" @click="close">{{ resultText ? '关闭' : '取消' }}</el-button>
      <el-button v-if="panel === 'attendance' && attendance && !resultText" type="primary"
                 :disabled="formDisabled || (!clockingOut && !location.shift)" :loading="busy" @click="clock">
        {{ clockingOut ? '签退' : '签到' }}
      </el-button>
      <el-button v-if="panel === 'team'" type="primary" :disabled="!selectedMembers.length" @click="confirmTeam">确认成员</el-button>
      <el-button v-if="panel === 'registration' && !resultText" type="primary" :disabled="formDisabled" :loading="busy" @click="register">保存登记</el-button>
      <el-button v-if="panel === 'label' && !resultText" type="primary" :loading="busy"
                 :disabled="formDisabled || !preview || !selectedTemplate?.printing || !(copies >= 1 && copies <= 500)" @click="issueLabel">发起打印</el-button>
      <el-button v-if="panel === 'label' && issue" @click="openPrintDialog">重新预览</el-button>
      <PdfActions v-if="panel === 'label' && preview" ref="labelOutput" :url="base + 'label/'"
                  :title="preview.template + ' ' + preview.title" :params="labelParams" :printing="false"
                  :disabled="busy || !(copies >= 1 && copies <= 500)" fixed />
      <el-button v-if="(panel === 'correction' || panel === 'withdrawal') && !resultText"
                 :type="panel === 'withdrawal' ? 'danger' : 'primary'" :loading="busy"
                 :disabled="formDisabled || !reason.trim()" @click="changeReport">{{ panel === 'withdrawal' ? '确认撤回' : '保存更正' }}</el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.operation-buttons { display: flex; flex-wrap: wrap; gap: 10px; }
.operation-buttons :deep(.el-button) { margin-left: 0; min-height: var(--dye-touch-min); }
.team-list { display: grid; gap: 4px; }
.label-preview dd { white-space: pre-wrap; }
.quantity-inputs, .label-options { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; }
.label-options { grid-template-columns: minmax(0, 1.2fr) minmax(0, 1fr) minmax(68px, .4fr); }
.label-preview { display: flex; align-items: center; justify-content: space-between; gap: 14px; padding: 12px;
  border: 1px dashed var(--el-border-color); background: var(--el-fill-color-blank); }
.label-preview dl { margin: 0; min-width: 0; }
.label-preview dl div { display: grid; grid-template-columns: 75px minmax(0, 1fr); }
.label-preview dt { color: var(--el-text-color-secondary); }
.label-preview dd { margin: 0; overflow-wrap: anywhere; }
.label-preview img { width: 84px; height: 84px; }
</style>
