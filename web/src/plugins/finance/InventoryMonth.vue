<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { api } from '../../api'
import { useAccount } from '../../store'

const props = defineProps<{period:number; word?:number; status:any}>()
const emit = defineEmits(['refresh','inventory'])
const session = useAccount()
const can = (key:string) => session.can('finance_period_end:' + key)
const root = '/api/plugins/finance/period-end/'
const kind = ref('sources'), page = ref(1), busy = ref(false), info = ref<any>()
const check = ref<any>(), preview = ref<any>(), result = ref<any>(), groups = ref<string[]>([])
const reason = ref(''), accepted = ref(false), dialog = ref(''), form = ref<any>({})
const run = computed(() => info.value?.run)
const confirmed = computed(() => run.value?.status === 'confirmed')
const editable = computed(() => !props.status.is_closed && !confirmed.value)
const stages:Record<string,string> = {stuff:'染化料',article:'机物料',gray:'坯料',semi:'半成品',product:'成品'}
const names:Record<string,string> = {purchase:'采购',purchase_return:'采购退回',issue:'领料',issue_return:'退料',
  complete:'完工',sale:'直销',dispatch:'发出商品',sign:'签收',sale_return:'实退',transfer_in:'调入',
  transfer_out:'调出',gain:'盘盈',loss:'盘亏',pending:'待核实',external:'客供',opening:'存货期初',
  expense:'已入账费用',wip_open:'在制期初',adjust:'调整',settle:'暂估到票结算',dispatch_open:'原发出结存'}
const sections = {sources:'收发与补价',lines:'计价明细',closing:'结存和在制',warnings:'异常',pending:'待制证',
  events:'签收与实退',adjustments:'补差记录',incomplete:'业务待补'}
const fields:Record<string,string> = {unit:'单位',supplier:'供应商编码',customer:'客户编码',job:'工卡',department:'部门',
  lot:'批号',origin:'原入库明细号',transfer:'调拨配对号',amount:'金额',estimate:'暂估单价',prior_line:'跨期原成本行',
  weight:'分配权重',completion_amount:'完工转出额',evidence:'依据'}
