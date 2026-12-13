<script setup lang="ts">
import {computed} from 'vue'
import {swatchColor} from '../color-swatch'

const props = defineProps<{
  rgb?:string|number|null
  code?:string
  name?:string
  size?:'sm'|'md'|'lg'
  showValue?:boolean
}>()
const color = computed(()=>swatchColor(props.rgb))
</script>

<template>
  <span class="color-swatch" :data-size="size">
    <i v-if="color" aria-hidden="true" :style="{backgroundColor:color}"/>
    <span v-if="code || name">{{ code }} {{ name }}</span>
    <span v-else-if="showValue">{{ rgb ?? '—' }}</span>
    <span v-else-if="color">{{ color }}</span>
  </span>
</template>

<style scoped>
.color-swatch {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  overflow-wrap: anywhere;
  vertical-align: middle;
}
i {
  flex: none;
  width: 18px;
  height: 18px;
  border-radius: 4px;
  border: 1px solid var(--dye-ink-3);
}
[data-size="sm"] i {
  width: 14px;
  height: 14px;
}
[data-size="lg"] i {
  width: 26px;
  height: 26px;
}
</style>
