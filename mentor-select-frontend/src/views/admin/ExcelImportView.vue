<script setup lang="ts">
import { ref, computed, onBeforeUnmount, onMounted, watch } from 'vue'
import { onBeforeRouteLeave, useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { useAdminStore } from '@/stores/admin'
import { errorStatus } from '@/api/http'
import { UserRole } from '@/types'
import { userRoleToBackend } from '@/api/enum-mapper'
import { downloadImportTemplateApi, getImportTemplateFieldsApi, previewTeacherRosterApi, type ImportTemplateField, type TeacherRosterPreview } from '@/api/write-api'
import AppButton from '@/components/base/AppButton.vue'
import AppCard from '@/components/base/AppCard.vue'
import ExcelUpload from '@/components/base/ExcelUpload.vue'
import ImportTaskList from '@/components/base/ImportTaskList.vue'

const adminStore = useAdminStore()
const route = useRoute()
const router = useRouter()

/* 角色选择 — 默认学生 */
const requestedRole = route.query.role as UserRole | undefined
const selectedRole = ref<UserRole>(
  requestedRole && Object.values(UserRole).includes(requestedRole) ? requestedRole : UserRole.STUDENT,
)

function importRoleCode(role: UserRole): number {
  return userRoleToBackend[role]
}

function roleLabel(role: UserRole): string {
  switch (role) {
    case UserRole.STUDENT:
      return '学生'
    case UserRole.TEACHER:
      return '导师'
    case UserRole.ADMIN:
      return '管理员'
    default:
      return '—'
  }
}

function rosterRowStatusLabel(status: string): string {
  const labels: Record<string, string> = {
    ready: '可处理', invalid: '数据格式错误', duplicate: '文件内重复',
    account_missing: '缺少教师账号', profile_missing: '缺少导师档案',
    account_role_mismatch: '账号角色不符',
    soft_deleted: '档案已停用', name_mismatch: '工号姓名不一致',
    major_invalid: '专业未匹配', account_exists: '账号已存在',
    account_inactive: '教师账号未启用', already_imported: '已处理，本次跳过',
  }
  return labels[status] ?? status
}

function rosterChangeSummary(row: TeacherRosterPreview['rows'][number]): string {
  const labels: Record<string, string> = {
    name: '姓名', college: '院系', research_area: '研究方向',
    title: '职称', graduation_direction: '指导课题', thesis_topic: '研究课题',
    legacy_research_area_clear: '清除历史错位的研究方向副本',
    student_requirement: '招生要求', profile: '联系方式',
    responsible_majors: '负责专业', max_quota: '招生名额',
    max_quota_held: '招生名额保持原值',
    restore_profile: '恢复原档案', restore_teacher_account: '恢复原账号启用状态',
    teacher_account: '创建教师账号（随机初始密码）',
    existing_account_profile: '复用已有教师账号', teacher_profile: '创建导师档案',
  }
  const fields = row.changes.map((field) => labels[field] ?? field)
  if (row.action === 'restore_profile_and_account' || row.action === 'restore_profile') {
    if (row.profile_id != null) fields.unshift(`保留原档案 ID ${row.profile_id}`)
  }
  if (row.reason) fields.push(row.reason)
  return fields.join('；') || '无变更'
}

/* Field names and descriptions come from the same backend definitions as the downloaded workbook. */
const templateFields = ref<ImportTemplateField[]>([])
async function loadTemplateFields(role: UserRole) {
  try {
    const fields = await getImportTemplateFieldsApi(importRoleCode(role))
    if (selectedRole.value === role) templateFields.value = fields
  } catch {
    if (selectedRole.value === role) {
      templateFields.value = []
      ElMessage.error('模板字段说明暂时不可用，请稍后重试')
    }
  }
}

/* 当前选择的文件 */
const selectedFile = ref<File | null>(null)
const isImporting = ref(false)
const uploadOutcomeUnknown = ref(false)
const importHistoryChecked = ref(false)
const allowRetryAfterCheck = ref(false)
const matchingTaskId = ref<number | null>(null)
const beforeUploadTaskIds = ref<Set<number>>(new Set())
const uploadStartedAt = ref<number | null>(null)
const teacherPreview = ref<TeacherRosterPreview | null>(null)
const previewToken = ref('')
const isPreviewing = ref(false)

const beforeUnloadHandler = (event: BeforeUnloadEvent) => {
  if (!isImporting.value) return
  event.preventDefault()
  event.returnValue = ''
}
/* Allow the one intentional transition to the result page after the server
 * has responded; all user-initiated navigation remains blocked while pending. */
const allowResultNavigation = ref(false)

onMounted(() => {
  window.addEventListener('beforeunload', beforeUnloadHandler)
  void loadTemplateFields(selectedRole.value)
})
onBeforeUnmount(() => window.removeEventListener('beforeunload', beforeUnloadHandler))

onBeforeRouteLeave(() => {
  if (!isImporting.value || allowResultNavigation.value) return true
  ElMessage.warning('Excel 正在上传和处理，请等待结果后再离开此页面')
  return false
})

function handleFileSelect(file: File) {
  selectedFile.value = file
  teacherPreview.value = null
  previewToken.value = ''
}

async function handlePreview() {
  if (!selectedFile.value || isPreviewing.value) return
  const academicYearId = adminStore.currentAcademicYearId
  if (!academicYearId) {
    ElMessage.error('请先选择有效学年')
    return
  }
  isPreviewing.value = true
  try {
    const preview = await previewTeacherRosterApi({
      file: selectedFile.value,
      role: userRoleToBackend[selectedRole.value as UserRole],
      academic_year: academicYearId,
    })
    teacherPreview.value = preview
    previewToken.value = preview.preview_token
    ElMessage.success(`预览完成：${preview.total_rows} 行，${preview.ready_count} 行可处理，${preview.exception_count} 行需核对`)
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '预览失败')
  } finally {
    isPreviewing.value = false
  }
}

