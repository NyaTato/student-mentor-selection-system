<script setup lang="ts">
import { ref, reactive, computed, watch, onMounted } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { useAdminStore } from '@/stores/admin'
import { AccountStatus } from '@/types'
import AppCard from '@/components/base/AppCard.vue'
import AppButton from '@/components/base/AppButton.vue'
import StatusBadge from '@/components/base/StatusBadge.vue'
import EmptyState from '@/components/base/EmptyState.vue'
import ExcelImportButton from '@/components/base/ExcelImportButton.vue'
import AdminManagementFrame from '@/components/base/AdminManagementFrame.vue'
import AdminRowActions from '@/components/base/AdminRowActions.vue'
import { Close } from '@element-plus/icons-vue'
import { useAdminPasswordReset } from '@/composables/useAdminPasswordReset'
import { listMajorChoicesApi } from '@/api/write-api'

const adminStore = useAdminStore()
const router = useRouter()
const resetPassword = useAdminPasswordReset()

/* ========== 搜索与筛选 ========== */
const searchKeyword = ref('')
const departmentFilter = ref<string>('ALL')
const classFilter = ref<string>('ALL')
const EMPTY_CLASS = '__EMPTY_CLASS__'

/* 院系选项 — 从学生列表中提取 */
const departmentOptions = computed(() => {
  const set = new Set<string>()
  adminStore.students.forEach((s) => set.add(s.department))
  return Array.from(set)
})

const classOptions = computed(() => [...new Set(
  adminStore.students.map((student) => String(student.grade ?? '').trim()).filter(Boolean),
)].sort((a, b) => a.localeCompare(b, 'zh-CN', { numeric: true })))

function searchableText(value: unknown): string {
  return String(value ?? '').toLocaleLowerCase()
}

/* 过滤后的学生列表 — 按姓名/学号搜索 + 院系/班级筛选 */
const filteredStudents = computed(() => {
  const kw = searchKeyword.value.trim().toLowerCase()
  return adminStore.students.filter((s) => {
    const matchKeyword =
      !kw ||
      searchableText(s.name).includes(kw) ||
      searchableText(s.studentId).includes(kw)
    const matchDept =
      departmentFilter.value === 'ALL' || s.department === departmentFilter.value
    const matchClass = classFilter.value === 'ALL'
      || (classFilter.value === EMPTY_CLASS
        ? !String(s.grade ?? '').trim()
        : String(s.grade ?? '').trim() === classFilter.value)
    return matchKeyword && matchDept && matchClass
  })
})

const currentPage = ref(1)
const pageSize = ref(20)
const pageCount = computed(() => Math.max(1, Math.ceil(filteredStudents.value.length / pageSize.value)))
const pagedStudents = computed(() => {
  const start = (currentPage.value - 1) * pageSize.value
  return filteredStudents.value.slice(start, start + pageSize.value)
})

const selectedStudentIds = ref<number[]>([])
watch([searchKeyword, departmentFilter, classFilter, pageSize], () => {
  selectedStudentIds.value = []
  currentPage.value = 1
})
watch(pageCount, (count) => {
  if (currentPage.value > count) currentPage.value = count
})
const allCurrentPageStudentsSelected = computed(() =>
  pagedStudents.value.length > 0 && pagedStudents.value.every((s) => selectedStudentIds.value.includes(s.id)),
)
const someCurrentPageStudentsSelected = computed(() =>
  pagedStudents.value.some((s) => selectedStudentIds.value.includes(s.id)),
)
const allFilteredStudentsSelected = computed(() =>
  filteredStudents.value.length > 0 && filteredStudents.value.every((s) => selectedStudentIds.value.includes(s.id)),
)

function toggleStudentSelected(id: number, checked: boolean) {
  selectedStudentIds.value = checked
    ? [...new Set([...selectedStudentIds.value, id])]
    : selectedStudentIds.value.filter((selectedId) => selectedId !== id)
}

function toggleStudentScope(ids: number[], checked: boolean) {
  const scope = new Set(ids)
  selectedStudentIds.value = checked
    ? [...new Set([...selectedStudentIds.value, ...ids])]
    : selectedStudentIds.value.filter((id) => !scope.has(id))
}

function toggleCurrentPageStudents(checked: boolean) {
  toggleStudentScope(pagedStudents.value.map((student) => student.id), checked)
}

function toggleAllFilteredStudents() {
  toggleStudentScope(filteredStudents.value.map((student) => student.id), !allFilteredStudentsSelected.value)
}

