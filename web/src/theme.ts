// Only derive display values. The stored color remains the user's choice.
function luminance(hex: string) {
  const channels = [1, 3, 5].map(i => {
    const v = parseInt(hex.slice(i, i + 2), 16) / 255
    return v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4
  })
  return channels[0] * 0.2126 + channels[1] * 0.7152 + channels[2] * 0.0722
}
export function readable(color: string, background: string, fallback: string) {
  const a = luminance(color) + 0.05, b = luminance(background) + 0.05
  return Math.max(a / b, b / a) >= 4.5 ? color : fallback
}
export function applyPalette(style: CSSStyleDeclaration, saved: string, dark: boolean) {
  const primary = dark && saved === '#24508f' ? '#93c5fd' : saved
  const ink = luminance(primary) > 0.179 ? '#000000' : '#ffffff'
  const text = readable(primary, dark ? '#20365a' : '#eef3fa', dark ? '#93c5fd' : '#24508f')
  const hover = 'color-mix(in srgb, '+primary+' 86%, '+(ink === '#ffffff' ? 'black' : 'white')+')'
  style.setProperty('--dye-primary', primary)
  style.setProperty('--dye-on-primary', ink)
  style.setProperty('--dye-primary-text', text)
  style.setProperty('--dye-primary-hover', hover)
  style.setProperty('--el-color-primary', primary)
  style.setProperty('--el-color-primary-dark-2', hover)
  for (let i = 1; i < 10; i++) {
    style.setProperty('--el-color-primary-light-' + i,
      'color-mix(in srgb, '+primary+' '+(100-i*10)+'%, var(--dye-surface))')
  }
}
