<script setup lang="ts">
import {computed} from 'vue'
import {primaryNode} from './client'

const props = defineProps<{node: any; lookup: any; fields: any[]; finance?: boolean}>()
const emit = defineEmits<{remove:[]}>()
const rule = [['dept_leader','部门负责人'],['supervisor_chain','多级主管'],['user','指定人员'],['role','系统角色'],['post','指定岗位'],
  ['initiator','发起人'],['initiator_pick','发起人自选'],['form_user','表单人员']]
const conditionFields = computed(() => [
  {key:'initiator',label:'发起人'}, {key:'department',label:'部门'},
  ...props.fields.filter(f=>f.condition||f.amount),
  ...props.fields.filter(f=>f.kind==='daterange'&&(f.condition||f.amount)).map(f=>({key:f.key+'_days',label:f.label+'天数'})),
  ...props.fields.filter(f=>f.kind==='daterange'&&(f.condition||f.amount)).map(f=>({key:f.key+'_hours',label:f.label+'小时'})),
])
const comparators = [['eq','等于'],['ne','不等于'],['gt','大于'],['gte','大于等于'],['lt','小于'],['lte','小于等于']]
function changeRule() {
  const {node} = props
  for (const key of ['roles','users','posts','field','level']) delete node[key]
  if (['dept_leader','supervisor_chain'].includes(node.settype)) node.level = 1
}
function addChild(parent:any, kind:number) {
  const config = primaryNode()
  if (kind===4) {
    parent.childNode = {type:4,nodeName:'条件分支',conditionNodes:[
      {nodeName:'条件分支',priorityLevel:1,conditionList:[{field:'',op:'eq',value:''}]},
      {nodeName:'其他',priorityLevel:2,conditionList:[]},
    ]}
  } else {
    parent.childNode = {...config, type:kind, nodeName:kind===2?'抄送':kind===5?'办理':'审批人'}
  }
}
function addBranch() {
  const list = props.node.conditionNodes
  list.splice(list.length-1,0,{nodeName:'条件分支',conditionList:[{field:'',op:'eq',value:''}]})
  list.forEach((branch:any, i:number)=>{branch.priorityLevel=i+1})
}
</script>

