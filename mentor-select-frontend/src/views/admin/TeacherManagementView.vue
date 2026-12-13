<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Close } from '@element-plus/icons-vue'
import { useAdminStore } from '@/stores/admin'
import { AccountStatus, type TeacherInfo } from '@/types'
import AppCard from '@/components/base/AppCard.vue'
import AppButton from '@/components/base/AppButton.vue'
import StatusBadge from '@/components/base/StatusBadge.vue'
import EmptyState from '@/components/base/EmptyState.vue'
import QuotaBadge from '@/components/base/QuotaBadge.vue'
import ExcelImportButton from '@/components/base/ExcelImportButton.vue'
import AdminManagementFrame from '@/components/base/AdminManagementFrame.vue'
import AdminRowActions from '@/components/base/AdminRowActions.vue'
import { useAdminPasswordReset } from '@/composables/useAdminPasswordReset'
import { applyTeacherBatchUpdateApi, listMajorChoicesApi, previewTeacherBatchUpdateApi, type TeacherBatchUpdateBody, type TeacherBatchPreview } from '@/api/write-api'

/* 导师行类型 — TeacherInfo + 账号状态 */
type TeacherRow = TeacherInfo & { status: AccountStatus }

const adminStore = useAdminStore()
const router = useRouter()
const resetPassword = useAdminPasswordReset()

/* ========== 搜索与筛选 ========== */
const searchKeyword = ref('')
const departmentFilter = ref<string>('ALL')

/* 院系选项 — 从导师列表中提取 */
const departmentOptions = computed(() => {
  const set = new Set<string>()
  adminStore.teachers.forEach((t) => set.add(t.department))
  return Array.from(set)
})
const majorChoices = ref<string[]>([])
const responsibleMajorOptions = computed(() => [...new Set([
  ...majorChoices.value,
  ...adminStore.teachers.flatMap((teacher) => teacher.responsibleMajors ?? []),
  ...form.responsibleMajors,
])].sort((a, b) => a.localeCompare(b, 'zh-CN')))
onMounted(async () => {
  try {
    majorChoices.value = (await listMajorChoicesApi()).map((major) => major.name)
  } catch {
    ElMessage.error('专业字典暂不可用，无法加载负责专业选项')
  }
})

function searchableText(value: unknown): string {
  return String(value ?? '').toLocaleLowerCase()
}

/* 过滤后的导师列表 — 按姓名/工号搜索 + 院系筛选 */
const filteredTeachers = computed<TeacherRow[]>(() => {
  const kw = searchKeyword.value.trim().toLowerCase()
  const dept = departmentFilter.value
  return adminStore.teachers.filter((t) => {
    const matchKeyword =
      !kw ||
      searchableText(t.name).includes(kw) ||
      searchableText(t.teacherNumber).includes(kw) ||
      searchableText(t.username).includes(kw)
    const matchDept = dept === 'ALL' || t.department === dept
    return matchKeyword && matchDept
  })
})

const currentPage = ref(1)
const pageSize = 20
const pageCount = computed(() => Math.max(1, Math.ceil(filteredTeachers.value.length / pageSize)))
const pagedTeachers = computed(() => {
  const start = (currentPage.value - 1) * pageSize
  return filteredTeachers.value.slice(start, start + pageSize)
})

const selectedTeacherIds = ref<number[]>([])
const batchDialogVisible = ref(false)
const batchBusy = ref(false)
const batchPreview = ref<TeacherBatchPreview | null>(null)
const batchFilters = reactive({ college: '', class_name: '', major: '' })
const batchInclude = reactive({ profile: false, research_area: false, graduation_direction: false, thesis_topic: false, student_requirement: false, max_quota: false })
const batchValues = reactive({ profile: '', research_area: '', graduation_direction: '', thesis_topic: '', student_requirement: '', max_quota: 0 })

function batchPayload(): TeacherBatchUpdateBody | null {
  const changes: TeacherBatchUpdateBody['changes'] = {}
  for (const key of ['profile', 'research_area', 'graduation_direction', 'thesis_topic', 'student_requirement'] as const) {
    if (batchInclude[key]) changes[key] = batchValues[key]
  }
  if (batchInclude.max_quota) changes.max_quota = batchValues.max_quota
  if (!Object.keys(changes).length) {
    ElMessage.warning('请勾选至少一项需要更新的字段')
    return null
  }
  if (batchInclude.max_quota && !adminStore.currentAcademicYearId) {
    ElMessage.warning('请先选择学年，再批量修改招生名额')
    return null
  }
  const filters = Object.fromEntries(Object.entries(batchFilters).filter(([, value]) => value.trim()))
  return {
    teacher_ids: [...selectedTeacherIds.value],
    ...(batchInclude.max_quota ? { academic_year: adminStore.currentAcademicYearId } : {}),
    ...(Object.keys(filters).length ? { filters } : {}),
    changes,
  }
}

