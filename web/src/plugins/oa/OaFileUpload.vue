<script setup lang="ts">
import {ref} from 'vue'
import {oa} from './client'

const props = defineProps<{existing?: {id: number; name: string}[]}>()
const selected = defineModel<number[]>()
const input = ref<HTMLInputElement>()
const busy = ref(false)
const uploaded = ref<Record<number, string>>({})

function name(id: number) {
  return uploaded.value[id] ?? props.existing?.find(file => file.id === id)?.name ?? String(id)
}

async function upload(event: Event) {
  const field = event.target as HTMLInputElement
  const files = Array.from(field.files || [])
  field.value = ''
  busy.value = true
  try {
    for (const file of files) {
      const data = new FormData()
      data.append('file', file)
      const {data: record} = await oa<{id: number; name: string}>('attachments/', {method: 'POST', data})
      uploaded.value[record.id] = record.name
      selected.value = [...(selected.value || []), record.id]
    }
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <div class="oa-actions">
    <input ref="input" type="file" multiple hidden @change="upload">
    <el-button :loading="busy" @click="input?.click()">上传附件</el-button>
    <el-tag v-for="id in selected || []" :key="id" closable
            @close="selected = selected?.filter(value => value !== id)">{{ name(id) }}</el-tag>
  </div>
</template>
