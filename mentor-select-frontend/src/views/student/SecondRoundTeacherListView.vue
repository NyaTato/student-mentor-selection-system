<script setup lang="ts">
import { onMounted, ref, computed, watch } from 'vue'
import { useRouter } from 'vue-router'
import { useStudentStore } from '@/stores/student'
import { useSharedStore } from '@/stores/shared'
import { SystemState, type TeacherInfo } from '@/types'
import { teamApi, type StudentTeam } from '@/api/teams'
import AppCard from '@/components/base/AppCard.vue'
import AppButton from '@/components/base/AppButton.vue'
import QuotaBadge from '@/components/base/QuotaBadge.vue'
import EmptyState from '@/components/base/EmptyState.vue'
import TeacherDetailDialog from '@/components/base/TeacherDetailDialog.vue'

const studentStore = useStudentStore()
const sharedStore = useSharedStore()
const router = useRouter()

const team = ref<StudentTeam | null>(null)
const eligibilityLoaded = ref(false)
const firstRoundRejectedForAll = computed(() => Boolean(team.value?.members.length
  && team.value.members.every((member) => member.first_round_application_status === 3)))
/* 第二轮队伍流程仅供有效队伍队长进入，队员与未组队学生不能提交。 */
const canAccess = computed(() => Boolean(
  eligibilityLoaded.value
  && studentStore.systemState === SystemState.SECOND_ROUND_OPEN
  && team.value?.status === 1
  && team.value.is_leader
  && team.value.active_member_count <= team.value.max_members
  && firstRoundRejectedForAll.value,
))
const hasSecondRoundApplication = computed(() => Boolean(
  team.value?.applications.some((app) => app.round === 2 && app.status !== 4)
  || (team.value?.members ?? []).some((member) => member.second_round_application_status != null
    && member.second_round_application_status !== 4),
))
const isSubmitting = ref(false)

/* 搜索词 — 按姓名搜索 */
const searchKeyword = ref('')

/* 学院筛选条件 */
const selectedDepartment = ref('')

/* 选中的导师（用于详情弹窗） */
const selectedTeacher = ref<TeacherInfo | null>(null)
const currentPage = ref(1)
const pageSize = 10

/* 通知消息（成功 / 失败提示） */
interface ToastMessage {
  type: 'success' | 'error'
  text: string
}
const toast = ref<ToastMessage | null>(null)
let toastTimer: ReturnType<typeof setTimeout> | null = null

function showToast(type: 'success' | 'error', text: string) {
  if (toastTimer) {
    clearTimeout(toastTimer)
  }
  toast.value = { type, text }
  toastTimer = setTimeout(() => {
    toast.value = null
  }, 3000)
}

/* 学院列表 — 从导师数据中提取去重 */
const departments = computed(() => {
  const set = new Set<string>()
  studentStore.teachers.forEach((t) => set.add(t.department))
  return Array.from(set)
})

/* 过滤后的导师列表 */
const filteredTeachers = computed(() => {
  const keyword = searchKeyword.value.trim().toLowerCase()
  const dept = selectedDepartment.value
  return studentStore.teachers.filter((t) => {
    const searchable = [
      t.name, t.teacherNumber, t.department, t.researchArea,
      t.profile, t.projectDirection, t.researchTopics, t.requirements,
    ].join(' ').toLowerCase()
    const matchKeyword = keyword ? searchable.includes(keyword) : true
    const matchDept = dept ? t.department === dept : true
    return matchKeyword && matchDept
  }).sort((a, b) =>
    a.teacherNumber.localeCompare(b.teacherNumber, 'zh-CN', { numeric: true, sensitivity: 'base' })
      || a.id - b.id,
  )
})
const totalPages = computed(() => Math.max(1, Math.ceil(filteredTeachers.value.length / pageSize)))
const paginatedTeachers = computed(() => {
  const start = (currentPage.value - 1) * pageSize
  return filteredTeachers.value.slice(start, start + pageSize)
})
watch([searchKeyword, selectedDepartment], () => { currentPage.value = 1 })
watch(totalPages, (pages) => {
  if (currentPage.value > pages) currentPage.value = pages
})

/* 名额是否已满 */
function isQuotaFull(teacher: TeacherInfo): boolean {
  return teacher.maxQuota - teacher.currentAdmitted < (team.value?.active_member_count ?? 1)
}

