<script setup lang="ts">
import {computed,ref,onMounted,nextTick,useId,watch,watchEffect} from 'vue'
import {isAxiosError} from 'axios'
import {ElMessage,type FormInstance} from 'element-plus'
import {api} from '../../api'
import {useAccount} from '../../store'
import FieldInput from '../../components/FieldInput.vue'
import {cloneDeep,isEqual} from 'lodash-es'
import {entryChoices,formEntry,entryRule,originalValues,formField,createValues,formRequired,presentSpecFields,materialName,sourceFieldTitle} from './source-form'
import OrderPriceChooser from './OrderPriceChooser.vue'
import FieldDisplayPicker from './FieldDisplayPicker.vue'
import {useFieldDisplay} from './field-display'
const props=defineProps<{meta:any;row:any;context?:Record<string,any>}>(),emit=defineEmits(['saved'])
const account=useAccount(),head=ref<Record<string,any>>({}),children=ref<any[]>([]),saving=ref(false),ready=ref(false)
const clearsQuantity=ref(false)
watch([()=>head.value.old_station_id,()=>head.value.old_process_id],async ([station,process],_,onCleanup)=>{
  clearsQuantity.value=false
  if(props.meta.entity!=='erp_production_sourcedyewprocess'||!station||!process)return
  let current=true
  onCleanup(()=>{current=false})
  const {data}=await api('/api/system/'+props.meta.entity+'/',{params:{work_rule:1,station,process}})
  if(current)clearsQuantity.value=data.clears_quantity
})
const headForm=ref<FormInstance>(),detailForms=new Map<object,FormInstance>(),useLayout=ref(true)
const editor=ref<HTMLElement>()
const visibilityStyle=ref<HTMLStyleElement>()
const editorScope=useId()
type FieldLocation={region:string;field:string;row?:object}
type SaveIssue={message:string;location?:FieldLocation}
const revealed=ref<FieldLocation[]>([]),saveIssues=ref<SaveIssue[]>([])
let nextDraft=0
const headLayout=useFieldDisplay(()=>props.meta.field_display,()=>account.user.id)
const childLayouts=new Map<string,ReturnType<typeof useFieldDisplay>>()
const headFields=computed(()=>props.meta.fields.filter((f:any)=>!f.readonly&&f.is_update&&f.key!=='id'))
const parentContext=computed(()=>originalValues(props.meta,head.value))
const headChoices=computed(()=>{
  const entry=props.row.entry_name
  const required=new Set<string>(headLayout.enabled.value?headFields.value.filter((field:any)=>
    headRequired(field)).map((field:any)=>field.key):[])
  const fields=headFields.value.map((field:any)=>displayField(props.meta,field,entry))
  return {fields:[...fields,...readMaterial(props.meta,props.row,head.value,props.row)],required}
})
const headRegion=computed(()=>headLayout.resolve(headChoices.value.fields,headChoices.value.required))
const childChoices=computed(()=>Object.fromEntries(children.value.map(child=>{
  const layout=childLayouts.get(child.entity)!
  const required=new Set<string>(layout.enabled.value?child.fields.filter((field:any)=>child.rows.some((detail:any)=>
    detailRequired(child,detail,field))).map((field:any)=>field.key):[])
  const entry=child.rows[0]?.entry??child.entry
  const fields=child.fields.map((field:any)=>displayField(child.meta,field,entry))
  const materials=child.meta.fields.filter((field:any)=>field.material_name&&child.rows.some((detail:any)=>
    detail.display[field.key]&&isEqual(detail.data[field.material_dependency],detail.original[field.material_dependency])))
  return [child.entity,{fields:[...fields,...materials],required}]
})))
const childRegions=computed(()=>Object.fromEntries(children.value.map(child=>{
  const {fields,required}=childChoices.value[child.entity]
  return [child.entity,childLayouts.get(child.entity)!.resolve(fields,required)]
})))

