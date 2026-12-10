<script setup lang="ts">
import {computed, ref} from 'vue'
import type {DisplayField} from './field-display'

const props = defineProps<{options: () => (DisplayField & {shown: boolean; locked: boolean})[]}>()
const emit = defineEmits<{change: [key: string, shown: boolean]; reset: []}>()
const open = ref(false)
const search = ref('')
const fields = computed(() => {
  if (!open.value) return []
  const term = search.value.trim().toLowerCase()
  return props.options().filter(field => field.title.toLowerCase().includes(term))
})
</script>

<template>
  <el-popover v-model:visible="open" trigger="click" placement="bottom-start" :width="300">
    <template #reference><el-button>字段显示</el-button></template>
    <div v-if="open" class="field-picker">
      <el-input v-model="search" aria-label="搜索字段" placeholder="搜索字段" size="small" clearable />
      <div class="field-picker-options">
        <el-checkbox v-for="field in fields" :key="field.key" :model-value="field.shown" :disabled="field.locked"
          @change="emit('change', field.key, $event === true)">{{ field.title }}</el-checkbox>
        <p v-if="!fields.length">没有匹配的字段</p>
      </div>
      <el-button text size="small" @click="emit('reset')">恢复默认</el-button>
    </div>
  </el-popover>
</template>

<style scoped>
.field-picker { display: grid; gap: 8px; }
.field-picker-options { max-height: min(50vh, 320px); overflow: auto; display: grid; }
.field-picker-options :deep(.el-checkbox) { height: auto; min-height: 28px; margin-right: 0; white-space: normal; }
</style>
