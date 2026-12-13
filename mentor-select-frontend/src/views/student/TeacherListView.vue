<script setup lang="ts">
import { onMounted, ref, computed, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { useStudentStore } from '@/stores/student'
import { useSharedStore } from '@/stores/shared'
import { SystemState, type TeacherInfo } from '@/types'
import { teamApi, type StudentTeam } from '@/api/teams'
import AppCard from '@/components/base/AppCard.vue'
import TeacherDetailDialog from '@/components/base/TeacherDetailDialog.vue'

const studentStore = useStudentStore()
const sharedStore = useSharedStore()

/* 搜索词 — 按姓名搜索 */
const searchKeyword = ref('')

/* 学院筛选条件 */
const selectedDepartment = ref('')

/* 选中的导师（用于详情弹窗） */
const selectedTeacher = ref<TeacherInfo | null>(null)
const team = ref<StudentTeam | null>(null)
const submittingPreference = ref(false)
const currentPage = ref(1)
const pageSize = 10

const canSubmitFirstRoundTeamPreference = computed(() => Boolean(
  studentStore.systemState === SystemState.FIRST_ROUND_OPEN
  && team.value?.status === 1
  && team.value.is_leader
  && team.value.active_member_count > 0
  && team.value.active_member_count <= team.value.max_members
  && !team.value.applications.some((app) => app.round === 1
    && (app.status === 1 || app.status === 2)),
))

function teacherMatchesTeam(teacher: TeacherInfo | null) {
  return Boolean(teacher && team.value?.members.length
    && team.value.members.every((member) => member.major
      && (teacher.responsibleMajors ?? []).includes(member.major)))
}

async function loadMyTeam() {
  const yearId = sharedStore.currentAcademicYearId
  if (yearId) team.value = await teamApi.mine(yearId)
}

async function applyFromDetail(teacherId: number) {
  const currentTeam = team.value
  const teacher = selectedTeacher.value
  if (!canSubmitFirstRoundTeamPreference.value || !currentTeam || !teacher || !teacherMatchesTeam(teacher) || submittingPreference.value) return
  const roster = currentTeam.members.map((member) => `${member.name}（${member.class_name}）`).join('、')
  try {
    await ElMessageBox.confirm(
      `队伍：${currentTeam.team_no}\n成员：${roster}\n导师：${teacher.name}\n提交后将作为整队第一轮志愿。`,
      '确认填报队伍志愿',
      { type: 'warning', confirmButtonText: '确认填报', cancelButtonText: '再检查一下' },
    )
  } catch { return }
  submittingPreference.value = true
  try {
    await teamApi.submit(currentTeam, teacherId, 1)
    await loadMyTeam()
    await sharedStore.loadFromServer()
    selectedTeacher.value = null
    ElMessage.success('整队志愿已提交')
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '志愿提交失败，请刷新后重试')
  } finally {
    submittingPreference.value = false
  }
}

onMounted(() => { void loadMyTeam() })

/* 学院列表 — 从导师数据中提取去重 */
const departments = computed(() => {
  const set = new Set<string>()
  studentStore.teachers.forEach((t) => set.add(t.department))
  return Array.from(set)
})

/* 完整目录只在进入时读取；搜索、自然排序和分页均在本地完成。 */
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

/* 打开导师详情弹窗 */
function openDetail(teacher: TeacherInfo) {
  selectedTeacher.value = teacher
}

/* 关闭弹窗 */
function closeDetail() {
  selectedTeacher.value = null
}

</script>

<template>
  <div class="page-container">
    <h1 class="page-title">导师列表</h1>
    <p class="page-description">浏览、搜索导师并查看详情。符合条件的队长可在导师详情中为整队填报志愿。</p>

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
        @click="openDetail(teacher)"
      >
        <div class="card-header">
          <div class="header-left">
            <h3 class="teacher-name">{{ teacher.name }}</h3>
            <span class="teacher-title">{{ teacher.title }}</span>
          </div>
          <span class="teacher-dept">{{ teacher.department }}</span>
        </div>

        <div class="card-body">
          <div class="info-row">
            <span class="info-key">负责专业</span>
            <span class="info-val">{{ (teacher.responsibleMajors ?? []).join('、') || '未设置' }}</span>
          </div>
          <div class="info-row">
            <span class="info-key">研究方向</span>
            <span class="info-val">{{ teacher.researchArea }}</span>
          </div>
          <div class="quota-row">
            <div class="quota-item">
              <span class="quota-key">招生名额</span>
              <span class="quota-val">{{ teacher.maxQuota }} 人</span>
            </div>
            <div class="quota-item">
              <span class="quota-key">当前轮次申请人数</span>
              <span class="quota-val">{{ teacher.applicantCount ?? 0 }} 人</span>
            </div>
          </div>
        </div>

        <div class="card-footer">
          <span class="view-detail">查看详情 →</span>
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
    <p v-if="!filteredTeachers.length" class="empty-text">未找到匹配的导师</p>

    <!-- 导师详情弹窗 -->
    <TeacherDetailDialog
      v-if="selectedTeacher"
      :teacher="selectedTeacher"
      :show-apply-button="canSubmitFirstRoundTeamPreference && teacherMatchesTeam(selectedTeacher)"
      :apply-disabled="submittingPreference"
      apply-button-text="填报队伍志愿"
      @close="closeDetail"
      @apply="applyFromDetail"
    />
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
  cursor: pointer;
  transition: border-color 0.15s, box-shadow 0.15s;
}

.teacher-card:hover {
  border-color: var(--color-primary-border);
  box-shadow: var(--shadow-lg);
}

.card-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: var(--spacing-md);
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
  gap: var(--spacing-md);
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
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: var(--spacing-sm);
}

.quota-item {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.quota-key {
  font-size: var(--text-caption);
  color: var(--color-ink-subtle);
}

.quota-val {
  font-size: var(--text-body-sm);
  color: var(--color-ink);
  font-weight: 500;
}

.card-footer {
  margin-top: var(--spacing-md);
  padding-top: var(--spacing-sm);
  border-top: 1px solid var(--color-hairline);
}

.view-detail {
  font-size: var(--text-body-sm);
  color: var(--color-primary);
  font-weight: 500;
}

.empty-text {
  font-size: var(--text-body-sm);
  color: var(--color-ink-subtle);
  text-align: center;
  padding: var(--spacing-xxl);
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
