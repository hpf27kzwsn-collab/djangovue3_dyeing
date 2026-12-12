<script setup lang="ts">
import {computed,onMounted, ref} from 'vue'
import {ElMessage, ElMessageBox} from 'element-plus'
import {oa, primaryNode} from './client'
import FlowNode from './FlowNode.vue'
import SchemaEditor from './SchemaEditor.vue'
import './oa.css'

const rows = ref<any[]>([])
const lookup = ref<any>({})
const bindings = ref<any[]>([])
const current = ref<any>()
const versions = ref<any[]>([])
const editing = ref(false)
const busy = ref(false)
const conditionFields=computed(()=>[
  ...(current.value?.draft.form_schema || []),
  ...(current.value?.kind==='erp_document'?(bindings.value.find(item=>item.entity===current.value.biz_entity)?.fields || []):[]),
  ...(['finance','equipment'].includes(current.value?.kind)?[{key:'amount',label:'申请金额',condition:true,source:true}]:[]),
])

async function load() {
  const [templates, options, documents] = await Promise.all([oa('templates/'), oa('lookup/'), oa('bindings/')])
  rows.value = templates.data
  lookup.value = options.data
  bindings.value = documents.data
}

async function edit(row?:any) {
  current.value = row ? JSON.parse(JSON.stringify(row)) : {
    code:'',name:'',category_id:lookup.value.categories?.[0]?.id,kind:'form', biz_entity:'',finance_kind:'',
    initiator_roles:[],initiator_depts:[],admins:[],enabled:false,
    draft:{form_schema:[],flow_json:{type:0,nodeName:'发起人',childNode:primaryNode()},settings:{}},
  }
  versions.value = row ? (await oa('templates/'+row.id+'/versions/')).data : []
  editing.value = true
}

async function category() {
  const {value} = await ElMessageBox.prompt('输入分类名称','新增分类')
  const result = await oa('lookup/', {method:'POST',data:{name:value}})
  lookup.value.categories = [...lookup.value.categories.filter((c:any)=>c.id!==result.data.id),result.data]
  if (current.value) current.value.category_id = result.data.id
}

async function save(publish = false) {
  if (busy.value) return
  busy.value = true
  try {
    const data = {...current.value, category:current.value.category_id,
      biz_entity: current.value.kind === 'erp_document' ? current.value.biz_entity : '',
      finance_kind: current.value.kind === 'finance' ? current.value.finance_kind : '',
    }
    const result = await oa(current.value.id ? 'templates/'+current.value.id+'/' : 'templates/',
      {method:current.value.id?'PUT':'POST',data})
    current.value = result.data
    if (publish) {
      current.value = (await oa('templates/'+current.value.id+'/publish/', {method:'POST'})).data
      versions.value = (await oa('templates/'+current.value.id+'/versions/')).data
    }
    ElMessage.success(publish?'已发布':'已保存草稿')
    await load()
  } finally { busy.value = false }
}

async function toggle(row:any) {
  await oa('templates/'+row.id+'/'+(row.enabled?'disable':'enable')+'/',{method:'POST'})
  await load()
}
onMounted(load)
</script>

