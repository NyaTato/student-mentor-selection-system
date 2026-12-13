<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useTeacherStore } from '@/stores/teacher'
import { useSharedStore } from '@/stores/shared'
import { SystemState, ApplicationStatus, UserRole, type Application } from '@/types'
import { teamApi, type TeamApplication } from '@/api/teams'
import { ElMessage, ElMessageBox } from 'element-plus'
import { InfoFilled } from '@element-plus/icons-vue'
import AppCard from '@/components/base/AppCard.vue'
import AppButton from '@/components/base/AppButton.vue'
import AppDialog from '@/components/base/AppDialog.vue'
import StatusBadge from '@/components/base/StatusBadge.vue'
import EmptyState from '@/components/base/EmptyState.vue'
import StateNotice from '@/components/base/StateNotice.vue'
import FilterTabs from '@/components/base/FilterTabs.vue'
import { formatDateTime } from '@/composables/useFormatTime'
import { getApplicationStatusBadge } from '@/utils/badges'

const teacherStore = useTeacherStore()
const sharedStore = useSharedStore()
const teamApplications = ref<TeamApplication[]>([])
const teamLoading = ref(false)
const teamLoadFailed = ref(false)
const teamBusyId = ref<number | null>(null)

async function loadTeams() {
  if (!sharedStore.currentAcademicYearId) return
  teamLoading.value = true
  try {
    teamApplications.value = await teamApi.teacherApplications(sharedStore.currentAcademicYearId)
    teamLoadFailed.value = false
  } catch {
    teamApplications.value = []
    teamLoadFailed.value = true
    ElMessage.error('整队申请加载失败，请刷新后重试')
  } finally {
    teamLoading.value = false
  }
}
watch(() => sharedStore.currentAcademicYearId, () => { void loadTeams() }, { immediate: true })

type ReviewRow = { key: string; personal: Application; team?: never; status: ApplicationStatus; createdAt: string }
  | { key: string; personal?: never; team: TeamApplication; status: ApplicationStatus; createdAt: string }
const teamStatus = (status: number): ApplicationStatus =>
  status === 2 ? ApplicationStatus.ACCEPTED : status === 3 ? ApplicationStatus.REJECTED
    : status === 4 ? ApplicationStatus.CANCELLED : ApplicationStatus.PENDING

/* 仅在导师筛选阶段允许录取/拒绝操作（R2-04 / R2-07 / R2-08） */
const canReview = computed(() => teacherStore.systemState === SystemState.TEACHER_REVIEW)

/* 筛选状态 */
type FilterStatus = 'ALL' | ApplicationStatus
const filterStatus = ref<FilterStatus>('ALL')

const filteredApplications = computed(() => {
  const list: ReviewRow[] = [
    ...teacherStore.myApplications.map((app) => ({ key: `individual-${app.id}`, personal: app, status: app.status, createdAt: app.createdAt })),
    ...teamApplications.value.map((app) => ({ key: `team-${app.id}`, team: app, status: teamStatus(app.status), createdAt: app.submitted_at })),
  ].sort((a, b) => b.createdAt.localeCompare(a.createdAt))
  if (filterStatus.value === 'ALL') return list
  return list.filter((a) => a.status === filterStatus.value)
})

async function reviewTeam(row: TeamApplication, approve: boolean) {
  if (teamBusyId.value !== null || teamLoadFailed.value) return
  const action = approve ? '录取' : '拒绝'
  try {
    await ElMessageBox.confirm(`将整队${action} ${row.member_count} 名学生，名额将按人数更新。`, `确认整队${action}`, { type: 'warning' })
  } catch { return }
  teamBusyId.value = row.id
  try {
    await teamApi.review(row, approve)
    const refresh = await Promise.allSettled([loadTeams(), sharedStore.loadFromServer(UserRole.TEACHER)])
    if (refresh.some((result) => result.status === 'rejected') || teamLoadFailed.value) {
      ElMessage.warning('审核已保存，但页面数据刷新失败，请重新打开页面核对')
    }
    ElMessage.success(`已整队${action}`)
  } catch {
    ElMessage.error('整队审核失败，请刷新后核对')
  } finally {
    teamBusyId.value = null
  }
}

/* 名额信息 */
const quota = computed(() => teacherStore.quotaInfo)

/* 是否已达名额上限（R2-05） */
const isQuotaFull = computed(() => quota.value.remaining <= 0)
const reviewDialogVisible = ref(false)
const reviewDialogBusy = ref(false)
const editingApplicationId = ref<number | null>(null)
const reviewCurrentStatus = ref<ApplicationStatus | null>(null)
const reviewTargetStatus = ref<ApplicationStatus.ACCEPTED | ApplicationStatus.REJECTED | null>(null)

function getStudent(id: number) {
  return teacherStore.getStudentById(id)
}


function openReviewDialog(applicationId: number, currentStatus: ApplicationStatus) {
  editingApplicationId.value = applicationId
  reviewCurrentStatus.value = currentStatus
  reviewTargetStatus.value = currentStatus === ApplicationStatus.PENDING
    ? null
    : currentStatus === ApplicationStatus.ACCEPTED
      ? ApplicationStatus.REJECTED
      : ApplicationStatus.ACCEPTED
  reviewDialogVisible.value = true
}

