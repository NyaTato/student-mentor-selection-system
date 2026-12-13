<script setup lang="ts">
import { computed } from 'vue'
import { StudentStatus } from '@/types'

const props = defineProps<{
  status: StudentStatus
}>()

const isAdmitted = computed(() =>
  props.status === StudentStatus.ACCEPTED || props.status === StudentStatus.ROUND2_MATCHED,
)
const config = computed(() => isAdmitted.value
  ? { label: '已录取', color: 'var(--color-semantic-success)', bg: 'var(--color-success-bg)' }
  : { label: '待录取', color: 'var(--color-semantic-warning)', bg: 'var(--color-warning-bg)' },
)
</script>

<template>
  <div class="student-status-card">
    <div class="status-indicator" :style="{ background: config.color }" />
    <div class="status-icon" :style="{ background: config.bg }">
      <span :style="{ color: config.color }">●</span>
    </div>
    <div class="status-text">
      <div class="status-label">{{ config.label }}</div>
    </div>
  </div>
</template>

<style scoped>
.student-status-card {
  display: flex;
  align-items: center;
  gap: var(--spacing-md);
  background: var(--color-card);
  border-radius: var(--rounded-lg);
  border: 1px solid var(--color-hairline);
  box-shadow: var(--shadow-card);
  padding: var(--spacing-lg);
  position: relative;
  overflow: hidden;
}

.status-indicator {
  position: absolute;
  left: 0;
  top: 0;
  bottom: 0;
  width: 4px;
}

.status-icon {
  display: flex;
  align-items: center;
  justify-content: center;
  width: 40px;
  height: 40px;
  border-radius: var(--rounded-md);
  font-size: 20px;
}

.status-label {
  font-size: var(--text-card-title);
  font-weight: var(--text-card-title-weight);
  color: var(--color-ink-muted);
}
</style>