<template>
  <div class="page oa-page">
    <div class="page-heading">
      <h2>流程管理</h2>
      <div class="oa-actions"><el-button @click="category">新增分类</el-button><el-button type="primary" @click="edit()">新建模板</el-button></div>
    </div>
    <el-table :data="rows" row-key="id">
      <el-table-column prop="name" label="流程名称" min-width="140"/>
      <el-table-column prop="category" label="分类"/>
      <el-table-column label="版本"><template #default="{row}">{{row.version ? 'v'+row.version.version : '未发布'}}</template></el-table-column>
      <el-table-column label="状态"><template #default="{row}"><el-tag :type="row.enabled?'success':'info'">{{row.enabled?'已启用':'停用'}}</el-tag></template></el-table-column>
      <el-table-column label="操作" width="160"><template #default="{row}">
        <el-button link type="primary" @click="edit(row)">编辑</el-button>
        <el-button v-if="row.version" link @click="toggle(row)">{{row.enabled?'停用':'启用'}}</el-button>
      </template></el-table-column>
    </el-table>
    <el-drawer v-model="editing" size="min(950px, 100vw)" :title="current?.id?'编辑流程':'新建流程'" destroy-on-close>
      <el-form v-if="current" label-position="top" class="oa-stack">
        <div class="oa-grid">
          <el-form-item label="名称" required><el-input v-model="current.name"/></el-form-item>
          <el-form-item label="编码" required><el-input v-model="current.code" :disabled="!!current.version"/></el-form-item>
          <el-form-item label="分类"><el-select v-model="current.category_id"><el-option v-for="cat in lookup.categories" :key="cat.id" :value="cat.id" :label="cat.name"/></el-select></el-form-item>
          <el-form-item label="类型"><el-select v-model="current.kind" :disabled="!!current.version">
            <el-option label="独立表单" value="form"/><el-option label="ERP 单据" value="erp_document"/><el-option label="财务流程" value="finance"/><el-option label="设备采购" value="equipment"/>
          </el-select></el-form-item>
          <el-form-item v-if="current.kind==='erp_document'" label="绑定 ERP 单据"><el-select v-model="current.biz_entity" :disabled="!!current.version" filterable>
            <el-option v-for="entry in bindings" :key="entry.entity" :label="entry.label" :value="entry.entity"/>
          </el-select></el-form-item>
          <el-form-item v-if="current.kind==='finance'" label="财务业务"><el-select v-model="current.finance_kind" :disabled="!!current.version">
            <el-option label="借款" value="loan"/><el-option label="费用报销" value="expense"/><el-option label="付款申请" value="payment"/>
          </el-select></el-form-item>
          <el-form-item label="发起角色"><el-select v-model="current.initiator_roles" multiple filterable placeholder="不限"><el-option v-for="item in lookup.roles" :key="item.id" :value="item.id" :label="item.name"/></el-select></el-form-item>
          <el-form-item label="发起部门"><el-select v-model="current.initiator_depts" multiple filterable placeholder="不限"><el-option v-for="item in lookup.depts" :key="item.id" :value="item.id" :label="item.name"/></el-select></el-form-item>
          <el-form-item label="模板管理员"><el-select v-model="current.admins" multiple filterable><el-option v-for="item in lookup.users" :key="item.id" :value="item.id" :label="item.name"/></el-select></el-form-item>
        </div>
        <el-tabs>
          <el-tab-pane v-if="current.kind!=='erp_document'" label="表单"><SchemaEditor :fields="current.draft.form_schema" :dictionaries="lookup.dictionaries"/></el-tab-pane>
          <el-tab-pane label="审批路径">
            <FlowNode :node="current.draft.flow_json" :lookup="lookup" :fields="conditionFields" :finance="current.kind==='finance'&&current.finance_kind!=='loan'"/>
            <div class="oa-actions" v-if="current.kind==='form'">
              <el-checkbox v-model="current.draft.settings.auto_pass_initiator">发起人本人自动同意</el-checkbox>
              <el-checkbox v-model="current.draft.settings.dedupe_adjacent">相邻审批人重复时自动同意</el-checkbox>
            </div>
            <el-select v-model="current.draft.settings.withdraw_policy" placeholder="撤回规则" style="width:185px">
              <el-option label="流程结束前可撤回" value="any"/><el-option label="无人处理时可撤回" value="untouched"/>
            </el-select>
          </el-tab-pane>
          <el-tab-pane label="历史版本"><el-timeline><el-timeline-item v-for="entry in versions" :key="entry.id" :timestamp="entry.published_at">版本 {{entry.version}}</el-timeline-item></el-timeline></el-tab-pane>
        </el-tabs>
      </el-form>
      <template #footer><el-button :disabled="busy" @click="save()">保存草稿</el-button><el-button type="primary" :loading="busy" @click="save(true)">发布</el-button></template>
    </el-drawer>
  </div>
</template>
