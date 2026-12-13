<script setup lang="ts">
defineProps<{
  title: string
  description: string
  totalCount: number
  visibleCount: number
}>()
</script>

<template>
  <div class="management-page">
    <header class="management-heading">
      <div class="management-heading-copy">
        <p class="management-kicker">账号与权限</p>
        <h1 class="management-title">{{ title }}</h1>
        <p class="management-description">{{ description }}</p>
      </div>
      <div class="management-summary" aria-live="polite">
        <strong class="management-summary-count">{{ visibleCount }}</strong>
        <span>条记录</span>
        <span class="management-summary-divider" aria-hidden="true" />
        <span class="management-summary-total">共 {{ totalCount }} 条</span>
      </div>
    </header>

    <div class="management-toolbar">
      <div class="management-toolbar-filters">
        <slot name="filters" />
      </div>
      <div class="management-toolbar-actions">
        <slot name="actions" />
      </div>
    </div>

    <section class="management-table-section">
      <slot />
    </section>
  </div>
</template>