async function handleImport() {
  if (isImporting.value) return
  if (!selectedFile.value) {
    alert('请先选择 Excel 文件')
    return
  }
  if (selectedRole.value === UserRole.TEACHER && !previewToken.value) {
    await handlePreview()
    return
  }
  if (uploadOutcomeUnknown.value && !allowRetryAfterCheck.value) {
    ElMessage.warning('请先刷新导入历史并确认后，再决定是否重试')
    return
  }
  const submittedFile = selectedFile.value
  beforeUploadTaskIds.value = new Set(adminStore.importTasks.map((task) => task.id))
  uploadStartedAt.value = Date.now()
  uploadOutcomeUnknown.value = false
  importHistoryChecked.value = false
  allowRetryAfterCheck.value = false
  matchingTaskId.value = null
  allowResultNavigation.value = false
  isImporting.value = true
  try {
    const taskId = await adminStore.importExcel(submittedFile, importRoleCode(selectedRole.value), previewToken.value || undefined)
    alert(`导入任务已创建，任务 ID：${taskId}。请在结果页查看异步执行状态和逐行结果。`)
    selectedFile.value = null
    uploadOutcomeUnknown.value = false
    /* 跳转到结果页 */
    allowResultNavigation.value = true
    await router.push(`/admin/import-result?taskId=${taskId}`)
  } catch (error) {
    if (errorStatus(error) === undefined) {
      /* A client-side network failure does not prove the server rolled back. */
      uploadOutcomeUnknown.value = true
      allowRetryAfterCheck.value = false
      ElMessage.warning('连接中断，服务器可能仍在处理。请先刷新导入历史，确认任务状态后再决定是否重试。')
    } else {
      alert(error instanceof Error ? error.message : '导入失败，请检查文件后重试')
    }
  } finally {
    isImporting.value = false
    allowResultNavigation.value = false
  }
}

