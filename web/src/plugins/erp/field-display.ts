import {computed, ref} from 'vue'

export interface FieldDisplayRule {
  entry: string
  mode: string
  region: string
  enabled: boolean
  required_fields: string[]
}

export interface DisplayField {
  key: string
  title: string
  is_query: boolean
}

function readPreferences(key: string | undefined): Record<string, boolean> {
  try {
    const saved = key && JSON.parse(localStorage.getItem(key) ?? '{}')
    return saved && typeof saved === 'object' && !Array.isArray(saved)
      ? Object.fromEntries(Object.entries(saved).filter((item): item is [string, boolean] => typeof item[1] === 'boolean'))
      : {}
  } catch {
    return {}
  }
}

export function useFieldDisplay(rule: () => FieldDisplayRule | undefined, account: () => number) {
  const key = computed(() => {
    const current = rule()
    return current && account() ? 'erp-field-display:' + JSON.stringify([account(), current.entry, current.mode, current.region]) : undefined
  })
  const stored = computed(() => readPreferences(key.value))
  const draft = ref<{key: string; fields: Record<string, boolean>}>()
  const preferences = computed(() => draft.value?.key === key.value ? draft.value?.fields ?? {} : stored.value)
  const enabled = computed(() => rule()?.enabled === true)
  const fixed = computed(() => new Set(rule()?.required_fields ?? []))

  function save(fields: Record<string, boolean>) {
    const storageKey = key.value
    if (!storageKey) return
    draft.value = {key: storageKey, fields}
    try {
      if (Object.keys(fields).length) localStorage.setItem(storageKey, JSON.stringify(fields))
      else localStorage.removeItem(storageKey)
    } catch {
      // The editor can still apply changes for the current visit.
    }
  }

  function resolve(fields: DisplayField[], required: Set<string>) {
    const allowed = fields.filter(field => field.is_query)
    const locked = new Set(allowed.filter(field => fixed.value.has(field.key) || required.has(field.key)).map(field => field.key))
    const shown = new Set(allowed.filter(field => !enabled.value || locked.has(field.key) || preferences.value[field.key] !== false).map(field => field.key))
    if (!shown.size && allowed.length) shown.add(allowed[0].key)
    return {allowed, locked, shown}
  }

  function options({allowed, locked, shown}: ReturnType<typeof resolve>) {
    return allowed.map(field => ({...field, shown: shown.has(field.key),
      locked: locked.has(field.key) || shown.size === 1 && shown.has(field.key)}))
  }

  return {
    enabled, resolve, options,
    change: (key: string, shown: boolean) => save({...preferences.value, [key]: shown}),
    reset: () => save({}),
  }
}