function teacherMatchesTeam(teacher: TeacherInfo) {
  return Boolean(team.value?.members.length && team.value.members.every((member) => member.major
    && (teacher.responsibleMajors ?? []).includes(member.major)))
}

/* 打开导师详情弹窗 */
function openDetail(teacher: TeacherInfo) {
  selectedTeacher.value = teacher
}

/* 关闭弹窗 */
function closeDetail() {
  selectedTeacher.value = null
}

/* 提交第二轮申请 */
async function handleApply(teacherId: number) {
  if (isSubmitting.value || hasSecondRoundApplication.value || !canAccess.value || !team.value) return
  isSubmitting.value = true
  try {
    await teamApi.submit(team.value, teacherId, 2)
    showToast('success', '整队第二轮申请已提交')
    await sharedStore.loadFromServer()
    selectedTeacher.value = null
    await router.push('/student/second-round/my')
  } catch (error) {
    showToast('error', error instanceof Error ? error.message : '提交失败，请刷新后重试')
  } finally {
    isSubmitting.value = false
  }
}

onMounted(async () => {
  try {
    if (sharedStore.currentAcademicYearId) team.value = await teamApi.mine(sharedStore.currentAcademicYearId)
  } catch (error) {
    showToast('error', error instanceof Error ? error.message : '队伍资格读取失败')
  } finally {
    eligibilityLoaded.value = true
  }
})
</script>

<template>
  <div class="page-container">
    <h1 class="page-title">二轮导师列表</h1>
    <p class="page-description">先到先得选择有余额的导师</p>

    <!-- 资格提示：非第一轮被拒学生不可参加第二轮 -->
    <AppCard v-if="!canAccess" variant="default">
      <p class="access-denied">第二轮申请仅限有效队伍的队长提交，且队伍所有成员须在第一轮被拒绝。</p>
    </AppCard>

    <template v-else>
      <!-- 通知提示 -->
      <transition name="toast">
        <div
          v-if="toast"
          :class="['toast', `toast-${toast.type}`]"
          role="status"
        >
          {{ toast.text }}
        </div>
      </transition>

      <!-- 搜索 + 筛选 -->
      <div class="toolbar">
        <div class="search-field">
          <label class="field-label" for="teacher-search">搜索导师</label>
          <el-input
            id="teacher-search"
            v-model="searchKeyword"
            class="search-input"
            placeholder="搜索姓名、工号、院系或研究方向"
            clearable
          />
        </div>
        <div class="filter-field">
          <label class="field-label" for="department-filter">学院筛选</label>
          <el-select
            id="department-filter"
            v-model="selectedDepartment"
            class="filter-select"
          >
            <el-option label="全部学院" value="" />
            <el-option v-for="dept in departments" :key="dept" :label="dept" :value="dept" />
          </el-select>
        </div>
      </div>

      <!-- 导师卡片列表 -->
      <div v-if="filteredTeachers.length" class="teacher-grid">
        <AppCard
          v-for="teacher in paginatedTeachers"
          :key="teacher.id"
          variant="default"
          class="teacher-card"
        >
          <div class="card-header" @click="openDetail(teacher)">
            <div class="header-left">
              <h3 class="teacher-name">{{ teacher.name }}</h3>
              <span class="teacher-title">{{ teacher.title }}</span>
            </div>
            <span class="teacher-dept">{{ teacher.department }}</span>
          </div>

          <div class="card-body" @click="openDetail(teacher)">
            <div class="info-row">
              <span class="info-key">负责专业</span>
              <span class="info-val">{{ (teacher.responsibleMajors ?? []).join('、') || '未设置' }}</span>
            </div>
            <div class="info-row">
              <span class="info-key">研究方向</span>
              <span class="info-val">{{ teacher.researchArea }}</span>
            </div>
            <div class="quota-row">
              <QuotaBadge
                :admitted="teacher.currentAdmitted"
                :max="teacher.maxQuota"
              />
              <span class="applicant-count">本轮申请 {{ teacher.applicantCount ?? 0 }} 人</span>
            </div>
          </div>

          <div class="card-footer">
            <AppButton
              variant="primary"
              :disabled="isQuotaFull(teacher) || hasSecondRoundApplication || isSubmitting"
              @click="handleApply(teacher.id)"
            >
              {{ hasSecondRoundApplication ? '已提交二轮申请' : isQuotaFull(teacher) ? '名额已满' : '申请' }}
            </AppButton>
          </div>
        </AppCard>
      </div>

      <el-pagination
        v-if="filteredTeachers.length > pageSize"
        v-model:current-page="currentPage"
        :page-size="pageSize"
        :total="filteredTeachers.length"
        layout="prev, pager, next, total"
        background
        aria-label="导师列表分页"
      />

      <!-- 空状态 -->
      <EmptyState
        v-if="!filteredTeachers.length"
        title="未找到匹配的导师"
        description="请尝试调整搜索或筛选条件"
      />

      <!-- 导师详情弹窗 -->
      <TeacherDetailDialog
        v-if="selectedTeacher"
        :teacher="selectedTeacher"
        :show-apply-button="canAccess && teacherMatchesTeam(selectedTeacher)"
        :apply-disabled="isQuotaFull(selectedTeacher) || hasSecondRoundApplication || isSubmitting"
        :apply-button-text="hasSecondRoundApplication ? '已提交整队申请' : isQuotaFull(selectedTeacher) ? '队伍名额不足' : '申请整队导师'"
        @close="closeDetail"
        @apply="handleApply"
      />
    </template>
  </div>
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