async function checkImportHistory() {
  try {
    await adminStore.refreshImportHistoryForCurrentYear()
    const fileName = selectedFile.value?.name
    const startedAt = uploadStartedAt.value ?? 0
    const newTask = adminStore.importTasks.find((task) =>
      !beforeUploadTaskIds.value.has(task.id) &&
      task.fileName === fileName &&
      new Date(task.createdAt).getTime() >= startedAt - 5000,
    )
    matchingTaskId.value = newTask?.id ?? null
    importHistoryChecked.value = true
    allowRetryAfterCheck.value = false
    if (newTask) {
      ElMessage.success(`已找到导入任务 #${newTask.id}，请查看任务详情，不要重复上传。`)
    } else {
      ElMessage.info('当前历史中未找到对应任务；如果请求刚超时，服务器仍可能稍后完成，请先确认后再决定是否重试。')
    }
  } catch {
    importHistoryChecked.value = false
    ElMessage.error('导入历史刷新失败，请稍后重试；在确认前不要重复上传。')
  }
}

/* 下载后端提供的 Excel 模板，与导入解析器字段保持一致。 */
async function downloadTemplate() {
  try {
  const blob = await downloadImportTemplateApi(
    importRoleCode(selectedRole.value),
  )
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = `${roleLabel(selectedRole.value)}-导入模板.xlsx`
  link.click()
  window.setTimeout(() => URL.revokeObjectURL(url), 1000)
  } catch (error) {
    alert(error instanceof Error ? error.message : '模板下载失败')
  }
}

/* 历史任务（按角色过滤） */
const filteredTasks = computed(() => {
  if (route.query.role) {
    return adminStore.importTasks.filter((t) => t.role === selectedRole.value)
  }
  return adminStore.importTasks
})

const roleOptions: { label: string; value: UserRole }[] = [
  { label: '学生', value: UserRole.STUDENT },
  { label: '导师', value: UserRole.TEACHER },
  { label: '管理员', value: UserRole.ADMIN },
]

watch(selectedRole, (role) => {
  void loadTemplateFields(role)
  teacherPreview.value = null
  previewToken.value = ''
})
</script>

