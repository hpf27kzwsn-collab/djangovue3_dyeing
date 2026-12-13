<script setup lang="ts">
import { ref, watch } from 'vue'
import { api } from '../../api'

const props = defineProps<{ modelValue?: number | number[], family?: string, category?: number,
  endpoint?: string, archive?: string, selected?: any[], multiple?: boolean }>()
const emit = defineEmits(['update:modelValue','change'])
const rows = ref<any[]>([])
const more = ref(false)
let term = '', page = 1, version = 0
function ids() {
  return Array.isArray(props.modelValue) ? props.modelValue : props.modelValue ? [props.modelValue] : []
}
async function lookup(search = '', append = false, hydrate = false) {
  const request = ++version
  const selected = ids()
  const keep = rows.value.filter(r => selected.includes(r.id))
  const missing = selected.filter(id => !keep.some(r => r.id === id))
  if (hydrate && !missing.length) return
  if (!hydrate) { term = search; page = append ? page + 1 : 1 }
  const {data} = await api<any>(props.endpoint || '/api/plugins/finance/reference/', {params: {
    options: 1, aux: 1, family: props.family, category: props.category, item_archive: props.archive, legacy: 1,
    search: search || undefined, page, ids: hydrate ? missing.join(',') : undefined, state: props.endpoint?.endsWith('configuration/') ? 'true' : undefined
  }})
  if (version !== request) return
  rows.value = [...new Map([...(append ? rows.value : keep), ...data.items].map(row => [row.id, row])).values()]
  more.value = data.more
}
watch([() => props.family, () => props.category, () => props.archive, () => props.endpoint, () => JSON.stringify(props.modelValue)], () => {
  rows.value = [...new Map([...(props.selected ?? []), ...rows.value].filter(r => ids().includes(r.id)).map(r => [r.id, r])).values()]
  void lookup('', false, true)
}, {immediate:true})
</script>
<template>
  <el-select :model-value="modelValue" :multiple="multiple" remote filterable
    :remote-method="(q:string) => lookup(q)" @visible-change="(open:boolean) => open && lookup()"
    @update:model-value="(value:any) => emit('update:modelValue',value)" @change="(value:any) => emit('change',value)">
    <el-option v-for="a in rows" :key="a.id" :value="a.id" :label="a.code + ' ' + a.name"/>
    <template #footer v-if="more"><el-button link @click="lookup(term,true)">更多</el-button></template>
  </el-select>
</template>