function openBatchProfileDialog() {
  if (!selectedTeacherIds.value.length) return
  batchPreview.value = null
  batchDialogVisible.value = true
}

async function previewBatchProfileUpdate() {
  const payload = batchPayload()
  if (!payload) return
  batchBusy.value = true
  try {
    batchPreview.value = await previewTeacherBatchUpdateApi(payload)
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '生成预览失败')
  } finally {
    batchBusy.value = false
  }
}

async function confirmBatchProfileUpdate() {
  const payload = batchPayload()
  if (!payload || !batchPreview.value || batchPreview.value.ready_count === 0) return
  try {
    await ElMessageBox.confirm(`将更新预览中的 ${batchPreview.value.ready_count} 位导师，继续吗？`, '确认批量更新', { type: 'warning', confirmButtonText: '确认提交', cancelButtonText: '返回预览' })
  } catch { return }
  batchBusy.value = true
  try {
    const result = await applyTeacherBatchUpdateApi(payload)
    await adminStore.refreshTeacherRecords()
    selectedTeacherIds.value = []
    batchPreview.value = null
    ElMessage.success(`批量更新完成：成功 ${result.success_count} 位，失败 ${result.failure_count} 位`)
    if (result.failure_count) {
      const details = result.results.filter((row) => row.status === 'failed').map((row) => `${row.name ?? row.teacher_id}：${row.reason ?? '更新失败'}`).join('\n')
      await ElMessageBox.alert(details, '未更新的导师', { confirmButtonText: '知道了' })
    }
    batchDialogVisible.value = false
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '批量更新失败，请刷新后核对')
  } finally {
    batchBusy.value = false
  }
}
watch([searchKeyword, departmentFilter], () => {
  selectedTeacherIds.value = []
  currentPage.value = 1
})
watch(pageCount, (count) => {
  if (currentPage.value > count) currentPage.value = count
})
const allVisibleTeachersSelected = computed(() =>
  filteredTeachers.value.length > 0 && filteredTeachers.value.every((teacher) => selectedTeacherIds.value.includes(teacher.id)),
)
const someVisibleTeachersSelected = computed(() =>
  filteredTeachers.value.some((teacher) => selectedTeacherIds.value.includes(teacher.id)),
)

function toggleTeacherSelected(id: number, checked: boolean) {
  selectedTeacherIds.value = checked
    ? [...new Set([...selectedTeacherIds.value, id])]
    : selectedTeacherIds.value.filter((selectedId) => selectedId !== id)
}

function toggleAllVisibleTeachers(checked: boolean) {
  selectedTeacherIds.value = checked ? filteredTeachers.value.map((teacher) => teacher.id) : []
}

async function handleBatchTeacherStatus(status: AccountStatus.ACTIVE | AccountStatus.DISABLED) {
  const ids = [...selectedTeacherIds.value]
  if (!ids.length) return
  const action = status === AccountStatus.ACTIVE ? '启用' : '禁用'
  try {
    await ElMessageBox.confirm(`确认${action}选中的 ${ids.length} 个导师账号？`, '批量状态操作', {
      confirmButtonText: `确认${action}`,
      cancelButtonText: '取消',
      type: status === AccountStatus.DISABLED ? 'warning' : 'info',
    })
  } catch {
    return
  }
  try {
    const result = await adminStore.batchSetAccountStatus(ids, status)
    selectedTeacherIds.value = []
    if (result.failed) {
      ElMessage.warning(`已更新 ${result.updated} 个，未变化 ${result.unchanged} 个，失败 ${result.failed} 个`)
    } else {
      ElMessage.success(`已更新 ${result.updated} 个账号，未变化 ${result.unchanged} 个`)
    }
  } catch {
    ElMessage.error('批量状态操作失败，请刷新列表后核对账号状态')
  }
}

/* 状态徽章映射 */
function getStatusBadge(status: AccountStatus) {
  return status === AccountStatus.ACTIVE
    ? { variant: 'success' as const, label: '启用' }
    : { variant: 'default' as const, label: '禁用' }
}

/* ========== 新增/编辑弹窗 ========== */
interface TeacherForm {
  username: string
  teacherNumber: string
  name: string
  department: string
  title: string
  researchArea: string
  responsibleMajors: string[]
  profile: string
  maxQuota: number
  projectDirection: string
  researchTopics: string
  requirements: string
  /* v2 创建导师时 password 必填；编辑时不修改密码 */
  password: string
}

