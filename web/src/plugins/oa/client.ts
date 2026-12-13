import {api} from '../../api'
import {onActivated, onDeactivated} from 'vue'

// 首次挂载由页面自行加载。仅在从其他标签返回时更新缓存页。
export function onOaReturn(refresh: () => void) {
  let inactive = false
  onDeactivated(() => { inactive = true })
  onActivated(() => {
    if (!inactive) return
    inactive = false
    return refresh()
  })
}

const clock = new Intl.DateTimeFormat('sv-SE', {
  timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit',
  hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23',
})
export function oaTime(value?: string) {
  if (!value) return '—'
  if (!/(Z|[+-]\d\d:\d\d)$/.test(value)) return value
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? value : clock.format(date)
}

export function oa<T = any>(path: string, options?: Parameters<typeof api<T>>[1]) {
  return api<T>('/api/plugins/oa/' + path, options)
}

export const statuses: Record<string, string> = {
  draft: '草稿', running: '审批中', returned: '退回发起人',
  approved: '已通过', withdrawn: '已撤回', terminated: '已拒绝',
}
export const states: Record<string, string> = {
  ...statuses, assigned: '分配待办', submitted: '提交', unassigned: '待指定处理人',
  pending: '待办理', waiting: '等待', rejected: '拒绝', returned_previous: '退回上一审批节点',
  canceled: '已取消', transferred: '转交', copied: '抄送', auto_approved: '自动同意',
  node_completed: '节点通过', fields_edited: '修改表单', reminded: '催办', comment: '评论',
  biz_reopened: 'ERP 反审核',
}

export const primaryNode = () => ({
  type: 1, key: crypto.randomUUID(), nodeName: '审批人', settype: 'dept_leader', mode: 'or', level: 1,
})

export function pickNodes(node: any): any[] {
  if (!node) return []
  return [
    ...(node.settype === 'initiator_pick' ? [node] : []),
    ...(node.conditionNodes || []).flatMap((branch: any) => pickNodes(branch.childNode)),
    ...pickNodes(node.childNode),
  ]
}