<template>
  <div class="flow-node">
    <div class="oa-actions">
      <strong>{{node.type===0?'发起人':node.type===4?'条件分支':node.type===2?'抄送':node.type===5?'办理':'审批'}}</strong>
      <el-input v-if="[1,2,5].includes(node.type)" v-model="node.nodeName" placeholder="节点名称" style="width:180px"/>
      <el-button v-if="node.type" text type="danger" @click="emit('remove')">删除节点</el-button>
    </div>
    <template v-if="[1,2,5].includes(node.type)">
      <div class="oa-actions">
        <el-select v-model="node.settype" @change="changeRule" aria-label="处理人规则" style="width:150px">
          <el-option v-for="[key,label] in rule" :key="key" :value="key" :label="label"/>
        </el-select>
        <el-select v-if="node.type!==2" v-model="node.mode" aria-label="多人审批方式" style="width:105px">
          <el-option label="或签" value="or"/><el-option label="会签" value="and"/><el-option label="依次审批" value="seq"/>
        </el-select>
        <el-input-number v-if="['dept_leader','supervisor_chain'].includes(node.settype)" v-model="node.level" :min="1" :max="20" aria-label="主管层级"/>
        <template v-if="node.settype==='post'">
          <el-select v-model="node.posts" multiple filterable placeholder="选择岗位" style="width:240px">
            <el-option v-for="post in lookup.posts" :key="post.id" :label="post.name+'（'+post.code+'）'" :value="post.id"/>
          </el-select>
          <small class="muted">所选岗位的全部在岗人员（跨部门）</small>
        </template>
        <el-select v-if="node.settype==='user'" v-model="node.users" multiple filterable placeholder="指定人员" style="min-width:170px">
          <el-option v-for="person in lookup.users" :key="person.id" :label="person.name" :value="person.id"/>
        </el-select>
        <el-select v-if="['role','initiator_pick','supervisor_chain'].includes(node.settype)" v-model="node.roles" multiple clearable
                   :placeholder="node.settype==='supervisor_chain'?'达到该角色后停止':'限定角色'" style="min-width:170px">
          <el-option v-for="role in lookup.roles" :key="role.key" :label="role.name" :value="role.key"/>
        </el-select>
        <el-select v-if="node.settype==='form_user'" v-model="node.field" placeholder="表单人员字段" style="min-width:170px">
          <el-option v-for="field in fields.filter(f=>f.kind==='user')" :key="field.key" :label="field.label" :value="field.key"/>
        </el-select>
      </div>
      <el-select v-if="node.type!==2" v-model="node.editable_fields" multiple clearable placeholder="节点可编辑字段" style="width:min(100%,350px)">
        <el-option v-for="field in fields.filter(f=>!f.condition&&!f.amount)" :key="field.key" :label="field.label" :value="field.key"/>
        <el-option v-if="finance" value="lines" label="财务审核明细"/>
      </el-select>
    </template>
    <template v-if="node.type===4">
      <div class="oa-grid">
        <el-card v-for="(branch,index) in node.conditionNodes" :key="index" shadow="never">
          <div class="oa-actions">
            <el-input v-model="branch.nodeName" placeholder="分支名称" style="width:150px"/>
            <el-button v-if="branch.conditionList.length && node.conditionNodes.length > 2" text type="danger" @click="node.conditionNodes.splice(index,1)">移除分支</el-button>
          </div>
          <div v-for="(condition,i) in branch.conditionList" :key="i" class="oa-actions">
            <el-select v-model="condition.field" placeholder="字段" style="width:125px">
              <el-option v-for="field in conditionFields" :key="field.key" :label="field.label" :value="field.key"/>
            </el-select>
            <el-select v-model="condition.op" aria-label="条件" style="width:125px">
              <el-option v-for="[key,label] in comparators" :key="key" :value="key" :label="label"/>
            </el-select>
            <el-input v-model="condition.value" placeholder="比较值" style="width:115px"/>
            <el-button v-if="branch.conditionList.length>1" text @click="branch.conditionList.splice(i,1)">删除条件</el-button>
          </div>
          <el-button v-if="branch.conditionList.length" text @click="branch.conditionList.push({field:'',op:'eq',value:''})">添加条件</el-button>
          <span v-else class="muted">兜底分支</span>
          <FlowNode v-if="branch.childNode" :node="branch.childNode" :lookup="lookup" :fields="fields" :finance="finance" @remove="branch.childNode=branch.childNode.childNode"/>
          <el-button v-else text type="primary" @click="addChild(branch,1)">添加分支审批</el-button>
        </el-card>
      </div>
      <el-button text @click="addBranch">添加条件分支</el-button>
    </template>
    <FlowNode v-if="node.childNode" :node="node.childNode" :lookup="lookup" :fields="fields" :finance="finance" @remove="node.childNode=node.childNode.childNode"/>
    <div v-else class="oa-actions">
      <el-dropdown @command="(kind:number)=>addChild(node,kind)">
        <el-button type="primary" plain>添加后续节点</el-button>
        <template #dropdown><el-dropdown-menu>
          <el-dropdown-item :command="1">审批</el-dropdown-item><el-dropdown-item :command="5">办理</el-dropdown-item>
          <el-dropdown-item :command="2">抄送</el-dropdown-item><el-dropdown-item :command="4">条件分支</el-dropdown-item>
        </el-dropdown-menu></template>
      </el-dropdown>
    </div>
  </div>
</template>

<style scoped>
.flow-node { border-left: 2px solid var(--el-border-color); padding: 4px 0 4px 12px; margin-top: 10px; }
</style>
