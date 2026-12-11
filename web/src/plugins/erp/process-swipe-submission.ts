import { ref } from 'vue'
import axios from 'axios'
import { api } from '../../api'

export const swipeApi = '/api/plugins/erp/process-swipe/'

export const swipeOperations = {
  submit: '工序报工', attendance: '考勤', registration: '染色登记', label: '标签打印',
  correction: '更正报工', withdrawal: '撤回报工', inspection: '异常处理', 'shift-transfer': '调班',
}

type Operation = keyof typeof swipeOperations
type Payload = Record<string, unknown>
export interface SwipeLabel {
  template: string
  title: string
  width: number
  height: number
  columns: number
  fields: { name: string; value: string | null }[]
  qr: string | null
}
export interface PrintResult { request_id: string; number: string; copies: number; label: SwipeLabel }
interface ReceiptResult {
  number?: string
  work?: { number: string }
  record?: { number: string }
  label?: SwipeLabel
  copies?: number
}
interface Pending {
  operation: Operation
  body: Payload & { request_id: string; station: string }
}
interface Confirmation {
  operation: Operation
  requestId: string
  result: ReceiptResult
}

function uuid() {
  const bytes = crypto.getRandomValues(new Uint8Array(16))
  bytes[6] = (bytes[6] & 15) | 64
  bytes[8] = (bytes[8] & 63) | 128
  const hex = Array.from(bytes, value => value.toString(16).padStart(2, '0')).join('')
  return [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16), hex.slice(16, 20), hex.slice(20)].join('-')
}

export function swipeError(error: unknown) {
  return axios.isAxiosError(error) ? { status: error.response?.status, body: error.response?.data } : {}
}

export function useSwipeSubmission(accountId: number) {
  const storageKey = 'erp-swipe-pending:' + accountId
  const stored = sessionStorage.getItem(storageKey)
  const pending = ref<Pending | null>(stored ? JSON.parse(stored) : null)
  const working = ref(false)
  const checked = ref(false)
  const confirmation = ref<Confirmation>()

  function remember(value: Pending | null) {
    if (value) sessionStorage.setItem(storageKey, JSON.stringify(value))
    else sessionStorage.removeItem(storageKey)
    pending.value = value
    checked.value = false
  }

  async function send<T>(item: Pending, retry = false): Promise<T> {
    working.value = true
    try {
      const response = await api<T>(swipeApi + item.operation + '/', {
        method: 'post', data: item.body, timeout: 15000, localForbidden: true,
      })
      if (response.code !== 2000) throw new Error('未收到有效的工作台回执')
      remember(null)
      return response.data
    } catch (error) {
      const { status, body } = swipeError(error)
      if (status && body?.code === status && ([400, 409].includes(status) || (!retry && status === 403))) {
        remember(null)
      }
      throw error
    } finally {
      working.value = false
    }
  }

  function submit<T>(operation: Operation, body: Payload & { station: string }) {
    const item = { operation, body: { ...body, request_id: uuid() } }
    confirmation.value = undefined
    remember(item)
    return send<T>(item)
  }

  async function check() {
    const item = pending.value
    if (!item || working.value) return
    checked.value = false
    working.value = true
    try {
      const { data } = await api<{ state: 'unknown' } | { state: 'committed'; result: ReceiptResult }>(
        swipeApi + 'recover/', {
          params: { operation: item.operation, request_id: item.body.request_id },
          timeout: 15000, localForbidden: true,
        })
      if (data.state === 'committed') {
        confirmation.value = { operation: item.operation, requestId: item.body.request_id, result: data.result }
        remember(null)
      } else {
        checked.value = true
      }
    } finally {
      working.value = false
    }
  }

  async function retry() {
    const item = pending.value
    if (!item || working.value || !checked.value) return
    checked.value = false
    const result = await send<ReceiptResult>(item, true)
    confirmation.value = { operation: item.operation, requestId: item.body.request_id, result }
  }

  return { pending, working, checked, confirmation, submit, check, retry }
}

export type SwipeSubmit = ReturnType<typeof useSwipeSubmission>['submit']
