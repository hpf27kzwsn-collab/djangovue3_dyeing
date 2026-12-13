<script setup lang="ts">
import RecordPicker from './RecordPicker.vue'
import { ref, watch, computed, onBeforeUnmount } from 'vue'
import { api,batchLabels } from '../../api'

defineOptions({inheritAttrs:false})
const props = defineProps<{ modelValue?: number | number[], family?: string, category?: number,
  endpoint?: string, archive?: string, selected?: any[], disabled?:boolean, multiple?: boolean, day?:string, extra?:Record<string,any> }>()
const emit = defineEmits(['update:modelValue','change','label'])
const rows = ref<any[]>([])
const more = ref(false)
let term = '', page = 1, version = 0, hydration = 0
const matches=ref<Set<number>>(new Set())
const quickState=ref<'idle'|'loading'|'ready'|'failed'>('idle')
let typed:string|undefined
function onInput(event:Event){
  if(event.target instanceof HTMLInputElement)typed=event.target.value
}
function onVisible(open:boolean){
  if(open){typed=undefined;void lookup()}
}
function moreSearch(){
  const keyword=typed??term
  select.value?.blur()
  picker.value?.open(keyword)
}
const picker=ref<any>(),select=ref<any>()
const path=computed(()=>props.endpoint||'/api/plugins/finance/reference/')
const params=computed(()=>({options:1,aux:1,family:props.family,category:props.category,item_archive:props.archive,legacy:1,
  day:props.day||undefined,state:props.endpoint?.endsWith('configuration/')?'true':undefined,...props.extra}))
let control:AbortController|undefined
onBeforeUnmount(()=>{++version;++hydration;control?.abort()})
function choose(row:any){
  if(props.disabled)return
  rows.value=[...rows.value.filter(x=>x.id!==row.id),row]
  const value=props.multiple?[...new Set([...ids(),row.id])]:row.id
  if(JSON.stringify(value)!==JSON.stringify(props.modelValue)){emit('update:modelValue',value);emit('change',value)}
}
function ids() {
  return Array.isArray(props.modelValue) ? props.modelValue : props.modelValue ? [props.modelValue] : []
}
const unresolved=computed(()=>ids().filter(id=>!rows.value.some(row=>row.id===id)))
async function lookup(search = '', append = false, hydrate = false) {
  const request = hydrate ? ++hydration : ++version
  const selected = ids()
  const keep = rows.value.filter(r => selected.includes(r.id))
  const missing = selected.filter(id => !keep.some(r => r.id === id))
  if (hydrate && !missing.length) return
  if(hydrate){
    const pathNow=path.value,body={...params.value,mode:'quick'}
    const records=await batchLabels(JSON.stringify([pathNow,body]),missing,async keys=>{
      const items:any[]=[]
      for(let i=0;i<keys.length;i+=100){
        const result=await api<any>(pathNow,{params:{...body,ids:keys.slice(i,i+100).join(',')}})
        items.push(...result.data.items)
      }
      return items
    },'id')
    if(request===hydration)rows.value=[...new Map([...records,...rows.value].map(r=>[r.id,r])).values()]
    return
  }
  term = search
  if(!append){
    matches.value=new Set()
    rows.value=keep
    more.value=false
  }
  const next=append?page+1:1
  control?.abort()
  control=new AbortController()
  quickState.value='loading'
  let data:any
  try{
    data=(await api<any>(path.value,{signal:control.signal,params:{
      ...params.value,mode:'quick', search:search||undefined,page:next
    }})).data
  }catch{
    if(version===request)quickState.value='failed'
    return
  }
  if (version !== request) return
  quickState.value='ready'
  matches.value = new Set([...(append?matches.value:[]),...data.items.map((r:any)=>r.id)])
  const retained=rows.value.filter(r=>ids().includes(r.id))
  rows.value = [...new Map([...(append ? rows.value : retained), ...data.items].map(row => [row.id, row])).values()]
  page=next
  more.value = data.more
}

watch(()=>rows.value.find(r=>r.id===props.modelValue),r=>emit('label',r?[r.name,r.code].join(' · '):''))
watch([()=>JSON.stringify([path.value,params.value,props.disabled]),()=>JSON.stringify(props.modelValue)], ([scope],[old]) => {
  ++version
  control?.abort()
  quickState.value='idle'
  if(scope!==old){rows.value=[];matches.value=new Set();more.value=false;term='';page=1}
  rows.value = [...new Map([...(props.selected ?? []), ...rows.value].filter(r => ids().includes(r.id)).map(r => [r.id, r])).values()]
  void lookup('', false, true)
}, {immediate:true})
</script>
<template>
  <el-select v-bind="$attrs" :disabled="disabled" clearable ref="select" :model-value="modelValue" :multiple="multiple" remote filterable
    :remote-method="(q:string) => lookup(q)" @input.capture="onInput" @visible-change="onVisible"
    @update:model-value="(value:any) => emit('update:modelValue',value)" @change="(value:any) => emit('change',value)">
    <el-option v-for="key in unresolved" :key="'pending'+key" :value="key" label="名称待核实" disabled hidden/>
    <el-option v-for="a in rows" :hidden="!matches.has(a.id)" :disabled="!matches.has(a.id)&&!multiple" :key="a.id" :value="a.id" :label="a.code + ' ' + a.name"/>
    <template #footer>
      <span v-if="quickState==='loading'">查询中…</span>
      <el-button v-else-if="quickState==='failed'" link @click="lookup(term)">加载失败，重试</el-button>
      <span v-else-if="quickState==='ready'&&!matches.size&&rows.length">没有匹配项</span>
      <el-button v-if="more" link @click="lookup(term,true)">继续加载</el-button>
      <el-button type="primary" link @click="moreSearch">搜索更多…</el-button>
    </template>
  </el-select>
  <RecordPicker :disabled="disabled" ref="picker" title="选择核算项目" :path="path" :params="{...params,mode:'dialog'}" kind="aux" @select="choose"><template #default><span hidden/></template></RecordPicker>
</template>
