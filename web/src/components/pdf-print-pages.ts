import {getDocument, GlobalWorkerOptions} from 'pdfjs-dist'
import workerUrl from 'pdfjs-dist/build/pdf.worker.min.mjs?url'

GlobalWorkerOptions.workerSrc = workerUrl

export function openPreview(url: string) {
  return getDocument({url, useWasm: false})
}

export async function renderPrintPages(file: Blob, signal: AbortSignal, scale = 2) {
  const data = await file.arrayBuffer()
  signal.throwIfAborted()
  const loading = getDocument({data, useWasm: false})
  const cancel = () => { void loading.destroy().catch(() => {}) }
  signal.addEventListener('abort', cancel, {once: true})
  const urls: string[] = []
  try {
    const pdf = await loading.promise
    const canvas = document.createElement('canvas')
    for (let number = 1; number <= pdf.numPages; number++) {
      signal.throwIfAborted()
      const page = await pdf.getPage(number)
      const viewport = page.getViewport({scale})
      canvas.width = Math.ceil(viewport.width)
      canvas.height = Math.ceil(viewport.height)
      await page.render({canvas, viewport}).promise
      const image = await new Promise<Blob | null>(resolve => canvas.toBlob(resolve))
      if (!image) throw new Error('无法生成打印页。')
      urls.push(URL.createObjectURL(image))
      page.cleanup()
    }
    signal.throwIfAborted()
    return urls
  } catch (error) {
    urls.forEach(url => URL.revokeObjectURL(url))
    throw error
  } finally {
    signal.removeEventListener('abort', cancel)
    if (!signal.aborted) await loading.destroy()
  }
}