async function handleBatchStudentStatus(status: AccountStatus.ACTIVE | AccountStatus.DISABLED) {
  const ids = [...selectedStudentIds.value]
  if (!ids.length) return
  const action = status === AccountStatus.ACTIVE ? '启用' : '禁用'
  try {
    await ElMessageBox.confirm(`确认${action}选中的 ${ids.length} 个学生账号？`, '批量状态操作', {
      confirmButtonText: `确认${action}`,
      cancelButtonText: '取消',
      type: status === AccountStatus.DISABLED ? 'warning' : 'info',
    })
  } catch {
    return
  }
  try {
    const result = await adminStore.batchSetAccountStatus(ids, status)
    selectedStudentIds.value = []
    if (result.failed) {
      ElMessage.warning(`已更新 ${result.updated} 个，未变化 ${result.unchanged} 个，失败 ${result.failed} 个`)
      const failedDetails = result.results
        .filter((row) => row.status === 'failed')
        .map((row) => {
          const student = adminStore.students.find((item) => item.id === row.user_id)
          const label = student ? `${student.name}（${student.studentId}）` : `账号 #${row.user_id}`
          return `${label}：${row.reason || '状态更新失败'}`
        })
      await ElMessageBox.alert(failedDetails.join('\n'), '未完成的账号', {
        confirmButtonText: '知道了',
        type: 'warning',
      })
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
interface StudentForm {
  studentId: string
  name: string
  major: string
  grade: string
  department: string
  phone: string
  username: string
  /* v2 创建学生时 password 必填；编辑时不修改密码 */
  password: string
}

function emptyForm(): StudentForm {
  return {
    studentId: '',
    name: '',
    major: '',
    grade: '',
    department: '',
    phone: '',
    username: '',
    password: '',
  }
}

const modalVisible = ref(false)
const isEditMode = ref(false)
const editingId = ref<number | null>(null)
const form = reactive<StudentForm>(emptyForm())
const majorOptions = ref<string[]>([])
const studentMajorOptions = computed(() => [...new Set([
  ...majorOptions.value,
  ...(form.major ? [form.major] : []),
])].sort((a, b) => a.localeCompare(b, 'zh-CN')))
onMounted(async () => {
  try {
    majorOptions.value = (await listMajorChoicesApi()).map((major) => major.name)
  } catch {
    ElMessage.error('专业字典暂不可用，无法加载专业选项')
  }
})

/* ========== 表单实时验证（blur 时触发，与后端 Serializer 规则一致） ========== */
const errors = reactive<Record<string, string>>({
  studentId: '',
  name: '',
  major: '',
  grade: '',
  department: '',
  phone: '',
  username: '',
  password: '',
})

function validateField(field: keyof typeof errors): string {
  const value = (form as Record<string, string>)[field]?.trim() ?? ''
  switch (field) {
    case 'studentId':
      if (!value) return '请输入学号'
      if (!/^[a-zA-Z0-9]{6,20}$/.test(value)) return '学号只能包含字母和数字，长度6-20位'
      return ''
    case 'name':
      if (!value) return '请输入姓名'
      return ''
    case 'major':
      if (!value) return '请选择专业'
      return ''
    case 'grade':
      if (!value) return '请输入班级'
      return ''
    case 'department':
      /* 非必填：空值不报错 */
      return ''
    case 'phone':
      /* 非必填：空值不报错，有值时验证格式 */
      if (value && !/^1[3-9]\d{9}$/.test(value)) return '手机号格式不正确（应为11位数字，1开头）'
      return ''
    case 'username':
      if (!value) return '请输入用户名'
      if (!/^[a-zA-Z0-9_]{3,20}$/.test(value)) return '用户名只能包含字母、数字、下划线，长度3-20位'
      return ''
    case 'password':
      if (isEditMode.value) return ''
      if (!value) return '请输入初始密码'
      if (value.length < 8) return '密码长度至少8位'
      return ''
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
  const target = adminStore.students.find((s) => s.id === id)
  if (!target) return
  isEditMode.value = true
  editingId.value = id
  Object.assign(form, {
    studentId: target.studentId,
    name: target.name,
    major: target.major,
    grade: target.grade,
    department: target.department,
    phone: target.phone,
    username: target.username,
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
  /* R6-02~R6-04：管理员可修改学生的学号/姓名/专业等所有字段 */
  if (isEditMode.value && editingId.value !== null) {
    const updated = await adminStore.updateStudent(editingId.value, {
      studentId: form.studentId.trim(),
      name: form.name.trim(),
      major: form.major.trim(),
      grade: form.grade.trim(),
      department: form.department.trim(),
      phone: form.phone.trim(),
      username: form.username.trim(),
    })
    if (!updated) {
      ElMessage.error('修改学生失败，请检查信息后重试')
      return
    }
  } else {
    const result = await adminStore.addStudent({
      studentId: form.studentId.trim(),
      name: form.name.trim(),
      major: form.major.trim(),
      grade: form.grade.trim(),
      department: form.department.trim(),
      phone: form.phone.trim(),
      username: form.username.trim(),
      password: form.password.trim(),
    })
    if (!result.success) {
      ElMessage.error(result.error || '新增学生失败，请检查必填信息后重试')
      return
    }
    if (result.success && result.generatedPassword) {
      ElMessageBox.alert(
        `初始密码：${result.generatedPassword}`,
        '学生创建成功',
        { confirmButtonText: '已知晓' },
      )
    } else if (result.success) {
      alert('学生创建成功')
    }
    if (result.warning) ElMessage.warning(result.warning)
  }
  modalVisible.value = false
}

/* ========== 删除（R5-03） ========== */
async function handleDelete(id: number) {
  const student = adminStore.students.find((s) => s.id === id)
  if (!student) return
  try {
    await ElMessageBox.confirm(
      `确认删除学生「${student.name}」？此操作不可恢复。`,
      '删除确认',
      { confirmButtonText: '确定删除', cancelButtonText: '取消', type: 'warning' },
    )
  } catch {
    return
  }
  const deleted = await adminStore.deleteStudent(id)
  if (!deleted) {
    ElMessage.error('删除失败：该学生可能存在受保护的申请或录取历史')
    return
  }
  ElMessage.success('学生及其账号已完全删除')
}

/* ========== 启用/禁用 ========== */
async function handleToggleStatus(id: number) {
  const student = adminStore.students.find((s) => s.id === id)
  if (!student) return
  const next =
    student.status === AccountStatus.ACTIVE
      ? AccountStatus.DISABLED
      : AccountStatus.ACTIVE
  const action = next === AccountStatus.DISABLED ? '禁用' : '启用'
  if (!confirm(`确认${action}学生「${student.name}」的账号？`)) return
  await adminStore.toggleStudentStatus(id, next)
}

/* ========== Excel 导入入口 ========== */
function goToExcelImport() {
  router.push('/admin/excel-import?role=STUDENT')
}
</script>

<template>
  <AdminManagementFrame
    title="学生管理"
    description="按院系与班级核对学生档案、筛选账号并批量维护状态"
    :total-count="adminStore.students.length"
    :visible-count="filteredStudents.length"
  >
    <template #filters>
        <el-input
          v-model="searchKeyword"
          class="management-search"
          placeholder="按姓名或学号搜索"
          aria-label="按姓名或学号搜索"
          clearable
        />
        <el-select
          v-model="departmentFilter"
          class="management-select"
          placeholder="全部院系"
          aria-label="按院系筛选"
        >
          <el-option label="全部院系" value="ALL" />
          <el-option v-for="d in departmentOptions" :key="d" :label="d" :value="d" />
        </el-select>
        <el-select
          v-model="classFilter"
          class="management-select"
          placeholder="全部班级"
          aria-label="按班级筛选"
        >
          <el-option label="全部班级" value="ALL" />
          <el-option v-for="item in classOptions" :key="item" :label="item" :value="item" />
          <el-option label="未填写班级" :value="EMPTY_CLASS" />
        </el-select>
    </template>
    <template #actions>
        <el-checkbox
          :model-value="allCurrentPageStudentsSelected"
          :indeterminate="someCurrentPageStudentsSelected && !allCurrentPageStudentsSelected"
          :disabled="pagedStudents.length === 0"
          @change="toggleCurrentPageStudents(Boolean($event))"
        >全选当前页</el-checkbox>
        <button
          v-if="filteredStudents.length > pagedStudents.length"
          type="button"
          class="select-filtered-students"
          @click="toggleAllFilteredStudents"
        >{{ allFilteredStudentsSelected ? '取消全选筛选结果' : `选择全部筛选结果（${filteredStudents.length} 人）` }}</button>
        <span v-if="selectedStudentIds.length" class="bulk-selection-count">已选 {{ selectedStudentIds.length }} 人</span>
        <AppButton
          v-if="selectedStudentIds.length"
          variant="secondary"
          @click="handleBatchStudentStatus(AccountStatus.ACTIVE)"
        >批量启用</AppButton>
        <AppButton
          v-if="selectedStudentIds.length"
          variant="danger"
          @click="handleBatchStudentStatus(AccountStatus.DISABLED)"
        >批量禁用</AppButton>
        <AppButton variant="primary" @click="openAddModal">新增学生</AppButton>
        <ExcelImportButton label="Excel 导入" @click="goToExcelImport" />
    </template>

    <!-- 学生表格 -->
    <AppCard class="management-table-card" variant="compact">
        <div v-if="filteredStudents.length" class="management-table-wrap">
        <div class="management-table management-student-table">
          <div class="management-table-header">
            <div class="col-select">
              <el-checkbox
                :model-value="allCurrentPageStudentsSelected"
                :indeterminate="someCurrentPageStudentsSelected && !allCurrentPageStudentsSelected"
                :disabled="pagedStudents.length === 0"
                aria-label="全选当前页学生"
                @change="toggleCurrentPageStudents(Boolean($event))"
              />
            </div>
            <div class="col-id">学号</div>
            <div class="col-name">姓名</div>
            <div class="col-major">专业</div>
            <div class="col-grade">班级</div>
            <div class="col-dept">院系</div>
            <div class="col-phone">电话</div>
            <div class="col-status">状态</div>
            <div class="col-action" data-label="操作">操作</div>
          </div>
          <div v-for="s in pagedStudents" :key="s.id" class="management-table-row">
            <div class="col-select" data-label="选择">
              <el-checkbox
                :model-value="selectedStudentIds.includes(s.id)"
                :aria-label="`选择学生 ${s.name || s.studentId}`"
                @change="toggleStudentSelected(s.id, Boolean($event))"
              />
            </div>
            <div class="col-id" data-label="学号" :title="s.studentId || '—'"><span class="management-cell-value">{{ s.studentId || '—' }}</span></div>
            <div class="col-name" data-label="姓名" :title="s.name || '—'"><span class="management-cell-value">{{ s.name || '—' }}</span></div>
            <div class="col-major" data-label="专业" :title="s.major || '—'"><span class="management-cell-value">{{ s.major || '—' }}</span></div>
            <div class="col-grade" data-label="班级" :title="s.grade || '—'"><span class="management-cell-value">{{ s.grade || '—' }}</span></div>
            <div class="col-dept" data-label="院系" :title="s.department || '—'"><span class="management-cell-value">{{ s.department || '—' }}</span></div>
            <div class="col-phone" data-label="电话" :title="s.phone || '—'"><span class="management-cell-value">{{ s.phone || '—' }}</span></div>
            <div class="col-status" data-label="状态">
              <StatusBadge
                :variant="getStatusBadge(s.status).variant"
                :label="getStatusBadge(s.status).label"
              />
            </div>
            <div class="col-action" data-label="操作">
              <AppButton variant="tertiary" @click="openEditModal(s.id)">编辑</AppButton>
              <AdminRowActions
                :label="`更多学生操作：${s.name || s.studentId}`"
                :items="[
                  { key: 'reset', label: '重置密码', onSelect: () => resetPassword(s.id, s.name) },
                  { key: 'status', label: s.status === AccountStatus.ACTIVE ? '禁用账号' : '启用账号', onSelect: () => handleToggleStatus(s.id) },
                  { key: 'delete', label: '删除学生', danger: true, divided: true, onSelect: () => handleDelete(s.id) },
                ]"
              />
            </div>
          </div>
        </div>
        </div>
        <EmptyState
          v-else
          :title="adminStore.students.length === 0 ? '暂无学生记录' : '未找到匹配结果'"
          :description="adminStore.students.length === 0 ? '点击右上角「新增学生」或「Excel 导入」开始添加' : '请调整搜索关键字、院系或班级筛选条件'"
        />
    </AppCard>

    <nav v-if="filteredStudents.length" class="management-pagination" aria-label="学生列表分页">
      <span>共 {{ filteredStudents.length }} 人 · {{ filteredStudents.length ? (currentPage - 1) * pageSize + 1 : 0 }}–{{ Math.min(currentPage * pageSize, filteredStudents.length) }}</span>
      <div class="management-pagination-controls">
        <el-select v-model="pageSize" aria-label="每页显示数量" class="page-size-select">
          <el-option v-for="size in [10, 20, 50]" :key="size" :label="`${size} 条/页`" :value="size" />
        </el-select>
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
            <h2 class="dialog-title management-dialog-title">{{ isEditMode ? '编辑学生' : '新增学生' }}</h2>
            <button type="button" class="close-btn management-dialog-close" aria-label="关闭" @click="closeModal"><el-icon><Close /></el-icon></button>
          </div>
          <form class="dialog-body management-dialog-body" @submit.prevent="handleSubmit">
            <div class="form-grid management-form-grid">
              <div class="form-field management-form-field">
                <label class="form-label management-form-label">学号 <span style="color: var(--color-semantic-error)">*</span></label>
                <el-input
                  v-model="form.studentId"
                  placeholder="请输入学号"
                  @blur="onFieldBlur('studentId')"
                  @input="clearFieldError('studentId')"
                />
                <span v-if="errors.studentId" class="field-error management-field-error">{{ errors.studentId }}</span>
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
                <label class="form-label management-form-label">专业 <span style="color: var(--color-semantic-error)">*</span></label>
                <el-select
                  v-model="form.major"
                  filterable
                  placeholder="请选择专业"
                  style="width: 100%"
                  @blur="onFieldBlur('major')"
                  @change="clearFieldError('major')"
                >
                  <el-option v-for="major in studentMajorOptions" :key="major" :label="major" :value="major" />
                </el-select>
                <span v-if="errors.major" class="field-error management-field-error">{{ errors.major }}</span>
              </div>
              <div class="form-field management-form-field">
                <label class="form-label management-form-label">班级 <span style="color: var(--color-semantic-error)">*</span></label>
                <el-input
                  v-model="form.grade"
                  placeholder="请输入班级"
                  @blur="onFieldBlur('grade')"
                  @input="clearFieldError('grade')"
                />
                <span v-if="errors.grade" class="field-error management-field-error">{{ errors.grade }}</span>
              </div>
              <div class="form-field management-form-field">
                <label class="form-label management-form-label">院系</label>
                <el-input
                  v-model="form.department"
                  placeholder="请输入院系"
                  @blur="onFieldBlur('department')"
                  @input="clearFieldError('department')"
                />
                <span v-if="errors.department" class="field-error management-field-error">{{ errors.department }}</span>
              </div>
              <div class="form-field management-form-field">
                <label class="form-label management-form-label">电话</label>
                <el-input
                  v-model="form.phone"
                  placeholder="请输入电话"
                  @blur="onFieldBlur('phone')"
                  @input="clearFieldError('phone')"
                />
                <span v-if="errors.phone" class="field-error management-field-error">{{ errors.phone }}</span>
              </div>
              <div class="form-field management-form-field form-field-full management-form-field-full">
                <label class="form-label management-form-label">用户名（登录账号） <span style="color: var(--color-semantic-error)">*</span></label>
                <el-input
                  v-model="form.username"
                  placeholder="请输入用户名"
                  @blur="onFieldBlur('username')"
                  @input="clearFieldError('username')"
                />
                <span v-if="errors.username" class="field-error management-field-error">{{ errors.username }}</span>
              </div>
              <!-- v2 创建学生时 password 必填；编辑时不显示 -->
              <div v-if="!isEditMode" class="form-field management-form-field form-field-full management-form-field-full">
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
  </AdminManagementFrame>
</template>

<style scoped>
.management-pagination { display:flex; align-items:center; justify-content:space-between; gap:12px; margin-top:12px; color:var(--color-ink-subtle); font-size:12px; }
.management-pagination-controls { display:flex; align-items:center; gap:8px; }
.page-size-select { width:112px; }
.select-filtered-students { border:0; padding:4px 2px; background:transparent; color:var(--color-primary); font:inherit; cursor:pointer; }
.select-filtered-students:hover { text-decoration:underline; }
.management-pagination-controls button { min-height:34px; padding:0 11px; border:1px solid var(--color-hairline); border-radius:9px; background:var(--color-card); color:var(--color-ink); font:inherit; cursor:pointer; }
.management-pagination-controls button:disabled { cursor:not-allowed; opacity:.45; }
@media (max-width:600px) { .management-pagination { align-items:flex-start; flex-direction:column; font-size:11px; } .management-pagination-controls { width:100%; justify-content:space-between; gap:5px; } .management-pagination-controls button { min-height:36px; padding-inline:9px; } .page-size-select { width:100px; } }
</style>
