<script setup lang="ts">
import {ref, watch} from 'vue'
import {api} from '../api'

const props = defineProps<{entry?: string; id?: string; token?: string}>()
type Document = {
  title: string
  header: [string, string][]
  columns: [string, string][]
  rows: Record<string, string>[]
  totals: Record<string, string>
}
const document = ref<Document>()
const loading = ref(false)
const error = ref('')

watch(() => [props.entry, props.id, props.token], async (_, __, onCleanup) => {
  const request = new AbortController()
  onCleanup(() => request.abort())
  document.value = undefined
  error.value = ''
  loading.value = true
  try {
    if (props.token) {
      const response = await fetch('/api/plugins/erp/pdf/shared/?' + new URLSearchParams({token: props.token}),
        {signal: request.signal})
      if (response.ok) document.value = (await response.json()).data
      else error.value = '此分享链接已失效或被撤销。'
    } else {
      const response = await api<Document>(`/api/plugins/erp/pdf/read/${props.entry}/${props.id}/`,
        {signal: request.signal, localForbidden:true})
      document.value = response.data
    }
  } catch {
    if (!request.signal.aborted) error.value = '无法打开单据，请检查链接或查看权限。'
  } finally {
    if (!request.signal.aborted) loading.value = false
  }
}, {immediate:true})
</script>

<template>
  <main class="document-reader" v-loading="loading">
    <el-alert v-if="error" :title="error" type="info" :closable="false" />
    <template v-if="document">
      <h1>{{ document.title }}</h1>
      <p v-if="token">分享时的单据内容</p>
      <dl>
        <template v-for="[label,value] in document.header" :key="label">
          <dt>{{ label }}</dt><dd>{{ value }}</dd>
        </template>
      </dl>
      <div v-if="document.columns.length" class="document-lines">
        <table>
          <thead><tr><th v-for="[key,label] in document.columns" :key="key" scope="col">{{ label }}</th></tr></thead>
          <tbody><tr v-for="(row,index) in document.rows" :key="index">
            <td v-for="[key] in document.columns" :key="key">{{ row[key] }}</td>
          </tr></tbody>
          <tfoot v-if="Object.keys(document.totals).length"><tr>
            <td v-for="([key], index) in document.columns" :key="key">{{ document.totals[key] ?? (index===0?'合计':'') }}</td>
          </tr></tfoot>
        </table>
      </div>
    </template>
  </main>
</template>

<style scoped>
.document-reader { max-width: 1060px; min-height: 180px; padding: 24px; margin: auto; }
dl { display: grid; grid-template-columns: minmax(80px, max-content) 1fr; gap: 8px 16px; }
dt { color: var(--el-text-color-secondary); }
dd { margin: 0; overflow-wrap: anywhere; white-space: pre-wrap; }
.document-lines { overflow: auto; }
table { width: 100%; border-collapse: collapse; }
th, td { padding: 8px; text-align: left; border-bottom: 1px solid var(--el-border-color-lighter); }
th, tfoot { background: var(--el-fill-color-light); }
</style>
