export interface SwipeLabel {
  template: string
  title: string
  width: number
  height: number
  columns: number
  fields: { name: string; value: string | null }[]
  qr: string | null
}

export async function printSwipeLabels(frame: HTMLIFrameElement, label: SwipeLabel, copies: number) {
  const page = frame.contentDocument
  const printer = frame.contentWindow
  if (!page || !printer) throw new Error('打印预览不可用')
  page.head.replaceChildren()
  page.body.replaceChildren()
  page.title = label.title
  const style = page.createElement('style')
  style.textContent = [
    '@page { size: ' + label.width + 'mm ' + label.height + 'mm; margin: 0; }',
    'body { margin: 0; font: 6pt/1.1 sans-serif; color: #111; }',
    '.page { width: ' + label.width + 'mm; height: ' + label.height + 'mm; display: grid;',
    'grid-template-columns: repeat(' + label.columns + ', minmax(0, 1fr)); break-after: page; }',
    '.page:last-child { break-after: auto; }',
    '.label { box-sizing: border-box; padding: 1mm; display: flex; align-items: center; min-width: 0;',
    'min-height: 0; overflow: hidden; gap: .5mm; }',
    '.label.external { padding-block: .4mm; line-height: 1; }',
    '.fields { min-width: 0; overflow-wrap: anywhere; } .remark { white-space: pre-wrap; }',
    '.qr { width: 10mm; height: 10mm; flex: none; }',
  ].join(' ')
  page.head.append(style)
  const images: HTMLImageElement[] = []
  for (let offset = 0; offset < copies; offset += label.columns) {
    const sheet = page.createElement('section')
    sheet.className = 'page'
    for (let index = offset; index < Math.min(offset + label.columns, copies); index++) {
      const article = page.createElement('article')
      article.className = 'label'
      if (label.template === 'H122') article.classList.add('external')
      const fields = page.createElement('div')
      fields.className = 'fields'
      for (const field of label.fields) {
        const line = page.createElement('div')
        const isRemark = field.name === '备注'
        if (isRemark) line.className = 'remark'
        line.textContent = field.name + ' ' + (field.value || (isRemark ? '' : '—'))
        fields.append(line)
      }
      article.append(fields)
      if (label.qr) {
        const qr = page.createElement('img')
        qr.className = 'qr'
        qr.alt = '工卡二维码'
        qr.src = label.qr
        images.push(qr)
        article.append(qr)
      }
      sheet.append(article)
    }
    page.body.append(sheet)
  }
  await Promise.all(images.map(img => img.decode()))
  printer.focus()
  printer.print()
}