<template>
  <div class="page-container">
    <div class="page-header">
      <h1 class="page-title">Excel 批量导入</h1>
      <p class="page-description">通过 Excel 文件批量导入账号或更新导师资料</p>
    </div>

    <!-- 角色选择 -->
    <section class="section role-section">
      <h2 class="section-title">选择导入角色</h2>
      <div
        class="role-control"
        style="display: inline-flex; width: fit-content; max-width: 100%; align-items: center; padding: 3px; border: 1px solid var(--color-hairline); border-radius: 999px; background: #f5f7fa;"
      >
        <el-radio-group v-model="selectedRole" class="role-selector" size="small">
          <el-radio-button
            v-for="opt in roleOptions"
            :key="opt.value"
            :value="opt.value"
          >
            {{ opt.label }}
          </el-radio-button>
        </el-radio-group>
      </div>
    </section>

    <!-- 上传区 -->
    <section class="section">
      <div class="section-header">
        <h2 class="section-title">上传 Excel 文件</h2>
        <AppButton variant="tertiary" @click="downloadTemplate">
          下载原版模板
        </AppButton>
      </div>
      <AppCard variant="default">
        <ExcelUpload @select="handleFileSelect" />

        <!-- 模板字段说明 -->
        <div class="template-info">
          <h4 class="template-title">{{ roleLabel(selectedRole) }}模板字段</h4>
          <div class="template-fields">
            <span v-for="f in templateFields" :key="f.field" class="field-chip" :title="f.description">{{ f.header }}</span>
          </div>
          <p class="template-hint">每种角色提供一个完整的单工作表模板。导师“负责专业”与“研究方向”分开填写；多个负责专业可用逗号、顿号或分号分隔。重复导入只更新有变化且非空的允许字段，空值保留原资料，已有账号密码不会重置。</p>
        </div>

        <div v-if="teacherPreview" class="preview-summary" role="status">
          <strong>预览：{{ teacherPreview.total_rows }} 行；可处理 {{ teacherPreview.ready_count }} 行；已处理跳过 {{ teacherPreview.already_imported_count || 0 }} 行；需核对 {{ teacherPreview.exception_count }} 行</strong>
          <div class="preview-table-wrap">
            <table class="preview-table">
              <thead><tr><th>Excel 行</th><th>工号 / 姓名</th><th>结果</th><th>变更字段 / 原因</th><th>负责专业 / 名额</th><th>职称 / 指导课题 / 研究课题 / 招生要求</th><th>联系方式原文预览</th></tr></thead>
              <tbody>
                <tr v-for="row in teacherPreview.rows" :key="row.row_number">
                  <td>{{ row.row_number }}</td>
                  <td>{{ row.teacher_number }}<br>{{ row.name }}</td>
                  <td>{{ rosterRowStatusLabel(row.status) }}</td>
                  <td>{{ rosterChangeSummary(row) }}</td>
                  <td>{{ row.responsible_majors?.join('、') || '保留现有关联' }}<br>名额：{{ row.max_quota || '保留现有名额' }}</td>
                  <td>{{ [row.title, row.graduation_direction, row.thesis_topic, row.student_requirement].filter(Boolean).join(' / ') || '无非空更新' }}</td>
                  <td>{{ row.profile_text || '空值，保留现有联系方式' }}</td>
                </tr>
              </tbody>
            </table>
          </div>
          <p>联系方式按原文写入并向学生展示。异常行不会创建账号；没有权威账号资料的导师保持未补录。</p>
        </div>

        <!-- 导入按钮 -->
        <div class="import-actions">
          <AppButton
            variant="primary"
            :disabled="!selectedFile || isImporting || isPreviewing || (uploadOutcomeUnknown && !allowRetryAfterCheck) || (selectedRole === UserRole.TEACHER && !!teacherPreview && teacherPreview.ready_count === 0)"
            @click="handleImport"
          >
            {{ isImporting ? '创建任务中…' : selectedRole === UserRole.TEACHER ? (previewToken ? '确认并创建导入任务' : isPreviewing ? '正在预览…' : '预览导师资料') : '开始导入' }}
          </AppButton>
        </div>
        <div v-if="uploadOutcomeUnknown" class="uncertain-result" role="status" aria-live="polite">
          <strong>导入结果尚未确认</strong>
          <p>网络超时不代表服务器处理失败。请先刷新导入历史；若出现同名新任务，请查看结果，切勿重复上传。</p>
          <div class="uncertain-actions">
            <AppButton variant="secondary" @click="checkImportHistory">刷新导入历史</AppButton>
            <AppButton
              v-if="matchingTaskId"
              variant="primary"
              @click="router.push(`/admin/import-result?taskId=${matchingTaskId}`)"
            >查看任务 #{{ matchingTaskId }}</AppButton>
          </div>
          <label v-if="importHistoryChecked && !matchingTaskId" class="retry-confirm">
            <input v-model="allowRetryAfterCheck" type="checkbox">
            我已核对导入历史，并确认可以重新提交
          </label>
        </div>
      </AppCard>
    </section>

    <!-- 历史任务 -->
    <section class="section">
      <div class="section-header">
        <h2 class="section-title">导入历史</h2>
        <span class="section-count">共 {{ filteredTasks.length }} 个任务</span>
      </div>
      <AppCard variant="default">
        <ImportTaskList :tasks="filteredTasks" />
      </AppCard>
    </section>
  </div>
  <Teleport to="body">
    <div v-if="isImporting" class="import-overlay" role="status" aria-live="assertive">
      <div class="import-progress">
        <span class="progress-spinner" aria-hidden="true"></span>
        <strong>正在创建 Excel 导入任务</strong>
        <p>正在上传文件并登记持久化任务。后台 Worker 会继续处理，任务编号会在返回后显示。</p>
      </div>
    </div>
  </Teleport>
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

.role-section {
  align-items: flex-start;
}

