<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { api, requestUuid } from '../../api'
import { useAccount } from '../../store'

const props = defineProps<{period:number; word?:number; status:any}>()
const emit = defineEmits(['refresh','inventory'])
const session = useAccount()
const can = (key:string) => session.can('finance_period_end:' + key)
const root = '/api/plugins/finance/period-end/'
const kind = ref('sources'), page = ref(1), busy = ref(false), info = ref<any>()
const check = ref<any>(), preview = ref<any>(), result = ref<any>(), groups = ref<string[]>([])
const voucherWarnings = ref<string[]>([])
const reason = ref(''), accepted = ref(false), dialog = ref(''), form = ref<any>({})
const run = computed(() => info.value?.run)
const confirmed = computed(() => run.value?.status === 'confirmed')
const editable = computed(() => !props.status.is_closed && !confirmed.value)
const stages:Record<string,string> = {stuff:'染化料',article:'机物料',gray:'坯料',semi:'半成品',product:'成品'}
const names:Record<string,string> = {purchase:'采购',purchase_return:'采购退回',issue:'领料',issue_return:'退料',
  complete:'完工',processing:'来料加工成本',sale:'直销',dispatch:'发出商品',sign:'签收',sale_return:'实退',transfer_in:'调入',
  transfer_out:'调出',gain:'盘盈',loss:'盘亏',pending:'待核实',external:'客供',opening:'存货期初',
  expense:'已入账费用',wip_open:'在制期初',adjust:'调整',settle:'暂估到票结算',dispatch_open:'原发出结存'}
const sections = {sources:'收发与补价',lines:'计价明细',closing:'结存和在制',warnings:'异常',pending:'待制证',
  events:'签收与实退',adjustments:'补差记录',incomplete:'业务待补'}
const fields:Record<string,string> = {unit:'单位',supplier:'供应商编码',customer:'客户编码',job:'工卡',department:'部门',
  lot:'批号',origin:'原入库明细号',transfer:'调拨配对号',amount:'金额',estimate:'暂估单价',prior_line:'跨期原成本行',
  weight:'分配权重',completion_amount:'完工转出额',evidence:'依据'}