function fieldSelector(region:string,key:string) {
  return `[data-field-region="${CSS.escape(region)}"][data-field-key="${CSS.escape(key)}"]`
}

// Keep form items registered for validation and apply visibility without rendering all detail rows again.
watchEffect(()=>{
  const style=visibilityStyle.value
  if(!style)return
  const selectors:string[]=[]
  const scope=`[data-field-display-scope="${CSS.escape(editorScope)}"]`
  function hide(region:string, choice:typeof headRegion.value, rows:object[] = []) {
    const errors=revealed.value.filter(error=>error.region===region)
    for(const field of choice.allowed) {
      if(choice.shown.has(field.key))continue
      const matching=errors.filter(error=>error.field===field.key)
      if(matching.length&&region==='head')continue
      const exceptions=matching.flatMap(error=>{
        const index=error.row?rows.indexOf(error.row):-1
        return index>=0?[`:not([data-field-row="${index}"])`]:[]
      }).join('')
      selectors.push(`${scope} ${fieldSelector(region,field.key)}${exceptions}`)
    }
  }
  if(headLayout.enabled.value)hide('head',headRegion.value)
  for(const child of children.value) {
    if(childLayouts.get(child.entity)?.enabled.value) {
      hide(child.entity,childRegions.value[child.entity],child.rows)
    }
  }
  style.textContent=selectors.length?`${selectors.join(',')} { display: none; }`:''
})
function values(row:any,fields:any[]){return Object.fromEntries(fields.filter(f=>f.key in row).map(f=>[f.key,row[f.key]]))}
function changed(row:any,original:any,fields:any[]){return Object.fromEntries(Object.entries(values(row,fields)).filter(([key,value])=>!isEqual(value,original[key])))}
function codeLocked(field:any){return props.meta.numbering?.some((rule:any)=>rule.field===field.key&&(!rule.entry||rule.entry===props.row.entry_name)&&!rule.allow_code_change)}
function displayField(meta:any,field:any,entry?:string){
  return {key:field.key,is_query:field.is_query,title:sourceFieldTitle(meta,field.key,entryRule(meta,entry,field.key)?.title||field.title,entry)}
}
function input(meta:any,field:any,entry:string|undefined,row:any,context:Record<string,any>={},display:any={}){
  return {...formField(meta,field,entry,row,context),materialLabel:display[field.material_display]}
}
function readMaterial(meta:any,display:any,data:any,original:any){
  return meta.fields.filter((field:any)=>field.material_name&&field.is_query&&display[field.key]
    &&isEqual(data[field.material_dependency],original[field.material_dependency]))
}
function disabled(meta:any,field:any,entry:string|undefined){return useLayout.value&&entryRule(meta,entry,field.key)?.readonly===true}
function headDisabled(field:any){return field.key in (props.meta.foundation?.filters??{})||codeLocked(field)||disabled(props.meta,field,props.row.entry_name)}
function detailDisabled(child:any,detail:any,field:any){return !(detail.id===null?field.is_create:field.is_update)||disabled(child.meta,field,detail.entry)}
function headRequired(field:any){return !headDisabled(field)&&formRequired(props.meta,field,props.row.entry_name,false)}
function detailRequired(child:any,detail:any,field:any){return !detailDisabled(child,detail,field)&&formRequired(child.meta,field,detail.entry,detail.useDefaults)}
function rules(meta:any,field:any,entry:string|undefined,data:any,original:any,required:boolean){
  if(!required||original&&isEqual(data[field.key],original[field.key]))return []
  return [{required:true,message:'请填写'+displayField(meta,field,entry).title}]
}
function setDetailForm(row:object, form:unknown){
  if(form)detailForms.set(row,form as FormInstance)
  else detailForms.delete(row)
}
function add(child:any){child.rows.push({draftKey:'new-'+nextDraft++,data:Object.fromEntries(child.fields.map((f:any)=>[f.key,f.default])),display:{},original:{},id:null,entry:formEntry(child.meta,child.entry,props.row.entry_name),useDefaults:true})}
function remove(child:any,index:string|number){
  const [row]=child.rows.splice(Number(index),1)
  if(row.id!==null)child.deleted.push(row.id)
  revealed.value=revealed.value.filter(error=>error.row!==row)
  saveIssues.value=saveIssues.value.filter(issue=>issue.location?.row!==row)
}
function changeDisplay(region:string, key:string, shown:boolean){
  revealed.value=revealed.value.filter(error=>error.region!==region||error.field!==key)
  const layout=region==='head'?headLayout:childLayouts.get(region)
  layout?.change(key,shown)
}
function resetDisplay(region:string){
  revealed.value=revealed.value.filter(error=>error.region!==region)
  const layout=region==='head'?headLayout:childLayouts.get(region)
  layout?.reset()
}
async function previewPurchase(child:any,detail:any){
  const headChanges=changed(head.value,props.row,headFields.value)
  const line=detail.id===null?values(detail.data,child.fields):changed(detail.data,detail.original,child.fields)
  detail.preview=(await api(`/api/system/${child.entity}/preview_purchase/`,{method:'POST',data:{
    line:{...line,[child.key]:props.row.id},head:headChanges,id:detail.id
  }})).data
}

