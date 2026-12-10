<script setup lang="ts">
import {ref, watch} from 'vue'
import {api} from '../api'

const props = defineProps<{url: string}>()
const selected = defineModel<boolean>({default:false})
const open = ref(false), days = ref(7), busy = ref(false)
const share = ref<{url?: string; expires_at?: string}>({})

async function show() {
  open.value = true
  busy.value = true
  try {
    share.value = (await api(props.url, {localForbidden:true})).data
  } finally { busy.value = false }
}

async function change(method: 'POST'|'DELETE') {
  busy.value = true
  try {
    share.value = (await api(props.url, {method, data:method==='POST'?{days:days.value}:undefined, localForbidden:true})).data
    selected.value = method==='POST'
  } finally { busy.value = false }
}

watch(() => props.url, () => { selected.value = false; share.value = {}; open.value = false })
</script>

<template>
  <el-button @click="show">客户分享</el-button>
  <el-checkbox v-if="share.url" v-model="selected">导出或打印客户分享版</el-checkbox>
  <el-dialog v-model="open" append-to-body title="客户只读分享" width="min(520px, 94vw)">
    <p>分享网页和客户版 PDF 使用签发时的同一份内容。重新签发会撤销旧链接。</p>
    <el-input v-if="share.url" :model-value="share.url" readonly aria-label="客户分享链接" @focus="(event: FocusEvent) => (event.target as HTMLInputElement).select()" />
    <p v-if="share.expires_at">有效至 {{ new Date(share.expires_at).toLocaleString() }}</p>
    <el-select v-model="days" aria-label="分享有效期">
      <el-option label="1 天" :value="1" /><el-option label="7 天" :value="7" /><el-option label="30 天" :value="30" />
    </el-select>
    <template #footer>
      <el-button v-if="share.url" :loading="busy" @click="change('DELETE')">撤销链接</el-button>
      <el-button type="primary" :loading="busy" @click="change('POST')">{{ share.url?'重新签发':'生成链接' }}</el-button>
    </template>
  </el-dialog>
</template>
