<script setup lang="ts">
import {computed, onBeforeUnmount, onMounted, ref, watch} from 'vue'
import {api, fetchPdf} from '../api'

const props = withDefaults(defineProps<{
  url: string
  title: string
  params?: Record<string, unknown>
  printing?: boolean
  cardStyles?: boolean
  fixed?: boolean
  batch?: boolean
  disabled?: boolean
}>(), {printing: true})

type Style = {id: string; title: string; printing: boolean}

const open = ref(false), loading = ref(false), downloading = ref(false)
const styles = ref<Style[]>([]), notice = ref('')
const operation = ref<'print' | 'export'>('print')
const selecting = ref(false), style = ref('')
const available = computed(() => styles.value.filter(item => operation.value === 'export' || item.printing))
const outputTitle = computed(() => styles.value.find(item => style.value && item.id === style.value)?.title ?? props.title)
const paper = ref(''), orientation = ref(''), layout = ref('')
const href = ref(''), frame = ref<HTMLIFrameElement>()
const frameHtml = ref(''), printReady = ref(false), previewFailed = ref(false)
let pageImages: string[] = []
let request: AbortController | undefined

onMounted(async () => {
  if (!props.cardStyles) return
  const {data} = await api<{styles: Style[]; notice: string}>(props.url + 'styles/', {params: props.params})
  styles.value = data.styles
  notice.value = data.notice
})

function releasePreview() {
  if (href.value) URL.revokeObjectURL(href.value)
  href.value = ''
  pageImages.forEach(url => URL.revokeObjectURL(url))
  pageImages = []
  frameHtml.value = ''
  printReady.value = false
}

function clear() {
  request?.abort()
  releasePreview()
}

function printHtml(paper: string, landscape: boolean, pages: string[], fixedWidth?: number, fixedHeight?: number) {
  const size = paper === 'A5' ? 'A5' : 'A4'
  const shortSide = size === 'A5' ? 148 : 210
  const longSide = size === 'A5' ? 210 : 297
  const height = fixedHeight ?? (landscape ? shortSide : longSide)
  const pageSize = fixedWidth ? `${fixedWidth}mm ${fixedHeight}mm` : `${size} ${landscape ? 'landscape' : 'portrait'}`
  return `<!doctype html><meta charset="utf-8"><style>
    body { margin: 0; background: #eef1f5; }
    img { display: block; width: min(100%, ${fixedWidth ? fixedWidth + 'mm' : '1000px'}); margin: 0 auto 12px; background: white; }
    @page { size: ${pageSize}; margin: 0; }
    @media print {
      body { background: white; }
      img { width: ${fixedWidth ? fixedWidth + 'mm' : '100%'}; height: ${height - (fixedWidth ? 0.2 : 4)}mm; margin: 0; object-fit: contain; }
      img + img { break-before: page; }
    }
    </style>${pages.map((url, index) => `<img src="${url}" alt="PDF 第 ${index + 1} 页">`).join('')}`
}

async function preview() {
  request?.abort()
  const next = new AbortController()
  request = next
  releasePreview()
  previewFailed.value = false
  loading.value = true
  try {
    const response = await fetchPdf(props.url, {...props.params,
      ...(style.value ? {style: style.value} : {}),
      ...(paper.value ? {paper: paper.value} : {}),
      ...(orientation.value ? {orientation: orientation.value} : {})
    }, next.signal)
    if (next.signal.aborted) return
    href.value = URL.createObjectURL(response.data)
    const actualPaper = String(response.headers['x-pdf-paper']).toUpperCase()
    const landscape = response.headers['x-pdf-orientation'] === 'landscape'
    const width = Number(response.headers['x-pdf-width-mm'])
    const height = Number(response.headers['x-pdf-height-mm'])
    layout.value = width ? `${width} × ${height} mm` : actualPaper + ' · ' + (landscape ? '横向' : '竖向')
    const {renderPrintPages} = await import('./pdf-print-pages')
    const images = await renderPrintPages(response.data, next.signal, width ? 300 / 72 : 2)
    if (next.signal.aborted) {
      images.forEach(url => URL.revokeObjectURL(url))
      return
    }
    pageImages = images
    frameHtml.value = printHtml(actualPaper, landscape, images, width || undefined, height || undefined)
  } catch {
    if (!next.signal.aborted && href.value) previewFailed.value = true
  } finally {
    if (!next.signal.aborted) loading.value = false
  }
}

