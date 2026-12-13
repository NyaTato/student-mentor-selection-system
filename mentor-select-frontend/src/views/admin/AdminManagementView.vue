<script setup lang="ts">
import { ref, reactive, computed } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Close } from '@element-plus/icons-vue'
import { useAdminStore } from '@/stores/admin'
import AppCard from '@/components/base/AppCard.vue'
import AppButton from '@/components/base/AppButton.vue'
import EmptyState from '@/components/base/EmptyState.vue'
import ExcelImportButton from '@/components/base/ExcelImportButton.vue'
import AdminManagementFrame from '@/components/base/AdminManagementFrame.vue'
import AdminRowActions from '@/components/base/AdminRowActions.vue'
import { AccountStatus, type AdminInfo } from '@/types'
import StatusBadge from '@/components/base/StatusBadge.vue'
import { formatDateTime } from '@/composables/useFormatTime'
import { useAdminPasswordReset } from '@/composables/useAdminPasswordReset'

const adminStore = useAdminStore()
const router = useRouter()
const resetPassword = useAdminPasswordReset()

/* ========== 搜索与筛选 ========== */
const searchKeyword = ref('')

const filteredAdmins = computed(() => {
  const kw = searchKeyword.value.trim().toLowerCase()
  if (!kw) return adminStore.admins
  return adminStore.admins.filter(
    (a) =>
      String(a.name ?? '').toLocaleLowerCase().includes(kw) ||
      String(a.username ?? '').toLocaleLowerCase().includes(kw),
  )
})

/* ========== 新增/编辑弹窗 ========== */
const modalVisible = ref(false)
const isEditMode = ref(false)
const editingId = ref<number | null>(null)
/* v2 创建管理员时 password 必填；编辑时不修改密码 */
const form = ref({ username: '', name: '', password: '' })

function emptyForm() {
  return { username: '', name: '', password: '' }
}

/* ========== 表单实时验证（blur 时触发，与后端 Serializer 规则一致） ========== */
const errors = reactive<Record<string, string>>({
  username: '',
  name: '',
  password: '',
})