function emptyForm(): TeacherForm {
  return {
    username: '',
    teacherNumber: '',
    name: '',
    department: '',
    title: '',
    researchArea: '',
    responsibleMajors: [],
    profile: '',
    maxQuota: 0,
    projectDirection: '',
    researchTopics: '',
    requirements: '',
    password: '',
  }
}

const modalVisible = ref(false)
const isEditMode = ref(false)
const editingId = ref<number | null>(null)
const form = reactive<TeacherForm>(emptyForm())

/* ========== 表单实时验证（blur 时触发，与后端 Serializer 规则一致） ========== */
const errors = reactive<Record<string, string>>({
  username: '',
  teacherNumber: '',
  name: '',
  department: '',
  maxQuota: '',
  password: '',
})

function validateField(field: keyof typeof errors): string {
  switch (field) {
    case 'username': {
      const v = form.username.trim()
      if (!v) return '请输入登录用户名'
      if (!/^[a-zA-Z0-9_]{3,20}$/.test(v)) return '用户名只能包含字母、数字、下划线，长度3-20位'
      return ''
    }
    case 'teacherNumber': {
      const v = form.teacherNumber.trim()
      if (!v) return '请输入工号'
      if (!/^[a-zA-Z0-9]{6,20}$/.test(v)) return '工号只能包含字母和数字，长度6-20位'
      return ''
    }
    case 'name': {
      const v = form.name.trim()
      if (!v) return '请输入姓名'
      return ''
    }
    case 'department': {
      const v = form.department.trim()
      if (!v && !isEditMode.value) return '请输入院系'
      return ''
    }
    case 'maxQuota': {
      if (!Number.isInteger(form.maxQuota) || form.maxQuota < 0 || form.maxQuota > 99) return '招生名额必须为 0–99 的整数'
      if (!isEditMode.value && form.maxQuota > 0 && !adminStore.currentAcademicYearId) return '请先创建并选择学年，再设置招生名额'
      return ''
    }
    case 'password': {
      if (isEditMode.value) return ''
      const v = form.password.trim()
      if (!v) return '请输入初始密码'
      if (v.length < 8) return '密码长度至少8位'
      return ''
    }
  }
  return ''
}

function onFieldBlur(field: keyof typeof errors) {
  errors[field] = validateField(field)
}

function clearFieldError(field: keyof typeof errors) {
  errors[field] = ''
}

function clearAllErrors() {
  for (const key of Object.keys(errors)) {
    errors[key] = ''
  }
}

function openAddModal() {
  isEditMode.value = false
  editingId.value = null
  Object.assign(form, emptyForm())
  clearAllErrors()
  modalVisible.value = true
}

function openEditModal(id: number) {
  const target = adminStore.teachers.find((t) => t.id === id)
  if (!target) return
  isEditMode.value = true
  editingId.value = id
  Object.assign(form, {
    username: target.username,
    teacherNumber: target.teacherNumber,
    name: target.name,
    department: target.department,
    title: target.title,
    researchArea: target.researchArea,
    responsibleMajors: [...(target.responsibleMajors ?? [])],
    profile: target.profile,
    maxQuota: target.maxQuota,
    projectDirection: target.projectDirection,
    researchTopics: target.researchTopics,
    requirements: target.requirements,
    /* 编辑模式下不修改密码，重置为空 */
    password: '',
  })
  clearAllErrors()
  modalVisible.value = true
}

function closeModal() {
  modalVisible.value = false
}

function validateForm(): boolean {
  let hasError = false
  for (const field of Object.keys(errors) as (keyof typeof errors)[]) {
    const err = validateField(field)
    errors[field] = err
    if (err) hasError = true
  }
  return !hasError
}

