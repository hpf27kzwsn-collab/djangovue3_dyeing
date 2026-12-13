<script setup lang="ts">
import {computed,onBeforeUnmount,ref,watch} from 'vue'
import {api,batchLabels} from '../../api'
const props=defineProps<{modelValue:any;entity:string;entry:string;field:string;context?:Record<string,any>;disabled?:boolean;hideLabel?:boolean;initialLabel?:string;editor?:string}>()
const titles:Record<string,string>={DetailCustName:'明细客户',NameC:'中文全称',Mnemonic:'助记码',DeptIDName:'部门名称'}
const emit=defineEmits(['update:modelValue','select'])
const visible=ref(false),filter=ref(''),result=ref<any>(),busy=ref(false),page=ref(1),label=ref('')
const endpoint=computed(()=>`/api/system/${props.entity}/lookup_options/`)
const scope=computed(()=>JSON.stringify([endpoint.value,props.entry,props.field,props.context]))
const payload=()=>({entry:props.entry,field:props.field,context:props.context})
let version=0,edit=0,control:AbortController|undefined
function stop(){version++;control?.abort();busy.value=false}
onBeforeUnmount(()=>{stop();edit++})
watch(visible,value=>{if(!value)stop()})
watch([scope,()=>props.disabled],()=>{visible.value=false;stop()})
async function load(first=false){
  if(!visible.value||props.disabled)return
  stop()
  if(first)page.value=1
  const current=version
  busy.value=true
  control=new AbortController()
  result.value=undefined
  try{
    const response=await api(endpoint.value,{method:'POST',localForbidden:true,signal:control.signal,data:{...payload(),page:page.value,limit:50,filter_text:filter.value}})
    if(current===version)result.value=response.data
  }catch(error){if(current===version)throw error}
  finally{if(current===version)busy.value=false}
}
function open(){if(!props.disabled){filter.value='';visible.value=true;load(true)}}
let local:{value:any;label:string;scope:string}|undefined
function update(value:any,text=''){
  if(props.disabled)return
  edit++
  local={value,label:text,scope:scope.value}
  label.value=text
  emit('update:modelValue',value)
  emit('select',text)
}
function choose(row:any){update(row.id,row.text||'');visible.value=false}
watch([scope,()=>props.modelValue,()=>props.initialLabel],async([key,value,initial],previous)=>{
  const current=++edit
  label.value=''
  if(local?.scope===key&&local?.value===value){label.value=local?.label||'';local=undefined;return}
  local=undefined
  if(props.hideLabel||value==null||value==='')return
  if(initial&&(!previous.length||(key===previous[0]&&initial!==previous[2]))){label.value=initial;return}
  if(!['B001','B054','B006','B061','B062','B154','B122','B005','B405','B034','B035','B094','B036','B037','B081','B084','B091','S005','B093'].includes(props.editor||''))return
  const path=endpoint.value,data=payload()
  const items=await batchLabels(key,[String(value)],async ids=>{
    const rows:any[]=[]
    for(let pos=0;pos<ids.length;pos+=100){
      const response=await api<any>(path,{method:'POST',localForbidden:true,data:{...data,page:1,codes:ids.slice(pos,pos+100)}}).catch(()=>null)
      if(response)rows.push(...response.data.rows)
    }
    return rows
  },'id')
  if(current===edit)label.value=items[0]?.text||''
},{immediate:true})
</script>
<template>
  <div class="original-lookup">
    <el-input :model-value="modelValue" :disabled="disabled" @update:model-value="update($event)"/>
    <span v-if="!hideLabel&&label&&label!==modelValue">{{label}}</span>
    <el-button :disabled="disabled" @click="open">选资料</el-button>
    <el-button :disabled="disabled" @click="update(null)">空值</el-button>
    <el-dialog v-if="visible" v-model="visible" title="选择资料" width="80%" append-to-body>
      <el-input v-model="filter" clearable placeholder="代码、名称或可查附列" @clear="load(true)" @keydown.enter.stop="!$event.isComposing&&($event.preventDefault(),load(true))"><template #append><el-button :loading="busy" @click="load(true)">查询</el-button></template></el-input>
      <template v-if="result">
        <p v-if="result.status==='missing_context'">请先填写关联的上游单据或站点。</p>
        <p v-else-if="result.status==='incomplete_configuration'">联动字段配置不完整，暂不能选取。</p>
        <p v-else-if="!result.implemented">此项资料选项尚未接通，可在表单中手工填写业务编码。</p>
        <el-table :data="result.rows" height="50vh" border>
          <el-table-column type="index" label="行" width="60"/>
          <el-table-column prop="id" label="代码"/><el-table-column prop="text" label="名称"/>
          <el-table-column v-for="key in Object.keys(result.rows[0]??{}).filter(k=>!['id','text'].includes(k))" :key="key" :prop="key" :label="result.columns.find((c:any)=>c.FieldName===key)?.Caption||titles[key]||key"/>
          <el-table-column label="选择"><template #default="scope"><el-button :disabled="disabled" @click="choose(scope.row)">采用此行</el-button></template></el-table-column>
        </el-table>
        <el-pagination :current-page="page" :page-size="50" :total="result.total" layout="total,prev,pager,next" @current-change="(n:number)=>{page=n;load()}"/>
        <p>重复代码和名称分别保留。</p>
      </template>
    </el-dialog>
  </div>
</template>
<style scoped>.original-lookup{display:flex;gap:4px;width:100%;align-items:center;flex-wrap:wrap}.original-lookup .el-input{flex:1;min-width:90px}</style>
