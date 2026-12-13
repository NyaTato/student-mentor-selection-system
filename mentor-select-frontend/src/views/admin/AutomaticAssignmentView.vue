<script setup lang="ts">
import { ref, computed, watch, onMounted, onBeforeUnmount } from 'vue'
import { useRouter } from 'vue-router'
import { useAdminStore } from '@/stores/admin'
import { SystemState } from '@/types'
import AppButton from '@/components/base/AppButton.vue'
import AppCard from '@/components/base/AppCard.vue'
import StatusBadge from '@/components/base/StatusBadge.vue'
import StateNotice from '@/components/base/StateNotice.vue'
import AutoAssignPreview from '@/components/base/AutoAssignPreview.vue'
import EmptyState from '@/components/base/EmptyState.vue'
import { formatDateTime } from '@/composables/useFormatTime'
import { getAutoAssignmentStatusBadge } from '@/utils/badges'
import { controlDurableTaskApi, listDurableTasksApi, type DurableTaskResult } from '@/api/write-api'

const adminStore = useAdminStore()
const router = useRouter()

watch(
  () => adminStore.currentAcademicYearId,
  () => { void adminStore.refreshAutoAssignmentTeamGuard() },
  { immediate: true },
)

/* R10-02 / PROJECT.md 9.5：仅 AUTO_ASSIGN / FINISHED 可执行自动分配 */
const canExecute = computed(
  () =>
    adminStore.systemState === SystemState.AUTO_ASSIGN ||
    adminStore.systemState === SystemState.FINISHED,
)

const isExecuting = ref(false)
const durableTasks = ref<DurableTaskResult[]>([])
let taskPoll: ReturnType<typeof setTimeout> | undefined

async function refreshDurableTasks() {
  try {
    const groups = await Promise.all([
      listDurableTasksApi('auto_assignment'),
      listDurableTasksApi('first_round_auto_admission'),
    ])
    durableTasks.value = groups.flat().sort((left, right) =>
      Date.parse(right.created_at) - Date.parse(left.created_at),
    )
  } catch { /* surface via page state on the next refresh */ }
  finally {
    if (taskPoll) clearTimeout(taskPoll)
    if (durableTasks.value.some((task) => ['PENDING', 'RUNNING', 'RETRY'].includes(task.status))) {
      taskPoll = setTimeout(() => { void refreshDurableTasks() }, 5000)
    }
  }
}

async function controlTask(task: DurableTaskResult, action: 'cancel' | 'retry') {
  if (action === 'cancel' && !confirm(`确认取消任务 #${task.id}？执行中的任务会在安全检查点停止，已经提交的业务事务不会回滚。`)) return
  if (action === 'retry' && !confirm(`确认重新执行失败任务 #${task.id}？`)) return
  try {
    await controlDurableTaskApi(task.id, action)
    await refreshDurableTasks()
  } catch (error) {
    alert(error instanceof Error ? error.message : '任务操作失败')
  }
}

onMounted(() => {
  void refreshDurableTasks()
})
onBeforeUnmount(() => { if (taskPoll) clearTimeout(taskPoll) })

function taskTypeLabel(taskType: string): string {
  if (taskType === 'auto_assignment') return '自动分配'
  if (taskType === 'first_round_auto_admission') return '第一轮自动录取'
  return taskType
}

function taskCandidateCount(task: DurableTaskResult): number | string {
  const value = task.result.total_unassigned ?? task.result.total_candidate_count
  return typeof value === 'number' || typeof value === 'string' ? value : '—'
}

function taskSuccessCount(task: DurableTaskResult): number | string {
  const value = task.result.assigned_count ?? task.result.auto_approved_count
  return typeof value === 'number' || typeof value === 'string' ? value : '—'
}

function taskFailureSummary(task: DurableTaskResult): string {
  const failures = Array.isArray(task.result.failures) ? task.result.failures : []
  const failedCount = typeof task.result.failed_count === 'number'
    ? task.result.failed_count
    : failures.length
  const firstReason = failures.find((item) =>
    Boolean(item && typeof item === 'object' && 'reason' in item),
  ) as { reason?: unknown } | undefined
  const reason = typeof firstReason?.reason === 'string' ? firstReason.reason : task.error_message
  return failedCount ? `${failedCount}${reason ? `：${reason}` : ''}` : (task.error_message || '—')
}

