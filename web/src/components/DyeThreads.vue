<template>
  <svg aria-hidden="true" class="dye-threads" viewBox="0 0 800 310" preserveAspectRatio="none">
    <path v-for="i in 64" :key="i"
      :d="'M-15 '+(95+i*2.7)+' C240 '+(385-i*3)+' 445 '+(-170+i*5)+' 825 '+(56+i*2.2)" />
  </svg>
</template>

<style scoped>
.dye-threads {
  position: absolute;
  bottom: 0;
  right: 0;
  width: 100%;
  height: 100%;
  fill: none;
  stroke: currentColor;
  stroke-width: .8;
  pointer-events: none;
  opacity: .35;
  mask-image: linear-gradient(to right, transparent, black 24%);
}
</style>