function reasonText(value:unknown):string {
  if(Array.isArray(value))return [...new Set(value.map(reasonText).filter(Boolean))].join('、')
  if(value instanceof Error)return value.message
  if(value&&typeof value==='object')return 'message' in value?reasonText(value.message):reasonText(Object.values(value))
  return value==null?'':String(value)
}

function fieldLabel(region:string, key:string, row?:any) {
  if(region==='head') {
    const field=headFields.value.find((candidate:any)=>candidate.key===key&&candidate.is_query)
    return field&&displayField(props.meta,field,props.row.entry_name).title
  }
  const child=children.value.find(child=>child.entity===region)
  if(key==='entry'&&child&&entryChoices(child.meta).length)return '明细业务类型'
  const field=child?.fields.find((candidate:any)=>candidate.key===key&&candidate.is_query)
  return field&&displayField(child.meta,field,row?.entry??child.entry).title
}

function fieldIssues(errors:unknown, region?:string, row?:object):SaveIssue[] {
  const entries:[string,unknown][]=errors&&typeof errors==='object'&&!Array.isArray(errors)&&!(errors instanceof Error)
    ?Object.entries(errors):[['',errors]]
  const child=children.value.find(child=>child.entity===region)
  const index=row&&child?child.rows.indexOf(row):-1
  const area=region==='head'?'单据表头':child?.title??'整单'
  return entries.flatMap(([path,detail])=>{
    const key=path==='_entry'?'entry':path.replace(/^data\./,'')
    const reason=reasonText(detail)
    if(!reason)return []
    const label=region?fieldLabel(region,key,row):['head',...children.value.map(child=>child.entity)]
      .map(candidate=>fieldLabel(candidate,key)).find(Boolean)
    const location=label&&region&&(region==='head'||index>=0)?{region,field:key,row}:undefined
    return [{message:`${area}${index>=0?`，第 ${index+1} 行`:''}${label?` · ${label}`:''}：${reason}`,location}]
  })
}

async function showIssues(issues:SaveIssue[]){
  saveIssues.value=issues
  revealed.value=issues.flatMap(issue=>issue.location?[issue.location]:[])
  if(!issues.length)return
  ElMessage.error(issues.length===1?issues[0].message:`有 ${issues.length} 处需要修正。${issues[0].message}`)
  await nextTick()
  for(const {region,field,row} of revealed.value){
    const index=children.value.find(child=>child.entity===region)?.rows.indexOf(row)
    const selector=fieldSelector(region,field)+(index!==undefined&&index>=0?`[data-field-row="${index}"]`:'')
    const item=editor.value?.querySelector<HTMLElement>(selector)
    if(item?.getClientRects().length){item.scrollIntoView({block:'nearest'});return}
  }
  editor.value?.querySelector('.document-save-issues')?.scrollIntoView({block:'nearest'})
}