/* 资格拒绝提示 */
.access-denied {
  font-size: var(--text-body);
  color: var(--color-ink-muted);
  text-align: center;
  padding: var(--spacing-md);
}

/* 通知 toast */
.toast {
  font-size: var(--text-body-sm);
  border-radius: var(--rounded-md);
  padding: var(--spacing-sm) var(--spacing-md);
  margin-bottom: var(--spacing-md);
  border: 1px solid;
}

.toast-success {
  background: var(--color-success-bg);
  color: var(--color-semantic-success);
  border-color: var(--color-success-border);
}

.toast-error {
  background: var(--color-error-bg);
  color: var(--color-semantic-error);
  border-color: var(--color-error-border);
}

.toast-enter-active,
.toast-leave-active {
  transition: opacity 0.2s, transform 0.2s;
}

.toast-enter-from,
.toast-leave-to {
  opacity: 0;
  transform: translateY(-4px);
}

/* 工具栏：搜索 + 筛选 */
.toolbar {
  display: grid;
  grid-template-columns: 1fr 220px;
  gap: var(--spacing-md);
  margin-bottom: var(--spacing-lg);
}

.search-field,
.filter-field {
  display: flex;
  flex-direction: column;
  gap: var(--spacing-xs);
}

.field-label {
  font-size: var(--text-body-sm);
  color: var(--color-ink-muted);
}

.search-input,
.filter-select {
  width: 100%;
}

/* 导师卡片网格 — 桌面 2 列 */
.teacher-grid {
  display: grid;
  grid-template-columns: repeat(2, 1fr);
  gap: var(--spacing-md);
  align-items: start;
}

.teacher-card {
  display: flex;
  flex-direction: column;
  gap: var(--spacing-md);
}

.card-header,
.card-body {
  cursor: pointer;
  transition: color 0.15s;
}

.card-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding-bottom: var(--spacing-sm);
  border-bottom: 1px solid var(--color-hairline);
}

.header-left {
  display: flex;
  align-items: center;
  gap: var(--spacing-sm);
}

.teacher-name {
  font-size: var(--text-card-title);
  font-weight: var(--text-card-title-weight);
  color: var(--color-ink);
}

.teacher-title {
  font-size: var(--text-caption);
  color: var(--color-ink-muted);
  background: var(--color-surface-3);
  border-radius: var(--rounded-pill);
  padding: 2px var(--spacing-xs);
}

.teacher-dept {
  font-size: var(--text-body-sm);
  color: var(--color-ink-subtle);
}

.card-body {
  display: flex;
  flex-direction: column;
  gap: var(--spacing-sm);
}

.info-row {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.info-key {
  font-size: var(--text-caption);
  color: var(--color-ink-subtle);
}

.info-val {
  font-size: var(--text-body-sm);
  color: var(--color-ink);
}

.quota-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.applicant-count { color: var(--color-ink-muted); font-size: var(--text-caption); white-space: nowrap; }

.card-footer {
  display: flex;
  justify-content: flex-end;
  padding-top: var(--spacing-sm);
  border-top: 1px solid var(--color-hairline);
}

/* 响应式：移动端单列 */
@media (max-width: 768px) {
  .toolbar {
    grid-template-columns: 1fr;
  }

  .teacher-grid {
    grid-template-columns: 1fr;
  }
}
</style>