async function handleSubmit() {
  if (!validateForm()) return
  if (isEditMode.value && editingId.value !== null) {
    const updated = await adminStore.updateTeacher(editingId.value, {
      username: form.username.trim(),
      teacherNumber: form.teacherNumber.trim(),
      name: form.name.trim(),
      department: form.department.trim() || undefined,
      title: form.title.trim(),
      researchArea: form.researchArea.trim(),
      responsibleMajors: [...form.responsibleMajors],
      profile: form.profile.trim(),
      maxQuota: form.maxQuota,
      projectDirection: form.projectDirection.trim(),
      researchTopics: form.researchTopics.trim(),
      requirements: form.requirements.trim(),
    })
    if (!updated) {
      ElMessage.error('修改导师失败，请检查信息后重试')
      return
    }
    alert('修改成功')
  } else {
    const result = await adminStore.addTeacher({
      username: form.username.trim(),
      teacherNumber: form.teacherNumber.trim(),
      name: form.name.trim(),
      department: form.department.trim(),
      title: form.title.trim(),
      researchArea: form.researchArea.trim(),
      responsibleMajors: [...form.responsibleMajors],
      profile: form.profile.trim(),
      maxQuota: form.maxQuota,
      currentAdmitted: 0,
      projectDirection: form.projectDirection.trim(),
      researchTopics: form.researchTopics.trim(),
      requirements: form.requirements.trim(),
      password: form.password.trim(),
    })
    if (!result.success) {
      ElMessage.error(result.error || '新增导师失败，请检查必填信息、学年和名额后重试')
      return
    }
    if (result.generatedPassword) {
      ElMessageBox.alert(
        `初始密码：${result.generatedPassword}`,
        '导师创建成功',
        { confirmButtonText: '已知晓' },
      )
    } else {
      alert('新增导师成功')
    }
    if (result.warning) ElMessage.warning(result.warning)
  }
  modalVisible.value = false
}

/* ========== 设置名额弹窗 ========== */
const quotaModalVisible = ref(false)
const quotaTeacherId = ref<number | null>(null)
const quotaTeacherName = ref('')
const quotaCurrentAdmitted = ref(0)
const quotaInput = ref(0)
const quotaError = ref('')

function openQuotaModal(id: number) {
  const target = adminStore.teachers.find((t) => t.id === id)
  if (!target) return
  quotaTeacherId.value = id
  quotaTeacherName.value = target.name
  quotaCurrentAdmitted.value = target.currentAdmitted
  quotaInput.value = target.maxQuota
  quotaError.value = ''
  quotaModalVisible.value = true
}

function closeQuotaModal() {
  quotaModalVisible.value = false
  quotaTeacherId.value = null
  quotaError.value = ''
}

async function submitQuota() {
  if (quotaTeacherId.value === null) return
  if (!Number.isFinite(quotaInput.value) || quotaInput.value < 0) {
    quotaError.value = '请输入有效的非负整数'
    return
  }
  /* 校验：不能少于已录取人数 */
  if (quotaInput.value < quotaCurrentAdmitted.value) {
    quotaError.value = `名额不能少于已录取人数（${quotaCurrentAdmitted.value}）`
    return
  }
  await adminStore.setTeacherQuota(quotaTeacherId.value, quotaInput.value)
  alert('名额设置成功')
  closeQuotaModal()
}

/* ========== 启用/禁用 ========== */
async function handleToggleStatus(id: number) {
  const teacher = adminStore.teachers.find((t) => t.id === id)
  if (!teacher) return
  const next =
    teacher.status === AccountStatus.ACTIVE
      ? AccountStatus.DISABLED
      : AccountStatus.ACTIVE
  const action = next === AccountStatus.DISABLED ? '禁用' : '启用'
  if (!confirm(`确认${action}导师「${teacher.name}」的账号？`)) return
  await adminStore.toggleTeacherStatus(id, next)
  alert(`${action}成功`)
}

/* ========== 删除（R5-03） ========== */
async function handleDelete(id: number) {
  const teacher = adminStore.teachers.find((t) => t.id === id)
  if (!teacher) return
  try {
    await ElMessageBox.confirm(
      `确认删除导师「${teacher.name}」？此操作不可恢复。`,
      '删除确认',
      { confirmButtonText: '确定删除', cancelButtonText: '取消', type: 'warning' },
    )
  } catch {
    return
  }
  const deleted = await adminStore.deleteTeacher(id)
  if (!deleted) {
    ElMessage.error('删除失败：该导师可能存在受保护的申请、录取或名额记录')
    return
  }
  ElMessage.success('导师及其账号已完全删除')
}

/* ========== Excel 导入入口 ========== */
function goToExcelImport() {
  router.push('/admin/excel-import?role=TEACHER')
}
</script>

