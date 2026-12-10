<script setup lang="ts">
import {computed, onBeforeUnmount, onMounted, ref, watch} from 'vue'
import {ElMessage} from 'element-plus'
import {api, fetchPdf} from '../api'
import {useAccount} from '../store'

type Rule = {
  entry: string
  title: string
  enabled: boolean
  printing: boolean
  paper: string
  orientation: string
  fields: Record<string, [string, string][]>
  regions: Record<string, string[]>
}

const url = '/api/management/print-columns/'
const account = useAccount()
const entries = ref<Rule[]>([])
const entry = ref('')
const samplePages = ref<string[]>([])
const sampling = ref(false)
let sampleRequest: AbortController | undefined
const active = computed(() => entries.value.find(item => item.entry === entry.value))

onMounted(async () => {
  entries.value = (await api<Rule[]>(url)).data
  entry.value = entries.value[0]?.entry ?? ''
})

function move(fields: string[], pos: number, step: number) {
  const [field] = fields.splice(pos, 1)
  fields.splice(pos + step, 0, field)
}

async function save(rule: Rule) {
  const result = await api(url, {method: 'PUT', data: rule, localForbidden: true})
  ElMessage.success(result.msg)
}

async function reset(rule: Rule) {
  const result = await api(url, {method: 'DELETE', params: {entry: rule.entry}, localForbidden: true})
  Object.assign(rule, result.data)
  ElMessage.success(result.msg)
}

async function preview(rule: Rule) {
  clearSample()
  const request = new AbortController()
  sampleRequest = request
  sampling.value = true
  try {
    const response = await fetchPdf(url, {}, request.signal, rule)
    const {renderPrintPages} = await import('../components/pdf-print-pages')
    const images = await renderPrintPages(response.data, request.signal)
    if (request.signal.aborted) images.forEach(image => URL.revokeObjectURL(image))
    else samplePages.value = images
  } catch {
    if (!request.signal.aborted) ElMessage.error('无法显示打印样张')
  } finally {
    if (!request.signal.aborted) sampling.value = false
  }
}

function clearSample() {
  sampleRequest?.abort()
  samplePages.value.forEach(page => URL.revokeObjectURL(page))
  samplePages.value = []
  sampling.value = false
}

watch(entry, clearSample)
onBeforeUnmount(clearSample)
</script>

<template>
  <section v-if="active" class="print-settings">
    <el-select v-model="entry" filterable aria-label="表单或报表">
      <el-option v-for="item in entries" :key="item.entry" :label="item.title" :value="item.entry" />
    </el-select>
    <el-checkbox v-model="active.enabled">启用 PDF 输出</el-checkbox>
    <el-checkbox v-model="active.printing" :disabled="!active.enabled">同时启用打印</el-checkbox>
    <el-form label-position="top">
      <el-form-item v-if="active.printing" label="默认打印纸张">
        <el-radio-group v-model="active.paper"><el-radio-button value="a4">A4</el-radio-button><el-radio-button value="a5">A5</el-radio-button></el-radio-group>
      </el-form-item>
      <el-form-item v-if="active.printing" label="默认打印方向">
        <el-radio-group v-model="active.orientation">
          <el-radio-button value="auto">自动</el-radio-button><el-radio-button value="portrait">竖向</el-radio-button><el-radio-button value="landscape">横向</el-radio-button>
        </el-radio-group>
      </el-form-item>
      <el-form-item v-for="(fields, region) in active.fields" :key="region" :label="region==='head'?'单据表头':'输出列'">
        <el-select v-model="active.regions[region]" multiple filterable>
          <el-option v-for="[key, label] in fields" :key="key" :label="label" :value="key" />
        </el-select>
        <ol>
          <li v-for="(key, index) in active.regions[region]" :key="key">
            {{ fields.find(field => field[0] === key)?.[1] }}
            <el-button text size="small" :disabled="index===0" @click="move(active.regions[region],index,-1)">上移</el-button>
            <el-button text size="small" :disabled="index===active.regions[region].length-1" @click="move(active.regions[region],index,1)">下移</el-button>
          </li>
        </ol>
      </el-form-item>
      <el-button v-if="account.can('print_columns:save')" type="primary" @click="save(active)">保存</el-button>
      <el-button v-if="account.can('print_columns:reset')" @click="reset(active)">恢复默认</el-button>
      <el-button v-if="account.can('print_columns:preview')" :loading="sampling" @click="preview(active)">预览样张</el-button>
    </el-form>
    <img v-for="(page, index) in samplePages" :key="page" :src="page" :alt="`PDF 样张第 ${index + 1} 页`" />
  </section>
</template>

<style scoped>
.print-settings { padding: 16px; max-width: 800px; }
.print-settings .el-select { width: min(100%, 560px); }
.print-settings ol { width: 100%; padding-left: 32px; }
.print-settings img { display: block; width: 100%; margin-top: 12px; }
</style>