const editableKinds = computed(() => {
  const choices = form.value.source.direction === 'In'
    ? ['purchase','complete','transfer_in'] : ['issue','sale','dispatch','transfer_out']
  return [...choices,'purchase_return','issue_return','sale_return','gain','loss','external','pending']
})
const visibleFields = computed(() => {
  const f = form.value
  const action = f.values.kind || f.source.kind
  const keys = ['amount','evidence']
  if (f.ledger) {
    keys.push('unit','lot','job','department')
    if (action.startsWith('purchase')) keys.push('supplier','estimate')
    if (['sale','dispatch','sale_return','external'].includes(action)) keys.push('customer')
    if (action.startsWith('transfer')) keys.push('transfer')
    if (action.endsWith('_return')) keys.push('prior_line')
    if (action==='complete') keys.push('weight','completion_amount')
    if (f.source.direction==='Out' || action.endsWith('_return')) keys.push('origin')
  }
  return Object.fromEntries(Object.entries(fields).filter(([key]) => keys.includes(key) || key in f.values))
})
const candidates=ref<Record<string,any[]>>({})
const searches:Record<string,number>={}
async function lookup(target:string,search='') {
  const token=searches[target]=(searches[target] || 0)+1
  const f=form.value
  if (['reversal','semi','product'].includes(target) && !f.original || target==='sign' && !f.stock_source) return
  const {data}=await api(root+'cost-lines/',{params:{period:props.period,kind:'options',target,search,
    original:f.original,stock_source:f.stock_source,material:f.source?.material}})
  if (f===form.value && token===searches[target]) candidates.value[target]=data
}
function chooseShipment() {
  const f=form.value
  f.version=candidates.value.dispatch?.find(v=>v.id===f.stock_source)?.version
  f.original=f.return_source=undefined
  candidates.value.sign=[]
}
const expanded=ref(new Set<string>())
const categories=computed(()=>{
  const byTitle=new Map<string,any[]>()
  for (const g of preview.value?.groups || []) {
    if (!byTitle.has(g.title)) byTitle.set(g.title,[])
    byTitle.get(g.title)!.push(g)
  }
  const selected=new Set(groups.value)
  return Array.from(byTitle,([title,items])=>({title,items,selected:items.filter(g=>selected.has(g.key)).length,
    amount:(items.reduce((sum,g)=>sum+Math.round(Number(g.debit)*100),0)/100).toFixed(2)}))
})
const chosen=computed(()=>{
  const selected=new Set(groups.value)
  const source=(preview.value?.groups??[]).filter((g:any)=>selected.has(g.key))
  return {drafts:new Set(source.map((g:any)=>g.bundle)).size, lines:source.reduce((n:number,g:any)=>n+g.rows.length,0)}
})
function generateSelected() {
  const selected = new Set(groups.value)
  const active = categories.value.filter(c=>c.selected)
  const exclude = active.flatMap(c=>c.items.filter(g=>!selected.has(g.key)).map(g=>g.key))
  return post('cost-generate',{categories:active.map(c=>c.title),exclude,count:selected.size,
    digest:preview.value.digest},'按选定分组生成只读草稿？')
}
function selectCategory(items:any[],enabled:boolean) {
  const selected=new Set(groups.value)
  for (const g of items) enabled ? selected.add(g.key) : selected.delete(g.key)
  groups.value=[...selected]
}
function summary(rows:any[]) {
  const reasons=new Map<string,Set<string>>()
  for (const [i,row] of rows.entries()) {
    if (!reasons.has(row.message)) reasons.set(row.message,new Set())
    reasons.get(row.message)!.add(row.source ?? row.line ?? row.key ?? i)
  }
  return Array.from(reasons,([message,ids])=>({message,count:ids.size}))
}
const notices=computed(()=>summary(check.value?.warnings || []))
async function trial() {
  if (!props.status.inventory_closed) {
    let reason
    try { reason=(await ElMessageBox.prompt('确认库存截止并试算，请填写截止依据','库存截止')).value }
    catch { return }
    if (!alive || busy.value) return
    busy.value=true
    try { await api(root+'inventory/',{method:'POST',data:{period:props.period,closed:true,reason}}) }
    finally { busy.value=false; emit('refresh') }
  }
  await post('cost-trial')
}
const reasonRequired = computed(() => check.value?.warnings.length && !(accepted.value && reason.value.trim()))
let request = 0, alive = true
onBeforeUnmount(() => { alive = false })
onMounted(() => load())
function clear() {
  preview.value = check.value = result.value = undefined
  groups.value = []
  accepted.value = false
}
async function load(reset=false) {
  if (reset) page.value=1
  const ticket = ++request
  const {data} = await api(root+'cost-lines/',{params:{period:props.period,kind:kind.value,page:page.value}})
  if (!alive || ticket !== request) return
  if (run.value?.id !== data.run?.id || run.value?.status !== data.run?.status) clear()
  info.value = data
}
function open(name:string,row?:any) {
  candidates.value={}
  const f = {...row?.facts,...row?.inputs,...row?.basis}
  form.value = {id:row?.id,ledger:row?.ledger,version:row?.version,values:{...row?.inputs,evidence:''},reference:'',
    manual:{kind:'expense'},action:'sign',stock_source:row?.id,source:f,suggestion:row?.suggested_price,
    control_level:info.value.control_level, enabled:true,method:{stuff:'monthly',article:'monthly',
      gray:'batch',semi:'batch',product:'monthly', ...info.value.settings.methods},
    settings:JSON.stringify({...info.value.settings,methods:undefined},null,2),distribution:{}}
  delete form.value.values.operator
  if (name==='补配原批') form.value.request_id=requestUuid()
  if (name==='签收或退回' && row) candidates.value.dispatch=[{id:row.id,label:[f.series,f.detail,f.material].filter(Boolean).join(' · ')}]
  dialog.value = name
}
async function submit() {
  const f=form.value
  if (dialog.value==='补配原批') {
    if (!f.origin || !f.quantity || !f.reason) return ElMessage.warning('请选择原批，填写数量和依据')
    await post('cost-inputs',{allocation:{line:f.id,origin:f.origin,quantity:f.quantity,reason:f.reason,request_id:f.request_id}})
  } else if (dialog.value==='配置') {
    let settings
    try { settings = JSON.parse(f.settings) } catch { return ElMessage.error('请检查配置格式') }
    await post('cost-config',{control_level:f.control_level,enabled:f.enabled,settings:{...settings,methods:f.method}},
      '确认从所选期间月初生效？请先核对期初、历史凭证与未清业务。')
  } else if (dialog.value==='补录依据') {
    await post('cost-inputs',{rows:[{id:f.id,version:f.version,values:f.values}]})
  } else if (dialog.value==='期初或费用') {
    await post('cost-inputs',{reference:f.reference,manual:f.manual})
  } else if (dialog.value==='签收或退回') {
    const {action,stock_source,version,reference,day,quantity,original,return_source,net,tax,billing_quantity,billing_unit}=f
    if (!stock_source || !version) return ElMessage.warning('请选择原发货单')
    if (['return','sold'].includes(action) && !return_source) return ElMessage.warning('请选择实退行')
    if (action==='sold' && !original) return ElMessage.warning('请选择原签收')
    await post('dispatch',{action,stock_source,version,reference,day,quantity,original,return_source,net,tax,billing_quantity,billing_unit},
      net ? '同时生成独立收入草稿？' : '登记此事件？')
  } else if (dialog.value==='撤销确认') {
    await post('cost-unconfirm',{reason:f.reason},'确认撤销此版本？')
  } else {
    const {original,amount,reference,reason,reversal,invoice}=f
    const distribution:Record<string,string>={}
    for (const [key,val] of Object.entries(f.distribution)) if (val!=='' && val!=null) distribution[key]=String(val)
    for (const key of ['semi','product']) {
      if (f[key+'Cost'] && !f[key+'Line']) return ElMessage.warning('请先选择'+stages[key]+'原成本行')
      if (f[key+'Cost']) distribution['inventory:'+f[key+'Line']]=f[key+'Cost']
    }
    if (!original || !Object.keys(distribution).length) return ElMessage.warning('请选择原成本行和分配去向')
    await post('cost-adjust',{original,amount,reference,reason,distribution,reversal,invoice},'确认此笔开放期调整及分配依据？')
  }
}
async function post(action:string, payload:any={}, prompt='') {
  if (busy.value) return
  if (prompt) {
    try { await ElMessageBox.confirm(prompt,'操作确认') } catch { return }
  }
  if (!alive || busy.value) return
  busy.value=true
  try {
    const {data}=await api(root+action+'/',{method:'POST',data:{period:props.period,voucher_word:props.word,
      run:run.value?.id,...payload}})
    if (!alive) return
    clear()
    dialog.value=''
    if (action==='checks') check.value=data
    else if (action==='cost-preview') preview.value=data
    else if (['cost-config','close'].includes(action)) { ElMessage.success('已完成'); emit('refresh') }
    else {
      if (action==='cost-generate') result.value=data
      else ElMessage.success(action==='cost-confirm' ? '计价已确认，尚未生成草稿' : '已处理')
      if (action==='cost-trial') {
        kind.value='lines'
        voucherWarnings.value=data.voucher_warnings
      }
      await load(true)
      if (action==='cost-confirm' && can('cost-preview') && alive) {
        preview.value=(await api(root+'cost-preview/',{method:'POST',data:{period:props.period,run:data.id}})).data
      }
    }
  } catch (error:any) {
    if (error.response?.status===400 && !dialog.value) {
      clear()
      await load()
      if (action==='close') check.value=(await api(root+'checks/',{method:'POST',data:{period:props.period}})).data
    }
    if (action==='cost-generate' && !error.response) ElMessage.warning('提交结果未返回，可用本次选项重试，已生成组自动跳过')
    throw error
  } finally { busy.value=false }
}
const fact = (row:any) => ({...row.facts,...row.inputs,...row.basis,...row.dimensions})
</script>