<template>
  <AdminManagementFrame
    title="导师管理"
    description="管理导师档案、招生名额与账号状态"
    :total-count="adminStore.teachers.length"
    :visible-count="filteredTeachers.length"
  >
    <template #filters>
        <el-input
          v-model="searchKeyword"
          class="management-search"
          placeholder="按姓名或工号搜索"
          aria-label="按姓名、工号或用户名搜索"
          clearable
        />
        <el-select
          v-model="departmentFilter"
          class="management-select"
          placeholder="全部院系"
          aria-label="按院系筛选"
          clearable
          @clear="departmentFilter = 'ALL'"
        >
          <el-option label="全部院系" value="ALL" />
          <el-option v-for="d in departmentOptions" :key="d" :label="d" :value="d" />
        </el-select>
    </template>
    <template #actions>
        <el-checkbox
          :model-value="allVisibleTeachersSelected"
          :indeterminate="someVisibleTeachersSelected && !allVisibleTeachersSelected"
          :disabled="filteredTeachers.length === 0"
          @change="toggleAllVisibleTeachers(Boolean($event))"
        >全选当前结果</el-checkbox>
        <span v-if="selectedTeacherIds.length" class="bulk-selection-count">已选 {{ selectedTeacherIds.length }} 人</span>
        <AppButton
          v-if="selectedTeacherIds.length"
          variant="secondary"
          @click="handleBatchTeacherStatus(AccountStatus.ACTIVE)"
        >批量启用</AppButton>
        <AppButton
          v-if="selectedTeacherIds.length"
          variant="danger"
          @click="handleBatchTeacherStatus(AccountStatus.DISABLED)"
        >批量禁用</AppButton>
        <AppButton v-if="selectedTeacherIds.length" variant="secondary" @click="openBatchProfileDialog">批量更新资料</AppButton>
        <AppButton variant="primary" @click="openAddModal">新增导师</AppButton>
        <ExcelImportButton label="Excel 导入" @click="goToExcelImport" />
    </template>

    <!-- 导师表格 -->
    <AppCard class="management-table-card" variant="compact">
        <div v-if="filteredTeachers.length" class="management-table-wrap">
        <div class="management-table management-teacher-table">
          <div class="management-table-header">
            <div class="col-select">
              <el-checkbox
                :model-value="allVisibleTeachersSelected"
                :indeterminate="someVisibleTeachersSelected && !allVisibleTeachersSelected"
                :disabled="filteredTeachers.length === 0"
                aria-label="全选当前筛选结果中的导师"
                @change="toggleAllVisibleTeachers(Boolean($event))"
              />
            </div>
            <div class="col-id">工号</div>
            <div class="col-name">姓名</div>
            <div class="col-dept">院系</div>
            <div class="col-title">职称</div>
            <div class="col-area">负责专业</div>
            <div class="col-quota">招生名额</div>
            <div class="col-admitted">已录取</div>
            <div class="col-status">状态</div>
            <div class="col-action" data-label="操作">操作</div>
          </div>
          <div v-for="t in pagedTeachers" :key="t.id" class="management-table-row">
            <div class="col-select" data-label="选择">
              <el-checkbox
                :model-value="selectedTeacherIds.includes(t.id)"
                :aria-label="`选择导师 ${t.name || t.teacherNumber}`"
                @change="toggleTeacherSelected(t.id, Boolean($event))"
              />
            </div>
            <div class="col-id" data-label="工号" :title="t.teacherNumber || '—'"><span class="management-cell-value">{{ t.teacherNumber || '—' }}</span></div>
            <div class="col-name" data-label="姓名" :title="t.name || '—'"><span class="management-cell-value">{{ t.name || '—' }}</span></div>
            <div class="col-dept" data-label="院系" :title="t.department || '—'"><span class="management-cell-value">{{ t.department || '—' }}</span></div>
            <div class="col-title" data-label="职称" :title="t.title || '—'"><span class="management-cell-value">{{ t.title || '—' }}</span></div>
            <div class="col-area" data-label="负责专业" :title="(t.responsibleMajors ?? []).join('、') || '未设置'"><span class="management-cell-value">{{ (t.responsibleMajors ?? []).join('、') || '未设置' }}</span></div>
            <div class="col-quota" data-label="招生名额"><span class="management-cell-value">{{ t.maxQuota ?? '—' }}</span></div>
            <div class="col-admitted" data-label="已录取"><span class="management-cell-value">{{ t.currentAdmitted ?? '—' }}</span></div>
            <div class="col-status" data-label="状态">
              <StatusBadge
                :variant="getStatusBadge(t.status).variant"
                :label="getStatusBadge(t.status).label"
              />
            </div>
            <div class="col-action" data-label="操作">
              <AppButton variant="tertiary" @click="openEditModal(t.id)">编辑</AppButton>
              <AppButton variant="secondary" @click="openQuotaModal(t.id)">设置名额</AppButton>
              <AdminRowActions
                :label="`更多导师操作：${t.name || t.teacherNumber}`"
                :items="[
                  { key: 'reset', label: '重置密码', onSelect: () => resetPassword(t.id, t.name) },
                  { key: 'status', label: t.status === AccountStatus.ACTIVE ? '禁用账号' : '启用账号', onSelect: () => handleToggleStatus(t.id) },
                  { key: 'delete', label: '删除导师', danger: true, divided: true, onSelect: () => handleDelete(t.id) },
                ]"
              />
            </div>
          </div>
        </div>
        </div>
        <EmptyState
          v-else
          :title="adminStore.teachers.length === 0 ? '暂无导师记录' : '未找到匹配结果'"
          :description="adminStore.teachers.length === 0 ? '点击右上角「新增导师」或「Excel 导入」开始添加' : '请调整搜索关键字或院系筛选条件'"
        />
    </AppCard>

    <nav v-if="filteredTeachers.length > pageSize" class="management-pagination" aria-label="导师列表分页">
      <span>{{ (currentPage - 1) * pageSize + 1 }}–{{ Math.min(currentPage * pageSize, filteredTeachers.length) }} / {{ filteredTeachers.length }}</span>
      <div class="management-pagination-controls">
        <button type="button" :disabled="currentPage <= 1" aria-label="上一页" @click="currentPage--">上一页</button>
        <span>{{ currentPage }} / {{ pageCount }}</span>
        <button type="button" :disabled="currentPage >= pageCount" aria-label="下一页" @click="currentPage++">下一页</button>
      </div>
    </nav>

    <!-- 新增/编辑弹窗 -->
    <Teleport to="body">
      <div v-if="modalVisible" class="dialog-overlay management-dialog-overlay">
        <div class="dialog-content management-dialog-content" @click.stop>
          <div class="dialog-header management-dialog-header">
            <h2 class="dialog-title management-dialog-title">{{ isEditMode ? '编辑导师' : '新增导师' }}</h2>
            <button type="button" class="close-btn management-dialog-close" aria-label="关闭" @click="closeModal"><el-icon><Close /></el-icon></button>
          </div>
          <form class="dialog-body management-dialog-body" @submit.prevent="handleSubmit">
            <div class="form-grid management-form-grid">
              <div class="form-field management-form-field">
                <label class="form-label management-form-label">登录用户名 <span style="color: var(--color-semantic-error)">*</span></label>
                <el-input
                  v-model="form.username"
                  placeholder="请输入登录用户名"
                  @blur="onFieldBlur('username')"
                  @input="clearFieldError('username')"
                />
                <span v-if="errors.username" class="field-error management-field-error">{{ errors.username }}</span>
              </div>
              <div class="form-field management-form-field">
                <label class="form-label management-form-label">工号 <span style="color: var(--color-semantic-error)">*</span></label>
                <el-input
                  v-model="form.teacherNumber"
                  placeholder="请输入工号"
                  @blur="onFieldBlur('teacherNumber')"
                  @input="clearFieldError('teacherNumber')"
                />
                <span v-if="errors.teacherNumber" class="field-error management-field-error">{{ errors.teacherNumber }}</span>
              </div>
              <!-- v2 创建导师时 password 必填；编辑时不显示 -->
              <div v-if="!isEditMode" class="form-field management-form-field">
                <label class="form-label management-form-label">初始密码 <span style="color: var(--color-semantic-error)">*</span></label>
                <el-input
                  v-model="form.password"
                  type="password"
                  placeholder="请输入初始密码"
                  show-password
                  @blur="onFieldBlur('password')"
                  @input="clearFieldError('password')"
                />
                <span v-if="errors.password" class="field-error management-field-error">{{ errors.password }}</span>
              </div>
              <div class="form-field management-form-field">
                <label class="form-label management-form-label">姓名 <span style="color: var(--color-semantic-error)">*</span></label>
                <el-input
                  v-model="form.name"
                  placeholder="请输入姓名"
                  @blur="onFieldBlur('name')"
                  @input="clearFieldError('name')"
                />
                <span v-if="errors.name" class="field-error management-field-error">{{ errors.name }}</span>
              </div>
              <div class="form-field management-form-field">
                <label class="form-label management-form-label">院系 <span style="color: var(--color-semantic-error)">*</span></label>
                <el-input
                  v-model="form.department"
                  placeholder="请输入院系"
                  @blur="onFieldBlur('department')"
                  @input="clearFieldError('department')"
                />
                <span v-if="errors.department" class="field-error management-field-error">{{ errors.department }}</span>
              </div>
              <div class="form-field management-form-field">
                <label class="form-label management-form-label">职称</label>
                <el-input v-model="form.title" placeholder="请输入职称" />
              </div>
              <div class="form-field management-form-field">
                <label class="form-label management-form-label">招生名额</label>
                <el-input
                  v-model.number="form.maxQuota"
                  type="number"
                  min="0"
                  @blur="onFieldBlur('maxQuota')"
                  @input="clearFieldError('maxQuota')"
                />
                <span v-if="errors.maxQuota" class="field-error management-field-error">{{ errors.maxQuota }}</span>
              </div>
              <div class="form-field management-form-field form-field-full management-form-field-full">
                <label class="form-label management-form-label">研究方向</label>
                <el-input
                  v-model="form.researchArea"
                  type="textarea"
                  :rows="3"
                  placeholder="请输入研究方向"
                />
              </div>
              <div class="form-field management-form-field">
                <label class="form-label management-form-label">负责专业</label>
                <el-select
                  v-model="form.responsibleMajors"
                  multiple
                  filterable
                  collapse-tags
                  collapse-tags-tooltip
                  placeholder="请选择负责专业，可多选"
                  style="width: 100%"
                >
                  <el-option v-for="major in responsibleMajorOptions" :key="major" :label="major" :value="major" />
                </el-select>
                <span class="form-help-text">专业选项来自系统专业字典；研究方向、负责专业、指导课题和研究课题分别保存。</span>
              </div>
              <div class="form-field management-form-field form-field-full management-form-field-full">
                <label class="form-label management-form-label">联系方式</label>
                <el-input
                  v-model="form.profile"
                  type="textarea"
                  :rows="3"
                  placeholder="请输入联系方式"
                />
              </div>
              <div class="form-field management-form-field form-field-full management-form-field-full">
                <label class="form-label management-form-label">指导课题</label>
                <el-input v-model="form.projectDirection" placeholder="请输入指导课题" />
              </div>
              <div class="form-field management-form-field form-field-full management-form-field-full">
                <label class="form-label management-form-label">研究课题</label>
                <el-input
                  v-model="form.researchTopics"
                  type="textarea"
                  :rows="3"
                  placeholder="请输入研究课题，多个用换行分隔"
                />
              </div>
              <div class="form-field management-form-field form-field-full management-form-field-full">
                <label class="form-label management-form-label">招生要求</label>
                <el-input
                  v-model="form.requirements"
                  type="textarea"
                  :rows="3"
                  placeholder="请输入招生要求"
                />
              </div>
            </div>
            <div class="dialog-footer management-dialog-footer">
              <AppButton type="button" variant="tertiary" @click="closeModal">取消</AppButton>
              <AppButton type="submit" variant="primary">
                {{ isEditMode ? '保存' : '新增' }}
              </AppButton>
            </div>
          </form>
        </div>
      </div>
    </Teleport>

    <!-- 设置名额弹窗 -->
    <Teleport to="body">
      <div v-if="quotaModalVisible" class="dialog-overlay management-dialog-overlay">
        <div class="dialog-content management-dialog-content dialog-content-sm management-dialog-content-sm" @click.stop>
          <div class="dialog-header management-dialog-header">
            <h2 class="dialog-title management-dialog-title">设置招生名额</h2>
            <button type="button" class="close-btn management-dialog-close" aria-label="关闭" @click="closeQuotaModal"><el-icon><Close /></el-icon></button>
          </div>
          <form class="dialog-body management-dialog-body" @submit.prevent="submitQuota">
            <div class="quota-info-row management-quota-info-row">
              <span class="quota-info-label management-quota-info-label">导师</span>
              <span class="quota-info-value management-quota-info-value">{{ quotaTeacherName }}</span>
            </div>
            <div class="quota-info-row management-quota-info-row">
              <span class="quota-info-label management-quota-info-label">已录取</span>
              <span class="quota-info-value management-quota-info-value">{{ quotaCurrentAdmitted }} 人</span>
            </div>
            <div class="form-field management-form-field">
              <label class="form-label management-form-label">招生名额上限</label>
              <el-input v-model.number="quotaInput" type="number" min="0" />
              <p v-if="quotaError" class="form-error management-form-error">{{ quotaError }}</p>
              <p class="form-hint management-form-hint">名额不能少于已录取人数</p>
            </div>
            <div class="quota-preview management-quota-preview">
              <QuotaBadge :admitted="quotaCurrentAdmitted" :max="quotaInput" />
            </div>
            <div class="dialog-footer management-dialog-footer">
              <AppButton type="button" variant="tertiary" @click="closeQuotaModal">取消</AppButton>
              <AppButton type="submit" variant="primary">确定</AppButton>
            </div>
          </form>
        </div>
      </div>
    </Teleport>

    <Teleport to="body">
      <div v-if="batchDialogVisible" class="dialog-overlay management-dialog-overlay">
        <div class="dialog-content management-dialog-content" style="width:min(920px, calc(100vw - 24px))" @click.stop>
          <div class="dialog-header management-dialog-header">
            <h2 class="dialog-title management-dialog-title">批量更新导师资料</h2>
            <button type="button" class="close-btn management-dialog-close" aria-label="关闭" @click="batchDialogVisible = false"><el-icon><Close /></el-icon></button>
          </div>
          <div class="dialog-body management-dialog-body">
            <p>已选 {{ selectedTeacherIds.length }} 位导师。班级与专业按当前学年已有申请和录取记录筛选；请预览目标名单后确认。</p>
            <div class="form-grid management-form-grid">
              <div class="form-field management-form-field"><label class="form-label management-form-label">适用院系</label><el-select v-model="batchFilters.college" clearable placeholder="全部院系"><el-option v-for="d in departmentOptions" :key="d" :label="d" :value="d" /></el-select></div>
              <div class="form-field management-form-field"><label class="form-label management-form-label">适用班级</label><el-input v-model="batchFilters.class_name" placeholder="可选，例如 计科2401" /></div>
              <div class="form-field management-form-field"><label class="form-label management-form-label">适用专业</label><el-input v-model="batchFilters.major" placeholder="可选，按已有学生申请/录取匹配" /></div>
              <div
                v-for="item in [
                  { key: 'profile', label: '联系方式' },
                  { key: 'research_area', label: '研究方向' },
                  { key: 'graduation_direction', label: '指导课题' },
                  { key: 'thesis_topic', label: '研究课题' },
                  { key: 'student_requirement', label: '对学生要求' },
                  { key: 'max_quota', label: '招生名额' },
                ]"
                :key="item.key"
                class="form-field management-form-field"
              >
                <el-checkbox v-model="batchInclude[item.key as keyof typeof batchInclude]">{{ item.label }}</el-checkbox>
                <el-input v-if="item.key === 'max_quota'" v-model.number="batchValues.max_quota" type="number" min="0" max="99" :disabled="!batchInclude.max_quota" />
                <el-input v-else-if="item.key === 'profile' || item.key === 'student_requirement'" v-model="batchValues[item.key]" type="textarea" :rows="2" :disabled="!batchInclude[item.key as keyof typeof batchInclude]" />
                <el-input v-else v-model="batchValues[item.key]" :disabled="!batchInclude[item.key as keyof typeof batchInclude]" />
              </div>
            </div>
            <div v-if="batchPreview" class="management-table-wrap" style="margin-top:16px">
              <p>预览：符合范围 {{ batchPreview.ready_count }} 位，排除 {{ batchPreview.excluded_count }} 位。</p>
              <el-table :data="batchPreview.teachers" max-height="280" size="small">
                <el-table-column prop="teacher_number" label="工号" width="130" />
                <el-table-column prop="name" label="导师" width="110" />
                <el-table-column label="当前值" min-width="220"><template #default="{ row }">{{ row.status === 'ready' ? JSON.stringify(row.current) : row.reason }}</template></el-table-column>
                <el-table-column label="预览修改" min-width="220"><template #default="{ row }">{{ row.status === 'ready' ? JSON.stringify(row.proposed) : '—' }}</template></el-table-column>
              </el-table>
            </div>
            <div class="dialog-footer management-dialog-footer">
              <AppButton type="button" variant="tertiary" @click="batchDialogVisible = false">关闭</AppButton>
              <AppButton type="button" variant="secondary" :disabled="batchBusy" @click="previewBatchProfileUpdate">{{ batchBusy ? '处理中…' : '生成预览' }}</AppButton>
              <AppButton v-if="batchPreview" type="button" variant="primary" :disabled="batchBusy || batchPreview.ready_count === 0" @click="confirmBatchProfileUpdate">确认更新</AppButton>
            </div>
          </div>
        </div>
      </div>
    </Teleport>
  </AdminManagementFrame>
</template>

<style scoped>
.management-pagination { display:flex; align-items:center; justify-content:space-between; gap:12px; margin-top:12px; color:var(--color-ink-subtle); font-size:12px; }
.form-help-text { display:block; margin-top:6px; color:var(--color-ink-subtle); font-size:12px; line-height:1.5; }
.management-pagination-controls { display:flex; align-items:center; gap:8px; }
.management-pagination-controls button { min-height:34px; padding:0 11px; border:1px solid var(--color-hairline); border-radius:9px; background:var(--color-card); color:var(--color-ink); font:inherit; cursor:pointer; }
.management-pagination-controls button:disabled { cursor:not-allowed; opacity:.45; }
@media (max-width:480px) { .management-pagination { font-size:11px; } .management-pagination-controls { gap:5px; } .management-pagination-controls button { min-height:36px; padding-inline:9px; } }
</style>
