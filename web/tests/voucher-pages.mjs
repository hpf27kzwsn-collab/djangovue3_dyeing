import assert from 'node:assert/strict'
import { nextTick, reactive } from 'vue'
import { deferredApi, setupScript } from './component-script.mjs'

const route = reactive({ path: '/finance/vouchers', query: {} })
const { api, calls } = deferredApi()
const grants = new Set()
let dispose, printPath
const v = setupScript('finance/Vouchers',
  'loadBook, book, bookScope, references, rows, detail, draft, editing, form, open, readonly, paginateLines, ' +
  'visibleLines, linePage, linePageSize, attachments, showPreview, preview, printVoucher, save', {
    api, fetchFile: async url => (await api(url)).data, download: path => { printPath = path },
    useAccount: () => ({ can: key => grants.has(key.split(':')[1]) }), useRoute: () => route,
    onMounted() {}, onUnmounted(fn) { dispose = fn },
  })
const settle = async () => { await nextTick(); await Promise.resolve(); await nextTick() }
const row = (id, count, props) => ({
  id, status: 'posted', ...props,
  lines: Array.from({ length: count }, (_, i) => ({
    id: i + 10, debit: '0.10', credit: '', quantity: '-2.000', currency: 'USD',
    original_amount: '1.0000', exchange_rate: '7.1234', summary: String(i), aux_links: [{ item: i }],
  })),
})
async function open(data) {
  const promise = v.detail(data.id)
  calls.at(-1).respond(data)
  await promise
}
for (const n of [0, 1, 100, 101, 2000, 50]) {
  const original = row(n + 1, n)
  await open(original)
  assert.equal(v.linePage.value, 1)
  assert.equal(v.linePageSize.value, 100)
  assert.equal(v.paginateLines.value, n > 100)
  assert.equal(v.visibleLines.value.length, Math.min(n, 100))
  if (n <= 100) continue
  for (const size of [100, 50, 20]) {
    v.linePageSize.value = size
    const all = []
    for (let page = 1; page <= Math.ceil(n / size); page++) {
      v.linePage.value = page
      for (const { selectedItems, aux_items, ...line } of v.visibleLines.value) {
        assert.equal(aux_items[0], selectedItems[0].id)
        all.push(line)
      }
    }
    assert.deepEqual(all, original.lines)
  }
}
assert.equal(calls.length, 6)
await open(row(5, 101, { status: 'draft' }))
assert.ok(v.paginateLines.value)
grants.add('update')
for (const props of [{ voided_at: 'now' }, { is_readonly_source: true }, { correction: 'red' }]) {
  await open(row(5, 101, { status: 'draft', ...props }))
  assert.ok(v.paginateLines.value)
}
await open(row(5, 101, { status: 'draft' }))
assert.equal(v.visibleLines.value, v.form.value.lines)
v.references.value = { book: { currency: 'CNY' }, periods: [] }
const saving = v.save()
assert.equal(calls.at(-1).config.data.lines.length, 101)
calls.at(-1).respond({})
await saving

const old = v.detail(1), late = calls.at(-1)
await open(row(2, 2000))
v.linePage.value = 2
late.respond(row(1, 1))
await old
assert.equal(v.editing.value, 2)
assert.equal(v.linePage.value, 2)
v.printVoucher(false)
assert.match(printPath, /vouchers\/2\/pdf/)
for (const original of [undefined, row(1, 1)]) {
  const pending = v.detail(3)
  v.draft(original)
  calls.at(-1).respond(row(3, 1))
  await pending
  assert.equal(v.editing.value, undefined)
  assert.equal(v.form.value.correction, original ? 'red' : undefined)
  assert.ok(!v.paginateLines.value)
}
grants.add('attachments')
const first = open(row(4, 1))
await settle()
const staleAttachment = calls.at(-1)
const stalePreview = v.printVoucher(true), file = calls.at(-1)
assert.ok(file.url.endsWith('/vouchers/4/pdf/preview/'))
v.open.value = false
const second = open(row(4, 1))
await settle()
calls.at(-1).respond({ name: 'new' })
staleAttachment.respond({ name: 'old' })
file.respond(new Blob([], { type: 'application/pdf' }))
await Promise.all([first, second, stalePreview])
assert.equal(v.attachments.value.name, 'new')
assert.equal(v.preview.value, undefined)
const currentPreview = v.printVoucher(true)
const pdf = new Blob(['%PDF-'], { type: 'application/pdf' })
calls.at(-1).respond(pdf)
await currentPreview
assert.equal(v.preview.value.voucher, true)
assert.equal(v.preview.value.image, false)
const previewUrl = v.preview.value.url
assert.equal(await (await fetch(previewUrl)).text(), '%PDF-')
const closing = v.detail(5)
v.open.value = false
calls.at(-1).respond(row(5, 1))
await closing
assert.equal(v.preview.value, undefined)
await assert.rejects(fetch(previewUrl), TypeError)
assert.ok(!v.open.value)

route.path = '/oa/vouchers'
const switchTo = async id => {
  route.query = { book: id, voucher: 7 }
  await settle()
  return calls.at(-1)
}
const access = id => ({ id, actions: ['reference', 'list', 'detail'] })
const staleAccess = await switchTo(1)
const request = await switchTo(2)
request.respond(access(2))
await settle()
const staleReference = calls.at(-1)
const third = await switchTo(3)
third.respond(access(3))
await settle()
calls.at(-1).respond({ periods: [], id: 3 })
await settle()
const staleList = calls.at(-1)
const fourth = await switchTo(4)
fourth.respond(access(4))
await settle()
calls.at(-1).respond({ periods: [], id: 4 })
await settle()
const currentList = calls.at(-1)
assert.match(currentList.url, /book=4/)
await open(row(9, 100))
currentList.respond([{ id: 9 }])
staleAccess.respond(access(1))
staleReference.respond({ periods: [], id: 2 })
staleList.respond([{ id: 3 }])
await settle()
assert.equal(v.bookScope.value.id, 4)
assert.equal(v.references.value.id, 4)
assert.equal(v.rows.value[0].id, 9)
assert.equal(v.editing.value, 9)
assert.match(calls.at(-1).url, /vouchers\/9\//)
const last = v.detail(1)
dispose()
calls.at(-1).respond(row(1, 1))
await last
assert.equal(v.editing.value, 9)
console.log('Voucher pagination and selection C01-C03 passed')
