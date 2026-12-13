<script setup lang="ts">
defineProps<{title:string;description?:string}>()
</script>

<template>
  <header class="page-heading">
    <div>
      <h1>{{ title }}</h1>
      <p v-if="description">{{ description }}</p>
    </div>
    <slot/>
  </header>
</template>

<style scoped>
h1 {
  font-size: 20px;
  margin: 0;
  font-weight: 600;
}
p {
  color: var(--dye-ink-2);
  margin: 6px 0 0;
  line-height: 1.6;
}
.page-heading {
  gap: 12px;
  flex-wrap: wrap;
}
</style>
