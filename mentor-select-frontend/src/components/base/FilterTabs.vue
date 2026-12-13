<script setup lang="ts" generic="T extends string | number">
interface FilterOption {
  label: string
  value: T
}

defineProps<{
  options: FilterOption[]
  modelValue: T
}>()

defineEmits<{
  'update:modelValue': [value: T]
}>()
</script>

<template>
  <div class="filter-options">
    <button
      v-for="opt in options"
      :key="opt.value"
      :class="['filter-btn', { active: modelValue === opt.value }]"
      @click="$emit('update:modelValue', opt.value)"
    >
      {{ opt.label }}
    </button>
  </div>
</template>

<style scoped>
.filter-options {
  display: flex;
  flex: 0 1 auto;
  max-width: 100%;
  gap: var(--spacing-xxs);
  background: var(--color-surface-2);
  padding: 2px;
  border-radius: var(--rounded-md);
  overflow-x: auto;
  overscroll-behavior-x: contain;
  scrollbar-width: thin;
}

.filter-btn {
  flex: 0 0 auto;
  padding: 4px 12px;
  border: none;
  background: transparent;
  color: var(--color-ink-muted);
  font-size: var(--text-body-sm);
  border-radius: var(--rounded-sm);
  cursor: pointer;
  white-space: nowrap;
  transition: background 0.15s, color 0.15s;
}

.filter-btn:hover {
  color: var(--color-ink);
}

.filter-btn.active {
  background: var(--color-surface-1);
  color: var(--color-ink);
  font-weight: 500;
  box-shadow: var(--shadow-sm);
}
</style>
