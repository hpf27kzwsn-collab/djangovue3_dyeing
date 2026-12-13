<script setup lang="ts">
import {computed,ref,watch,onBeforeUnmount,nextTick} from 'vue'
import {ElMessage} from 'element-plus'
import {api} from '../../api'

const props=defineProps<{title:string;path:string;params?:Record<string,any>;kind?:string;disabled?:boolean;
  caption?:string;multi?:boolean;allocations?:any[];reserved?:any[];amount?:string|number;refund?:boolean;limit?:number;
  selected?:any;clearable?:boolean;context?:string;prepay?:boolean}>()
const emit=defineEmits(['select','update:allocations','clear'])
const visible=ref(false),loading=ref(false),failed=ref(false),more=ref(false),onlySelected=ref(false)
const rows=ref<any[]>([]),chosen=ref<any[]>([]),single=ref<any>(),page=ref(1),total=ref(0)
const size=computed(()=>props.limit||50)
const aux=computed(()=>props.kind==='aux'), blue=computed(()=>props.kind==='blue')
const qty=computed(()=>['inventory','invoice-sale','invoice-purchase','stock'].includes(props.kind||''))
const loan=computed(()=>props.kind==='loan')
const financial=computed(()=>!aux.value&&!blue.value&&!loan.value)
const advance=computed(()=>props.kind?.endsWith('-advance'))
const query=ref(''),sort=ref(''),openOnly=ref(true)
const fresh=()=>({date_from:'',date_to:'',amount_kind:'available',min:'',max:'',source_kind:'',status:'',unit:''})
const draft=ref(fresh()),filters=ref(fresh())
const payableTypes=[['invoice','采购发票'],['outwork','外协'],['semi-outwork','半成品外协']]
const statusNames:Record<string,string>={draft:'草稿',audited:'已审核',posted:'已过账',confirmed:'已确认',pending:'待匹配'}
let ticket=0,control:AbortController|undefined,timer:ReturnType<typeof setTimeout>|undefined
let trigger:HTMLElement|null=null
function cancel(){
  ++ticket; clearTimeout(timer);control?.abort();loading.value=false
}
onBeforeUnmount(cancel)
watch(()=>JSON.stringify([props.path,props.params,props.kind,props.disabled]),()=>{cancel();visible.value=false})
function restore(){nextTick(()=>trigger?.focus())}
function close(){cancel();visible.value=false}
function description(r:any){
  return [...new Set([r.partner_name,r.rule,r.invoice_code&&'发票代码 '+r.invoice_code,r.number,r.reference&&'参考号 '+r.reference,
    r.source&&'来源 '+r.source,r.receipt_no&&'收货 '+r.receipt_no,...(r.invoice_nos||[]).map((n:string)=>'发票 '+n),
    r.line_no && '行 '+r.line_no,r.job&&'工卡 '+r.job,r.material_name,r.material_code,r.title,r.name,r.code,r.measure,r.voucher_date||r.invoice_date].filter(Boolean))].join(' · ')
}
function usable(r:any){
  const reserved=(props.reserved||[]).reduce((sum,x)=>x.match===r.id?sum+cents(x.amount):sum,0n)
  const value=cents(r.open_amount)-reserved
  return reserved?format(value>0n?value:0n):r.open_amount
}
function normalize(r:any){
  return {...r,label:description(r)||r.label||'无原单摘要',amount:undefined}
}
let verifyHidden=false
function syncSelected(records:any[], complete=false){
  const latest=new Map(records.map(r=>[r.id,r]))
  for(const a of chosen.value){
    const match=latest.get(a.match)
    if(match)Object.assign(a,{...match,amount:a.amount})
    else if(complete)Object.assign(a,{selectable:false,open_amount:'0.00'})
  }
}
async function verify(seq:number){
  if(!chosen.value.length)return true
  const ids=chosen.value.map(r=>r.match).join(',')
  const result=await api<any>(props.path,{signal:control?.signal,params:{
    ...props.params,page:1,limit:50,picker:1,selected_ids:ids,open_only:false
  }})
  if(seq!==ticket)return false
  const records=(result.data.targets??result.data).map(normalize)
  syncSelected(records,true)
  const selected=new Map(chosen.value.map(r=>[r.match,r]))
  rows.value=rows.value.map(r=>selected.get(r.id)??r)
  verifyHidden=false
  return true
}
function open(term=''){
  if(props.disabled||visible.value)return
  trigger=document.activeElement as HTMLElement
  query.value=term;sort.value='';more.value=false;openOnly.value=true;onlySelected.value=false
  draft.value=fresh();filters.value=fresh();single.value=undefined
  verifyHidden=true
  chosen.value=(props.allocations||[]).map(r=>({...r}))
  visible.value=true;rows.value=[];total.value=0;load()
}
defineExpose({open})
async function load(n=1){
  cancel()
  if(!visible.value)return
  onlySelected.value=false;failed.value=false;loading.value=true
  const seq=ticket
  single.value=undefined
  control=new AbortController()
  const f=filters.value, prefix=qty.value?'quantity':'amount'
  const params:any={...props.params,page:n,limit:size.value,picker:1,search:query.value.trim()||undefined,
    sort:sort.value||undefined,open_only:financial.value?openOnly.value:undefined,
    date_from:f.date_from||undefined,date_to:f.date_to||undefined,amount_kind:f.amount_kind,
    source_kind:f.source_kind||undefined,status:f.status||undefined,unit:f.unit||undefined,
    [prefix+'_min']:f.min||undefined,[prefix+'_max']:f.max||undefined}
  try {
    const result=await api<any>(props.path,{params,signal:control.signal})
    if(ticket!==seq)return
    const body=result.data
    const list=body?.targets??body?.items??body?.rows??body
    rows.value=list.map(normalize)
    total.value=body.targets_total??body.total??result.total??list.length
    syncSelected(rows.value)
    if(verifyHidden && chosen.value.some(a=>!pickInPage(a.match))){
      if(!await verify(seq))return
    }
    verifyHidden=false
    if(!props.multi)single.value=pickInPage(props.selected?.id)
    if(chosen.value.some(a=>!available(a)||cents(a.amount)>cents(usable(a))))onlySelected.value=true
    page.value=n
  } catch {
    if(ticket===seq){failed.value=true;rows.value=[];total.value=0}
  } finally {if(ticket===seq)loading.value=false}
}
function search(){filters.value={...draft.value}; load()}
function debounce(){
  cancel();loading.value=true;onlySelected.value=false
  timer=setTimeout(search,300)
}
function reset(){query.value='';draft.value=fresh();sort.value='';openOnly.value=true;search()}
function pickInPage(id:number){return rows.value.find(r=>r.id===id)}
function pick(row:any){return chosen.value.find(x=>x.match===row.id)}
function toggle(row:any){
  if(pick(row))chosen.value=chosen.value.filter(x=>x.match!==row.id)
  else if(available(row)){
    if(chosen.value.length>=50)return ElMessage.warning('一次最多分配 50 笔')
    chosen.value.push({...row,match:row.id,amount:''})
  }
}
function available(row:any){return row.selectable!==false && (!financial.value||Number(row.open_quantity??usable(row))>0)}
function cents(value:any){
  const str=String(value??'')
  if(!/^\d{1,16}(\.\d{1,2})?$/.test(str))return 0n
  const [a,b='']=str.split('.')
  return BigInt(a)*100n+BigInt(b.padEnd(2,'0'))
}
function format(v:bigint){return (v<0n?'-':'')+String((v<0n?-v:v)/100n)+'.'+String((v<0n?-v:v)%100n).padStart(2,'0')}
const sum=computed(()=>chosen.value.reduce((s:bigint,r:any)=>s+cents(r.amount),0n))
const left=computed(()=>cents(props.amount)-sum.value)
async function confirm(){
  if(!visible.value||loading.value||failed.value||props.disabled)return
  if(props.multi){
    const invalid=()=>chosen.value.find(x=>!available(x)||!cents(x.amount)||cents(x.amount)>cents(usable(x)))
    const bad=invalid()
    if(bad){onlySelected.value=true;return ElMessage.warning('请核对本次金额和可用余额：'+bad.label)}
    if(props.amount!=null && (left.value<0n || (props.refund&&left.value!==0n)))return ElMessage.warning(props.refund?'退款请完整分配':'分配超过本次可用金额')
    const seq=ticket
    loading.value=true
    try{
      if(!await verify(seq))return
      const changed=invalid()
      if(changed){
        onlySelected.value=true
        return ElMessage.warning('可用余额已变化，请核对或移除：'+changed.label)
      }
      emit('update:allocations',chosen.value.map(x=>({...x})))
    }catch{
      if(seq===ticket){failed.value=true;verifyHidden=true}
      return
    }finally{if(seq===ticket)loading.value=false}
  }else{
    if(!single.value||!available(single.value))return ElMessage.warning('请选择有效明细')
    emit('select',single.value)
  }
  close()
}
</script>

