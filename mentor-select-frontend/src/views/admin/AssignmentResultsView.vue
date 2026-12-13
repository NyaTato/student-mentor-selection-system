<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { useAdminStore } from '@/stores/admin'
import { SystemState, AssignmentSource } from '@/types'
import { InfoFilled } from '@element-plus/icons-vue'
import AppCard from '@/components/base/AppCard.vue'
import AppButton from '@/components/base/AppButton.vue'
import StatusBadge from '@/components/base/StatusBadge.vue'
import EmptyState from '@/components/base/EmptyState.vue'
import StateNotice from '@/components/base/StateNotice.vue'
import StatItem from '@/components/base/StatItem.vue'
import FilterTabs from '@/components/base/FilterTabs.vue'
import { formatDateTime } from '@/composables/useFormatTime'
import { getAssignmentSourceBadge } from '@/utils/badges'
import { downloadAssignmentResults } from '@/api/assignment-results-export'
import {
  getFirstRoundStudentReport,
  type FirstRoundReportStatus,
  type FirstRoundStudentReportRow,
} from '@/api/student-first-round-report'

const adminStore = useAdminStore()

/* 系统完成后才显示最终分配结果（PROJECT.md 7.7） */
const isFinished = computed(() => adminStore.systemState === SystemState.FINISHED)

const results = computed(() => adminStore.assignmentResults)
const studentReports = ref<FirstRoundStudentReportRow[]>([])
const reportLoading = ref(true)
const reportError = ref(false)
let reportRequestSequence = 0

async function loadFirstRoundReport() {
  const sequence = ++reportRequestSequence
  const yearId = adminStore.currentAcademicYearId
  studentReports.value = []
  reportError.value = false
  reportLoading.value = true
  if (!yearId) {
    reportLoading.value = false
    return
  }
  try {
    const rows = await getFirstRoundStudentReport(yearId)
    if (sequence !== reportRequestSequence || yearId !== adminStore.currentAcademicYearId) return
    studentReports.value = rows
  } catch {
    if (sequence === reportRequestSequence) {
      reportError.value = true
      ElMessage.error('学生名单和第一轮录取结果暂不可用，请稍后刷新')
    }
  } finally {
    if (sequence === reportRequestSequence) reportLoading.value = false
  }
}

watch(() => adminStore.currentAcademicYearId, () => { void loadFirstRoundReport() }, { immediate: true })

/* 筛选 */
type SourceFilter = 'ALL' | AssignmentSource
const sourceFilter = ref<SourceFilter>('ALL')
const statusFilter = ref<'ALL' | FirstRoundReportStatus>('ALL')
const classFilter = ref('ALL')
const statusOptions: Array<{ label: string; value: 'ALL' | FirstRoundReportStatus }> = [
  { label: '全部录取状态', value: 'ALL' },
  { label: '已录取', value: 'ADMITTED' },
  { label: '未选到导师', value: 'NOT_SELECTED' },
  { label: '未提交', value: 'NOT_SUBMITTED' },
  { label: '待审核', value: 'PENDING' },
  { label: '已取消', value: 'CANCELLED' },
  { label: '录取数据待核对', value: 'DATA_REVIEW' },
]

const classes = computed(() => [...new Set(
  studentReports.value.map((row) => String(row.class_name ?? '').trim()).filter(Boolean),
)].sort((a, b) => a.localeCompare(b, 'zh-CN', { numeric: true })))

const assignmentByStudent = computed(() => {
  const map = new Map<string, typeof results.value>()
  for (const result of results.value) {
    const rows = map.get(result.studentNumber) ?? []
    rows.push(result)
    map.set(result.studentNumber, rows)
  }
  return map
})

const fullRoster = computed(() => studentReports.value.map((report) => ({
  report,
  assignments: assignmentByStudent.value.get(report.student_number) ?? [],
})))

/* 搜索 */
const searchKeyword = ref('')
const searchedResults = computed(() => {
  const keyword = searchKeyword.value.trim().toLocaleLowerCase()
  return fullRoster.value.filter(({ report, assignments }) => {
    const matchesSource = sourceFilter.value === 'ALL'
      || assignments.some((row) => row.source === sourceFilter.value)
    const matchesStatus = statusFilter.value === 'ALL' || report.status === statusFilter.value
    const matchesClass = classFilter.value === 'ALL' || report.class_name === classFilter.value
    const matchesKeyword = !keyword
      || report.name.toLocaleLowerCase().includes(keyword)
      || report.student_number.toLocaleLowerCase().includes(keyword)
      || report.teacher_names.some((name) => name.toLocaleLowerCase().includes(keyword))
    return matchesSource && matchesStatus && matchesClass && matchesKeyword
  })
})

const pageSize = 20
const currentPage = ref(1)
const pageCount = computed(() => Math.max(1, Math.ceil(searchedResults.value.length / pageSize)))
const pagedResults = computed(() => {
  const start = (currentPage.value - 1) * pageSize
  return searchedResults.value.slice(start, start + pageSize)
})