<template>
<section v-if="info" v-loading="busy">
  <div class="bar">
    <b>{{ info.start ? info.start+' 起按月核算' : '当前沿用原流程' }}</b>
    <span v-if="run">第 {{run.version}} 版 · {{confirmed?'已确认':run.status==='trial'?'试算':'已撤销'}} · 覆盖 {{run.coverage}} 行 · {{run.warnings}} 项提示</span>
    <el-button v-if="can('cost-config') && !status.is_closed" @click="open('配置')">切换和计价政策</el-button>
  </div>
  <template v-if="info.start">
    <div v-if="!status.is_closed" class="bar">
      <el-button v-if="can('inventory') && !confirmed && (status.inventory_closed || !can('cost-trial'))" @click="emit('inventory')">{{status.inventory_closed?'解除截止':'库存截止'}}</el-button>
      <template v-if="editable">
        <details v-if="can('cost-inputs')"><summary>期初与收发补录</summary>
          <el-button @click="post('cost-inputs',{sync:true})">读取收发</el-button>
          <el-button @click="open('期初或费用')">登记期初或费用</el-button>
        </details>
        <el-button v-if="can('cost-adjust')" @click="open('开放期补差')">补差</el-button>
        <el-button v-if="can('dispatch')" @click="open('签收或退回')">跨期签收或退回</el-button>
        <el-button v-if="can('cost-trial')" type="primary" :disabled="!status.inventory_closed && !can('inventory')" @click="trial">① {{status.inventory_closed?'整月试算':can('inventory')?'截止并试算':'待有权限人员截止'}}</el-button>
        <el-button v-if="can('cost-confirm')" :disabled="run?.status!=='trial'" @click="post('cost-confirm',{fingerprint:run.fingerprint},'冻结当前计价结果？本次不生成凭证。')">② 确认计价</el-button>
      </template>
      <template v-else>
        <el-button v-if="can('cost-unconfirm')" @click="open('撤销确认')">撤销确认</el-button>
        <el-button v-if="can('cost-preview')" type="primary" @click="post('cost-preview')">③ 预览凭证</el-button>
      </template>
      <el-button v-if="can('checks')" @click="post('checks')">④ 检查并月结</el-button>
    </div>
    <el-alert v-if="run?.status==='trial' && voucherWarnings.length" :closable="false" type="warning"
      :title="'制证前请核对：'+voucherWarnings.join('、')"/>
    <template v-if="check">
      <el-alert v-for="message in check.blocking" :key="message" type="error" :closable="false" :title="message"/>
      <p>确认发生额 {{check.totals.confirmed}}　未过账 {{check.totals.draft}}　已过账 {{check.totals.posted}}　待处理 {{check.totals.pending}} 行</p>
      <p>库存成本 {{check.totals.inventory_cost ?? '待定'}}　库存总账 {{check.totals.inventory_gl}}　差额 {{check.totals.difference ?? '待定'}}</p>
      <p v-for="w in notices" :key="w.message">{{w.message}} · {{w.count}} 项</p>
      <div class="bar" v-if="!check.blocking.length">
        <template v-if="check.warnings.length">
          <el-checkbox v-model="accepted">已核对并接受全部提示</el-checkbox>
          <el-input v-model="reason" placeholder="接受原因及后续安排" style="width:340px"/>
        </template>
        <el-button v-if="can('close')" type="primary" :disabled="!!reasonRequired" @click="post('close',{reason,accepted,digest:check.digest},'确认本期结账？')">月结</el-button>
      </div>
    </template>
    <template v-if="preview">
      <p>已选 {{chosen.lines}} 条来源，预计生成 {{chosen.drafts}} 张，跳过 {{preview.missing.length}} 行。只生成勾选的草稿。</p>
      <div v-for="category in categories" :key="category.title" class="bar">
        <el-checkbox :model-value="category.selected===category.items.length" :indeterminate="!!category.selected && category.selected<category.items.length"
          @change="selectCategory(category.items,!!$event)">{{category.title}} · 已选 {{category.selected}} / {{category.items.length}} 组 · 合计 {{category.amount}} 元</el-checkbox>
        <details @toggle="($event.target as HTMLDetailsElement).open ? expanded.add(category.title) : expanded.delete(category.title)">
          <summary>查看或排除个别组</summary>
          <el-checkbox-group v-if="expanded.has(category.title)" v-model="groups">
            <div v-for="g in category.items" :key="g.key">
              <el-checkbox :value="g.key">{{g.reference || g.title}} · {{g.rows.length}} 行 · 借 {{g.debit}}　贷 {{g.credit}}</el-checkbox>
              <details><summary>来源与分录</summary>{{g.sources.join("、")}}<p v-for="(l,i) in g.lines" :key="i">{{l.code || l.account}}　借 {{l.debit || 0}}　贷 {{l.credit || 0}}　辅助 {{l.aux_items.join('、')}}</p></details>
            </div>
          </el-checkbox-group>
        </details>
      </div>
      <el-button v-if="can('cost-generate')" :disabled="!groups.length || !word" type="primary" @click="generateSelected()">生成 {{chosen.drafts}} 张草稿</el-button>
      <p v-for="m in summary(preview.missing)" :key="m.message">{{m.message}} · 跳过 {{m.count}} 行</p>
    </template>
    <template v-if="result">
      <p>已生成草稿 {{new Set(Object.values(result.drafts)).size}} 张</p>
      <router-link v-if="session.can('finance_vouchers:detail')" to="/finance/vouchers">查看并审核凭证</router-link>
      <p v-for="r in result.failures" :key="r.group">{{r.message}}</p>
    </template>
    <el-radio-group v-model="kind" @change="load(true)">
      <el-radio-button v-for="(title,key) in sections" :key="key" :value="key">{{title}}</el-radio-button>
    </el-radio-group>
    <el-table :data="info.rows" border>
      <el-table-column type="expand"><template #default="{row}">
        <p>{{fact(row).series}} {{fact(row).detail}}　批号 {{fact(row).lot || '—'}}　仓库 {{fact(row).warehouse || '—'}}　{{fact(row).evidence || fact(row).problem}}</p>
        <p v-if="row.unallocated">未分配净量 {{row.quantity}} {{fact(row).unit}}，已计入实际结存</p>
        <p v-if="row.target || fact(row).target">转至 {{fact(row).target}}</p>
      </template></el-table-column>
      <el-table-column prop="id" label="编号" width="88"/>
      <el-table-column label="来源"><template #default="{row}">{{fact(row).series || row.reference || row.event || row.entity || row.source_id || row.source}} {{fact(row).detail}}</template></el-table-column>
      <el-table-column label="业务"><template #default="{row}">{{row.unallocated ? '未分配' : fact(row).assignment ? '原批补配' : fact(row).kind==='wip_transfer' ? '在制转交' : names[row.purpose || fact(row).kind] || row.kind || row.job}}</template></el-table-column>
      <el-table-column label="物料 / 工卡"><template #default="{row}">{{fact(row).material}} {{fact(row).job}}</template></el-table-column>
      <el-table-column align="right" label="数量"><template #default="{row}">{{row.quantity ?? fact(row).quantity}} {{fact(row).unit}}</template></el-table-column>
      <el-table-column align="right" label="金额"><template #default="{row}">{{row.amount ?? (row.basis || row.dimensions ? '待定' : fact(row).amount ?? '—')}}</template></el-table-column>
      <el-table-column v-if="kind==='warnings'||kind==='incomplete'" prop="message" label="提示"/>
      <el-table-column v-if="kind==='pending' && editable && can('cost-inputs')" label="操作"><template #default="{row}">
        <el-button v-if="row.purpose==='pending' && row.basis.method==='lot' && ['issue','sale','loss'].includes(row.basis.kind)" link @click="open('补配原批',row)">补配原批</el-button>
      </template></el-table-column>
      <el-table-column v-if="kind==='sources' && editable" label="操作" width="160"><template #default="{row}">
        <el-button v-if="can('cost-inputs') && row.facts.assignment" link @click="post('cost-inputs',{allocation:{cancel:row.id}},'撤回本次补配？')">撤回补配</el-button>
        <el-button v-else-if="can('cost-inputs') && !['LegacyDispatch','VoucherLine'].includes(row.ledger) && row.facts.kind!=='wip_transfer'" link type="primary" @click="open('补录依据',row)">补录</el-button>
        <el-button v-if="can('dispatch') && ['dispatch','dispatch_open'].includes(fact(row).kind)" link @click="open('签收或退回',row)">签收或退回</el-button>
      </template></el-table-column>
    </el-table>
    <el-pagination v-model:current-page="page" :total="info.count" :page-size="50" layout="total, prev, pager, next" @current-change="load()"/>
    <details v-if="status.is_closed && run"><summary>封存的月结记录</summary><pre>{{JSON.stringify(run.closing,null,2)}}</pre></details>
  </template>
  <el-dialog  :model-value="!!dialog" @close="dialog=''" :title="dialog" width="min(620px,94vw)">
    <el-form label-width="136px">
      <template v-if="dialog==='补配原批'">
        <el-form-item label="入库原批"><el-select v-model="form.origin" clearable filterable remote :remote-method="(q:string)=>lookup('origin',q)" @visible-change="$event && lookup('origin')" placeholder="请选择或搜索原单" >
              <el-option v-for="r in candidates['origin']" :key="r.id" :value="r.id" :label="r.label"/>
            </el-select></el-form-item>
        <el-form-item label="补配数量"><el-input v-model="form.quantity"/></el-form-item>
        <el-form-item label="依据"><el-input v-model="form.reason"/></el-form-item>
      </template>
      <template v-else-if="dialog==='配置'">
        <el-form-item label="启用"><el-switch v-model="form.enabled"/></el-form-item>
        <el-form-item label="库存控制"><el-select v-model="form.control_level"><el-option v-for="[v,t] in [['warn','提示放行'],['off','不限制'],['strict','严格']]" :key="v" :label="t" :value="v"/></el-select></el-form-item>
        <p>同批两笔各 100 kg，单价 10 元和 14 元。指定第一笔领 50 kg，原批法为 500 元，批号月均为 600 元。单项政策优先。</p>
        <el-form-item v-for="(name,key) in stages" :key="key" :label="name"><el-select v-model="form.method[key]">
          <el-option label="物料月均" value="monthly"/><el-option label="批号月均" value="batch"/><el-option label="指定原批" value="lot"/>
        </el-select></el-form-item>
        <el-form-item label="高级配置 JSON"><el-input type="textarea" :rows="4" v-model="form.settings"/></el-form-item>
      </template>
      <template v-else-if="dialog==='补录依据'">
        <p>保留仓库原始数量，补充本月核算资料。截止日采购参考价 {{form.suggestion ?? '暂无'}}</p>
        <el-form-item v-if="form.ledger" label="业务"><el-select clearable v-model="form.values.kind" :placeholder="names[form.source.kind]"><el-option v-for="k in editableKinds" :key="k" :value="k" :label="names[k]"/></el-select></el-form-item>
        <el-form-item v-if="form.ledger" label="货权"><el-select clearable v-model="form.values.owner" :placeholder="form.source.owner"><el-option value="own" label="自有"/><el-option value="customer" label="客供"/></el-select></el-form-item>
        <el-form-item v-for="(name,key) in visibleFields" :key="key" :label="name"><template v-if="key==='prior_line'"><el-select v-model="form.values.prior_line" clearable filterable remote :remote-method="(q:string)=>lookup('prior_line',q)" @visible-change="$event && lookup('prior_line')" placeholder="请选择或搜索原单" >
              <el-option v-for="r in candidates['prior_line']" :key="r.id" :value="r.id" :label="r.label"/>
            </el-select></template><el-input v-else v-model="form.values[key]" :placeholder="String(form.source[key] ?? '')"/></el-form-item>
      </template>
      <el-form-item v-else-if="dialog==='撤销确认'" label="原因"><el-input v-model="form.reason"/></el-form-item>
      <template v-else-if="dialog">
        <el-form-item label="事件号"><el-input v-model="form.reference"/></el-form-item>
        <template v-if="dialog==='期初或费用'">
          <el-form-item label="类别"><el-select v-model="form.manual.kind"><el-option v-for="k in ['expense','opening','wip_open']" :key="k" :value="k" :label="names[k]"/></el-select></el-form-item>
          <template v-if="form.manual.kind==='opening'">
            <el-form-item label="阶段"><el-select v-model="form.manual.stage"><el-option v-for="(name,key) in stages" :key="key" :value="key" :label="name"/></el-select></el-form-item>
            <el-form-item v-for="[k,t] in [['material','物料'],['warehouse','仓库'],['lot','批号'],['unit','单位'],['quantity','数量']]" :key="k" :label="t"><el-input v-model="form.manual[k]"/></el-form-item>
          </template>
          <el-form-item v-else label="工卡"><el-input v-model="form.manual.job"/></el-form-item>
          <el-form-item label="金额"><el-input v-model="form.manual.amount"/></el-form-item>
          <el-form-item label="依据"><el-input v-model="form.manual.evidence"/></el-form-item>
        </template>
        <template v-else-if="dialog==='签收或退回'">
          <el-form-item label="事件"><el-select v-model="form.action" @change="form.original=form.return_source=undefined"><el-option v-for="[k,t] in [['sign','签收'],['return','未签实退'],['sold','已售退回'],['cancel','撤销事件']]" :key="k" :value="k" :label="t"/></el-select></el-form-item>
          <el-form-item label="原发货单"><el-select v-model="form.stock_source" clearable filterable remote :remote-method="(q:string)=>lookup('dispatch',q)" @visible-change="$event && lookup('dispatch')" placeholder="请选择或搜索原单" @change="chooseShipment" :disabled="!!form.id">
              <el-option v-for="r in candidates['dispatch']" :key="r.id" :value="r.id" :label="r.label"/>
            </el-select></el-form-item>
          <el-form-item v-if="['return','sold'].includes(form.action)" label="实际退回"><el-select v-model="form.return_source" clearable filterable remote :remote-method="(q:string)=>lookup('return',q)" @visible-change="$event && lookup('return')" placeholder="请选择或搜索原单" >
              <el-option v-for="r in candidates['return']" :key="r.id" :value="r.id" :label="r.label"/>
            </el-select></el-form-item>
          <el-form-item v-if="form.action==='sold'" label="原签收"><el-select v-model="form.original" clearable filterable remote :remote-method="(q:string)=>lookup('sign',q)" @visible-change="$event && lookup('sign')" placeholder="请选择或搜索原单" >
              <el-option v-for="r in candidates['sign']" :key="r.id" :value="r.id" :label="r.label"/>
            </el-select></el-form-item>
          <el-form-item label="日期"><el-date-picker v-model="form.day" value-format="YYYY-MM-DD"/></el-form-item>
          <el-form-item v-for="[k,t] in [['quantity','实物数量'],['billing_quantity','计费量'],['billing_unit','计费单位'],['net','另记收入净额'],['tax','税额']]" :key="k" :label="t"><el-input v-model="form[k]"/></el-form-item>
        </template>
        <template v-else>
          <el-form-item label="原成本行"><el-select v-model="form.original" clearable filterable remote :remote-method="(q:string)=>lookup('original',q)" @visible-change="$event && lookup('original')" placeholder="请选择或搜索原单" @change="form.reversal=form.semiLine=form.productLine=undefined">
              <el-option v-for="r in candidates['original']" :key="r.id" :value="r.id" :label="r.label"/>
            </el-select></el-form-item>
          <el-form-item label="本期采购发票"><el-select v-model="form.invoice" clearable filterable remote :remote-method="(q:string)=>lookup('invoice',q)" @visible-change="$event && lookup('invoice')" placeholder="结清剩余暂估时选择" >
              <el-option v-for="r in candidates['invoice']" :key="r.id" :value="r.id" :label="r.label"/>
            </el-select></el-form-item>
          <el-form-item label="冲销原调整"><el-select v-model="form.reversal" clearable filterable remote :remote-method="(q:string)=>lookup('reversal',q)" @visible-change="$event && lookup('reversal')" placeholder="请选择或搜索原单" :disabled="!form.original">
              <el-option v-for="r in candidates['reversal']" :key="r.id" :value="r.id" :label="r.label"/>
            </el-select></el-form-item>
          <el-form-item label="差额"><el-input v-model="form.amount"/></el-form-item>
          <el-form-item v-for="[key,title] in [['semi','半成品'],['product','成品']]" :key="key" :label="title+'库存'">
            <el-select v-model="form[key+'Line']" clearable filterable remote :remote-method="(q:string)=>lookup(key,q)" @visible-change="$event && lookup(key)" placeholder="请选择或搜索原单" :disabled="!form.original">
              <el-option v-for="r in candidates[key]" :key="r.id" :value="r.id" :label="r.label"/>
            </el-select>
            <el-input v-model="form[key+'Cost']" placeholder="分摊金额" style="width:135px"/>
          </el-form-item>
          <el-form-item v-for="[k,t] in [['inventory','原库存'],['wip','在制'],['dispatch','发出商品'],['sales','销售成本']]" :key="k" :label="t"><el-input v-model="form.distribution[k]"/></el-form-item>
          <el-form-item label="分配依据"><el-input v-model="form.reason"/></el-form-item>
        </template>
      </template>
    </el-form>
    <template #footer><el-button @click="dialog=''">取消</el-button><el-button type="primary" :loading="busy" @click="submit">确认</el-button></template>
  </el-dialog>
</section>
</template>

<style scoped>
.bar { display:flex; align-items:center; flex-wrap:wrap; gap:10px; margin:12px 0 }
.bar .el-button { margin-left:0 }
details, .el-radio-group { margin:12px 0 }
pre { padding:12px; max-height:320px; overflow:auto; background:var(--el-fill-color-light); white-space:pre-wrap; overflow-wrap:anywhere }
</style>
