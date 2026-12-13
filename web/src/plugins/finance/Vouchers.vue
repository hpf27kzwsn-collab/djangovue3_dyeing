<script setup lang="ts">
import PdfPreview from '../../components/PdfPreview.vue'
import AuxSelect from "./AuxSelect.vue"
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { useRoute } from 'vue-router'
import { api, download, fetchFile } from '../../api'
import { useAccount } from '../../store'

type Action = 'audit' | 'unaudit' | 'post' | 'unpost' | 'void'
type Line = {
  account?: number; summary: string; debit: string; credit: string; quantity: string;
  currency: string; original_amount: string; exchange_rate: string; unit_price: string; aux_items: number[];
}
const actions: Record<Action, [string, string]> = {
  audit: ['审核', 'draft'], unaudit: ['反审核', 'audited'], post: ['过账', 'audited'],
  unpost: ['反过账', 'posted'], void: ['作废', 'draft'],
}
const labels: Record<string, string> = { draft: '草稿', audited: '已审核', posted: '已过账' }
const base = '/api/plugins/finance/', session = useAccount(), route = useRoute()
const oaVoucher = computed(() => route.path === '/oa/vouchers')
const bookScope = ref<{id:number; name:string; actions:string[]}>()
const book = computed(() => oaVoucher.value ? String(route.query.book || bookScope.value?.id || '') : '')
const can = (action: string) => book.value ? Boolean(bookScope.value?.actions.includes(action)) : session.can('finance_vouchers:' + action)
const financeUrl = (path:string) => base + path + (book.value ? '?book=' + encodeURIComponent(book.value) : '')
const references = ref<any>(), rows = ref<any[]>([]), selected = ref<any[]>([])
const period = ref<number>(), status = ref(''), page = ref(1), total = ref(0)
const open = ref(false), readonly = ref(false), editing = ref<number>(), correcting = ref<number>()
const form = ref<any>(), setup = ref(''), setupForm = ref<any>({})
const linePage = ref(1), linePageSize = ref(100)
const paginateLines = computed(() => readonly.value && (!correcting.value || form.value?.correction !== 'red')
  && form.value?.lines?.length > 100)
const visibleLines = computed(() => {
  const lines = form.value?.lines ?? []
  if (!paginateLines.value) return lines
  const start = (linePage.value - 1) * linePageSize.value
  return lines.slice(start, start + linePageSize.value)
})
function resetLinePage() {
  linePage.value = 1
  linePageSize.value = 100
}
type Original = { kind: 'voucher' | 'source'; id: number; name: string; size: number | null; preview: boolean }
type Attachments = { electronic_count: number; files: Original[]; source_files: Original[]; source_gaps: string[] }
const attachments = ref<Attachments>(), attachmentBusy = ref(false), batchBusy = ref(false)
const preview = ref<{ url: string; name: string; image: boolean; voucher: boolean }>(), previewOpen = ref(false)
let bookVersion = 0, selection = 0, listVersion = 0, previewVersion = 0
function invalidateSelection() {
  selection++
  previewVersion++
  previewOpen.value = false
  releasePreview()
  attachments.value = undefined
  attachmentBusy.value = false
}
function currentSelection() {
  const version = selection, scope = book.value, id = editing.value
  return () => version === selection && scope === book.value && id === editing.value && open.value
}
watch(open, value => { if (!value) invalidateSelection() }, { flush: 'sync' })
const attachmentEditable = computed(() => editing.value && form.value.status === 'draft' && !form.value.voided_at
  && !form.value.is_readonly_source && form.value.correction !== 'red'
  && !references.value?.periods.find((p: any) => p.id === form.value.period)?.is_closed)