function validateField(field: keyof typeof errors): string {
  switch (field) {
    case 'username': {
      const v = form.value.username.trim()
      if (!v) return '请输入登录用户名'
      if (!/^[a-zA-Z0-9_]{3,20}$/.test(v)) return '用户名只能包含字母、数字、下划线，长度3-20位'
      return ''
    }
    case 'name': {
      const v = form.value.name.trim()
      if (!v) return '请输入姓名'
      return ''
    }
    case 'password': {
      if (isEditMode.value) return ''
      const v = form.value.password.trim()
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
  form.value = emptyForm()
  clearAllErrors()
  modalVisible.value = true
}

function openEditModal(admin: AdminInfo) {
  isEditMode.value = true
  editingId.value = admin.id
  /* 编辑模式下不修改密码，重置为空 */
  form.value = { username: admin.username, name: admin.name, password: '' }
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
  const username = form.value.username.trim()
  const name = form.value.name.trim()
  if (isEditMode.value && editingId.value !== null) {
    const updated = await adminStore.updateAdmin(editingId.value, { username, name })
    if (!updated) {
      ElMessage.error('修改管理员失败，请检查信息后重试')
      return
    }
    alert('修改管理员成功')
  } else {
    const result = await adminStore.addAdmin({
      username,
      name,
      password: form.value.password.trim(),
      createdAt: new Date().toISOString(),
    })
    if (!result.success) {
      ElMessage.error(result.error || '新增管理员失败，请检查必填信息后重试')
      return
    }
    if (result.success && result.generatedPassword) {
      ElMessageBox.alert(
        `初始密码：${result.generatedPassword}`,
        '管理员创建成功',
        { confirmButtonText: '已知晓' },
      )
    } else if (result.success) {
      alert('新增管理员成功')
    }
    if (result.warning) ElMessage.warning(result.warning)
  }
  modalVisible.value = false
}

/* R5-01：账号不提供注册，仅由管理员管理。至少保留一个管理员（store 层强制） */
async function handleDelete(admin: AdminInfo) {
  try {
    await ElMessageBox.confirm(
      `确定删除管理员「${admin.name}」吗？此操作不可撤销。`,
      '删除确认',
      { confirmButtonText: '确定删除', cancelButtonText: '取消', type: 'warning' },
    )
  } catch {
    return
  }
  const ok = await adminStore.deleteAdmin(admin.id)
  if (!ok) {
    ElMessage.error('删除失败：请检查最后一个管理员保护规则或关联审计记录')
    return
  }
  ElMessage.success('管理员及其账号已完全删除')
}

/* ========== Excel 导入入口 ========== */
function goToExcelImport() {
  router.push('/admin/excel-import?role=ADMIN')
}
</script>

<template>
  <AdminManagementFrame
    title="管理员管理"
    description="管理后台管理员账号与访问权限"
    :total-count="adminStore.admins.length"
    :visible-count="filteredAdmins.length"
  >
    <template #filters>
        <el-input
          v-model="searchKeyword"
          class="management-search"
          placeholder="按用户名或姓名搜索"
          aria-label="按用户名或姓名搜索"
          clearable
        />
    </template>
    <template #actions>
        <AppButton variant="primary" @click="openAddModal">新增管理员</AppButton>
        <ExcelImportButton label="Excel 导入" @click="goToExcelImport" />
    </template>

    <!-- 管理员表格 -->
    <AppCard class="management-table-card" variant="compact">
        <div v-if="filteredAdmins.length" class="management-table-wrap">
        <div class="management-table management-admin-table">
          <div class="management-table-header">
            <div class="col-username">用户名</div>
            <div class="col-name">姓名</div>
            <div class="col-time">创建时间</div>
            <div class="col-time">最近登录</div>
            <div class="col-status">状态</div>
            <div class="col-action" data-label="操作">操作</div>
          </div>
          <div v-for="admin in filteredAdmins" :key="admin.id" class="management-table-row">
            <div class="col-username" data-label="用户名" :title="admin.username || '—'"><span class="management-cell-value">{{ admin.username || '—' }}</span></div>
            <div class="col-name" data-label="姓名" :title="admin.name || '—'"><span class="management-cell-value">{{ admin.name || '—' }}</span></div>
            <div class="col-time" data-label="创建时间" :title="formatDateTime(admin.createdAt) || '—'"><span class="management-cell-value">{{ formatDateTime(admin.createdAt) || '—' }}</span></div>
            <div class="col-time" data-label="最近登录" :title="formatDateTime(admin.lastLoginAt) || '—'"><span class="management-cell-value">{{ formatDateTime(admin.lastLoginAt) || '—' }}</span></div>
            <div class="col-status" data-label="状态">
              <StatusBadge
                :variant="admin.status === AccountStatus.ACTIVE ? 'success' : 'default'"
                :label="admin.status === AccountStatus.ACTIVE ? '启用' : admin.status === AccountStatus.DISABLED ? '禁用' : '未知'"
              />
            </div>
            <div class="col-action" data-label="操作">
              <AppButton variant="tertiary" @click="openEditModal(admin)">编辑</AppButton>
              <AdminRowActions
                :label="`更多管理员操作：${admin.name || admin.username}`"
                :items="[
                  { key: 'reset', label: '重置密码', onSelect: () => resetPassword(admin.id, admin.name) },
                  { key: 'delete', label: '删除管理员', danger: true, divided: true, onSelect: () => handleDelete(admin) },
                ]"
              />
            </div>
          </div>
        </div>
        </div>
        <EmptyState
          v-else
          :title="adminStore.admins.length === 0 ? '暂无管理员记录' : '未找到匹配结果'"
          :description="
            adminStore.admins.length === 0
              ? '点击右上角「新增管理员」或「批量导入」开始添加'
              : '尝试修改搜索关键字'
          "
        />
    </AppCard>

    <!-- 新增/编辑弹窗 — 与 StudentManagementView 完全一致 -->
    <Teleport to="body">
      <div v-if="modalVisible" class="dialog-overlay management-dialog-overlay">
        <div class="dialog-content management-dialog-content" @click.stop>
          <div class="dialog-header management-dialog-header">
            <h2 class="dialog-title management-dialog-title">{{ isEditMode ? '编辑管理员' : '新增管理员' }}</h2>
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
                <label class="form-label management-form-label">姓名 <span style="color: var(--color-semantic-error)">*</span></label>
                <el-input
                  v-model="form.name"
                  placeholder="请输入姓名"
                  @blur="onFieldBlur('name')"
                  @input="clearFieldError('name')"
                />
                <span v-if="errors.name" class="field-error management-field-error">{{ errors.name }}</span>
              </div>
              <!-- v2 创建管理员时 password 必填；编辑时不显示 -->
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
