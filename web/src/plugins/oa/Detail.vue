<script setup lang="ts">
import PdfPreview from '../../components/PdfPreview.vue'
import StatusBadge from '../../components/StatusBadge.vue'
import {computed, onBeforeUnmount, ref, watch} from 'vue'
import {useRoute, useRouter} from 'vue-router'
import {ElMessage} from 'element-plus'
import {oa, oaTime, onOaReturn, states} from './client'
import {download, fetchFile} from '../../api'
import OaFileUpload from './OaFileUpload.vue'
import FormFields from './FormFields.vue'
import FinanceLineFields from './FinanceLineFields.vue'
import './oa.css'

const route = useRoute()
const router = useRouter()
const item = ref<any>()
const original = ref<any>()
const lookup = ref<any>({})
const note = ref('')
const target = ref<number>()
const assignees = ref<number[]>([])
const attachments = ref<number[]>([])
const edits = ref<Record<string, any>>({})
const financeChoices = ref<any>({})
const busy = ref(false)
const preview = ref<{url: string; image: boolean; name: string}>()
const previewOpen = ref(false)
const previewTypes = ['application/pdf', 'image/jpeg', 'image/png', 'image/gif', 'image/webp', 'image/bmp']
const editable = computed(() => item.value?.my_task ? item.value.version.form_schema.filter(
  (field: any) => item.value.current?.editable_fields?.includes(field.key)) : [])
const options = computed(() => lookup.value.users?.filter((person: any) =>
  !item.value?.current?.roles?.length || person.role_keys?.some((key: string) => item.value.current.roles.includes(key))) || [])

function setItem(value: any) {
  item.value = value
  edits.value = Object.fromEntries(editable.value.map((field: any) => [field.key, value.form_data[field.key] ?? null]))
  if (value.my_task && value.current?.editable_fields?.includes('lines') && value.finance?.lines.length) {
    edits.value.lines = value.finance.lines.map((line:any)=>({...line}))
  }
}

function display(field: any, value: any): string {
  if (value === null || value === undefined || value === '') return '—'
  if (field.kind === 'user' || field.kind === 'dept') {
    return lookup.value[field.kind === 'user' ? 'users' : 'depts']?.find((entry: any) => entry.id === value)?.name || String(value)
  }
  if (field.kind === 'table') return value.map((row: any) =>
    (field.fields || []).map((cell: any) => cell.label+' '+display(cell,row[cell.key])).join('　')).join('\n')
  return Array.isArray(value) ? value.join(' 至 ') : String(value)
}

function attachmentPath(id: number) {
  return '/api/plugins/oa/instances/' + item.value.id + '/attachments/' + id + '/'
}

function releasePreview() {
  if (preview.value) URL.revokeObjectURL(preview.value.url)
  preview.value = undefined
}

async function previewAttachment(file: {id: number; name: string}) {
  const blob = await fetchFile(attachmentPath(file.id), {preview: 1})
  const image = blob.type.startsWith('image/')
  if (!image && blob.type !== 'application/pdf') {
    ElMessage.warning('此文件无法预览，请下载附件。')
    return
  }
  releasePreview()
  preview.value = {url: URL.createObjectURL(blob), image, name: file.name}
  previewOpen.value = true
}
onBeforeUnmount(releasePreview)

let sequence = 0
const loading = ref(false)
async function load() {
  const current = ++sequence
  loading.value = true
  try {
    const [response, refs] = await Promise.all([oa('instances/'+route.params.id+'/'), item.value ? null : oa('lookup/')])
    if (current !== sequence) return
    const next = response.data
    if (refs) lookup.value = refs.data
    const sameTask = item.value?.id === next.id && next.my_task && item.value.my_task === next.my_task
    if (sameTask) {
      // 同一待办切换标签时保留审批人尚未提交的字段。
      item.value = next
    } else {
      original.value = undefined
      setItem(next)
    }
    if (next.finance && !sameTask) {
      const choices = await oa('finance/options/',{params:{template:next.template_id,
        instance:next.id,book:next.finance.book}})
      if (current === sequence) financeChoices.value = choices.data
    }
  } finally {
    if (current === sequence) loading.value = false
  }
}

async function perform(action: string, payload: object = {}, task = false) {
  if (busy.value || loading.value) return
  busy.value = true
  try {
    const prefix = task ? 'tasks/'+item.value.my_task : 'instances/'+item.value.id
    setItem((await oa(prefix+'/'+action+'/', {method: 'POST', data: payload})).data)
    note.value = ''
    target.value = undefined
    attachments.value = []
    assignees.value = []
    ElMessage.success('已办理')
  } finally { busy.value = false }
}
watch(() => route.params.id, load, {immediate: true})
onOaReturn(() => { if (!busy.value) return load() })
</script>

