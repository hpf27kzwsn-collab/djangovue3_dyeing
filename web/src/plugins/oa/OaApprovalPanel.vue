<script setup lang="ts">
import {computed, ref, watch} from 'vue'
import {ElMessage} from 'element-plus'
import {oa, pickNodes} from './client'

const props = defineProps<{entity:string; id:number}>()
const emit = defineEmits<{changed:[]}>()
const state = ref<any>()
const lookup = ref<any>({})
const picks = ref<Record<string, number[]>>({})
const busy = ref(false)
const selectors = computed(() => pickNodes(state.value?.flow_json))
let generation = 0

async function load() {
  const current = ++generation
  const {data} = await oa('erp/status/', {params: {entity:props.entity, object_id:props.id}, localForbidden:true})
  if (current !== generation) return
  state.value = data
  if (selectors.value.length && !lookup.value.users) lookup.value = (await oa('lookup/')).data
}
async function submit() {
  if (busy.value) return
  busy.value = true
  try {
    await oa('erp/submit/', {method:'POST', data:{entity:props.entity, object_id:props.id, picks:picks.value}})
    ElMessage.success('已提交审批')
    await load()
    emit('changed')
  } finally { busy.value = false }
}

watch(() => [props.entity,props.id], () => { state.value=undefined; picks.value={}; void load() }, {immediate:true})
</script>

<template>
  <el-card v-if="state?.enabled" shadow="never" class="oa-stack">
    <template #header>OA 审批</template>
    <p v-if="state.instance">
      <el-tag>{{state.instance.status_label}}</el-tag>
      <span v-if="state.people?.length"> {{state.people.join('、')}}</span>
      <router-link :to="'/oa/detail/'+state.instance.id"> 查看审批</router-link>
    </p>
    <p v-else-if="state.state==='approved'">已审核</p>
    <el-form v-if="state.can_submit" label-position="top" @submit.prevent>
      <el-form-item v-for="node in selectors" :key="node.key" :label="node.nodeName">
        <el-select v-model="picks[node.key]" filterable multiple placeholder="选择审批人">
          <el-option v-for="person in (lookup.users||[]).filter((u:any)=>!node.roles?.length || u.role_keys.some((key:string)=>node.roles.includes(key)))" :key="person.id" :label="person.name" :value="person.id"/>
        </el-select>
      </el-form-item>
      <el-button type="primary" :loading="busy" @click="submit">提交审批</el-button>
    </el-form>
  </el-card>
</template>