/* 执行自动分配 */
async function handleExecute() {
  if (!canExecute.value) return
  if (preview.value.teamAssignmentBlocked) {
    alert(preview.value.teamGuardError || preview.value.teamBlockMessage || '当前队伍状态尚未核对，请刷新后重试')
    return
  }
  if (
    !confirm(
      `确认执行自动分配？\n未匹配学生：${adminStore.autoAssignPreview.totalCandidates} 人\n预计可分配：${adminStore.autoAssignPreview.assignableCount} 人`,
    )
  )
    return
  isExecuting.value = true
  try {
    const result = await adminStore.executeAutoAssign()
    if (!result.success) {
      alert(result.message)
      return
    }
    alert(result.message)
    /* 跳转到结果页查看详情 */
    if (result.logId) {
      router.push(`/admin/auto-assignment-result?logId=${result.logId}`)
    }
    if (result.taskId) await refreshDurableTasks()
  } finally {
    isExecuting.value = false
  }
}

/* 历史批次 */
const historyLogs = computed(() => adminStore.autoAssignmentLogs)

function viewResult(logId: number) {
  router.push(`/admin/auto-assignment-result?logId=${logId}`)
}

const preview = computed(() => adminStore.autoAssignPreview)
</script>

<template>
  <div class="page-container">
    <div class="page-header">
      <h1 class="page-title">自动分配</h1>
      <p class="page-description">系统按剩余名额自动为未匹配学生分配导师</p>
    </div>

    <!-- 阶段提示 -->
    <StateNotice v-if="!canExecute">
      <StatusBadge variant="warning" label="阶段提示" />
      <span>
        当前系统状态为「{{ adminStore.currentStateLabel }}」，自动分配仅在自动分配阶段或系统结束后可用。
      </span>
    </StateNotice>

    <!-- 并发控制提示 -->
    <StateNotice v-if="adminStore.isAutoAssignRunning">
      <StatusBadge variant="warning" label="运行中" />
      <span>已有自动分配任务正在运行，请等待完成后再执行。</span>
    </StateNotice>

    <!-- 预览 -->
    <section class="section">
      <h2 class="section-title">分配预览</h2>
      <AutoAssignPreview
        :total-candidates="preview.totalCandidates"
        :assignable-count="preview.assignableCount"
        :total-remaining="preview.totalRemaining"
        :is-insufficient="preview.isInsufficient"
        :top-teachers="preview.topTeachers"
        :loading="isExecuting"
        :team-blocked="preview.teamAssignmentBlocked"
        :team-block-message="preview.teamBlockMessage"
        :team-guard-loading="preview.teamGuardLoading"
        :team-guard-error="preview.teamGuardError"
        :team-issues="preview.teamIssues"
        @confirm="handleExecute"
        @cancel="() => {}"
      />
    </section>

    <!-- 历史批次 -->
    <section class="section">
      <div class="section-header"><h2 class="section-title">异步任务</h2><span class="section-count">共 {{ durableTasks.length }} 条</span></div>
      <AppCard variant="default">
        <div v-if="durableTasks.length" class="task-table">
          <div class="task-grid task-header"><span>任务</span><span>类型</span><span>学年</span><span>阶段</span><span>发起人</span><span>状态</span><span>候选</span><span>成功</span><span>失败/原因</span><span>创建</span><span>开始</span><span>完成</span><span>操作</span></div>
          <template v-for="task in durableTasks" :key="task.id">
            <div class="task-grid task-row">
              <div>#{{ task.id }}</div><div>{{ taskTypeLabel(task.task_type) }}</div><div>{{ task.academic_year_id ?? '—' }}</div><div>{{ task.phase || '—' }}</div><div>{{ task.requested_by_name }}</div>
              <div>{{ task.status }}<span v-if="task.cancel_requested">（已请求安全取消）</span></div>
              <div>{{ taskCandidateCount(task) }}</div><div>{{ taskSuccessCount(task) }}</div>
              <div>{{ taskFailureSummary(task) }}</div>
              <div>{{ formatDateTime(task.created_at) }}</div><div>{{ formatDateTime(task.started_at ?? undefined) }}</div><div>{{ formatDateTime(task.finished_at ?? undefined) }}</div>
              <div class="col-action">
                <AppButton v-if="['PENDING', 'RETRY', 'RUNNING'].includes(task.status)" variant="tertiary" @click="controlTask(task, 'cancel')">取消</AppButton>
                <AppButton v-if="task.status === 'FAILED'" variant="tertiary" @click="controlTask(task, 'retry')">重试</AppButton>
              </div>
            </div>
            <details v-if="task.attempt_history.length" class="attempt-history">
              <summary>执行记录（{{ task.attempt_history.length }} 次）</summary>
              <div v-for="attempt in task.attempt_history" :key="attempt.id" class="attempt-row">
                第 {{ attempt.attempt_number }} 次 · {{ attempt.status }} · Worker {{ attempt.worker_id }} ·
                开始 {{ formatDateTime(attempt.started_at) }} · 心跳 {{ formatDateTime(attempt.heartbeat_at ?? undefined) }}
                <span v-if="attempt.error_message"> · {{ attempt.error_message }}</span>
              </div>
            </details>
          </template>
        </div><EmptyState v-else title="暂无异步任务" description="点击自动分配后，任务会立即进入队列。" />
      </AppCard>
    </section>
    <!-- 历史批次 -->
    <section class="section">
      <div class="section-header">
        <h2 class="section-title">历史批次</h2>
        <span class="section-count">共 {{ historyLogs.length }} 个批次</span>
      </div>
      <AppCard variant="default">
        <div v-if="historyLogs.length" class="log-table">
          <div class="table-header">
            <div class="col-id">批次 ID</div>
            <div class="col-status">状态</div>
            <div class="col-candidates">候选</div>
            <div class="col-assigned">成功</div>
            <div class="col-failed">失败</div>
            <div class="col-time">创建时间</div>
            <div class="col-action">操作</div>
          </div>
          <div v-for="log in historyLogs" :key="log.id" class="table-row">
            <div class="col-id">#{{ log.id }}</div>
            <div class="col-status">
              <StatusBadge :variant="getAutoAssignmentStatusBadge(log.status).variant" :label="getAutoAssignmentStatusBadge(log.status).label" />
            </div>
            <div class="col-candidates">{{ log.totalCandidates }}</div>
            <div class="col-assigned">{{ log.assignedCount }}</div>
            <div class="col-failed">{{ log.failedCount }}</div>
            <div class="col-time">{{ formatDateTime(log.createdAt) }}</div>
            <div class="col-action">
              <AppButton variant="tertiary" @click="viewResult(log.id)">查看结果</AppButton>
            </div>
          </div>
        </div>
        <EmptyState v-else title="暂无历史批次" description="执行自动分配后，批次记录将显示在此处" />
      </AppCard>
    </section>
  </div>