const reasonRequired = computed(() => check.value?.warnings.length && !(accepted.value && reason.value.trim()))
let request = 0, alive = true
onBeforeUnmount(() => { alive = false })
onMounted(() => load())
function clear() {
  preview.value = check.value = result.value = undefined
  groups.value = []
  reason.value = ''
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
  const f = {...row?.facts,...row?.inputs}
  form.value = {id:row?.id,version:row?.version,values:{...row?.inputs,evidence:''},reference:'',
    manual:{kind:'expense'},action:'sign',stock_source:row?.id,source:f,suggestion:row?.suggested_price,
    control_level:info.value.control_level, enabled:true,method:{stuff:'monthly',article:'monthly',
      gray:'batch',semi:'batch',product:'monthly', ...info.value.settings.methods},
    settings:JSON.stringify({...info.value.settings,methods:undefined},null,2),distribution:{}}
  delete form.value.values.operator
  dialog.value = name
}
async function submit() {
  const f=form.value
  if (dialog.value==='配置') {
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
    await post('dispatch',{action,stock_source,version,reference,day,quantity,original,return_source,net,tax,billing_quantity,billing_unit},
      net ? '同时生成独立收入草稿？' : '登记此事件？')
  } else if (dialog.value==='撤销确认') {
    await post('cost-unconfirm',{reason:f.reason},'确认撤销此版本？')
  } else {
    const {original,amount,reference,reason,reversal,invoice}=f
    const distribution:Record<string,string>={}
    for (const [key,val] of Object.entries(f.distribution)) if (val!=='' && val!=null) distribution[key]=String(val)
    for (const key of ['semi','product']) {
      if (f[key+'Cost']) distribution['inventory:'+f[key+'Line']]=f[key+'Cost']
    }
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
      if (action==='cost-trial') kind.value='lines'
      await load(true)
    }
  } catch (error) {
    clear()
    await load()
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
      <el-button v-if="can('inventory')" :disabled="confirmed" @click="emit('inventory')">{{status.inventory_closed?'解除截止':'库存截止'}}</el-button>
      <template v-if="editable">
        <template v-if="can('cost-inputs')">
          <el-button @click="post('cost-inputs',{sync:true})">读取收发</el-button>
          <el-button @click="open('期初或费用')">登记期初或费用</el-button>
        </template>
        <el-button v-if="can('cost-adjust')" @click="open('开放期补差')">补差</el-button>
        <el-button v-if="can('dispatch')" @click="open('签收或退回')">跨期签收或退回</el-button>
        <el-button v-if="can('cost-trial')" type="primary" :disabled="!status.inventory_closed" @click="post('cost-trial')">整月试算</el-button>
        <el-button v-if="can('cost-confirm')" :disabled="run?.status!=='trial'" @click="post('cost-confirm',{fingerprint:run.fingerprint},'冻结当前计价结果？本次不生成凭证。')">确认计价</el-button>
      </template>
      <template v-else>
        <el-button v-if="can('cost-unconfirm')" @click="open('撤销确认')">撤销确认</el-button>
        <el-button v-if="can('cost-preview')" type="primary" @click="post('cost-preview')">预览凭证</el-button>
      </template>
      <el-button v-if="can('checks')" @click="post('checks')">执行月结检查</el-button>
    </div>
    <template v-if="check">
      <el-alert v-for="message in check.blocking" :key="message" type="error" :closable="false" :title="message"/>
      <p>确认发生额 {{check.totals.confirmed}}　未过账 {{check.totals.draft}}　已过账 {{check.totals.posted}}　待处理 {{check.totals.pending}} 行</p>
      <p>库存成本 {{check.totals.inventory_cost ?? '待定'}}　库存总账 {{check.totals.inventory_gl}}　差额 {{check.totals.difference ?? '待定'}}</p>
      <details v-if="check.warnings.length"><summary>查看 {{check.warnings.length}} 项提示</summary>
        <p v-for="(w,i) in check.warnings" :key="i">{{w.source || ''}} {{w.message}}</p>
      </details>
      <div class="bar" v-if="!check.blocking.length">
        <template v-if="check.warnings.length">
          <el-checkbox v-model="accepted">已核对并接受全部提示</el-checkbox>
          <el-input v-model="reason" placeholder="接受原因及后续安排" style="width:340px"/>
        </template>
        <el-button v-if="can('close')" type="primary" :disabled="!!reasonRequired" @click="post('close',{reason,accepted,digest:check.digest},'确认本期结账？')">月结</el-button>
      </div>
    </template>
    <template v-if="preview">
      <p>可生成 {{preview.groups.length}} 张，跳过 {{preview.missing.length}} 行。只生成勾选的草稿。</p>
      <el-checkbox-group v-model="groups">
        <div v-for="g in preview.groups" :key="g.key">
          <el-checkbox :value="g.key">{{g.title}} · 成本行 {{g.rows.join('、')}} · 借 {{g.debit}}　贷 {{g.credit}}</el-checkbox>
          <details><summary>分录</summary><p v-for="(l,i) in g.lines" :key="i">{{l.code || l.account}}　借 {{l.debit || 0}}　贷 {{l.credit || 0}}　辅助 {{l.aux_items.join('、')}}</p></details>
        </div>
      </el-checkbox-group>
      <el-button v-if="can('cost-generate')" :disabled="!groups.length || !word" type="primary" @click="post('cost-generate',{groups,digest:preview.digest},'按选定分组生成只读草稿？')">生成 {{groups.length}} 张草稿</el-button>
      <details v-if="preview.missing.length"><summary>跳过原因</summary><p v-for="m in preview.missing" :key="m.line">{{m.line}} {{m.message}}</p></details>
    </template>
    <template v-if="result">
      <p>已生成草稿 {{Object.values(result.drafts).join('、') || '无'}}</p>
      <p v-for="r in result.failures" :key="r.group">{{r.message}}</p>
    </template>
    <el-radio-group v-model="kind" @change="load(true)">
      <el-radio-button v-for="(title,key) in sections" :key="key" :value="key">{{title}}</el-radio-button>
    </el-radio-group>
    <el-table :data="info.rows" border>
      <el-table-column type="expand"><template #default="{row}"><pre>{{JSON.stringify(row,null,2)}}</pre></template></el-table-column>
      <el-table-column prop="id" label="编号" width="88"/>
      <el-table-column label="来源"><template #default="{row}">{{row.source_id || row.source || row.reference || row.event || fact(row).series || row.entity}} {{fact(row).detail}}</template></el-table-column>
      <el-table-column label="业务"><template #default="{row}">{{names[row.purpose || fact(row).kind] || row.kind || row.job}}</template></el-table-column>
      <el-table-column label="物料 / 工卡"><template #default="{row}">{{fact(row).material}} {{fact(row).job}}</template></el-table-column>
      <el-table-column label="数量"><template #default="{row}">{{row.quantity ?? fact(row).quantity}} {{fact(row).unit}}</template></el-table-column>
      <el-table-column label="金额"><template #default="{row}">{{row.amount ?? (row.basis ? '待定' : fact(row).amount ?? '—')}}</template></el-table-column>
      <el-table-column v-if="kind==='warnings'||kind==='incomplete'" prop="message" label="提示"/>
      <el-table-column v-if="kind==='sources' && editable" label="操作" width="160"><template #default="{row}">
        <el-button v-if="can('cost-inputs') && row.ledger!=='LegacyDispatch'" link type="primary" @click="open('补录依据',row)">补录</el-button>
        <el-button v-if="can('dispatch') && ['dispatch','dispatch_open'].includes(fact(row).kind)" link @click="open('签收或退回',row)">签收或退回</el-button>
      </template></el-table-column>
    </el-table>
    <el-pagination v-model:current-page="page" :total="info.count" :page-size="50" layout="total, prev, pager, next" @current-change="load()"/>
    <details v-if="status.is_closed && run"><summary>封存的月结记录</summary><pre>{{JSON.stringify(run.closing,null,2)}}</pre></details>
  </template>
  <el-dialog  :model-value="!!dialog" @close="dialog=''" :title="dialog" width="min(620px,94vw)">
    <el-form label-width="136px">
      <template v-if="dialog==='配置'">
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
        <el-form-item label="业务"><el-select clearable v-model="form.values.kind" :placeholder="names[form.source.kind]"><el-option v-for="(v,k) in names" :key="k" :value="k" :label="v"/></el-select></el-form-item>
        <el-form-item label="货权"><el-select clearable v-model="form.values.owner" :placeholder="form.source.owner"><el-option value="own" label="自有"/><el-option value="customer" label="客供"/></el-select></el-form-item>
        <el-form-item v-for="(name,key) in fields" :key="key" :label="name"><el-input v-model="form.values[key]" :placeholder="String(form.source[key] ?? '')"/></el-form-item>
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
          <el-form-item label="事件"><el-select v-model="form.action"><el-option v-for="[k,t] in [['sign','签收'],['return','未签实退'],['sold','已售退回'],['cancel','撤销事件']]" :key="k" :value="k" :label="t"/></el-select></el-form-item>
          <el-form-item v-for="[k,t] in [['stock_source','发货来源编号'],['version','来源版本'],['return_source','实际退回编号'],['original','原签收事件编号']]" :key="k" :label="t"><el-input-number :min="1" v-model="form[k]"/></el-form-item>
          <el-form-item label="日期"><el-date-picker v-model="form.day" value-format="YYYY-MM-DD"/></el-form-item>
          <el-form-item v-for="[k,t] in [['quantity','实物数量'],['billing_quantity','计费量'],['billing_unit','计费单位'],['net','另记收入净额'],['tax','税额']]" :key="k" :label="t"><el-input v-model="form[k]"/></el-form-item>
        </template>
        <template v-else>
          <el-form-item label="原成本行编号"><el-input-number v-model="form.original" :min="1"/></el-form-item>
          <el-form-item label="本期采购发票 ID"><el-input-number v-model="form.invoice" :min="1"/> 全额结清原行剩余暂估时填写</el-form-item>
          <el-form-item label="冲销原调整编号"><el-input-number v-model="form.reversal" :min="1"/></el-form-item>
          <el-form-item label="差额"><el-input v-model="form.amount"/></el-form-item>
          <el-form-item v-for="[key,title] in [['semi','半成品'],['product','成品']]" :key="key" :label="title+'库存'">
            <el-input-number v-model="form[key+'Line']" placeholder="上期成本行编号" :min="1"/>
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