async function submitReviewResultChange() {
  if (editingApplicationId.value === null || reviewTargetStatus.value === null || reviewDialogBusy.value) return
  reviewDialogBusy.value = true
  try {
    let succeeded = false
    if (reviewCurrentStatus.value === ApplicationStatus.PENDING) {
      if (reviewTargetStatus.value === ApplicationStatus.ACCEPTED && isQuotaFull.value) {
        alert('已达招生名额上限，无法继续录取')
        return
      }
      succeeded = reviewTargetStatus.value === ApplicationStatus.ACCEPTED
        ? await teacherStore.admitStudent(editingApplicationId.value)
        : await teacherStore.rejectStudent(editingApplicationId.value)
    } else {
      succeeded = await teacherStore.changeReviewResult(
        editingApplicationId.value,
        reviewTargetStatus.value,
      )
    }
    if (succeeded) reviewDialogVisible.value = false
  } finally {
    reviewDialogBusy.value = false
  }
}

const filterOptions: { label: string; value: FilterStatus }[] = [
  { label: '全部', value: 'ALL' },
  { label: '待审核', value: ApplicationStatus.PENDING },
  { label: '已录取', value: ApplicationStatus.ACCEPTED },
  { label: '已拒绝', value: ApplicationStatus.REJECTED },
]
</script>

<template>
  <div class="page-container">
    <h1 class="page-title">申请列表</h1>
    <p class="page-description">个人与队伍申请统一列示；整队申请按成员人数审核。</p>

    <!-- 名额提示 -->
    <AppCard variant="compact" :class="['quota-banner', { 'quota-banner-full': isQuotaFull }]">
      <div class="quota-banner-content">
        <span class="quota-text">
          招生名额：{{ quota.max }}｜已录取：{{ quota.admitted }}｜剩余：{{ quota.remaining }}
        </span>
        <span v-if="isQuotaFull" class="quota-warning">已达名额上限</span>
      </div>
    </AppCard>

    <!-- 阶段提示 -->
    <StateNotice v-if="!canReview" :icon="InfoFilled">
      当前非导师筛选阶段，仅可查看申请，不可操作录取/拒绝
    </StateNotice>
    <el-alert v-if="teamLoadFailed" type="error" :closable="false" title="队伍申请未能加载；当前列表不完整，请刷新后再审核。" />

    <!-- 筛选 -->
    <div class="filter-bar">
      <div class="filter-group">
        <span class="filter-label">状态筛选</span>
        <FilterTabs v-model="filterStatus" :options="filterOptions" />
      </div>
    </div>

    <!-- 申请列表 -->
    <AppCard variant="default">
      <div v-if="filteredApplications.length" class="app-table" :aria-busy="teamLoading">
        <div class="app-table-header">
          <div class="col-student">学生</div>
          <div class="col-major">专业</div>
          <div class="col-time">申请时间</div>
          <div class="col-status">状态</div>
          <div class="col-action">操作</div>
        </div>
        <div v-for="entry in filteredApplications" :key="entry.key" class="app-table-row">
          <div class="col-student">
            <template v-if="entry.team">
              <div class="student-name">{{ entry.team.team_no }} · 队长 {{ entry.team.leader_name }} · {{ entry.team.member_count }} 人</div>
              <div class="student-id">{{ entry.team.members.map((member) => member.student_name).join('、') }}</div>
              <div class="student-class">{{ entry.team.members.map((member) => `${member.student_name}：${member.class_name || '未填写班级'}`).join('；') }}</div>
            </template>
            <template v-else-if="entry.personal">
              <div class="student-name">{{ getStudent(entry.personal.studentId)?.name ?? '未知' }}</div>
              <div class="student-id">{{ getStudent(entry.personal.studentId)?.studentId ?? '-' }}</div>
              <div class="student-class">班级：{{ getStudent(entry.personal.studentId)?.grade || '暂无' }}</div>
            </template>
          </div>
          <div class="col-major">{{ entry.team ? [...new Set(entry.team.members.map((member) => member.major).filter(Boolean))].join('、') || '—' : getStudent(entry.personal!.studentId)?.major ?? '-' }}</div>
          <div class="col-time">{{ formatDateTime(entry.createdAt) }}</div>
          <div class="col-status">
            <el-tag v-if="entry.team?.auto_approved || entry.personal?.autoApproved" type="success">已自动录取</el-tag>
            <StatusBadge
              :variant="getApplicationStatusBadge(entry.status).variant"
              :label="getApplicationStatusBadge(entry.status).label"
            />
          </div>
          <div class="col-action">
            <template v-if="entry.team && entry.status === ApplicationStatus.PENDING && entry.team.teacher_id === teacherStore.currentTeacher?.id && !entry.team.auto_approved && canReview && !teamLoadFailed && entry.team.round === 1 && !entry.team.integrity_warning">
              <AppButton variant="primary" :disabled="teamBusyId !== null" @click="reviewTeam(entry.team!, true)">整队录取</AppButton>
              <AppButton variant="secondary" :disabled="teamBusyId !== null" @click="reviewTeam(entry.team!, false)">整队拒绝</AppButton>
            </template>
            <template v-else-if="entry.personal && !entry.personal.autoApproved && canReview && !teamLoadFailed && entry.status === ApplicationStatus.PENDING">
              <AppButton variant="primary" @click="openReviewDialog(entry.personal.id, entry.status)">审核</AppButton>
            </template>
            <AppButton
              v-else-if="entry.personal && !entry.personal.autoApproved && canReview && !teamLoadFailed && entry.personal.round === 1 && (entry.status === ApplicationStatus.ACCEPTED || entry.status === ApplicationStatus.REJECTED)"
              variant="secondary"
              @click="openReviewDialog(entry.personal.id, entry.status)"
            >
              修改审核结果
            </AppButton>
            <span v-else class="action-readonly">—</span>
          </div>
        </div>
      </div>
      <EmptyState v-else title="暂无符合条件的学生申请" />
    </AppCard>
  </div>

  <AppDialog
    v-model:visible="reviewDialogVisible"
    :title="reviewCurrentStatus === ApplicationStatus.PENDING ? '审核申请' : '修改审核结果'"
    :close-on-overlay="false"
  >
    <p class="review-dialog-description">
      {{ reviewCurrentStatus === ApplicationStatus.PENDING
        ? '请选择审核结果。录取将占用导师名额，拒绝不会改变学生填报的导师志愿。'
        : '修改后将同步更新录取名额及学生状态，原申请志愿保持不变。' }}
    </p>
    <el-radio-group v-model="reviewTargetStatus" class="review-result-options">
      <el-radio :value="ApplicationStatus.ACCEPTED">已录取</el-radio>
      <el-radio :value="ApplicationStatus.REJECTED">已拒绝</el-radio>
    </el-radio-group>
    <template #footer>
      <AppButton variant="secondary" :disabled="reviewDialogBusy" @click="reviewDialogVisible = false">取消</AppButton>
      <AppButton
        variant="primary"
        :disabled="reviewDialogBusy || reviewTargetStatus === null"
        @click="submitReviewResultChange"
      >
        {{ reviewDialogBusy ? '提交中…' : reviewCurrentStatus === ApplicationStatus.PENDING ? '确认审核' : '确认修改' }}
      </AppButton>
    </template>
  </AppDialog>
