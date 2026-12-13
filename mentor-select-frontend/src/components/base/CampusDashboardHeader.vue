<script setup lang="ts">
import CampusBuildingArt from './CampusBuildingArt.vue'

withDefaults(defineProps<{
  title: string
  description: string
  eyebrow?: string
}>(), { eyebrow: 'YANGJIANG VOCATIONAL COLLEGE' })
</script>

<template>
  <header class="campus-dashboard-heading">
    <div class="campus-dashboard-copy">
      <p class="campus-dashboard-eyebrow">{{ eyebrow }}</p>
      <h1 class="campus-dashboard-title">{{ title }}</h1>
      <p class="campus-dashboard-description">{{ description }}</p>
    </div>
    <div class="campus-dashboard-art" aria-hidden="true"><CampusBuildingArt /></div>
    <div v-if="$slots.actions" class="campus-dashboard-actions"><slot name="actions" /></div>
  </header>
</template>
