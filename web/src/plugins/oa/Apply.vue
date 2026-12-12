<script setup lang="ts">
import {computed, onMounted, ref} from 'vue'
import {useRoute, useRouter} from 'vue-router'
import {ElMessage} from 'element-plus'
import FormFields from './FormFields.vue'
import EquipmentForm from './EquipmentForm.vue'
import FinanceForm from './FinanceForm.vue'
import {oa, pickNodes} from './client'
import './oa.css'

const route = useRoute()
const router = useRouter()
const template = ref<any>()
const lookup = ref<any>({})
const title = ref('')
const fields = ref<Record<string, any>>({})
const equipment = ref<any>({lines:[]})
const finance = ref<any>({lines:[],offsets:[]})
const picks = ref<Record<string, number[]>>({})
const preview = ref<any[]>([])
const busy = ref(false)
const savedId = ref<number>()
const selectors = computed(() => pickNodes(template.value?.version?.flow_json))

async function load() {
  const [lookups, selected] = await Promise.all([
    oa('lookup/'),
    route.params.draft ? oa('instances/'+route.params.draft+'/') : oa('templates/'+route.params.template+'/'),
  ])
  lookup.value = lookups.data
  template.value = selected.data
  title.value = selected.data.title || selected.data.name
  if (!route.params.draft && route.query.equipment && selected.data.finance_kind==='payment') {
    finance.value={equipment_order:Number(route.query.equipment),allocations:[],prepayment:false,lines:[],offsets:[]}
  }
  if (!route.params.draft && route.query.travel && selected.data.finance_kind === 'expense') {
    finance.value.travel_instance = Number(route.query.travel)
  }
  if (route.params.draft) {
    savedId.value = selected.data.id
    fields.value = selected.data.form_data
    picks.value = selected.data.form_data._picks || {}
    if (selected.data.equipment) equipment.value=selected.data.equipment
    if (selected.data.finance) {
      finance.value = {...selected.data.finance, offsets:selected.data.finance.offsets.map((row:any)=>({loan:row.loan_id,amount:row.amount}))}
    }
  }
}

function payload() {
  return {template: template.value.template_id || template.value.id, title: title.value, form_data: fields.value,
    picks: picks.value, ...(template.value.kind==='equipment'?{equipment:equipment.value}:{}), ...(template.value.kind==='finance'?{finance:finance.value}:{})}
}

async function showPreview() {
  preview.value = (await oa('instances/preview/', {method: 'POST', data: {
    ...payload(), instance: savedId.value,
  }})).data
}

async function save(submit = false) {
  if (busy.value) return
  busy.value = true
  try {
    const result = await oa(savedId.value ? 'instances/'+savedId.value+'/' : 'instances/',
      {method: savedId.value ? 'PUT' : 'POST', data: payload()})
    savedId.value = result.data.id
    if (submit) await oa('instances/'+savedId.value+'/submit/', {method: 'POST'})
    ElMessage.success(submit ? '已提交' : '草稿已保存')
    await router.push('/oa/detail/'+savedId.value)
  } finally { busy.value = false }
}
onMounted(load)
</script>

<template>
  <div v-if="template" class="page oa-page">
    <div class="page-heading"><h2>{{template.name || template.template}}</h2><el-button @click="router.push('/oa/launch')">发起申请</el-button></div>
    <div class="oa-columns">
      <el-card shadow="never">
        <el-form label-position="top" @submit.prevent>
          <el-form-item label="标题" required><el-input v-model="title" maxlength="160"/></el-form-item>
          <EquipmentForm v-if="template.kind==='equipment'" :data="equipment" :template="template.template_id || template.id"
                         :instance="savedId" :depts="lookup.depts || []"/>
          <FinanceForm v-if="template.kind==='finance'" :data="finance"
                       :template="template.template_id || template.id" :kind="template.finance_kind || template.finance?.finance_kind"
                       :instance="savedId" :depts="lookup.depts || []"/>
          <FormFields :fields="template.version.form_schema" :data="fields" :lookup="lookup" :attachments="template.attachments"/>
          <el-form-item v-for="node in selectors" :key="node.key" :label="node.nodeName">
            <el-select v-model="picks[node.key]" filterable multiple clearable placeholder="选择审批人">
              <el-option v-for="person in lookup.users.filter((u:any)=>!node.roles?.length || u.role_keys.some((key:string)=>node.roles.includes(key)))" :key="person.id" :label="person.name" :value="person.id"/>
            </el-select>
          </el-form-item>
          <div class="oa-actions"><el-button :disabled="busy" @click="save()">保存草稿</el-button>
            <el-button type="primary" :loading="busy" @click="save(true)">提交审批</el-button></div>
        </el-form>
      </el-card>
      <el-card shadow="never">
        <template #header><div class="page-heading"><strong>审批路径</strong><el-button link type="primary" @click="showPreview">预览</el-button></div></template>
        <el-empty v-if="!preview.length" description="填写申请后可预览"/>
        <el-timeline v-else>
          <el-timeline-item v-for="step in preview" :key="step.key">{{step.name}}<div class="muted">{{step.users.map((p:any) => p.name).join('、') || '待指定'}}</div></el-timeline-item>
        </el-timeline>
      </el-card>
    </div>
  </div>
</template>