</template>

<style scoped>
.page-container {
  width: 100%;
  max-width: none;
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
  margin-bottom: var(--spacing-lg);
}

/* 名额横幅 */
.quota-banner {
  margin-bottom: var(--spacing-md);
  background: var(--color-surface-1);
}

.quota-banner-full {
  background: var(--color-error-bg);
}

.quota-banner-content {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--spacing-sm);
}

.quota-text {
  font-size: var(--text-body-sm);
  color: var(--color-ink);
  font-weight: 500;
}

.quota-warning {
  font-size: var(--text-caption);
  color: var(--color-semantic-error);
  font-weight: 600;
}

.review-dialog-description {
  margin: 0;
  color: var(--color-ink-muted);
  line-height: 1.6;
}

.review-result-options {
  display: flex;
  gap: var(--spacing-lg);
}

/* 筛选栏 */
.filter-bar {
  display: flex;
  align-items: center;
  gap: var(--spacing-md);
  margin-bottom: var(--spacing-md);
}

.filter-group {
  display: flex;
  align-items: center;
  gap: var(--spacing-sm);
}

.filter-label {
  font-size: var(--text-body-sm);
  color: var(--color-ink-subtle);
}

/* 表格 */
.app-table {
  display: flex;
  flex-direction: column;
}

.app-table-header,
.app-table-row {
  display: grid;
  grid-template-columns: 1.5fr 1.5fr 1.5fr 1fr 1.5fr;
  gap: var(--spacing-sm);
  align-items: center;
}

.app-table-header {
  padding: var(--spacing-sm) 0;
  border-bottom: 1px solid var(--color-hairline);
  font-size: var(--text-caption);
  font-weight: 600;
  color: var(--color-ink-subtle);
  text-transform: uppercase;
  letter-spacing: var(--text-eyebrow-spacing);
}

.app-table-row {
  padding: var(--spacing-md) 0;
  border-bottom: 1px solid var(--color-hairline);
}

.app-table-row:last-child {
  border-bottom: none;
}

.col-student {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.student-name {
  font-size: var(--text-body);
  font-weight: 500;
  color: var(--color-ink);
}

.student-id {
  font-size: var(--text-caption);
  color: var(--color-ink-subtle);
}

.student-class {
  margin-top: 2px;
  color: var(--color-ink-subtle);
  font-size: var(--text-caption);
}

.col-major,
.col-time {
  font-size: var(--text-body-sm);
  color: var(--color-ink-muted);
}

.col-action {
  display: flex;
  gap: var(--spacing-xs);
}

.action-readonly {
  color: var(--color-ink-tertiary);
}
</style>