watch([searchKeyword, sourceFilter, statusFilter, classFilter], () => {
  currentPage.value = 1
})
watch(pageCount, (count) => {
  if (currentPage.value > count) currentPage.value = count
})

/* 统计 */
const stats = computed(() => ({
  total: results.value.length,
  round1: results.value.filter((r) => r.source === AssignmentSource.ROUND1).length,
  round2: results.value.filter((r) => r.source === AssignmentSource.ROUND2).length,
  manual: results.value.filter((r) => r.source === AssignmentSource.MANUAL).length,
  auto: results.value.filter((r) => r.source === AssignmentSource.AUTO_ASSIGNED).length,
}))

/* 导出当前学年完整分配总表，不受页面筛选条件影响 */
async function handleExport() {
  const yearId = adminStore.currentAcademicYearId
  if (!yearId) {
    ElMessage.warning('请先选择学年')
    return
  }
  try {
    const blob = await downloadAssignmentResults(yearId)
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    const yearName = adminStore.currentAcademicYear?.name || String(yearId)
    link.download = `${yearName}_导师分配结果.xlsx`
    document.body.appendChild(link)
    link.click()
    link.remove()
    window.setTimeout(() => URL.revokeObjectURL(url), 1000)
  } catch {
    ElMessage.error('Excel 导出失败，请稍后重试')
  }
}

const filterOptions: { label: string; value: SourceFilter }[] = [
  { label: '全部', value: 'ALL' },
  { label: '第一轮', value: AssignmentSource.ROUND1 },
  { label: '第二轮', value: AssignmentSource.ROUND2 },
  { label: '管理员分配', value: AssignmentSource.MANUAL },
  { label: '系统自动分配', value: AssignmentSource.AUTO_ASSIGNED },
]
</script>

<template>
  <div class="page-container">
    <div class="page-header">
      <div>
        <h1 class="page-title">分配结果</h1>
        <p class="page-description">最终导师分配结果总表</p>
      </div>
      <AppButton variant="secondary" @click="handleExport">
        导出当前学年完整分配结果 Excel
      </AppButton>
    </div>

    <!-- 阶段提示 -->
    <StateNotice v-if="!isFinished" :icon="InfoFilled">
      系统尚未结束，当前结果可能仍会变化
    </StateNotice>
    <StateNotice v-if="reportError" :icon="InfoFilled">
      全体学生第一轮结果暂不可用，请刷新后重试
    </StateNotice>

    <!-- 统计卡片 -->
    <div class="stats-grid">
      <AppCard variant="compact">
        <StatItem label="总分配数" :value="stats.total" />
      </AppCard>
      <AppCard variant="compact">
        <StatItem label="第一轮录取" :value="stats.round1" tone="success" />
      </AppCard>
      <AppCard variant="compact">
        <StatItem label="第二轮匹配" :value="stats.round2" tone="warning" />
      </AppCard>
      <AppCard variant="compact">
        <StatItem label="管理员分配" :value="stats.manual" tone="info" />
      </AppCard>
      <AppCard variant="compact">
        <StatItem label="系统自动分配" :value="stats.auto" tone="success" />
      </AppCard>
    </div>

    <!-- 工具栏 -->
    <div class="toolbar">
      <el-input
        v-model="searchKeyword"
        class="search-input"
        placeholder="搜索学号/姓名/导师"
        clearable
      />
      <FilterTabs v-model="sourceFilter" :options="filterOptions" />
      <el-select v-model="classFilter" class="list-filter" aria-label="按班级筛选" placeholder="全部班级">
        <el-option label="全部班级" value="ALL" />
        <el-option v-for="className in classes" :key="className" :label="className" :value="className" />
      </el-select>
      <el-select v-model="statusFilter" class="list-filter" aria-label="按第一轮录取状态筛选" placeholder="全部录取状态">
        <el-option v-for="option in statusOptions" :key="option.value" :label="option.label" :value="option.value" />
      </el-select>
    </div>

    <!-- 结果表格 -->
    <AppCard variant="default">
      <div v-if="reportLoading" class="report-loading" role="status">正在加载当前学年全体学生…</div>
      <div v-else-if="searchedResults.length" class="result-table">
        <div class="result-table-header">
          <div class="col-student">学生</div>
          <div class="col-class">班级</div>
          <div class="col-major">专业</div>
          <div class="col-department">院系</div>
          <div class="col-outcome">第一轮录取结果</div>
          <div class="col-teacher">导师</div>
          <div class="col-source">分配来源</div>
          <div class="col-time">分配时间</div>
        </div>
        <div v-for="item in pagedResults" :key="item.report.student_id" class="result-table-row">
          <div class="col-student">
            <div class="student-name">{{ item.report.name }}</div>
            <div class="student-id">{{ item.report.student_number }}</div>
          </div>
          <div class="col-class">{{ item.report.class_name || '—' }}</div>
          <div class="col-major">{{ item.report.major || '—' }}</div>
          <div class="col-department">{{ item.report.department || '—' }}</div>
          <div class="col-outcome">{{ item.report.status_label }}</div>
          <div class="col-teacher">
            <div class="teacher-name">{{ item.report.teacher_names.join('、') || '—' }}</div>
            <div class="teacher-dept">{{ item.assignments[0]?.teacherDepartment || '' }}</div>
          </div>
          <div class="col-source">
            <template v-if="item.assignments.length">
              <StatusBadge
                v-for="source in [...new Set(item.assignments.map((assignment) => assignment.source))]"
                :key="source"
                :variant="getAssignmentSourceBadge(source).variant"
                :label="getAssignmentSourceBadge(source).label"
              />
            </template>
            <span v-else>—</span>
          </div>
          <div class="col-time">{{ item.assignments[0] ? formatDateTime(item.assignments[0].assignedAt) : '—' }}</div>
        </div>
        <nav v-if="searchedResults.length > pageSize" class="result-pagination" aria-label="分配结果分页">
          <span>{{ (currentPage - 1) * pageSize + 1 }}–{{ Math.min(currentPage * pageSize, searchedResults.length) }} / {{ searchedResults.length }}</span>
          <div class="result-pagination-controls">
            <button type="button" :disabled="currentPage <= 1" aria-label="上一页" @click="currentPage--">上一页</button>
            <span>{{ currentPage }} / {{ pageCount }}</span>
            <button type="button" :disabled="currentPage >= pageCount" aria-label="下一页" @click="currentPage++">下一页</button>
          </div>
        </nav>
      </div>
      <EmptyState v-else :title="reportError ? '学生数据暂不可用' : '暂无符合条件的学生'" />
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
  align-items: flex-start;
  justify-content: space-between;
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

