import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import ts from 'typescript'
import {deferredApi, setupScript} from './component-script.mjs'

const read = path => readFileSync(new URL('../src/'+path,import.meta.url),'utf8')
async function moduleFor(name) {
  const {outputText} = ts.transpileModule(read(name+'.ts'), {
    compilerOptions:{module:ts.ModuleKind.ESNext,target:ts.ScriptTarget.ES2022},
  })
  return import('data:text/javascript;base64,'+Buffer.from(outputText).toString('base64'))
}

const {swatchColor} = await moduleFor('color-swatch')
const {validationMessage} = await moduleFor('validation-message')
const shift = '只能删除当前白班产量！'
const msg = "{'shift': [ErrorDetail(string='" + shift + "', code='invalid')]}"
assert.equal(validationMessage({msg, data:{shift:[shift]}}),shift)
assert.equal(validationMessage({msg, data:{rows:[{weight:['缺少重量']},{shift:[shift]}]}}),'缺少重量；'+shift)
assert.equal(validationMessage({msg:'回执已存在',data:{id:1}}),'回执已存在')
assert.equal(validationMessage(undefined),'')
for (const [value, color] of [[0,'#000000'],[255,'#0000ff'],[0xffffff,'#ffffff'],
    [-16777216,'#000000'],[-65536,'#ff0000'],[-1,'#ffffff'],['#0099cc','#0099cc']]) {
  assert.equal(swatchColor(value),color)
}
for (const value of [null,undefined,'','0','-1','#foo',1.5,-16777217,16777216]) {
  assert.equal(swatchColor(value),undefined)
}

const {statusStyle,statusStyles} = await moduleFor('business-status')
assert.notEqual(statusStyle('approval','running').icon,statusStyle('machine','running').icon)
assert.match(statusStyle('approval','other').style.color,/neutral/)
const icons = JSON.parse(read('icons/subset.json'))
const css = read('styles/tokens.css')
for (const [domain,states] of Object.entries(statusStyles)) {
  for (const key of Object.keys(states)) {
    const {icon,style} = statusStyle(domain,key)
    assert.ok(icons[icon]?.body, icon)
    for (const token of Object.values(style)) assert.ok(css.includes(token.slice(4,-1)+':'),token)
  }
}

const {menuIcon} = await moduleFor('menu-icons')
for (const component_name of ['erp_kanban_board','erp_inventory_count','oa','finance_cash-flow','system_user','unknown']) {
  assert.ok(icons[menuIcon({component_name})]?.body)
}
const {applyPalette} = await moduleFor('theme')
const palette = {}
const style = {setProperty:(name,value)=>palette[name]=value}
for (const [dark,saved,expected] of [[false,'#24508f','#24508f'],[true,'#24508f','#93c5fd'],
    [true,'#409eff','#409eff'],[false,'#ffffff','#ffffff']]) {
  applyPalette(style,saved,dark)
  assert.equal(palette['--el-color-primary'],expected)
  assert.notEqual(palette['--dye-on-primary'],expected)
}
assert.notEqual(palette['--dye-primary-text'],'#ffffff')

// 连续扫码时，较早的查询即使最后才返回也不能覆盖新卡。
const {api,calls:queries} = deferredApi()
const scan = setupScript('erp/Scanning','kind,employeeKey,value,identify,loading,matches,searched',
  {api,onBeforeUnmount:()=>{}})
await scan.identify()
assert.equal(queries.length,0)
scan.value.value='A'
const first = scan.identify()
scan.value.value='B'
const second = scan.identify()
assert.ok(queries[0].config.signal.aborted)
queries[1].respond({matches:[{number:'B'}]})
await second
queries[0].respond({matches:[{number:'A'}]})
await first
assert.equal(scan.matches.value[0].number,'B')
scan.kind.value='employee'
assert.equal(scan.matches.value.length,0)
const employee = scan.identify()
scan.employeeKey.value='code'
queries[2].respond({matches:[{code:'OLD'}]})
await employee
assert.equal(scan.matches.value.length,0)
assert.equal(scan.loading.value,false)
assert.equal(scan.searched.value,false)
// 从编辑页提交后，旧详情页和待办列表都要以最新服务器状态为准。
const hooks = {}
let saved = {id:42, status:'draft', can_edit:true, form_data:{}}
const detail = setupScript('oa/Detail','item,note,load',{
  onBeforeUnmount:()=>{},
  useRoute:()=>({params:{id:42}}),useRouter:()=>({}),
  onOaReturn:fn=>{hooks.detail=fn},oa:async path=>({data:path==='lookup/' ? {} : saved}),
})
await detail.load()
assert.equal(detail.item.value.status,'draft')
saved = {...saved,status:'running',can_edit:false}
await hooks.detail()
assert.equal(detail.item.value.status,'running')
assert.equal(detail.item.value.can_edit,false)
detail.note.value='保留处理意见'
await hooks.detail()
assert.equal(detail.note.value,'保留处理意见')
const list = setupScript('oa/Workbench','rows,search,count',{
  useRouter:()=>({}),onMounted:()=>{},onOaReturn:fn=>{hooks.list=fn},
  oa:async (_,config)=>{
    assert.equal(config.params.search,'验收')
    const todo=saved.status==='running' ? 1 : 0
    return {data:{counts:{todo},total:todo,rows:todo?[saved]:[]}}
  },
})
list.search.value='验收'
await hooks.list()
assert.equal(list.count.value,1)
saved = {...saved,status:'approved'}
await hooks.list()
assert.equal(list.count.value,0)
assert.equal(list.rows.value.length,0)

const inventory = deferredApi()
let accept = false
const count = setupScript('inventory/Inventory','selected,pending,save',{
  api:inventory.api,useAccount:()=>({can:()=>true}),useRoute:()=>({path:'/inventory/count'}),
  ElMessageBox:{confirm:async()=>{if (!accept) throw 'cancel'}},
  isAxiosError:e=>e.isAxiosError,
})
inventory.calls[0].respond({as_of:'2026-12-13T10:00:00Z'})
count.selected.value={id:42,status:'draft',lines:[{actual:{Qty:'98'}}]}
await count.save(true)
assert.equal(inventory.calls.length,1)
accept=true
const rejected=count.save(true)
await Promise.resolve()
await Promise.resolve()
assert.equal(inventory.calls[1].config.method,'PUT')
inventory.calls[1].reject({isAxiosError:true,response:{status:400}})
await rejected
assert.equal(inventory.calls.length,2)
assert.equal(count.pending.value,false)
assert.equal(count.selected.value.lines[0].actual.Qty,'98')
console.log('PASS: inventory review, OA cache refresh, validation messages, scan ordering, color boundaries, domain status, local icons and theme presets')