<template>
  <slot :open="open">
    <el-button :disabled="disabled" type="primary" plain @click="open()">{{title}}</el-button>
    <span v-if="selected" class="short">{{selected.label}}</span>
    <el-button v-if="clearable && selected" :disabled="disabled" link @click="emit('clear')">清空</el-button>
  </slot>
  <div v-if="multi && allocations?.length" class="allocated">
    <div v-for="a in allocations" :key="a.match">{{a.label}}　可用 {{usable(a)}}　<strong>本次 {{a.amount}}</strong></div>
  </div>
  <el-dialog v-model="visible" append-to-body :title="title" width="min(1120px,96vw)" align-center
    :close-on-click-modal="false" destroy-on-close @close="cancel" @closed="restore">
    <div class="pick" @keydown.enter.stop>
      <p v-if="context||amount">{{context}}　<span v-if="amount">{{prepay?'可转抵':'本次金额'}} {{amount}}</span></p>
      <div class="tools">
        <el-input v-model="query" clearable :placeholder="aux?'编码或名称':loan?'单号或事由':blue?'发票代码、号码或往来单位':'单号、品名、编码或工卡'"
          @input="debounce" @keydown.enter.stop="!$event.isComposing && ($event.preventDefault(),search())"/>
        <el-button type="primary" @click="search">查询</el-button><el-button @click="reset">重置</el-button>
        <el-button v-if="!aux" text @click="more=!more">{{more?'收起筛选':'更多筛选'}}</el-button>
        <el-checkbox v-if="financial&&kind!=='stock'" v-model="openOnly" @change="search">{{qty?'仅看可匹配':'仅看可核销'}}</el-checkbox>
        <el-select v-if="!loan" v-model="sort" placeholder="默认排序" clearable @change="search">
          <el-option :value="aux?'name':'-date'" :label="aux?'名称升序':'日期从新到旧'"/>
          <el-option :value="aux?'-name':'date'" :label="aux?'名称降序':'日期从旧到新'"/>
          <el-option v-if="financial" value="-available" :label="qty?'余量从高到低':'余额从高到低'"/>
        </el-select>
      </div>
      <div v-if="more" class="tools">
        <span>{{blue?'开票日期':loan?'借款日期':kind==='stock'?'收货日期':'凭证日期'}}</span>
        <el-date-picker v-model="draft.date_from" type="date" value-format="YYYY-MM-DD" placeholder="起日"/>
        <el-date-picker v-model="draft.date_to" type="date" value-format="YYYY-MM-DD" placeholder="止日"/>
        <el-select v-if="kind==='payable'" v-model="draft.source_kind" clearable placeholder="来源类型">
          <el-option v-for="[k,label] in payableTypes" :key="k" :label="label" :value="k"/>
        </el-select>
        <el-select v-if="financial&&kind!=='stock'" v-model="draft.status" clearable placeholder="凭证状态">
          <el-option v-for="k in ['draft','audited','posted']" :key="k" :label="statusNames[k]" :value="k"/>
        </el-select>
        <el-select v-if="financial&&!qty" v-model="draft.amount_kind">
          <el-option label="可核余额" value="available"/><el-option label="原金额" value="original"/>
          <el-option v-if="advance" label="预收预付额" value="advance"/>
        </el-select>
        <template v-if="!loan">
          <span v-if="qty||blue">{{qty?'可匹配量':'票面净额'}}</span>
          <el-input v-model="draft.min" placeholder="最低值"/><el-input v-model="draft.max" placeholder="最高值"/>
          <el-input v-if="qty" v-model="draft.unit" placeholder="计量单位"/>
        </template>
        <el-button type="primary" @click="search">应用筛选</el-button>
      </div>
      <el-alert v-if="failed" title="加载失败，请重新查询" type="error" :closable="false"/>
      <el-alert v-if="multi&&chosen.some(a=>!available(a)||cents(a.amount)>cents(usable(a)))" type="warning"
        :closable="false" title="部分已选明细已不可用或超过余额，请在已选中核对或取消勾选。"/>
      <el-table v-loading="loading" :data="onlySelected?chosen:rows" border max-height="45vh" row-key="id"
        empty-text="没有符合条件的记录" @row-click="(r:any)=>{if(!multi&&available(r))single=r}">
        <el-table-column width="62" label="选择" align="center" fixed="left">
          <template #default="{row}">
            <el-checkbox v-if="multi" :aria-label="row.label" :model-value="!!pick(row)" :disabled="loading||(!available(row)&&!pick(row))" @change="toggle(row)"/>
            <el-radio v-else :aria-label="row.label" :model-value="single?.id" :value="row.id" :disabled="!available(row)" @change="single=row"><span/></el-radio>
          </template>
        </el-table-column>
        <template v-if="aux">
          <el-table-column prop="code" label="编码"/><el-table-column prop="name" label="名称"/>
          <el-table-column v-if="rows.some(r=>r.short_name)" prop="short_name" label="简称"/>
          <el-table-column v-if="rows.some(r=>r.full_name)" prop="full_name" label="全称"/>
          <el-table-column v-if="rows.some(r=>r.source_archive)" prop="source_archive" label="档案"/>
        </template>
        <template v-else>
          <el-table-column min-width="245" label="来源与明细"><template #default="{row}">{{row.label}}
            <strong v-if="!available(row)">（不可选）</strong></template></el-table-column>
          <el-table-column v-if="financial&&kind!=='stock'" label="状态" width="92"><template #default="{row}">{{statusNames[row.status]||row.status||'—'}}</template></el-table-column>
          <el-table-column v-if="!loan" :prop="qty?'quantity':blue?'net':'original_amount'" :label="qty?'原数量':blue?'票面净额':'原金额'" align="right" width="120"/>
          <el-table-column v-if="advance" prop="advance_amount" label="原预收预付" align="right" width="120"/>
          <el-table-column :label="qty?'可匹配量':blue?'可冲净额':loan?'可冲额':'可核余额'" width="135" align="right">
            <template #default="{row}">{{row.open_quantity??usable(row)??row.balance}}{{qty?row.unit:''}}</template>
          </el-table-column>
          <el-table-column v-if="blue" prop="remaining_tax" label="可冲税额" align="right" width="118"/>
          <el-table-column v-if="multi" label="本次核销" width="124" fixed="right"><template #default="{row}">
            <el-input v-if="pick(row)" :disabled="!available(row)||loading" :aria-label="row.label+' 本次核销'" :model-value="pick(row).amount" inputmode="decimal" placeholder="填写金额" @input="(v:string)=>pick(row).amount=v"/>
          </template></el-table-column>
        </template>
      </el-table>
      <div class="tools foot">
        <el-pagination v-if="!onlySelected" small layout="total,prev,pager,next" :pager-count="5" :total="total" :page-size="size" :current-page="page" @current-change="load"/>
        <template v-if="multi">
          <el-button :disabled="loading" @click="onlySelected=!onlySelected">{{onlySelected?'返回候选':'查看已选'}} ({{chosen.length}})</el-button>
          <strong>本次 {{format(sum)}}　{{prepay?'剩余可抵':'未分配'}} {{format(left)}}</strong>
        </template>
        <el-button @click="close">取消</el-button><el-button type="primary" :disabled="loading||failed" @click="confirm">确认选择</el-button>
      </div>
    </div>
  </el-dialog>
</template>
<style scoped>
.pick{display:grid;gap:12px;max-height:76vh;overflow:auto;grid-template-columns:minmax(0,1fr)}
.tools{display:flex;gap:8px;align-items:center;flex-wrap:wrap}
.tools :deep(.el-button){margin:0}
.tools :deep(.el-input),.tools :deep(.el-select){width:144px}
.tools :deep(.el-input:first-child){flex:1;min-width:205px}
.foot{justify-content:flex-end}
.foot :deep(.el-pagination){margin-right:auto}
.short,.allocated{display:block;font-size:13px;line-height:1.6;white-space:normal;overflow-wrap:anywhere}
.allocated{width:100%;margin:6px 0}
.allocated div{padding:6px;border-bottom:1px solid var(--el-border-color-lighter)}
@media(max-width:600px){
  .pick{gap:8px;max-height:78dvh}
  .foot{position:sticky;bottom:0;z-index:5;background:var(--el-bg-color);padding-block:6px}
  .foot :deep(.el-pagination){max-width:100%;overflow:auto}
  .tools :deep(.el-input:first-child){flex-basis:100%}
}
</style>
