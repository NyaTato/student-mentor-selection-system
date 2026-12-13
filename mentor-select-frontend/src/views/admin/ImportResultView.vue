<script setup lang="ts">
import { computed, onMounted, onUnmounted } from 'vue'
import { ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ArrowLeft } from '@element-plus/icons-vue'
import { useAdminStore } from '@/stores/admin'
import AppButton from '@/components/base/AppButton.vue'
import AppCard from '@/components/base/AppCard.vue'
import StatusBadge from '@/components/base/StatusBadge.vue'
import ImportLogDetail from '@/components/base/ImportLogDetail.vue'
import EmptyState from '@/components/base/EmptyState.vue'
import StateNotice from '@/components/base/StateNotice.vue'
import { formatDateTime } from '@/composables/useFormatTime'
import { getImportTaskStatusBadge, getRoleLabel } from '@/utils/badges'
import { ImportTaskStatus } from '@/types'
import { controlDurableTaskApi, downloadImportErrorReportApi, listDurableTasksApi, retryImportTaskApi, type DurableTaskResult } from '@/api/write-api'

const route = useRoute()
const router = useRouter()
const adminStore = useAdminStore()
const retrying = ref(false)
const durableTasks = ref<DurableTaskResult[]>([])
let refreshTimer: number | undefined

const taskId = computed(() => Number(route.query.taskId))

const task = computed(() =>
  adminStore.importTasks.find((t) => t.id === taskId.value) ?? null,
)

const logs = computed(() =>
  task.value ? adminStore.getImportLogsByTask(task.value.id) : [],
)

const legacyNeedsManualReview = computed(() => {
  if (!task.value || task.value.status !== ImportTaskStatus.PROCESSING || durableTasks.value.length) return false
  const started = Date.parse(task.value.createdAt)
  return Number.isFinite(started) && Date.now() - started > 5 * 60 * 1000
})

const canReimport = computed(() =>
  Boolean(task.value)
  && ![ImportTaskStatus.PENDING, ImportTaskStatus.PROCESSING].includes(task.value!.status)
  && !durableTasks.value.some((row) => ['PENDING', 'RUNNING', 'RETRY'].includes(row.status)),
)

/* 重新导入 — 跳回 Excel 导入页 */
function handleReimport() {
  if (!task.value) return
  router.push(`/admin/excel-import?role=${task.value.role}`)
}

function goBack() {
  router.push('/admin/excel-import')
}

async function downloadErrorReport() {
  if (!task.value || task.value.failureCount === 0) return
  try {
    const blob = await downloadImportErrorReportApi(task.value.id)
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = `导入错误报告_${task.value.id}.xlsx`
    link.click()
    window.setTimeout(() => URL.revokeObjectURL(url), 1000)
  } catch (error) {
    alert(error instanceof Error ? error.message : '错误报告下载失败')
  }
}

async function retryFailedImport() {
  if (!task.value || task.value.status !== 'FAILED') return
  try {
    const retryTask = await retryImportTaskApi(task.value.id)
    durableTasks.value = [...durableTasks.value, retryTask]
    retrying.value = true
    await pollTask()
  } catch (error) {
    alert(error instanceof Error ? error.message : '重新排队失败')
  }
}

async function cancelWorkerTask(workerTask: DurableTaskResult) {
  if (!confirm(`确认请求安全取消任务 #${workerTask.id}？已提交的业务事务不会回滚。`)) return
  try {
    await controlDurableTaskApi(workerTask.id, 'cancel')
    await pollTask()
  } catch (error) {
    alert(error instanceof Error ? error.message : '取消任务失败')
  }
}

/* 统计 */
const stats = computed(() => {
  if (!task.value) return { total: 0, success: 0, fail: 0 }
  return {
    total: task.value.totalRows,
    success: task.value.successCount,
    fail: task.value.failureCount,
  }
})

async function refreshTask() {
  if (!taskId.value || !adminStore.currentAcademicYearId) return
  try {
    await Promise.all([
      adminStore.refreshImportHistoryForCurrentYear(),
      adminStore.refreshImportTaskLogs(taskId.value),
      listDurableTasksApi('excel_import', taskId.value).then((rows) => { durableTasks.value = rows }),
    ])
    const activeWorkerTask = durableTasks.value.some((row) => ['PENDING', 'RUNNING', 'RETRY'].includes(row.status))
    if (retrying.value && !activeWorkerTask) retrying.value = false
  } catch {
    // Keep the last server-confirmed state visible; the next poll retries.
  }
}

