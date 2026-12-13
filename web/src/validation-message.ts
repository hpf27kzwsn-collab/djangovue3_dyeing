// DRF 的 msg 有时是异常对象的字符串，data 才是序列化后的校验提示。
export function validationMessage(body?: { msg?: string; data?: unknown } | null): string {
  const message = typeof body?.msg === 'string' ? body.msg : ''
  if (!message.includes('ErrorDetail(')) return message

  function messages(value: unknown): string[] {
    if (typeof value === 'string') return [value]
    if (value && typeof value === 'object') return Object.values(value).flatMap(messages)
    return []
  }
  return [...new Set(messages(body?.data).filter(Boolean))].join('；') || '校验未通过，请核对输入。'
}
