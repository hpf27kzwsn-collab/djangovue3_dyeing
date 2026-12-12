import {api} from '../../api'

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
  canceled: '已取消', transferred: '转交', reassigned: '管理员转交', copied: '抄送', auto_approved: '自动同意',
  node_completed: '节点通过', fields_edited: '修改表单', reminded: '催办', comment: '评论',
  equipment_submitted:'提交验收',equipment_return:'退回验收',equipment_cancel:'取消验收',
  equipment_confirm:'确认验收',equipment_withdraw:'撤销验收',equipment_identify:'补录设备编号',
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