/* 统计 */
.stats-grid {
  display: grid;
  grid-template-columns: repeat(5, 1fr);
  gap: var(--spacing-sm);
  margin-bottom: var(--spacing-md);
}

/* 工具栏 */
.toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: var(--spacing-md);
  margin-bottom: var(--spacing-md);
}

.search-input {
  flex: 1;
  max-width: 320px;
}

.list-filter { min-width: 150px; }
.report-loading { padding: 48px 16px; text-align: center; color: var(--color-ink-subtle); }

/* 表格 */
.result-table {
  display: flex;
  flex-direction: column;
  max-width: 100%;
  overflow-x: auto;
  overscroll-behavior-x: contain;
}

.result-table-header,
.result-table-row {
  display: grid;
  grid-template-columns: minmax(140px, 1.3fr) minmax(150px, 1.2fr) minmax(110px, 1fr) minmax(110px, 1fr) minmax(130px, 1.2fr) minmax(140px, 1.3fr) 130px 145px;
  min-width: 1120px;
  gap: var(--spacing-sm);
  align-items: center;
}

.result-table-header {
  padding: var(--spacing-sm) 0;
  border-bottom: 1px solid var(--color-hairline);
  font-size: var(--text-caption);
  font-weight: 600;
  color: var(--color-ink-subtle);
  text-transform: uppercase;
  letter-spacing: var(--text-eyebrow-spacing);
}

.result-table-row {
  padding: var(--spacing-md) 0;
  border-bottom: 1px solid var(--color-hairline);
}

.result-table-row:last-child { border-bottom: none; }

.col-student,
.col-teacher {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.student-name,
.teacher-name {
  font-size: var(--text-body);
  font-weight: 500;
  color: var(--color-ink);
}

.student-id,
.teacher-dept {
  font-size: var(--text-caption);
  color: var(--color-ink-subtle);
}

.col-major,
.col-department,
.col-time {
  font-size: var(--text-body-sm);
  color: var(--color-ink-muted);
}

.result-pagination {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-top: 12px;
  color: var(--color-ink-subtle);
  font-size: 12px;
}

.result-pagination-controls {
  display: flex;
  align-items: center;
  gap: 8px;
}

.result-pagination-controls button {
  min-height: 34px;
  padding: 0 11px;
  border: 1px solid var(--color-hairline);
  border-radius: 9px;
  background: var(--color-card);
  color: var(--color-ink);
  font: inherit;
  cursor: pointer;
}

.result-pagination-controls button:disabled { cursor: not-allowed; opacity: .45; }

@media (max-width: 1100px) {
  .stats-grid { grid-template-columns: repeat(3, 1fr); }
}

@media (max-width: 900px) {
  .stats-grid { grid-template-columns: repeat(2, 1fr); }
  .toolbar { flex-direction: column; align-items: stretch; }
  .search-input { max-width: none; }
  .result-table { width:100%; }
}

@media (max-width: 480px) {
  .result-pagination { font-size: 11px; }
  .result-pagination-controls { gap: 5px; }
  .result-pagination-controls button { min-height: 36px; padding-inline: 9px; }
}
</style>
