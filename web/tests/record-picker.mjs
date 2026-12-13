import { readFileSync } from 'node:fs'
import ts from 'typescript'
import assert from 'node:assert/strict'
import { nextTick, reactive } from 'vue'
import { deferredApi, setupScript } from './component-script.mjs'

const { api, calls } = deferredApi()
const events = [], warnings = []
const original = { id: 7, match: 7, label: '原分配', amount: '0.10', open_amount: '1.00' }
const props = reactive({ title: '应付', path: '/picker', kind: 'payable', multi: true,
  amount: '0.30', allocations: [original], params: { partner_item: 9 } })
const view = setupScript('finance/RecordPicker',
  'open,close,load,toggle,chosen,visible,rows,query,confirm,left,onlySelected', {
    api, nextTick, document: {}, defineProps: () => props, defineExpose() {}, onBeforeUnmount() {},
    defineEmits: () => (...args) => events.push(args), ElMessage: { warning: text => warnings.push(text) }
  })
view.open('蓝')
assert.equal(calls[0].config.params.search, '蓝')
assert.equal(calls[0].config.params.open_only, true)
view.query.value = '红'
const fresh = view.load(2)
assert.equal(calls[0].config.signal.aborted, true)
calls[1].respond({ targets: [{id: 8, reference: 'FP08', material_name: '分散红', open_amount: '0.30'}], targets_total: 51 })
await nextTick()
assert.equal(calls[2].config.params.selected_ids,'7')
assert.equal(calls[2].config.params.search,undefined)
assert.equal(calls[2].config.params.open_only,false)
calls[2].respond({targets:[{id:7,open_amount:'1.00'}]})
await fresh
calls[0].respond({ targets: [] })
await nextTick()
assert.match(view.rows.value[0].label, /分散红/)
view.toggle(view.rows.value[0])
view.chosen.value[1].amount = '0.21'
view.confirm()
assert.equal(events.length, 0)
assert.equal(warnings.length, 1)
view.chosen.value[1].amount = '0.20'
assert.equal(view.left.value, 0n)
const submit=view.confirm()
assert.equal(calls.at(-1).config.params.selected_ids,'7,8')
calls.at(-1).respond({targets:[{id:7,open_amount:'1.00'},{id:8,open_amount:'0.20'}]})
await submit
assert.deepEqual(events[0][1].map(x => [x.match, x.amount]), [[7, '0.10'], [8, '0.20']])
view.open()
view.chosen.value[0].amount = '1.00'
view.close()
assert.equal(original.amount, '0.10')
assert.equal(events.length, 1)
view.open()
calls.at(-1).respond({targets:[]})
await nextTick()
calls.at(-1).respond({targets:[]})
await new Promise(resolve=>setImmediate(resolve))
assert.equal(view.chosen.value[0].selectable,false)
assert.equal(view.onlySelected.value,true)
await view.confirm()
assert.equal(events.length,1)
assert.equal(original.open_amount,'1.00')
view.close()
view.open()
props.params.partner_item = 10
await nextTick()
assert.equal(view.visible.value, false)
assert.equal(calls.at(-1).config.signal.aborted, true)
console.log('PASS: picker search, stale responses, cents, allocation, cancel and scope changes')

// Another cashier settles a row between opening and confirming.
props.params.partner_item=9
await nextTick()
view.open()
calls.at(-1).respond({targets:[{id:7,open_amount:'1.00'}]})
await nextTick()
const attempt=view.confirm()
calls.at(-1).respond({targets:[{id:7,open_amount:'0.00',selectable:false}]})
await attempt
assert.equal(events.length,1)
assert.equal(view.onlySelected.value,true)
assert.equal(view.visible.value,true)
view.close()
props.reserved=[{match:7,amount:'0.95'}]
view.open()
calls.at(-1).respond({targets:[{id:7,open_amount:'1.00'}]})
await nextTick()
assert.equal(view.onlySelected.value,true)
await view.confirm()
assert.equal(events.length,1)
view.close()
console.log('PASS: selected row recheck and other rows sharing a receivable')

// Exercise the same label queue shared by TableSelect, OriginalLookupField and AuxSelect.
const apiSource = readFileSync(new URL('../src/api.ts', import.meta.url), 'utf8')
const queueSource = apiSource.slice(apiSource.indexOf('type LookupKey')).replace('export function batchLabels', 'function batchLabels')
const { outputText } = ts.transpileModule(queueSource, {compilerOptions:{target:ts.ScriptTarget.ES2022}})
const batch = new Function(outputText+'\nreturn batchLabels')()
const requests = []
const resolve = async keys => {
  requests.push(keys)
  return keys.map(id => ({id, name:'项目'+id}))
}
const labels = await Promise.all(Array.from({length:100},(_,index)=>batch('同一账套',[index%30],resolve,'id')))
assert.equal(requests.length,1)
assert.equal(requests[0].length,30)
assert.equal(labels[72][0].name,'项目12')
await Promise.all([batch('账套一',[1],resolve,'id'),batch('账套二',[1],resolve,'id')])
assert.equal(requests.length,3)
await batch('账套一',[1],resolve,'id')
assert.equal(requests.length,4)
console.log('PASS: 100-row batch lookup, separate scopes and no persistent cache')

const auxNet=deferredApi(), auxProps=reactive({family:'supplier',modelValue:7})
const auxView=setupScript('finance/AuxSelect','lookup,rows,matches,quickState',{
  api:auxNet.api,batchLabels:batch,onBeforeUnmount(){},defineOptions(){},defineProps:()=>auxProps,defineEmits:()=>()=>{}
})
await new Promise(resolve=>setImmediate(resolve))
const quick=auxView.lookup('华新')
auxNet.calls[1].respond({items:[{id:8,name:'华新'}],more:false})
await quick
auxNet.calls[0].respond({items:[{id:7,name:'原供应商'}]})
await new Promise(resolve=>setImmediate(resolve))
assert.equal(auxView.rows.value.find(r=>r.id===7).name,'原供应商')
assert.deepEqual([...auxView.matches.value],[8])
const noMatch=auxView.lookup('不相关')
auxNet.calls.at(-1).respond({items:[],more:false})
await noMatch
assert.equal(auxView.matches.value.size,0)
assert.equal(auxView.quickState.value,'ready')
assert.equal(auxView.rows.value.length,1)
assert.equal(auxView.rows.value[0].id,7)
console.log('PASS: quick search and selected label hydration resolve independently')