async function validateEditor(){
  const issues:SaveIssue[]=[]
  async function validate(form:FormInstance|undefined,region:string,row?:object){
    try{await form?.validate()}
    catch(errors){issues.push(...fieldIssues(errors,region,row))}
  }
  await validate(headForm.value,'head')
  for(const child of children.value)for(const row of child.rows)await validate(detailForms.get(row),child.entity,row)
  return issues
}

async function showSaveError(error:unknown, submitted:Record<string,any[]>){
  if(!isAxiosError(error)||error.response?.status!==400)throw error
  const body=error.response.data
  const errors=body?.data
  const location=body?.document_location
  const region=location?.region
  const child=children.value.find(child=>child.entity===region)
  const row=location?.row_id!==undefined?child?.rows.find((row:any)=>String(row.id)===String(location.row_id))
    :location?.submitted_index!==undefined?submitted[region]?.[Number(location.submitted_index)]:undefined
  const nested=children.value.filter(child=>errors?.children?.[child.entity])
  const issues=region?fieldIssues(errors?.children?.[region]??errors,region,row)
    :nested.length?nested.flatMap(child=>fieldIssues(errors.children[child.entity],child.entity))
    :fieldIssues(errors)
  await showIssues(issues.length?issues:[{message:body?.msg||error.message}])
}

