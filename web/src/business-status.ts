// Labels come from the business module or the authorized API response.
export const statusStyles = {
  machine: {
    running: ['run','tabler:player-play'],
    scheduled: ['queue','tabler:clock'],
    review: ['danger','tabler:alert-triangle'],
    idle: ['neutral','tabler:circle-dashed'],
    stopped: ['muted','tabler:ban'],
  },
  event: {
    pause: ['warning','tabler:player-pause'],
    abnormal: ['danger','tabler:alert-circle'],
    review: ['danger','tabler:alert-triangle'],
  },
  approval: {
    draft: ['neutral','tabler:file-text'],
    running: ['info','tabler:clock'],
    returned: ['warning','tabler:arrow-back-up'],
    approved: ['success','tabler:circle-check'],
    withdrawn: ['muted','tabler:arrow-back-up'],
    terminated: ['danger','tabler:circle-x'],
  },
} as const

export function statusStyle(domain: keyof typeof statusStyles, key: string) {
  const map: Record<string,readonly [string,string]> = statusStyles[domain]
  const [tone,icon] = Object.hasOwn(map,key) ? map[key] : ['neutral','tabler:help']
  const token = '--dye-state-' + tone
  return {icon, style:{
    color:'var('+token+'-text)',
    backgroundColor:'var('+token+'-bg)',
    borderColor:'var('+token+'-border)',
  }}
}
