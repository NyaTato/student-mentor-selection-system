<script setup lang="ts">
import { computed } from 'vue'
import { Calendar } from '@element-plus/icons-vue'
import { useAdminStore } from '@/stores/admin'
import { AcademicYearStatus } from '@/types'

/* DISPLAY 变体：学生/导师端仅显示文本，不可点击 */
withDefaults(
  defineProps<{
    variant?: 'selector' | 'display'
  }>(),
  {
    variant: 'selector',
  },
)

const adminStore = useAdminStore()

const currentYear = computed(() => adminStore.currentAcademicYear)
const years = computed(() =>
  [...adminStore.academicYears].sort((a, b) => b.startYear - a.startYear),
)

function statusLabel(status: AcademicYearStatus): string {
  switch (status) {
    case AcademicYearStatus.ACTIVE:
      return '进行中'
    case AcademicYearStatus.CLOSED:
      return '已结束'
    case AcademicYearStatus.DRAFT:
      return '草稿'
    default:
      return '—'
  }
}

async function handleSwitch(id: number) {
  await adminStore.switchAcademicYear(id)
}
</script>

<template>
  <!-- 管理员顶栏全局选择器 -->
  <template v-if="variant === 'selector'">
    <el-select
      v-if="years.length > 0"
      :model-value="adminStore.currentAcademicYearId || undefined"
      class="year-selector"
      size="small"
      aria-label="切换当前学年"
      :title="currentYear?.name ?? '选择学年'"
      @change="handleSwitch"
    >
      <el-option
        v-for="y in years"
        :key="y.id"
        :value="y.id"
        :label="`${y.name} · ${statusLabel(y.status)}`"
      />
    </el-select>
    <span v-else class="year-empty" role="status">未配置学年</span>
  </template>

  <!-- 学生/导师端只读文本 -->
  <span
    v-else
    class="year-display"
    :aria-label="`当前学年：${currentYear?.name ?? '—'}`"
    :title="currentYear?.name ?? '—'"
  >
    <el-icon class="year-display-icon"><Calendar /></el-icon>
    <span class="year-display-text">{{ currentYear?.name ?? '—' }}</span>
  </span>
</template>

<style scoped>
.year-selector {
  width: 200px;
}

.year-empty {
  color: var(--color-ink-muted);
  font-size: var(--text-body-sm);
}

.year-display {
  display: inline-flex;
  align-items: center;
  gap: var(--spacing-xs);
  font-size: var(--text-body-sm);
  color: var(--color-ink-muted);
}

.year-display-icon {
  font-size: 14px;
  color: var(--color-ink-subtle);
}

.year-display-text {
  font-weight: 500;
}
</style>