async function save(){
  if(saving.value)return
  saving.value=true
  const submitted:Record<string,any[]>={}
  try{
    const issues=await validateEditor()
    await showIssues(issues)
    if(issues.length){
      return
    }
    const changes=Object.fromEntries(children.value.map(child=>{
      const rows:any[]=[]
      submitted[child.entity]=rows
      const upsert=child.rows.flatMap((row:any)=>{
        const fields=child.fields.filter((field:any)=>row.id===null?field.is_create:field.is_update)
        const data=row.id!==null&&props.meta.workflow.source_model?changed(row.data,row.original,fields):values(row.data,fields)
        if(child.meta.workflow.order_pricing&&row.data._pricing)data._pricing=row.data._pricing
        if(row.id!==null&&props.meta.workflow.source_model&&!Object.keys(data).length)return []
        rows.push(row)
        return [row.id===null?createValues(child.meta,data,row.entry,row.useDefaults):{...data,id:row.id}]
      })
      return [child.entity,{upsert,delete:child.deleted}]
    }))
    const reply = await api(`/api/system/${props.meta.entity}/${props.row.id}/save_document/`,{method:'POST',localValidationError:true,params:{_foundation:props.context?._foundation},data:{head:props.meta.workflow.source_model?changed(head.value,props.row,headFields.value):values(head.value,headFields.value),children:changes}})
    if (reply.msg?.includes('待补')) ElMessage.warning(reply.msg)
    else ElMessage.success(reply.msg || '表头与全部明细已保存')
    emit('saved')
  }catch(error){
    await showSaveError(error,submitted)
  }finally{saving.value=false}
}
onMounted(async()=>{
  head.value=values(props.row,headFields.value)
  for(const config of props.meta.workflow.children.filter((child:any)=>child.atomic&&account.can(child.entity+':list'))){
    const entry=props.meta.field_display?.entry
    const meta=(await api('/api/meta/'+config.entity+'/',{params:entry?{field_display_entry:entry,field_display_region:config.entity}:undefined})).data
    presentSpecFields(meta,{[config.key]:props.row.id,_entry:config.entry})
    const parentFields=new Set((meta.workflow?.parent_bindings??[]).filter((binding:any)=>binding.relation===config.key).flatMap((binding:any)=>binding.fields.map((field:any)=>field.field)))
    const child={...config,meta,fields:meta.fields.filter((f:any)=>!f.readonly&&(f.is_create||f.is_update)&&!['id',config.key].includes(f.key)&&!parentFields.has(f.key)),rows:[] as any[],deleted:[] as number[]}
    let page=1,more=true
    while(more){const response=await api(`/api/system/${config.entity}/`,{params:{[config.key]:props.row.id,limit:200,page}});child.rows.push(...response.data.map((row:any)=>({id:row.id,entry:row.entry_name,display:row,data:{...values(row,child.fields),pricing_info:row.pricing_info},original:cloneDeep(values(row,child.fields))})));more=response.is_next===true;page++}
    childLayouts.set(child.entity,useFieldDisplay(()=>meta.field_display,()=>account.user.id))
    children.value.push(child)
  }
  ready.value=true
})
</script>
<template>
  <el-skeleton v-if="!ready" animated/>
  <div v-else ref="editor" class="document-editor" :data-field-display-scope="editorScope"><el-alert title="本页修改在点击保存后一次生效。审核或其他业务操作前，请先保存明细。" type="info" :closable="false"/>
    <el-alert v-if="saveIssues.length" class="document-save-issues" type="error" title="单据保存需要修正" :closable="false">
      <ul><li v-for="(issue,index) in saveIssues" :key="index">{{ issue.message }}</li></ul>
    </el-alert>
    <component v-if="meta.field_display" :is="'style'" ref="visibilityStyle" />
    <div v-if="headLayout.enabled.value&&headChoices.fields.some(field=>field.is_query)" class="document-region-heading">
      <h3>单据表头</h3><FieldDisplayPicker :options="()=>headLayout.options(headRegion)" @change="(key,shown)=>changeDisplay('head',key,shown)" @reset="resetDisplay('head')" />
    </div>
    <el-checkbox v-if="meta.workflow.source_model" v-model="useLayout">按业务类型的字段规则编辑</el-checkbox>
    <el-alert v-if="clearsQuantity" type="warning" :closable="false" :title="head.old_process_id+' 在当前工位不计产，保存后本次产量将清零'"/>
    <el-form ref="headForm" :model="head" label-width="150px">
      <el-form-item v-for="field in headFields" :key="field.key" :prop="field.key"
        data-field-region="head" :data-field-key="field.key" :label="input(meta,field,row.entry_name,head).title" :rules="rules(meta,field,row.entry_name,head,row,headRequired(field))">
        <FieldInput v-model="head[field.key]" :field="input(meta,field,row.entry_name,head,{},row)" :disabled="headDisabled(field)"/>
      </el-form-item>
      <el-form-item v-for="field in readMaterial(meta,row,head,row)" :key="field.key" :label="field.title" data-field-region="head" :data-field-key="field.key">
        {{ materialName(row[field.key],row[field.material_origin]) }}
      </el-form-item>
    </el-form>
    <section v-for="child in children" :key="child.entity">
      <div class="document-region-heading"><h3>{{ child.title }}</h3>
        <FieldDisplayPicker v-if="childLayouts.get(child.entity)?.enabled.value&&childChoices[child.entity].fields.some((field:any)=>field.is_query)"
          :options="()=>childLayouts.get(child.entity)!.options(childRegions[child.entity])"
          @change="(key,shown)=>changeDisplay(child.entity,key,shown)" @reset="resetDisplay(child.entity)" />
      </div>
      <el-button v-if="account.can(child.entity+':add')" @click="add(child)">添加明细</el-button>
      <div class="detail-row" v-for="(detail,index) in child.rows" :key="detail.id??detail.draftKey">
        <div class="detail-index">明细 {{ Number(index) + 1 }}</div>
        <el-form :ref="(form:unknown)=>setDetailForm(detail,form)" :model="detail" label-width="140px">
        <el-form-item v-if="child.meta.workflow.purchase_pricing" label="采购单价">
          <span>{{ (detail.preview||detail.display).price ?? (detail.preview ? '暂无匹配价格' : detail.display.old_price ?? '暂无匹配价格') }}</span>
          <el-button text @click="previewPurchase(child,detail)">预览取价</el-button>
        </el-form-item>
        <el-form-item v-if="child.meta.workflow.purchase_pricing" label="采购金额">
          {{ detail.preview ? detail.preview.amount ?? '—' : detail.display.old_amount ?? '—' }}
        </el-form-item>
        <el-form-item v-if="child.meta.workflow.order_pricing" label="染整报价" class="pricing-form-item"><OrderPriceChooser v-model="detail.data._pricing" :row="{...detail.data,id:detail.id,source_parent_1:row.id}" :order="{id:row.id,...head}"/></el-form-item>
        <el-form-item v-if="detail.id===null&&entryChoices(child.meta).length" :data-field-region="child.entity" data-field-key="entry" :data-field-row="index" label="明细业务类型" prop="entry" :rules="[{required:true,message:'请选择本行业务类型'}]"><el-select v-model="detail.entry" filterable><el-option v-for="entry in entryChoices(child.meta)" :key="entry.value" :label="entry.label+' · '+entry.value" :value="entry.value"/></el-select></el-form-item>
        <el-form-item v-if="detail.id===null&&entryChoices(child.meta).length" label="使用表单默认值"><el-switch v-model="detail.useDefaults"/></el-form-item>
        <el-form-item v-for="field in child.fields" :key="field.key" :prop="'data.'+field.key"
          :data-field-region="child.entity" :data-field-key="field.key" :data-field-row="index"
          :label="input(child.meta,field,detail.entry,detail.data,parentContext).title" :rules="rules(child.meta,field,detail.entry,detail.data,detail.id===null?undefined:detail.original,detailRequired(child,detail,field))">
          <FieldInput v-model="detail.data[field.key]" :field="input(child.meta,field,detail.entry,detail.data,parentContext,detail.display)" :disabled="detailDisabled(child,detail,field)"/>
        </el-form-item>
        <el-form-item v-for="field in readMaterial(child.meta,detail.display,detail.data,detail.original)" :key="field.key" :label="field.title"
          :data-field-region="child.entity" :data-field-key="field.key" :data-field-row="index">
          {{ materialName(detail.display[field.key],detail.display[field.material_origin]) }}
        </el-form-item>
      </el-form><el-button type="danger" v-if="detail.id===null||account.can(child.entity+':delete')" @click="remove(child,index)">移除此行</el-button></div>
    </section>
    <footer class="document-actions">
      <el-button type="primary" :loading="saving" @click="save">保存表头与明细</el-button>
    </footer>
  </div>
