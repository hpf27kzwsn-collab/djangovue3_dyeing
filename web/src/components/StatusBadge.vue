<script setup lang="ts">
import {computed} from 'vue'
import {statusStyle, type statusStyles} from '../business-status'
import MenuIcon from './MenuIcon.vue'

const props = defineProps<{domain:keyof typeof statusStyles;status:string;label?:string}>()
const badge = computed(()=>statusStyle(props.domain, props.status))
</script>

<template>
  <span class="status-badge" :data-state="status" :style="badge.style">
    <MenuIcon :name="badge.icon"/>{{ label || '状态未知' }}
  </span>
</template>

<style scoped>
.status-badge {
  width: fit-content;
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 3px 7px;
  border: 1px solid;
  border-radius: 6px;
  font-weight: 600;
  font-size: 13px;
  line-height: 1.5;
  white-space: nowrap;
}
.status-badge svg {
  font-size: 1.15em;
}
</style>
