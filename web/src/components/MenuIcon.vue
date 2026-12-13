<script setup lang="ts">
import {computed} from 'vue'
import * as elements from '@element-plus/icons-vue'
import {Icon} from '@iconify/vue'
import subset from '../icons/subset.json'
import {menuIcon} from '../menu-icons'
import type {Menu} from '../store'

const props = defineProps<{name?:string;menu?:Menu}>()
const name = computed(() => props.name?.trim() || '')
const image = computed(() => {
  const src = name.value
  if (/^data:image\//i.test(src)) return src
  if (!/^(?:https?:\/\/|\/|\.\.?\/)/i.test(src)) return ''
  try {
    const url = new URL(src,location.href)
    return url.origin === location.origin ? url.href : ''
  } catch { return '' }
})
const component = computed(() => {
  const key = name.value.startsWith('ep:')
    ? name.value.slice(3).replace(/(?:^|-)(\w)/g, (_,c) => c.toUpperCase())
    : name.value
  return Object.hasOwn(elements,key) ? elements[key as keyof typeof elements] : null
})
// Passing an icon object (never an unresolved string) keeps Iconify offline.
const data = computed(() => {
  const key = Object.hasOwn(subset,name.value) ? name.value : menuIcon(props.menu)
  return subset[key as keyof typeof subset]
})
</script>

<template>
  <img v-if="image" :src="image" alt="" class="menu-image-icon"/>
  <component v-else-if="component" :is="component" aria-hidden="true"/>
  <Icon v-else :icon="data" aria-hidden="true"/>
</template>

<style scoped>
.menu-image-icon {
  width: 1em;
  height: 1em;
  object-fit: contain;
  vertical-align: middle;
}
</style>
