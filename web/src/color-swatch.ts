export function swatchColor(rgb?: string | number | null) {
  if (typeof rgb === 'string') return /^#[0-9a-f]{6}$/i.test(rgb) ? rgb : undefined
  if (typeof rgb !== 'number' || !Number.isInteger(rgb) || rgb < -0x1000000 || rgb > 0xffffff) return
  // Legacy ColorNum formulas store the low 24 bits in a signed integer.
  return '#' + (rgb & 0xffffff).toString(16).padStart(6,'0')
}