</template>

<style scoped>
.page-container {
  width: 100%;
  max-width: none;
}

.page-header {
  margin-bottom: var(--spacing-lg);
}

.page-title {
  font-size: var(--text-headline);
  font-weight: var(--text-headline-weight);
  color: var(--color-ink);
  margin-bottom: var(--spacing-xs);
}

.page-description {
  font-size: var(--text-body);
  color: var(--color-ink-muted);
}

.section {
  margin-bottom: var(--spacing-lg);
  display: flex;
  flex-direction: column;
  gap: var(--spacing-sm);
}

.section-header {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: var(--spacing-sm);
}

.section-title {
  font-size: var(--text-subhead);
  font-weight: var(--text-card-title-weight);
  color: var(--color-ink);
}

.section-count {
  font-size: var(--text-caption);
  color: var(--color-ink-subtle);
}

.log-table {
  display: flex;
  flex-direction: column;
}

.task-table { overflow-x: auto; }
.task-grid { min-width: 1400px; display: grid; grid-template-columns: 62px 130px 56px 125px 110px 125px 56px 56px minmax(140px, 1fr) 135px 135px 135px 140px; gap: var(--spacing-sm); align-items: center; }
.task-header { padding: var(--spacing-sm) 0; border-bottom: 1px solid var(--color-hairline); color: var(--color-ink-subtle); font-size: var(--text-caption); font-weight: 600; }
.task-row { padding: var(--spacing-sm) 0; border-bottom: 1px solid var(--color-hairline); color: var(--color-ink-muted); font-size: var(--text-body-sm); }
.attempt-history { padding: var(--spacing-xs) var(--spacing-sm); border-bottom: 1px solid var(--color-hairline); font-size: var(--text-caption); color: var(--color-ink-subtle); }
.attempt-history summary { cursor: pointer; }
.attempt-row { padding: 4px 0; overflow-wrap: anywhere; }

.table-header,
.table-row {
  display: grid;
  grid-template-columns: 90px 110px 80px 80px 80px 1.4fr 1fr;
  gap: var(--spacing-sm);
  align-items: center;
}

.table-header {
  padding: var(--spacing-sm) 0;
  border-bottom: 1px solid var(--color-hairline);
  font-size: var(--text-caption);
  font-weight: 600;
  color: var(--color-ink-subtle);
  text-transform: uppercase;
  letter-spacing: 0.04em;
}

.table-row {
  padding: var(--spacing-sm) 0;
  border-bottom: 1px solid var(--color-hairline);
  font-size: var(--text-body-sm);
  color: var(--color-ink-muted);
}

.table-row:last-child {
  border-bottom: none;
}

.col-assigned {
  color: var(--color-semantic-success);
  font-weight: 500;
}

.col-failed {
  color: var(--color-semantic-error);
  font-weight: 500;
}

@media (max-width: 900px) {
  .table-header {
    display: none;
  }
  .table-row {
    grid-template-columns: 1fr 1fr;
    padding: var(--spacing-sm);
    border: 1px solid var(--color-hairline);
    border-radius: var(--rounded-md);
    margin-bottom: var(--spacing-sm);
  }
  .col-action {
    grid-column: 1 / -1;
  }
}
</style>
