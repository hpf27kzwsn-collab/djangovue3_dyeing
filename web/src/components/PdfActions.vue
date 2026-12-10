<script setup lang="ts">
import {onBeforeUnmount, ref, watch} from 'vue'
import {fetchPdf} from '../api'

const props = withDefaults(defineProps<{
  url: string
  title: string
  params?: Record<string, unknown>
  printing?: boolean
}>(), {printing: true})

const open = ref(false), loading = ref(false), downloading = ref(false)
const paper = ref(''), orientation = ref(''), layout = ref('')
const href = ref(''), frame = ref<HTMLIFrameElement>()
let request: AbortController | undefined

function clear() {
  request?.abort()
  if (href.value) URL.revokeObjectURL(href.value)
  href.value = ''
}

async function preview() {
  request?.abort()
  const next = new AbortController()
  request = next
  loading.value = true
  try {
    const response = await fetchPdf(props.url, {...props.params,
      ...(paper.value ? {paper: paper.value} : {}),
      ...(orientation.value ? {orientation: orientation.value} : {})
    }, next.signal)
    if (next.signal.aborted) return
    if (href.value) URL.revokeObjectURL(href.value)
    href.value = URL.createObjectURL(response.data)
    const actualPaper = String(response.headers['x-pdf-paper']).toUpperCase()
    const actualDirection = response.headers['x-pdf-orientation'] === 'landscape' ? '横向' : '竖向'
    layout.value = actualPaper + ' · ' + actualDirection
  } catch {
    if (!next.signal.aborted && href.value) {
      URL.revokeObjectURL(href.value)
      href.value = ''
    }
  } finally {
    if (!next.signal.aborted) loading.value = false
  }
}

function enter() {
  paper.value = ''
  orientation.value = ''
  layout.value = ''
  open.value = true
  void preview()
}

async function exportPdf() {
  downloading.value = true
  try {
    const response = await fetchPdf(props.url, {...props.params, download: true})
    const url = URL.createObjectURL(response.data)
    const link = document.createElement('a')
    link.href = url
    link.download = props.title + '.pdf'
    link.click()
    window.setTimeout(() => URL.revokeObjectURL(url), 1000)
  } catch {
    // The shared file request presents the API error.
  } finally {
    downloading.value = false
  }
}

function print() {
  frame.value?.contentWindow?.print()
}

watch(open, value => { if (!value) clear() })
onBeforeUnmount(clear)
</script>

<template>
  <el-button v-if="printing" @click="enter">打印</el-button>
  <el-button :loading="downloading" @click="exportPdf">导出 PDF</el-button>
  <el-dialog v-model="open" :title="title + ' · 打印预览'" width="min(1150px, 96vw)" append-to-body destroy-on-close>
    <div class="pdf-toolbar">
      <el-select v-model="paper" aria-label="纸张" @change="preview">
        <el-option label="默认纸张" value="" />
        <el-option label="A4" value="a4" />
        <el-option label="A5" value="a5" />
      </el-select>
      <el-select v-model="orientation" aria-label="方向" @change="preview">
        <el-option label="默认方向" value="" />
        <el-option label="自动" value="auto" />
        <el-option label="竖向" value="portrait" />
        <el-option label="横向" value="landscape" />
      </el-select>
      <span v-if="href">{{ layout }}</span>
      <el-button :disabled="!href || loading" type="primary" @click="print">打开打印对话框</el-button>
      <el-link v-if="href && !loading" :href="href" :download="title + '.pdf'">下载当前版式</el-link>
      <el-link v-if="href && !loading" :href="href" target="_blank" rel="noopener">新窗口打开</el-link>
    </div>
    <div v-loading="loading" class="pdf-view">
      <iframe v-if="href" ref="frame" :src="href" :title="title" />
    </div>
  </el-dialog>
</template>

<style scoped>
.pdf-toolbar { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; margin-bottom: 12px; }
.pdf-toolbar .el-select { width: 124px; }
.pdf-view { height: 65vh; }
.pdf-view iframe { width: 100%; height: 100%; border: 0; }
</style>
