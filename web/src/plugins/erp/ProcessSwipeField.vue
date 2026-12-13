<script setup lang="ts">
import { computed, ref } from 'vue'
import { api } from '../../api'
import { swipeApi as base, swipeError, type SwipeSubmit } from './process-swipe-submission'

type Kind = 'inspection' | 'shift'
interface Work { id: number; number: string; job: string; shift: string; revision: string }
interface Inspection { id: number; number: string; kind: string; issue: string; description: string; result: string; revision: string }
interface Shift { id: number; old_shift_id: string; old_name: string }
interface Member { id: number; code: string; name: string }
const props = defineProps<{ station: string; submit: SwipeSubmit; submissionPending: boolean }>()
const emit = defineEmits<{ changed: []; notice: [message: string] }>()
const visible = ref(false)
const kind = ref<Kind>('inspection')
const work = ref<Work>()
const records = ref<Inspection[]>([])
const shifts = ref<Shift[]>([])
const members = ref<Member[]>([])
const selected = ref<Inspection>()
const mode = ref('自检')
const issue = ref('')
const description = ref('')
const result = ref('')
const rolls = ref('')
const weight = ref('')
const shift = ref<number>()
const employee = ref<number>()
const reason = ref('')
const loading = ref(false)
const saving = ref(false)
const available = ref(false)
const canSave = computed(() => !props.submissionPending && available.value && (kind.value === 'inspection'
  ? selected.value ? !!result.value.trim() : !!(issue.value.trim() && description.value.trim())
  : !!(shift.value && employee.value && reason.value.trim())))

function options<T>(params: Record<string, unknown> = {}) {
  return api<T>(base + 'field-options/', {
    params: { station: props.station, kind: kind.value, work: work.value?.id, ...params }, localForbidden: true,
  }).then(response => response.data)
}

function edit(row?: Inspection) {
  selected.value = row
  result.value = row?.result || ''
}

async function open(action: Kind, row: Work) {
  if (loading.value || saving.value || props.submissionPending) return
  kind.value = action
  work.value = row
  records.value = []
  shifts.value = []
  members.value = []
  edit()
  mode.value = '自检'
  issue.value = description.value = rolls.value = weight.value = reason.value = ''
  shift.value = employee.value = undefined
  available.value = false
  visible.value = loading.value = true
  try {
    if (action === 'inspection') records.value = (await options<{ records: Inspection[] }>()).records
    else shifts.value = (await options<{ shifts: Shift[] }>()).shifts
    available.value = true
  } catch {
    // The shared API displays request errors.
  } finally {
    loading.value = false
  }
}

async function loadMembers() {
  members.value = []
  employee.value = undefined
  if (!shift.value) return
  loading.value = true
  try {
    members.value = (await options<{ members: Member[] }>({ shift: shift.value })).members
    if (members.value.length === 1) employee.value = members.value[0].id
  } catch {
    // The shared API displays request errors.
  } finally {
    loading.value = false
  }
}

function close() {
  if (!visible.value) return false
  if (!loading.value && !saving.value) visible.value = false
  return true
}

async function save() {
  if (!canSave.value || !work.value || saving.value || loading.value) return
  const fields = kind.value === 'inspection'
    ? selected.value
      ? { inspection: selected.value.id, inspection_revision: selected.value.revision, result: result.value }
      : { mode: mode.value, issue: issue.value, description: description.value, result: result.value,
          rolls: rolls.value || null, weight: weight.value || null }
    : { shift: shift.value, employee: employee.value, reason: reason.value }
  saving.value = true
  try {
    await props.submit(kind.value === 'inspection' ? 'inspection' : 'shift-transfer',
      { station: props.station, work: work.value.id, revision: work.value.revision, ...fields })
    visible.value = false
    emit('notice', kind.value === 'inspection' ? '异常处理已保存' : '调班已保存')
    emit('changed')
  } catch (error) {
    if (swipeError(error).status === 409) {
      visible.value = false
      emit('changed')
    }
  } finally {
    saving.value = false
  }
}

defineExpose({ open, close, isOpen: () => visible.value })
</script>

<template>
  <el-dialog class="swipe-dialog" v-model="visible" :title="kind === 'inspection' ? '异常处理' : '报工调班'"
             width="min(680px, 94vw)" append-to-body destroy-on-close :show-close="!saving && !loading"
             :close-on-click-modal="false" :close-on-press-escape="!saving && !loading">
    <div v-loading="loading">
      <p v-if="work">{{ work.job }} · {{ work.number }}<span v-if="work.shift"> · 原班组 {{ work.shift }}</span></p>
      <el-alert v-if="submissionPending && !saving" title="结果待核对，可关闭窗口后在工作台查看。" type="warning" :closable="false" />
      <el-table v-if="kind === 'inspection' && records.length" :data="records" row-key="id" max-height="220">
        <el-table-column prop="kind" label="类型" width="75" />
        <el-table-column prop="issue" label="异常项目" min-width="125" />
        <el-table-column prop="result" label="处理结果" min-width="140" />
        <el-table-column label="操作" width="105">
          <template #default="{ row }">
            <el-button v-if="row.revision && ['自检', '互检'].includes(row.kind)" link type="primary"
                       :disabled="submissionPending || saving" @click="edit(row)">填写结果</el-button>
          </template>
        </el-table-column>
      </el-table>
      <el-form label-position="top" :disabled="!available || loading || saving || submissionPending" @submit.prevent="save">
        <template v-if="kind === 'inspection'">
          <p v-if="selected">填写 {{ selected.number }} 的处理结果 <el-button link type="primary" @click="edit()">返回新增</el-button></p>
          <template v-else>
            <el-form-item label="检查类型">
              <el-radio-group v-model="mode"><el-radio value="自检">自检</el-radio><el-radio value="互检">互检</el-radio></el-radio-group>
            </el-form-item>
            <el-form-item label="异常项目" required><el-input v-model="issue" maxlength="100" /></el-form-item>
            <el-form-item label="检查说明" required><el-input v-model="description" type="textarea" maxlength="80" /></el-form-item>
            <div class="quantities">
              <el-form-item label="异常粒数"><el-input v-model="rolls" type="number" min="0" step="0.01" /></el-form-item>
              <el-form-item label="异常重量（kg）"><el-input v-model="weight" type="number" min="0" step="0.01" /></el-form-item>
            </div>
          </template>
          <el-form-item label="处理结果" :required="!!selected"><el-input v-model="result" type="textarea" maxlength="200" /></el-form-item>
        </template>
        <template v-else>
          <el-form-item label="目标班组" required>
            <el-select filterable v-model="shift" placeholder="选择本站班组" no-data-text="本站没有其他有效班组" @change="loadMembers">
              <el-option v-for="item in shifts" :key="item.id" :value="item.id" :label="item.old_name || item.old_shift_id" />
            </el-select>
          </el-form-item>
          <el-form-item label="目标员工" required>
            <el-select filterable v-model="employee" :disabled="!shift" placeholder="选择目标员工" no-data-text="该班组没有适用员工">
              <el-option v-for="item in members" :key="item.id" :value="item.id" :label="item.code + ' ' + item.name" />
            </el-select>
          </el-form-item>
          <el-form-item label="调班原因" required><el-input v-model="reason" type="textarea" maxlength="500" /></el-form-item>
        </template>
      </el-form>
    </div>
    <template #footer>
      <el-button :disabled="loading || saving" @click="close">取消</el-button>
      <el-button type="primary" :disabled="!canSave || loading" :loading="saving" @click="save">保存</el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.quantities { display: flex; gap: 14px; flex-wrap: wrap; }
</style>
