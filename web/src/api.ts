import axios, { type AxiosRequestConfig } from 'axios'
import { ElMessage } from 'element-plus'
import { validationMessage } from './validation-message'
export interface Result<T = any> {code: number; msg: string; data: T; page: number; limit: number; total: number; is_next?:boolean; is_previous?:boolean}
type RequestConfig = AxiosRequestConfig & { localForbidden?: boolean; localValidationError?: boolean; pdf?: boolean }
const client = axios.create()
client.interceptors.request.use(config => {
  const token = localStorage.getItem('access')
  if (token) config.headers.Authorization = `Bearer ${token}`
  return config
})
client.interceptors.response.use(response => response, async error => {
  if (axios.isCancel(error)) return Promise.reject(error)
  if (error.response?.status === 401 && localStorage.getItem('refresh') && !error.config.refreshed) {
    error.config.refreshed = true
    const refreshConfig:any={url:'/api/token/refresh/',method:'POST',data:{refresh:localStorage.getItem('refresh')},refreshed:true}
    const response = await client(refreshConfig)
    localStorage.setItem('access', response.data.access)
    localStorage.setItem('refresh', response.data.refresh)
    return client(error.config)
  }
  const url = String(error.config?.url || '')
  const finance = url.startsWith('/api/plugins/finance/') || /\/api\/(system|meta)\/erp_finance_/.test(url)
  let body = error.response?.data
  if ((finance || error.config?.pdf) && body instanceof Blob && body.type.includes('json')) body = JSON.parse(await body.text())
  const detail=body?.data
  if (!(error.config?.localValidationError && error.response?.status === 400)) {
    const fallback = error.code === 'ECONNABORTED' || error.code === 'ETIMEDOUT'
      ? '请求超时，未收到服务器响应。'
      : !error.response ? '无法连接服务器，请检查网络。'
      : error.response.status === 503 ? '服务暂不可用，请稍后再试。' : error.message
    ElMessage.error(detail?.sheet?`${detail.sheet}，第 ${detail.row} 行，${detail.field}：${typeof detail.detail==='string'?detail.detail:JSON.stringify(detail.detail)}`:validationMessage(body) || fallback)
  }
  if (error.response?.status === 401) {
    localStorage.removeItem('access'); localStorage.removeItem('refresh')
    window.location.href = url.startsWith('/api/plugins/erp/pdf/read/')
      ? '/login?' + new URLSearchParams({redirect: window.location.pathname + window.location.search})
      : '/login'
  }
  if(error.response?.status===403 && !finance && !error.config?.localForbidden)window.location.href='/401'
  return Promise.reject(error)
})
export async function api<T = any>(url: string, config: RequestConfig = {}): Promise<Result<T>> {
  return (await client({url, ...config})).data
}

const listPageSize = 200

export async function listAllRows<T = any>(url: string, params: Record<string, unknown> = {}): Promise<T[]> {
  const rows: T[] = []
  let page = 1
  for (;;) {
    const result = await api<T[]>(url, {params: {...params, page, limit: listPageSize}})
    rows.push(...result.data)
    if (!result.is_next) return rows
    page++
  }
}

export async function selectedRows<T = any>(url: string, key: string, ids: (string | number)[],
                                            params: Record<string, unknown> = {}): Promise<T[]> {
  const rows: T[] = []
  for (let offset = 0; offset < ids.length; offset += listPageSize) {
    const batch = ids.slice(offset, offset + listPageSize)
    rows.push(...await listAllRows<T>(url, {...params, [key + '__in']: batch.join(',')}))
  }
  return rows
}

export async function fetchFile(url: string, params = {}): Promise<Blob> {
  const response = await client.get(url, {responseType: 'blob', params})
  return response.data
}

export function fetchPdf(url: string, params = {}, signal?: AbortSignal, data?: object) {
  const config: RequestConfig = {responseType: 'blob', params, signal, pdf: true, localForbidden: true}
  return client<Blob>({url, ...config, method: data ? 'POST' : 'GET', data})
}

export async function download(url: string, filename: string, params = {}) {
  const href = URL.createObjectURL(await fetchFile(url, params))
  const link = document.createElement('a'); link.href = href; link.download = filename; link.click()
  URL.revokeObjectURL(href)
}

export function requestUuid() {
  const bytes = crypto.getRandomValues(new Uint8Array(16))
  bytes[6] = (bytes[6] & 15) | 64
  bytes[8] = (bytes[8] & 63) | 128
  const hex = Array.from(bytes, value => value.toString(16).padStart(2, '0')).join('')
  return [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16), hex.slice(16, 20), hex.slice(20)].join('-')
}

// 同一轮渲染只合并相同入口和固定条件的回显请求。完成后不缓存业务数据。
type LookupKey = string | number
type LabelBatch = {ids:Set<LookupKey>, promise:Promise<any[]>}
const pendingLabels = new Map<string,LabelBatch>()
export function batchLabels(scope:string, ids:LookupKey[], load:(ids:LookupKey[])=>Promise<any[]>, field:string) {
  if (!ids.length) return Promise.resolve([])
  let group=pendingLabels.get(scope)
  if (!group) {
    const keys=new Set<LookupKey>()
    const promise=Promise.resolve().then(()=>{
      pendingLabels.delete(scope)
      return load([...keys])
    })
    group={ids:keys,promise}
    pendingLabels.set(scope,group)
  }
  ids.forEach(id=>group.ids.add(id))
  return group.promise.then(rows=>rows.filter(row=>ids.some(id=>String(row[field])===String(id))))
}
