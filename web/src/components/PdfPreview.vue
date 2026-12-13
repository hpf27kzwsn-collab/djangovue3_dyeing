<script setup lang="ts">
import {onBeforeUnmount, onMounted, ref} from 'vue'
import type {PDFDocumentLoadingTask, PDFDocumentProxy} from 'pdfjs-dist'

const props = defineProps<{url: string; name: string}>()
const canvas = ref<HTMLCanvasElement>()
const page = ref(1), total = ref(0)
const busy = ref(true), failed = ref(false), native = ref(false)
let task: PDFDocumentLoadingTask | undefined
let pdf: PDFDocumentProxy | undefined
let closed = false

async function render(number: number) {
  if (!pdf || closed) return
  busy.value = true
  failed.value = false
  page.value = number
  try {
    const sheet = await pdf.getPage(number)
    const target = canvas.value
    if (closed || !target) return
    const {width, height} = sheet.getViewport({scale: 1})
    const viewport = sheet.getViewport({scale: Math.min(2, 2400 / Math.max(width, height))})
    target.width = Math.ceil(viewport.width)
    target.height = Math.ceil(viewport.height)
    await sheet.render({canvas: target, viewport}).promise
    sheet.cleanup()
  } catch {
    if (!closed) failed.value = true
  } finally {
    busy.value = false
  }
}

onMounted(async () => {
  try {
    // 只读取父组件已鉴权获取的临时文件，不再次请求业务接口。
    const {openPreview} = await import('./pdf-print-pages')
    if (closed) return
    task = openPreview(props.url)
    pdf = await task.promise
    total.value = pdf.numPages
    await render(1)
  } catch {
    failed.value = true
    busy.value = false
  }
})
onBeforeUnmount(() => {
  closed = true
  void task?.destroy().catch(() => {})
})
</script>

<template>
  <div class="pdf-preview">
    <div class="controls">
      <template v-if="!native && total">
        <el-button v-if="total > 1" :disabled="busy || page === 1" @click="render(page - 1)">上一页</el-button>
        <span>第 {{page}} / {{total}} 页</span>
        <el-button v-if="total > 1" :disabled="busy || page === total" @click="render(page + 1)">下一页</el-button>
      </template>
      <el-button link type="primary" @click="native = !native">{{native ? '返回分页预览' : '浏览器预览'}}</el-button>
    </div>
    <iframe v-if="native" :src="url" :title="name"/>
    <div v-show="!native" class="pages" v-loading="busy">
      <el-alert v-if="failed" title="此页无法显示，请尝试浏览器预览。" type="warning" :closable="false"/>
      <canvas v-show="!failed && !busy" ref="canvas" role="img" :aria-label="name + ' 第 ' + page + ' 页'"/>
    </div>
  </div>
</template>

<style scoped>
.controls { display: flex; align-items: center; justify-content: center; gap: 12px; margin-bottom: 8px; }
.pages, iframe { display: block; width: 100%; height: 65vh; border: 0; }
.pages { overflow: auto; background: var(--el-fill-color-light); }
canvas { display: block; width: 100%; height: auto; background: white; }
</style>