</template>
<style scoped>
.document-editor {
  display: flex;
  flex-direction: column;
  gap: 16px;
}
.document-region-heading {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 12px;
  margin-bottom: 8px;
}
.document-region-heading h3 {
  margin: 0;
  font-size: 16px;
}
.detail-row, .document-editor > .el-form {
  border: 1px solid var(--dye-cloth-line);
  background: var(--dye-surface);
  border-radius: var(--dye-radius);
  padding: 16px;
}
.detail-row {
  margin-top: 12px;
}
.detail-index {
  color: var(--dye-selected-text);
  font-weight: 600;
  background: var(--dye-selected-bg);
  margin: -16px -16px 16px;
  padding: 9px 16px;
  border-radius: var(--dye-radius) var(--dye-radius) 0 0;
}
.el-form {
  display: grid;
  grid-template-columns: repeat(2,minmax(0,1fr));
  gap: 0 20px;
}
.pricing-form-item {
  grid-column: 1/-1;
}
.el-form-item, .document-save-issues {
  scroll-margin-block: 20px 84px;
}
.document-actions {
  position: sticky;
  bottom: 0;
  z-index: 4;
  background: var(--dye-surface);
  border-top: 1px solid var(--dye-cloth-line);
  padding-block: 12px;
  text-align: right;
}
@media (max-width:800px) {
  .el-form {
    grid-template-columns: 1fr;
  }
  .document-actions {
    position: static;
  }
}
</style>