function shouldContinuePolling(): boolean {
  if (!task.value || legacyNeedsManualReview.value) return false
  return retrying.value
    || [ImportTaskStatus.PENDING, ImportTaskStatus.PROCESSING].includes(task.value.status)
    || durableTasks.value.some((row) => ['PENDING', 'RUNNING', 'RETRY'].includes(row.status))
}

async function pollTask() {
  await refreshTask()
  if (refreshTimer !== undefined) window.clearTimeout(refreshTimer)
  if (shouldContinuePolling()) {
    refreshTimer = window.setTimeout(() => { void pollTask() }, 5000)
  }
}

onMounted(() => {
  void pollTask()
})
onUnmounted(() => { if (refreshTimer !== undefined) window.clearTimeout(refreshTimer) })
</script>

<template>
  <div class="page-container">
    <div class="page-header">
      <AppButton variant="tertiary" @click="goBack">
        <el-icon><ArrowLeft /></el-icon>
        返回
      </AppButton>
      <h1 class="page-title">导入结果详情</h1>
    </div>

    <template v-if="task">
      <!-- 任务摘要 -->
      <section class="section">
        <h2 class="section-title">任务信息</h2>
        <StateNotice v-if="legacyNeedsManualReview">
          <StatusBadge variant="warning" label="需人工核对" />
          <span>该旧版导入记录没有关联 Worker 租约或执行历史，可能已有部分账号写入。系统不会自动重跑；请先核对逐行日志和账号状态。</span>
        </StateNotice>
        <AppCard variant="default">
          <div class="task-summary">
            <div class="summary-row">
              <span class="summary-label">任务 ID</span>
              <span class="summary-value">#{{ task.id }}</span>
            </div>
            <div class="summary-row">
              <span class="summary-label">导入角色</span>
              <span class="summary-value">{{ getRoleLabel(task.role) }}</span>
            </div>
            <div class="summary-row">
              <span class="summary-label">文件名</span>
              <span class="summary-value">{{ task.fileName }}</span>
            </div>
            <div class="summary-row">
              <span class="summary-label">状态</span>
              <StatusBadge :variant="getImportTaskStatusBadge(task.status).variant" :label="getImportTaskStatusBadge(task.status).label" />
            </div>
            <div class="summary-row">
              <span class="summary-label">创建时间</span>
              <span class="summary-value">{{ formatDateTime(task.createdAt) }}</span>
            </div>
            <div class="summary-row">
              <span class="summary-label">完成时间</span>
              <span class="summary-value">{{ formatDateTime(task.completedAt ?? undefined) }}</span>
            </div>
          </div>
        </AppCard>
      </section>

      <section v-if="durableTasks.length" class="section">
        <h2 class="section-title">Worker 任务执行历史</h2>
        <AppCard v-for="workerTask in durableTasks" :key="workerTask.id" variant="default">
          <div class="task-summary">
            <div class="summary-row"><span class="summary-label">任务 / 状态</span><span class="summary-value">#{{ workerTask.id }} · {{ workerTask.status }}</span></div>
            <div class="summary-row"><span class="summary-label">尝试次数</span><span class="summary-value">{{ workerTask.attempt_count }} / {{ workerTask.max_attempts }}</span></div>
            <div class="summary-row"><span class="summary-label">开始 / 完成</span><span class="summary-value">{{ formatDateTime(workerTask.started_at ?? undefined) }} / {{ formatDateTime(workerTask.finished_at ?? undefined) }}</span></div>
            <div class="summary-row"><span class="summary-label">最近错误</span><span class="summary-value">{{ workerTask.error_message || '—' }}</span></div>
          </div>
          <details v-if="workerTask.attempt_history.length" class="attempt-history">
            <summary>展开每次执行（{{ workerTask.attempt_history.length }} 次）</summary>
            <div v-for="attempt in workerTask.attempt_history" :key="attempt.id" class="attempt-row">
              第 {{ attempt.attempt_number }} 次 · {{ attempt.status }} · Worker {{ attempt.worker_id }} ·
              开始 {{ formatDateTime(attempt.started_at) }} · 心跳 {{ formatDateTime(attempt.heartbeat_at ?? undefined) }}
              <span v-if="attempt.error_message"> · {{ attempt.error_message }}</span>
            </div>
          </details>
          <div v-if="['PENDING', 'RUNNING', 'RETRY'].includes(workerTask.status)" class="actions">
            <AppButton variant="tertiary" @click="cancelWorkerTask(workerTask)">请求取消</AppButton>
          </div>
        </AppCard>
      </section>

      <!-- 统计 -->
      <section class="section">
        <h2 class="section-title">导入统计</h2>
        <div class="stats-grid">
          <AppCard variant="compact">
            <div class="stat-item">
              <span class="stat-label">总行数</span>
              <span class="stat-value">{{ stats.total }}</span>
            </div>
          </AppCard>
          <AppCard variant="compact">
            <div class="stat-item">
              <span class="stat-label">成功</span>
              <span class="stat-value stat-success">{{ stats.success }}</span>
            </div>
          </AppCard>
          <AppCard variant="compact">
            <div class="stat-item">
              <span class="stat-label">失败</span>
              <span class="stat-value stat-fail">{{ stats.fail }}</span>
            </div>
          </AppCard>
        </div>
      </section>

      <!-- 日志详情 -->
      <section class="section">
        <h2 class="section-title">行日志详情</h2>
        <AppCard variant="default">
          <ImportLogDetail :logs="logs" />
        </AppCard>
      </section>

      <!-- 操作 -->
      <section class="section">
        <div class="actions">
          <AppButton
            v-if="stats.fail > 0"
            variant="tertiary"
            @click="downloadErrorReport"
          >
            下载错误行报告
          </AppButton>
          <AppButton v-if="task.retryAvailable" variant="tertiary" @click="retryFailedImport">重试导入任务</AppButton>
          <AppButton v-if="canReimport && !legacyNeedsManualReview" variant="primary" @click="handleReimport">
            重新导入
          </AppButton>
        </div>
      </section>
    </template>

    <AppCard v-else variant="default">
      <EmptyState title="未找到任务" description="该任务不存在或已被删除">
        <AppButton variant="primary" @click="goBack">返回导入页</AppButton>
      </EmptyState>
    </AppCard>
  </div>
