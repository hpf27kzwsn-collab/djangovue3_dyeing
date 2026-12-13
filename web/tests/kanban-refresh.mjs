import assert from 'node:assert/strict'
import { createRenderer, defineComponent, h, KeepAlive, nextTick, onActivated, onDeactivated, onMounted, ref } from 'vue'
import { deferredApi, setupScript } from './component-script.mjs'

const node = type => ({ type, children: [] })
function detach(n) {
  if (n.parent) n.parent.children = n.parent.children.filter(child => child !== n)
}
const renderer = createRenderer({
  insert(n, parent) { detach(n); parent.children.push(n); n.parent = parent },
  remove: detach, createElement: node, createText: node, createComment: node, parentNode: n => n.parent,
  nextSibling: () => null, patchProp() {}, setText() {}, setElementText() {},
})
const settle = async () => { await Promise.resolve(); await nextTick(); await nextTick() }
function mount({ daily = false, hidden = false, cached = true } = {}) {
  const { calls, api } = deferredApi()
  const listeners = new Set(), timers = new Set(), active = ref(true)
  const document = {
    hidden, addEventListener: (_, fn) => listeners.add(fn), removeEventListener: (_, fn) => listeners.delete(fn),
  }
  const window = {
    clearTimeout: id => timers.delete(id),
    setTimeout(fn, ms) { assert.equal(ms, 30000); timers.add(fn); return fn },
  }
  const state = { calls, timers, active }
  const Child = defineComponent({
    props: ['canLoad', 'asOf'],
    setup(props) {
      state.list = setupScript('kanban/WorkshopList', 'load, busy, page, data, params', {
        api, defineProps: () => ({ daily, initial: 'all', endpoint: 'list', canLoad: props.canLoad,
          get asOf() { return props.asOf } }), defineEmits() {},
      })
      return () => h('div')
    },
  })
  const Main = defineComponent({
    setup() {
      const panel = state.panel = setupScript('kanban/ProductionPanel',
        'load, showDetail, data, detail, busy, detailBusy, failed, date, changeDate, canLoad', {
          api, document, window, onMounted, onActivated, onDeactivated, defineProps: () => ({ daily }),
        })
      return () => panel.data.value ? h(Child, { canLoad: panel.canLoad, asOf: panel.data.value.read_at }) : h('div')
    },
  })
  const other = defineComponent({ render: () => h('div') })
  const app = renderer.createApp({ render: () => cached
    ? h(KeepAlive, null, { default: () => h(active.value ? Main : other) }) : h(Main) })
  app.mount(node('root'))
  return Object.assign(state, {
    hide(value) { document.hidden = value; listeners.forEach(fn => fn()) },
    tick() { for (const fn of [...timers]) { timers.delete(fn); fn() } },
    close() { app.unmount(); assert.equal(listeners.size + timers.size, 0) },
  })
}

const t = mount(), { calls, panel, active } = t
assert.equal(calls.length, 1)
calls[0].respond({ read_at: 'A' })
await settle()
calls[1].respond({ total: 50 })
await settle()
assert.equal(t.timers.size, 1)
t.list.params.card = 'X'
t.list.load(2)
panel.showDetail({ machine: '1' })
t.tick()
active.value = false
await settle()
assert.equal(calls.length, 5)
assert.ok(calls.slice(2).every(c => c.config.signal.aborted))
assert.ok(!panel.busy.value && !panel.detailBusy.value && !t.list.busy.value)
calls[2].respond({ total: 20 })
t.hide(true)
t.hide(false)
for (let i = 0; i < 3; i++) t.tick()
await settle()
assert.equal(calls.length, 5)
active.value = true
await settle()
t.hide(false)
assert.equal(calls.length, 6)
calls[5].reject(Error('offline'))
await settle()
assert.ok(panel.failed.value)
assert.equal(t.list.data.value.total, 50)
assert.equal(calls.length, 6)
t.tick()
calls[6].respond({ read_at: 'B' })
await settle()
assert.equal(calls.length, 9)
const children = calls.slice(7)
assert.ok(children.every(c => c.config.params.as_of === 'B'))
assert.equal(children.find(c => c.url === 'list').config.params.card, 'X')
children.forEach(c => c.respond(c.url === 'list' ? { total: 50 } : { detail: 'B' }))
await settle()
calls[3].respond({ detail: 'A' })
calls[4].respond({ read_at: 'A' })
await settle()
assert.equal(panel.detail.value, 'B')
assert.equal(panel.data.value.read_at, 'B')
assert.equal(t.timers.size, 1)
t.list.load(2)
calls[9].respond({ total: 20 })
await settle()
assert.equal(calls[10].config.params.page, 1)
t.hide(true)
assert.ok(calls[10].config.signal.aborted)
t.hide(false)
t.hide(true)
t.hide(false)
calls[11].respond({ read_at: 'C' })
await settle()
assert.ok(panel.busy.value)
assert.equal(calls.length, 13)
t.close()
assert.ok(calls[12].config.signal.aborted)

const plain = mount({ cached: false, hidden: true })
assert.equal(plain.calls.length, 0)
plain.hide(false)
assert.equal(plain.calls.length, 1)
plain.close()
const daily = mount({ daily: true })
daily.panel.date.value = '2026-11-01'
daily.panel.changeDate()
daily.active.value = false
daily.hide(true)
await settle()
assert.ok(!daily.calls[1].config.signal.aborted)
daily.calls[1].respond({ date: '2026-11-01', read_at: 'D' })
await settle()
daily.hide(false)
daily.active.value = true
await settle()
assert.equal(daily.panel.date.value, '2026-11-01')
assert.equal(daily.calls.length, 3)
assert.equal(daily.timers.size, 0)
daily.close()
assert.ok(daily.calls[2].config.signal.aborted)
console.log('Kanban refresh B01-B04 passed')