.role-control {
  width: fit-content;
  max-width: 100%;
  padding: 3px;
  border: 1px solid var(--color-hairline);
  border-radius: var(--rounded-pill);
  background: var(--color-surface-2, #f5f7fa);
}

.role-selector {
  display: inline-flex;
  flex-wrap: nowrap;
}

.role-selector :deep(.el-radio-button__inner) {
  min-height: 30px;
  padding: 6px 16px;
  border: 0;
  border-radius: var(--rounded-pill);
  box-shadow: none !important;
  line-height: 18px;
}

.role-selector :deep(.el-radio-button:first-child .el-radio-button__inner),
.role-selector :deep(.el-radio-button:last-child .el-radio-button__inner) {
  border-radius: var(--rounded-pill);
}

.template-info {
  margin-top: var(--spacing-md);
  padding-top: var(--spacing-md);
  border-top: 1px solid var(--color-hairline);
  display: flex;
  flex-direction: column;
  gap: var(--spacing-sm);
}

.template-title {
  font-size: var(--text-body-sm);
  font-weight: 600;
  color: var(--color-ink);
  margin: 0;
}

.template-fields {
  display: flex;
  flex-wrap: wrap;
  gap: var(--spacing-xs);
}

.field-chip {
  display: inline-flex;
  align-items: center;
  padding: 2px var(--spacing-sm);
  background: var(--color-surface-3);
  border-radius: var(--rounded-pill);
  font-size: var(--text-caption);
  color: var(--color-ink-muted);
  font-family: var(--font-mono, monospace);
}

.template-hint {
  font-size: var(--text-caption);
  color: var(--color-ink-subtle);
}

.preview-summary {
  margin-top: var(--spacing-md);
  padding: var(--spacing-md);
  border: 1px solid var(--color-hairline);
  border-radius: var(--rounded-md);
  overflow: hidden;
}

.preview-table-wrap { overflow: auto; margin-top: var(--spacing-sm); }
.preview-table { width: 100%; border-collapse: collapse; font-size: var(--text-caption); }
.preview-table th, .preview-table td { padding: 8px; border-bottom: 1px solid var(--color-hairline); text-align: left; vertical-align: top; }
.preview-table td:last-child { min-width: 220px; white-space: normal; }

.import-actions {
  display: flex;
  justify-content: flex-end;
  margin-top: var(--spacing-md);
  padding-top: var(--spacing-md);
  border-top: 1px solid var(--color-hairline);
}

.uncertain-result {
  margin-top: var(--spacing-md);
  padding: var(--spacing-md);
  border: 1px solid var(--color-warning, #f0b429);
  border-radius: var(--rounded-md);
  background: var(--color-warning-bg, #fff8e6);
  color: var(--color-ink);
}

.uncertain-result p {
  margin: var(--spacing-xs) 0 var(--spacing-sm);
  color: var(--color-ink-muted);
}

.uncertain-actions {
  display: flex;
  flex-wrap: wrap;
  gap: var(--spacing-sm);
}

.retry-confirm {
  display: flex;
  align-items: center;
  gap: var(--spacing-xs);
  margin-top: var(--spacing-sm);
  font-size: var(--text-body-sm);
}

.import-overlay {
  position: fixed;
  inset: 0;
  z-index: 3000;
  display: grid;
  place-items: center;
  padding: var(--spacing-lg);
  background: rgb(18 32 51 / 38%);
}

.import-progress {
  width: min(420px, 100%);
  padding: var(--spacing-xl);
  border-radius: var(--rounded-lg);
  background: var(--color-surface, #fff);
  box-shadow: 0 18px 48px rgb(24 42 64 / 18%);
  text-align: center;
}

.import-progress p {
  margin: var(--spacing-sm) 0 0;
  color: var(--color-ink-muted);
}

.progress-spinner {
  display: inline-block;
  width: 28px;
  height: 28px;
  margin-bottom: var(--spacing-sm);
  border: 3px solid var(--color-primary-soft);
  border-top-color: var(--color-primary);
  border-radius: 50%;
  animation: import-spin 700ms linear infinite;
}

@keyframes import-spin {
  to { transform: rotate(360deg); }
}

@media (prefers-reduced-motion: reduce) {
  .progress-spinner { animation: none; }
}
</style>