const subjects = computed(() => {
  const accounts = references.value?.accounts || []
  const parents = new Set(accounts.map((a: any) => a.parent_id))
  return accounts.filter((a: any) => !parents.has(a.id))
})
const dimensions = ref<Record<string, Record<string, string>>>({})
watch(() => form.value?.period, async (periodId, _, cleanup) => {
  dimensions.value = {}
  if (!periodId || !can('reference')) return
  let active = true
  cleanup(() => { active = false })
  const version = bookVersion
  const response = await api(financeUrl('reference/'), {params: {period: periodId}})
  if (active && version === bookVersion && form.value?.period === periodId) dimensions.value = response.data.dimensions ?? {}
})
function lineDimensions(line: Line) {
  const categoryMap = dimensions.value[String(line.account)]
  const account = subjects.value.find((row: any) => row.id === line.account)
  return (references.value?.categories ?? []).filter((category: any) => categoryMap ?
    categoryMap[category.code] === 'required' : account?.aux_category_ids?.includes(category.id))
}
function family(line:Line) {
  const map = dimensions.value[String(line.account)]
  return map ? Object.keys(map).join(',') || '-' : undefined
}
async function filterLine(line:Line) {
  if (!line.aux_items.length || !family(line)) return
  const account = line.account
  const {data} = await api<any>(financeUrl('reference/'), {params:{aux:1, ids:line.aux_items.join(','), family: family(line)}})
  if (line.account === account) line.aux_items = data.items.map((i:any)=>i.id)
}
function newLine(): Line {
  return { summary: '', debit: '', credit: '', quantity: '', currency: '', original_amount: '',
    exchange_rate: '', unit_price: '', aux_items: [] }
}
async function load() {
  if (!can('list')) return
  const version = ++listVersion, scope = book.value
  const result = await api(financeUrl('vouchers/'), { params: {
    period: period.value || undefined, status: status.value || undefined, page: page.value, limit: 30,
  } })
  if (version !== listVersion || scope !== book.value) return
  rows.value = result.data
  total.value = result.total
}
async function loadReferences() {
  const version = bookVersion, scope = book.value
  const result = can('reference') ? await api(financeUrl('reference/'))
    : can('pdf-batch') ? await api(financeUrl('vouchers/pdf/'), { params: { options: 1 } }) : undefined
  if (result && version === bookVersion && scope === book.value) references.value = result.data
}
function filter() { page.value = 1; return load() }
function dateFor(id?: number) {
  const value = references.value?.periods.find((p: any) => p.id === id)
  return value ? value.year + '-' + String(value.month).padStart(2, '0') + '-01' : ''
}
function draft(original?: any) {
  invalidateSelection()
  resetLinePage()
  const active = references.value?.periods.find((p: any) => p.id === period.value && !p.is_closed)
    || references.value?.periods.find((p: any) => !p.is_closed)
  editing.value = undefined
  correcting.value = original?.id
  readonly.value = false
  form.value = {
    period: active?.id, voucher_word: references.value?.words?.[0]?.id, voucher_date: dateFor(active?.id),
    summary: original ? '更正原凭证 ' + original.word + ' ' + original.voucher_no : '',
    attachment_count: 0, correction: original ? 'red' : undefined, lines: [newLine(), newLine()],
  }
  open.value = true
}
async function detail(id: number) {
  invalidateSelection()
  const version = selection, scope = book.value
  const { data: row } = await api(financeUrl('vouchers/' + id + '/'))
  if (version !== selection || scope !== book.value || row.id !== id) return
  resetLinePage()
  form.value = { ...row, lines: row.lines.map((line: any) => ({ ...line, selectedItems: line.aux_links.map((a:any)=>({...a,id:a.item})), aux_items: line.aux_links.map((a: any) => a.item) })) }
  editing.value = row.id
  correcting.value = undefined
  readonly.value = !!row.voided_at || row.status !== 'draft' || row.is_readonly_source || row.correction === 'red' || !can('update')
  open.value = true
  if (can('attachments')) await loadAttachments(id)
}
async function loadAttachments(id: number) {
  const current = currentSelection()
  const result = await api<Attachments>(financeUrl('vouchers/' + id + '/attachments/'))
  if (current() && editing.value === id) attachments.value = result.data
}
async function uploadAttachment(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0], id = editing.value
  input.value = ''
  if (!file || !id) return
  const current = currentSelection()
  attachmentBusy.value = true
  try {
    const data = new FormData()
    data.append('file', file)
    await api(financeUrl('vouchers/' + id + '/attachments/'), { method: 'POST', data })
    if (current()) await loadAttachments(id)
  } finally { if (current()) attachmentBusy.value = false }
}
function originalPath(id: number, file: Original) {
  return financeUrl('vouchers/' + id + (file.kind === 'source' ? '/source-attachments/' : '/attachments/') + file.id + '/')
}
async function removeAttachment(file: Original) {
  const current = currentSelection()
  const id = editing.value!
  try { await ElMessageBox.confirm('移除此凭证的附件「' + file.name + '」？', '移除附件') } catch { return }
  if (!current()) return
  await api(originalPath(id, file), { method: 'DELETE' })
  if (current()) await loadAttachments(id)
}
function releasePreview() {
  if (preview.value) URL.revokeObjectURL(preview.value.url)
  preview.value = undefined
}
async function showPreview(path: string, name: string, original = false) {
  const current = currentSelection(), version = ++previewVersion
  const blob = await fetchFile(path, original ? { preview: 1 } : {})
  if (!current() || version !== previewVersion) return
  const image = blob.type.startsWith('image/')
  if (!image && blob.type !== 'application/pdf') {
    ElMessage.warning('此文件无法预览，请下载原件。')
    return
  }
  releasePreview()
  preview.value = { url: URL.createObjectURL(blob), name, image, voucher: !original }
  previewOpen.value = true
}
function printVoucher(previewOnly: boolean) {
  const path = 'vouchers/' + editing.value + '/pdf/'
  const name = '记账凭证-' + form.value.word + (form.value.voucher_no ?? '草稿') + '.pdf'
  return previewOnly ? showPreview(financeUrl(path + 'preview/'), name) : download(financeUrl(path), name)
}
async function batchPdf() {
  batchBusy.value = true
  try { await download(financeUrl('vouchers/pdf/'), '记账凭证-' + dateFor(period.value).slice(0, 7) + '.pdf', { period: period.value }) }
  finally { batchBusy.value = false }
}
async function save() {
  const current = currentSelection()
  const f = form.value
  const lines = f.correction === 'red' && correcting.value ? [] : f.lines.map((line: Line) => ({
    account: line.account, summary: line.summary, aux_items: line.aux_items,
    ...Object.fromEntries(['debit', 'credit', 'quantity', 'currency', 'original_amount', 'exchange_rate', 'unit_price']
      .map(key => [key, line[key as keyof Line]]).filter(([key, value]) => value !== '' && value !== null
        && (!['original_amount', 'exchange_rate'].includes(String(key)) || line.currency !== references.value.book.currency))),
  }))
  const path = correcting.value ? 'vouchers/' + correcting.value + '/corrections/'
    : editing.value ? 'vouchers/' + editing.value + '/' : 'vouchers/'
  await api(financeUrl(path), { method: editing.value ? 'PUT' : 'POST', data: { ...f, lines } })
  if (!current()) return
  open.value = false
  await filter()
}
async function run(action: Action, row?: any) {
  const version = bookVersion
  const ids = selected.value.filter(item => item.status === actions[action][1] && !item.voided_at && !item.is_history_reference).map(item => item.id)
  if (!row && !ids.length) return
  let reason = ''
  if (action === 'unpost') {
    try {
      reason = (await ElMessageBox.prompt('请填写反过账原因', '反过账', {
        inputValidator: value => !!value?.trim() || '请输入原因',
      })).value
    } catch { return }
  }
  if (version !== bookVersion) return
  const path = row ? 'vouchers/' + row.id + '/' + action + '/' : 'vouchers/batch/' + action + '/'
  const result = await api(financeUrl(path), { method: 'POST', data: row ? { reason } : { ids, reason } })
  if (version !== bookVersion) return
  if (!row) {
    const failed = result.data.filter((item: any) => !item.success)
    if (failed.length) ElMessage.warning(failed.map((item: any) => item.id + '：' + item.message).join('；'))
  }
  await load()
}
function setupNew(kind: string) { setup.value = kind; setupForm.value = {} }
async function saveSetup() {
  const version = bookVersion
  await api(financeUrl(setup.value === 'period' ? 'periods/' : 'aux-items/'), { method: 'POST', data: setupForm.value })
  if (version !== bookVersion) return
  setup.value = ''
  await loadReferences()
}
async function loadBook() {
  const version = ++bookVersion
  listVersion++
  if (open.value) open.value = false
  else invalidateSelection()
  resetLinePage()
  const initialSelection = selection
  editing.value = correcting.value = period.value = undefined
  form.value = references.value = bookScope.value = undefined
  setup.value = status.value = ''
  rows.value = []
  selected.value = []
  page.value = 1
  total.value = 0
  if (oaVoucher.value) {
    const access = await api('/api/plugins/oa/finance/voucher-access/', {params:{
      book:route.query.book,voucher:route.query.voucher,
    }})
    if (version !== bookVersion) return
    bookScope.value = access.data
  }
  const scope = book.value
  await loadReferences()
  if (version !== bookVersion || scope !== book.value) return
  period.value = references.value?.periods[0]?.id
  await load()
  if (version !== bookVersion || scope !== book.value || initialSelection !== selection) return
  const id = Number(route.query.voucher)
  if (can('detail') && Number.isInteger(id) && id > 0) await detail(id)
}
onMounted(loadBook)
watch([oaVoucher, () => route.query.book, () => route.query.voucher], loadBook)
onUnmounted(() => {
  bookVersion++
  listVersion++
  invalidateSelection()
})
</script>