function choose(action: 'print' | 'export') {
  operation.value = action
  style.value = available.value[0]?.id ?? ''
  if (available.value.length > 1) selecting.value = true
  else output()
}

function output() {
  selecting.value = false
  if (operation.value === 'export') {
    void exportPdf()
    return
  }
  previewPrint()
}

function previewPrint() {
  paper.value = ''
  orientation.value = ''
  layout.value = ''
  open.value = true
  void preview()
}

defineExpose({previewPrint})

async function exportPdf() {
  downloading.value = true
  try {
    const response = await fetchPdf(props.url, {...props.params, download: true,
      ...(style.value ? {style: style.value} : {})})
    const url = URL.createObjectURL(response.data)
    const link = document.createElement('a')
    link.href = url
    link.download = (style.value ? style.value + ' ' : '') + outputTitle.value + '.pdf'
    link.click()
    window.setTimeout(() => URL.revokeObjectURL(url), 1000)
  } catch {
    // The shared file request presents the API error.
  } finally {
    downloading.value = false
  }
}

function print() {
  if (printReady.value) frame.value?.contentWindow?.print()
}

watch(open, value => { if (!value) clear() })
onBeforeUnmount(clear)
</script>

<template>
  <el-button v-if="cardStyles ? styles.some(item => item.printing) : printing" @click="choose('print')">{{ batch ? '批量打印' : '打印' }}</el-button>
  <el-button v-if="!cardStyles || styles.length" :loading="downloading" :disabled="disabled" @click="choose('export')">{{ batch ? '批量导出 PDF' : '导出 PDF' }}</el-button>
  <span v-if="notice" role="status">{{ notice }}</span>
  <el-dialog v-model="selecting" title="选择输出样式" width="min(420px, 94vw)" append-to-body>
    <el-select v-model="style" aria-label="输出样式" style="width: 100%">
      <el-option v-for="item in available" :key="item.id"
                 :label="item.id ? item.id + ' · ' + item.title : item.title" :value="item.id" />
    </el-select>
    <template #footer>
      <el-button type="primary" @click="output">{{ operation === 'print' ? '预览' : '导出 PDF' }}</el-button>
    </template>
  </el-dialog>
  <el-dialog v-model="open" :title="outputTitle + ' · 打印预览'" width="min(1150px, 96vw)" append-to-body destroy-on-close>
    <div class="pdf-toolbar">
      <el-select v-if="!style && !fixed" v-model="paper" aria-label="纸张" @change="preview">
        <el-option label="默认纸张" value="" />
        <el-option label="A4" value="a4" />
        <el-option label="A5" value="a5" />
      </el-select>
      <el-select v-if="!style && !fixed" v-model="orientation" aria-label="方向" @change="preview">
        <el-option label="默认方向" value="" />
        <el-option label="自动" value="auto" />
        <el-option label="竖向" value="portrait" />
        <el-option label="横向" value="landscape" />
      </el-select>
      <span v-if="href">{{ layout }}</span>
      <el-button :disabled="!printReady || loading" type="primary" @click="print">打开打印对话框</el-button>
      <el-link v-if="href && !loading" :href="href" :download="outputTitle + '.pdf'">下载当前版式</el-link>
      <el-link v-if="href && !loading" :href="href" target="_blank" rel="noopener">新窗口打开</el-link>
    </div>
    <div v-loading="loading" class="pdf-view">
      <el-alert v-if="previewFailed" title="无法显示打印预览，可下载当前版式的 PDF。" type="warning" :closable="false" />
      <iframe v-if="frameHtml" :key="href" ref="frame" :srcdoc="frameHtml" :title="title" @load="printReady = true" />
    </div>
  </el-dialog>
</template>

<style scoped>
.pdf-toolbar { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; margin-bottom: 12px; }
.pdf-toolbar .el-select { width: 124px; }
.pdf-view { height: 65vh; }
.pdf-view iframe { width: 100%; height: 100%; border: 0; }
</style>