<template>
  <div v-if="item" v-loading="loading" class="page oa-page">
    <div class="page-heading">
      <div><h2>{{item.title}}</h2><span class="muted">{{item.number || '草稿'}} · {{item.initiator}}</span></div>
      <StatusBadge domain="approval" :status="item.status" :label="item.status_label"/>
    </div>
    <div class="oa-columns">
      <div class="oa-stack">
        <el-card shadow="never">
          <template #header>申请信息</template>
          <el-descriptions :column="1" border>
            <el-descriptions-item label="流程版本">{{item.template}} v{{item.version.version}}</el-descriptions-item>
            <template v-if="item.finance">
              <el-descriptions-item label="账套">{{item.finance.book_name}}</el-descriptions-item>
              <el-descriptions-item v-if="item.finance.partner_name" label="供应商">{{item.finance.partner_name}}</el-descriptions-item>
              <el-descriptions-item v-if="item.finance.payee" label="收款方">{{item.finance.payee}}</el-descriptions-item>
              <el-descriptions-item v-if="item.finance.due_date" label="预计还款日">{{item.finance.due_date}}</el-descriptions-item>
              <el-descriptions-item label="申报金额">{{item.finance.declared_amount}}</el-descriptions-item>
              <el-descriptions-item label="核定金额">{{item.finance.approved_amount}}</el-descriptions-item>
              <el-descriptions-item v-if="item.finance.offsets.length" label="冲借款合计">{{item.finance.offset_total}}</el-descriptions-item>
              <el-descriptions-item :label="item.finance.paid_amount === null ? '预计实付额' : '实际付款额'">
                {{item.finance.paid_amount ?? item.finance.payable_amount}}
              </el-descriptions-item>
              <el-descriptions-item v-if="item.finance.reference" label="付款依据">{{item.finance.reference}}</el-descriptions-item>
              <el-descriptions-item v-if="item.finance.voucher" label="财务凭证">
                <router-link :to="{path:'/oa/vouchers',query:{voucher:item.finance.voucher.id,book:item.finance.voucher.book}}">{{item.finance.voucher.number}}</router-link> · {{item.finance.voucher.status}}
              </el-descriptions-item>
            </template>
            <el-descriptions-item v-if="item.biz_number" label="ERP 单号">{{item.biz_number}}</el-descriptions-item>
            <el-descriptions-item v-if="item.biz_number" label="ERP 原单">
              <el-button link type="primary" @click="async()=>{original=(await oa('instances/'+item.id+'/original/')).data}">查看原单</el-button>
              <div v-for="(value,label) in original?.fields || {}" :key="label">{{label}}　{{value}}</div>
            </el-descriptions-item>
            <el-descriptions-item v-for="field in item.version.form_schema.filter((f:any)=>f.kind!=='attachment')" :key="field.key" :label="field.label">
              <div class="oa-detail-values">{{display(field,item.form_data[field.key])}}</div>
            </el-descriptions-item>
          </el-descriptions>
          <el-table v-if="original?.details.length" :data="original.details">
            <el-table-column v-for="key in [...new Set(original.details.flatMap((row:any)=>Object.keys(row)))]" :key="String(key)" :prop="String(key)" :label="String(key)" min-width="105"/>
          </el-table>
          <el-table v-if="item.finance?.lines.length" :data="item.finance.lines">
            <el-table-column prop="expense_type_name" label="费用类型" min-width="100"/>
            <el-table-column prop="dept_name" label="部门" min-width="100"/>
            <el-table-column prop="amount" label="申报含税"/><el-table-column prop="approved_amount" label="核定含税"/>
            <el-table-column prop="tax_amount" label="进项税"/>
            <el-table-column label="进项税科目" min-width="135">
              <template #default="{row}">{{row.tax_account_code}} {{row.tax_account_name}}</template>
            </el-table-column>
            <el-table-column prop="invoice_no" label="发票号" min-width="100"/>
            <el-table-column prop="summary" label="摘要" min-width="100"/>
          </el-table>
          <el-table v-if="item.finance?.offsets.length" :data="item.finance.offsets">
            <el-table-column prop="loan_number" label="借款单号"/>
            <el-table-column prop="amount" label="冲借款金额"/>
          </el-table>
          <div v-if="item.attachments.length" class="oa-actions">
            <span v-for="file in item.attachments" :key="file.field+':'+file.id">
              <el-button link type="primary" @click="download(attachmentPath(file.id), file.name)">{{file.name}} 下载</el-button>
              <el-button v-if="previewTypes.includes(file.mime)" link @click="previewAttachment(file)">预览</el-button>
            </span>
          </div>
          <div v-if="item.can_edit || item.can_withdraw || item.can_remind" class="oa-actions">
            <el-button v-if="item.can_edit" type="primary" @click="router.push('/oa/edit/'+item.id)">编辑申请</el-button>
            <el-button v-if="item.can_withdraw" :disabled="busy" @click="perform('withdraw')">撤回</el-button>
            <el-button v-if="item.can_remind" :disabled="busy" @click="perform('remind')">催办</el-button>
          </div>
        </el-card>
        <el-card v-if="item.my_task || item.can_assign || item.can_comment" shadow="never">
          <template #header>{{item.current?.nodeName || '处理意见'}}</template>
          <el-form label-position="top">
            <FormFields v-if="editable.length" :fields="editable" :data="edits" :lookup="lookup" :attachments="item.attachments"/>
            <FinanceLineFields v-if="edits.lines?.length" :lines="edits.lines" :choices="financeChoices" :depts="lookup.depts || []" review/>
            <el-form-item v-if="item.my_task || item.can_comment" label="意见"><el-input v-model="note" type="textarea" :rows="3" maxlength="2000"/></el-form-item>
            <template v-if="item.my_task">
              <div class="oa-actions">
                <el-button type="primary" :disabled="busy" @click="perform('approve',{comment:note,fields:edits},true)">{{item.current?.type===5?'完成':'同意'}}</el-button>
                <el-button :disabled="busy" @click="perform('return',{comment:note,target:'initiator'},true)">退回发起人</el-button>
                <el-button v-if="item.can_return_previous" :disabled="busy" @click="perform('return',{comment:note,target:'previous'},true)">退回上一审批节点</el-button>
                <el-button type="danger" plain :disabled="busy" @click="perform('reject',{comment:note},true)">拒绝</el-button>
              </div>
              <div class="oa-actions">
                <el-select v-model="target" placeholder="选择转交人员" clearable filterable style="width:200px">
                  <el-option v-for="person in lookup.users" :key="person.id" :label="person.name" :value="person.id"/>
                </el-select>
                <el-button :disabled="busy || !target" @click="perform('transfer',{user:target,comment:note},true)">转交</el-button>
              </div>
            </template>
            <div v-if="item.can_assign" class="oa-actions">
              <el-select v-model="assignees" filterable multiple placeholder="选择处理人" style="width:240px">
                <el-option v-for="person in options" :key="person.id" :label="person.name" :value="person.id"/>
              </el-select>
              <el-button :disabled="busy || !assignees.length" @click="perform('assign',{users:assignees})">指定处理人</el-button>
            </div>
            <div v-if="item.can_comment" class="oa-actions">
              <OaFileUpload v-model="attachments"/>
              <el-button :disabled="busy || !note.trim()" @click="perform('comment',{comment:note,attachments})">发表评论</el-button>
            </div>
          </el-form>
        </el-card>
      </div>
      <el-card shadow="never">
        <template #header>审批记录</template>
        <el-empty v-if="!item.actions.length" description="尚未提交"/>
        <el-timeline v-else>
          <el-timeline-item v-for="event in item.actions" :key="event.id" :timestamp="oaTime(event.time)">
            <strong>{{states[event.action] || event.action}}</strong> {{event.actor}}
            <div v-if="event.comment" class="oa-detail-values">{{event.comment}}</div>
            <small v-if="event.detail.reason">{{event.detail.reason==='initiator'?'发起人本人':'同一审批人'}}</small>
          </el-timeline-item>
        </el-timeline>
        <div v-for="task in item.tasks.filter((t:any)=>t.status==='pending')" :key="task.id">
          <el-tag type="warning">{{task.node}} · {{task.assignee}}</el-tag>
        </div>
      </el-card>
    </div>
    <el-dialog v-model="previewOpen" :title="preview?.name" width="min(900px, 94vw)" @closed="releasePreview">
      <el-image v-if="preview?.image" :src="preview.url" fit="contain" style="width:100%;max-height:70vh"/>
      <PdfPreview v-else-if="preview" :key="preview.url" :url="preview.url" :name="preview.name"/>
    </el-dialog>
  </div>
</template>