<template>
  <section class="vouchers">
    <h2>{{bookScope?.name ? bookScope.name+' · ' : ''}}记账凭证</h2>
    <el-form inline>
      <el-form-item label="期间">
        <el-select filterable v-model="period" clearable style="width: 145px" @change="filter">
          <el-option v-for="p in references?.periods" :key="p.id" :value="p.id" :label="p.year + '-' + p.month"/>
        </el-select>
      </el-form-item>
      <el-form-item label="状态">
        <el-select v-model="status" clearable style="width: 130px" @change="filter">
          <el-option v-for="(label, key) in labels" :key="key" :value="key" :label="label"/>
        </el-select>
      </el-form-item>
      <el-button v-if="can('create')" type="primary" @click="draft()">手工制单</el-button>
      <el-button v-if="can('period')" @click="setupNew('period')">新增期间</el-button>
      <el-button v-if="can('aux-item')" @click="setupNew('aux-item')">新增核算项目</el-button>
      <el-button v-if="can('pdf-batch')" :disabled="!period" :loading="batchBusy" @click="batchPdf">期间批量套打 PDF</el-button>
      <template v-for="(spec, action) in actions" :key="action">
        <el-button v-if="can(action + '-batch')" :disabled="!selected.some(row => row.status === spec[1] && !row.voided_at && !row.is_history_reference)"
          @click="run(action)">批量{{ spec[0] }}</el-button>
      </template>
    </el-form>
    <el-table :data="rows" border @selection-change="selected = $event">
      <el-table-column type="selection" width="44"/>
      <el-table-column prop="voucher_date" label="凭证日期" width="125"/>
      <el-table-column prop="word" label="凭证字" width="86"/>
      <el-table-column prop="voucher_no" label="凭证号" width="86"/>
      <el-table-column prop="summary" label="摘要" min-width="190"/>
      <el-table-column label="状态" width="100">
        <template #default="{ row }">{{ row.voided_at ? '已作废' : row.is_history_reference ? '历史核对' : labels[row.status] }}</template>
      </el-table-column>
      <el-table-column label="操作" min-width="270">
        <template #default="{ row }">
          <el-button v-if="can('detail')" link type="primary" @click="detail(row.id)">打开</el-button>
          <template v-for="(spec, action) in actions" :key="action">
            <el-button v-if="can(action) && spec[1] === row.status && !row.voided_at && !row.is_history_reference && !(action === 'void' && row.is_readonly_source && !row.is_closing_pnl)"
              link type="primary" @click="run(action, row)">{{ spec[0] }}</el-button>
          </template>
          <el-button v-if="can('correction') && row.status === 'posted'" link type="primary" @click="draft(row)">冲销或补充</el-button>
        </template>
      </el-table-column>
    </el-table>
    <el-pagination v-model:current-page="page" :page-size="30" :total="total" layout="prev, pager, next, total" @current-change="load"/>

    <el-dialog v-model="open" :title="correcting ? '更正凭证' : '记账凭证'" width="min(1180px, 94vw)">
      <router-link v-if="form?.is_readonly_source && editing && session.can('finance_generation:links')"
        :to="{ path: '/finance/generation', query: { voucher: editing } }">查看生成关联</router-link>
      <el-pagination v-if="paginateLines" v-model:current-page="linePage" v-model:page-size="linePageSize"
        :total="form.lines.length" :page-sizes="[20, 50, 100]" layout="total, sizes, prev, pager, next, jumper"
        @size-change="linePage = 1" />
      <el-form v-if="form" :disabled="readonly" label-position="top">
        <div class="header-fields">
          <el-form-item label="期间">
            <span v-if="readonly">{{ form.voucher_date?.slice(0, 7) }}</span>
            <el-select filterable v-else v-model="form.period" :disabled="!!form.voucher_no" @change="form.voucher_date = dateFor(form.period)">
              <el-option v-for="p in references?.periods" :key="p.id" :value="p.id" :label="p.year + '-' + p.month" :disabled="p.is_closed"/>
            </el-select>
          </el-form-item>
          <el-form-item label="日期">
            <el-date-picker v-model="form.voucher_date" type="date" value-format="YYYY-MM-DD"/>
          </el-form-item>
          <el-form-item label="凭证字">
            <span v-if="readonly">{{ form.word }}</span>
            <el-select filterable v-else v-model="form.voucher_word" :disabled="!!form.voucher_no">
              <el-option v-for="w in references?.words" :key="w.id" :value="w.id" :label="w.name"/>
            </el-select>
          </el-form-item>
          <el-form-item label="登记附件张数"><el-input-number v-model="form.attachment_count" :min="0"/></el-form-item>
          <el-form-item v-if="correcting" label="更正方式">
            <el-select v-model="form.correction"><el-option label="红字冲销" value="red"/><el-option label="补充凭证" value="supplement"/></el-select>
          </el-form-item>
        </div>
        <el-form-item label="摘要"><el-input v-model="form.summary" maxlength="255"/></el-form-item>
        <template v-if="!correcting || form.correction !== 'red'">
          <div v-for="(line, index) in visibleLines" :key="readonly ? line.id : index" class="line">
            <div class="line-fields">
              <el-form-item label="明细科目">
                <span v-if="readonly">{{ line.account_code }} {{ line.account_name }}</span>
                <el-select v-else v-model="line.account" filterable
                  @change="filterLine(line)">
                  <el-option v-for="a in subjects" :key="a.id" :value="a.id" :label="a.code + ' ' + a.name" :disabled="!a.enabled"/>
                </el-select>
              </el-form-item>
              <el-form-item label="借方"><el-input v-model="line.debit" class="amount-field" placeholder="0.00"/></el-form-item>
              <el-form-item label="贷方"><el-input v-model="line.credit" class="amount-field" placeholder="0.00"/></el-form-item>
              <el-form-item label="核算项目">
                <span v-if="readonly">{{ line.aux_links?.map((item: any) => item.code + ' ' + item.name).join(' / ') }}</span>
                <AuxSelect v-else v-model="line.aux_items" :selected="line.selectedItems" multiple :disabled="!line.account" :family="family(line)" :placeholder="lineDimensions(line).map((row:any)=>row.name).join('、') || '选择核算项目'"  />
              </el-form-item>
              <el-form-item label="数量"><el-input v-model="line.quantity" placeholder="0"/></el-form-item>
              <el-form-item v-if="!readonly" label="&nbsp;"><el-button link type="danger" @click="form.lines.splice(index, 1)">移除</el-button></el-form-item>
            </div>
            <el-collapse>
              <el-collapse-item title="分录摘要与币别">
                <div class="line-fields">
                  <el-form-item label="分录摘要"><el-input v-model="line.summary"/></el-form-item>
                  <el-form-item label="币别"><el-input v-model="line.currency" maxlength="3"/></el-form-item>
                  <el-form-item label="原币金额"><el-input v-model="line.original_amount"/></el-form-item>
                  <el-form-item label="汇率"><el-input v-model="line.exchange_rate"/></el-form-item>
                  <el-form-item label="单价"><el-input v-model="line.unit_price"/></el-form-item>
                </div>
              </el-collapse-item>
            </el-collapse>
          </div>
          <el-button v-if="!readonly" @click="form.lines.push(newLine())">添加分录</el-button>
        </template>
      </el-form>
      <section v-if="editing && attachments" class="voucher-files" aria-label="电子附件">
        <div class="file-heading">
          <strong>凭证电子附件（{{ attachments.electronic_count }}）</strong>
          <label v-if="attachmentEditable && can('attachment-add')">
            <span>上传附件</span>
            <input type="file" aria-label="上传凭证附件" :disabled="attachmentBusy" @change="uploadAttachment">
          </label>
        </div>
        <ul v-if="attachments.files.length || attachments.source_files.length">
          <li v-for="file in [...attachments.files, ...attachments.source_files]" :key="file.kind + file.id">
            <span>{{ file.name }}{{ file.kind === 'source' ? '（源单）' : '' }}</span>
            <template v-if="can(file.kind === 'source' ? 'attachment-source' : 'attachment-file')">
              <el-button v-if="file.preview" link type="primary" @click="showPreview(originalPath(editing, file), file.name, true)">预览</el-button>
              <el-button link type="primary" @click="download(originalPath(editing, file), file.name)">下载原件</el-button>
            </template>
            <el-button v-if="file.kind === 'voucher' && attachmentEditable && can('attachment-delete')"
              link type="danger" @click="removeAttachment(file)">移除</el-button>
          </li>
        </ul>
        <p v-for="gap in attachments.source_gaps" :key="gap" class="file-gap">{{ gap }}</p>
      </section>
      <template #footer>
        <el-button v-if="editing && can('pdf-preview')" @click="printVoucher(true)">预览凭证 PDF</el-button>
        <el-button v-if="editing && form.status === 'posted' && !form.voided_at && can('pdf-print')"
          @click="printVoucher(false)">下载套打 PDF</el-button>
        <el-button @click="open = false">关闭</el-button>
        <el-button v-if="!readonly" type="primary" @click="save">保存草稿</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="previewOpen" :title="preview?.name" width="min(1020px, 94vw)" append-to-body @closed="releasePreview">
      <p v-if="preview?.voucher">凭证套打时请选择实际大小（100%）。</p>
      <img v-if="preview?.image" :src="preview.url" :alt="preview.name" class="file-image">
      <PdfPreview v-else-if="preview" :key="preview.url" :url="preview.url" :name="preview.name"/>
    </el-dialog>

    <el-dialog :model-value="!!setup" :title="setup === 'period' ? '新增期间' : '新增核算项目'" width="420px" @close="setup = ''">
      <el-form label-position="top">
        <template v-if="setup === 'period'">
          <el-form-item label="年度"><el-input-number v-model="setupForm.year" :min="1" :max="9999"/></el-form-item>
          <el-form-item label="月份"><el-input-number v-model="setupForm.month" :min="1" :max="12"/></el-form-item>
        </template>
        <template v-else>
          <el-form-item label="核算类别">
            <el-select filterable v-model="setupForm.category">
                <el-option v-for="a in references?.categories.filter((category: any) => category.code !== 'material')" :key="a.id" :value="a.id" :label="a.name"/>
            </el-select>
          </el-form-item>
          <el-form-item label="编码"><el-input v-model="setupForm.code"/></el-form-item>
          <el-form-item label="名称"><el-input v-model="setupForm.name"/></el-form-item>
        </template>
      </el-form>
      <template #footer><el-button type="primary" @click="saveSetup">保存</el-button></template>
    </el-dialog>
  </section>
</template>

<style scoped>
.vouchers { padding: 16px; }
.el-pagination { margin-top: 16px; }
.header-fields, .line-fields { display: grid; grid-template-columns: 1.5fr 1fr 1fr 1.5fr 1fr auto; gap: 12px; }
.line { border: 1px solid var(--el-border-color); padding: 8px; margin-bottom: 8px; }
.voucher-files { border-top: 1px solid var(--el-border-color); margin-top: 16px; padding-top: 12px; }
.file-heading, .voucher-files li { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; }
.file-heading label input { margin-inline-start: 8px; }
.voucher-files ul { list-style: none; padding: 0; }
.file-gap { color: var(--el-text-color-secondary); }
.file-image { display: block; max-width: 100%; max-height: 65vh; margin: auto; }
.amount-field :deep(input) {
  text-align: right;
  font-variant-numeric: tabular-nums;
}
@media (max-width: 1050px) {
  .header-fields, .line-fields {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
</style>