</template>

<style scoped>
.page-container {
  width: 100%;
  max-width: none;
}

.page-header {
  display: flex;
  align-items: center;
  gap: var(--spacing-md);
  margin-bottom: var(--spacing-lg);
}

.page-title {
  font-size: var(--text-headline);
  font-weight: var(--text-headline-weight);
  color: var(--color-ink);
}

.section {
  margin-bottom: var(--spacing-lg);
  display: flex;
  flex-direction: column;
  gap: var(--spacing-sm);
}

.section-title {
  font-size: var(--text-subhead);
  font-weight: var(--text-card-title-weight);
  color: var(--color-ink);
}

.task-summary {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(240px, 1fr));
  gap: var(--spacing-sm) var(--spacing-md);
}

.summary-row {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.summary-label {
  font-size: var(--text-caption);
  color: var(--color-ink-subtle);
}

.summary-value {
  font-size: var(--text-body-sm);
  color: var(--color-ink);
  font-weight: 500;
}

.stats-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
  gap: var(--spacing-sm);
}

.stat-item {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: var(--spacing-xs);
}

.stat-label {
  font-size: var(--text-caption);
  color: var(--color-ink-subtle);
}

.stat-value {
  font-size: var(--text-display-md);
  font-weight: var(--text-display-md-weight);
  color: var(--color-ink);
}

.stat-success {
  color: var(--color-semantic-success);
}

.stat-fail {
  color: var(--color-semantic-error);
}

.actions {
  display: flex;
  justify-content: flex-end;
}

.attempt-history {
  margin-top: var(--spacing-sm);
  padding-top: var(--spacing-sm);
  border-top: 1px solid var(--color-hairline);
  color: var(--color-ink-subtle);
  font-size: var(--text-caption);
}

.attempt-history summary {
  cursor: pointer;
}

.attempt-row {
  padding: 4px 0;
  overflow-wrap: anywhere;
}
</style>
