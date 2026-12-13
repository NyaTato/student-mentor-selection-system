<script setup lang="ts">
import { onMounted, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { useSharedStore } from '@/stores/shared'
import { teamApi, type AdminTeamDetail, type AdminTeamPage, type StudentTeam, type TeamApplication, type TeamMember, type TeamAssignmentOptions } from '@/api/teams'

const shared = useSharedStore()
const data = ref<AdminTeamPage | null>(null)
const detail = ref<AdminTeamDetail | null>(null)
const detailOpen = ref(false)
const loading = ref(false)
const detailLoading = ref(false)
const assignmentOpen = ref(false)
const assignmentLoading = ref(false)
const assignmentBusy = ref(false)
const assignment = ref<TeamAssignmentOptions | null>(null)
const selectedTeacherId = ref<number | null>(null)
const filters = ref({ q: '', academic_year: shared.currentAcademicYearId || undefined as number | undefined, class_name: '', status: '' as '' | 1 | 2, page: 1, page_size: 20 })

async function load() {
  loading.value = true
  try { data.value = await teamApi.adminList(filters.value) }
  catch (error) { ElMessage.error(error instanceof Error ? error.message : '队伍列表加载失败') }
  finally { loading.value = false }
}

async function openDetail(row: StudentTeam) {
  detailOpen.value = true
  detailLoading.value = true
  try { detail.value = await teamApi.adminDetail(row.id) }
  catch (error) { ElMessage.error(error instanceof Error ? error.message : '队伍详情加载失败') }
  finally { detailLoading.value = false }
}

async function openAssignment(row: StudentTeam) {
  assignmentOpen.value = true
  assignmentLoading.value = true
  assignment.value = null
  selectedTeacherId.value = null
  try { assignment.value = await teamApi.teamAssignmentOptions(row.id) }
  catch (error) { ElMessage.error(error instanceof Error ? error.message : '整队分配信息加载失败') }
  finally { assignmentLoading.value = false }
}

async function assignTeam() {
  if (!assignment.value?.eligible || selectedTeacherId.value === null || assignmentBusy.value) return
  const selected = assignment.value.teachers.find((item) => item.teacher_id === selectedTeacherId.value)
  if (!selected?.eligible) return
  try {
    await ElMessageBox.confirm(`将为 ${assignment.value.member_count} 名队员一次性分配至 ${selected.teacher_name}，是否继续？`, '确认整队分配', { type: 'warning', confirmButtonText: '确认分配', cancelButtonText: '取消' })
  } catch { return }
  assignmentBusy.value = true
  try {
    await teamApi.manualAssignTeam(assignment.value.team_id, selected.teacher_id, assignment.value.version)
    ElMessage.success(`整队分配成功，已处理 ${assignment.value.member_count} 名学生`)
    assignmentOpen.value = false
    await load()
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '整队分配失败，请刷新后重试')
    const row = data.value?.results.find((item) => item.id === assignment.value?.team_id)
    if (row) await openAssignment(row)
    await load()
  } finally { assignmentBusy.value = false }
}

function search() { filters.value.page = 1; load() }
function statusText(status: number) { return status === 1 ? '组队中' : '已解散' }
function leaderName(row: StudentTeam) { return row.members.find((member: TeamMember) => member.student_id === row.leader_id)?.name ?? `学生 #${row.leader_id}` }
function teamClasses(row: StudentTeam) { return [...new Set(row.members.map((member: TeamMember) => member.class_name).filter(Boolean))].join('、') || '—' }
function applicationSummary(applications: TeamApplication[]) { return applications.map((app) => `${app.round_display} · ${app.teacher_name} · ${app.status_display}`).join('；') || '尚未提交' }
function inviteStatus(status: unknown) { return status === 1 ? '待处理' : status === 2 ? '已接受' : status === 3 ? '已拒绝' : status === 4 ? '已撤销' : '已过期' }
function logLabel(action: string) {
  const labels: Record<string, string> = {
    TEAM_CREATED: '创建队伍', INVITATION_SENT: '发送邀请', INVITATION_ACCEPTED: '接受邀请',
    INVITATION_REJECTED: '拒绝邀请', INVITATION_REVOKED: '撤销邀请', MEMBER_LEFT: '成员退出',
    MEMBER_REMOVED: '队长移除成员', MEMBER_REMOVED_BY_DISSOLUTION: '解散时移除成员',
    TEAM_DISSOLVED: '解散队伍', TEAM_APPLICATION_SUBMITTED: '提交队伍志愿',
    TEAM_APPLICATION_CANCELLED: '取消队伍志愿', TEAM_APPROVED: '整队录取', TEAM_REJECTED: '整队拒绝', TEAM_MANUAL_ASSIGNED: '管理员整队分配',
  }
  return labels[action] ?? action
}

watch(() => shared.currentAcademicYearId, (id) => { if (id) { filters.value.academic_year = id; filters.value.page = 1; load() } })
onMounted(load)
</script>

<template>
  <main class="admin-team-page page-container" :aria-busy="loading">
    <header class="admin-team-heading"><div><span class="eyebrow">ADMINISTRATION · TEAM RECORDS</span><h1 class="page-title">队伍管理</h1><p class="page-description">查看队伍成员、邀请、志愿提交与审核历史。管理员页面只读，不直接变更学生队伍状态。</p></div><div class="team-total"><strong>{{ data?.count ?? 0 }}</strong><span>支队伍</span></div></header>
    <el-card shadow="never" class="team-filter-card">
      <div class="team-filters">
        <el-input v-model="filters.q" placeholder="搜索队伍编号、队长姓名或学号" clearable @keyup.enter="search" />
        <el-select v-model="filters.academic_year" placeholder="全部学年" clearable><el-option v-for="year in shared.academicYears" :key="year.id" :label="year.name" :value="year.id" /></el-select>
        <el-select v-model="filters.class_name" placeholder="全部班级" clearable><el-option v-for="name in data?.classes ?? []" :key="name" :label="name" :value="name" /></el-select>
        <el-select v-model="filters.status" placeholder="全部状态" clearable><el-option label="组队中" :value="1" /><el-option label="已解散" :value="2" /></el-select>
        <el-button type="primary" @click="search">查询</el-button>
      </div>
    </el-card>
    <el-card shadow="never" class="team-list-card">
      <el-table v-loading="loading" :data="data?.results ?? []" row-key="id" empty-text="暂无队伍">
        <el-table-column prop="team_no" label="队伍编号" min-width="160" />
        <el-table-column prop="academic_year_name" label="学年" width="120" />
        <el-table-column label="队长" min-width="130"><template #default="{ row }">{{ leaderName(row) }}</template></el-table-column>
        <el-table-column label="队员名单" min-width="220"><template #default="{ row }">{{ row.members.map((member: TeamMember) => member.name).join('、') }}</template></el-table-column>
        <el-table-column label="人数" width="95"><template #default="{ row }">{{ row.active_member_count }}/{{ row.max_members }} 人</template></el-table-column>
        <el-table-column label="班级" min-width="170"><template #default="{ row }">{{ teamClasses(row) }}</template></el-table-column>
        <el-table-column label="志愿" min-width="190"><template #default="{ row }">{{ applicationSummary(row.applications) }}</template></el-table-column>
        <el-table-column label="分配核查" min-width="220"><template #default="{ row }"><el-tag v-if="row.assignment_issue" type="warning" effect="light">{{ row.assignment_issue.reason }}</el-tag><span v-else class="assignment-ok">无需处理</span></template></el-table-column>
        <el-table-column label="状态" width="110"><template #default="{ row }"><el-tag :type="row.status === 1 ? 'success' : 'info'">{{ statusText(row.status) }}</el-tag></template></el-table-column>
        <el-table-column label="操作" width="190" fixed="right"><template #default="{ row }"><div class="team-row-actions"><el-button link type="primary" @click="openDetail(row)">查看档案</el-button><el-button v-if="row.status === 1" link type="success" @click="openAssignment(row)">整队分配</el-button></div></template></el-table-column>
      </el-table>
      <div class="team-page-footer"><span>共 {{ data?.count ?? 0 }} 条记录</span><el-pagination v-model:current-page="filters.page" v-model:page-size="filters.page_size" :page-sizes="[10, 20, 50, 100]" :total="data?.count ?? 0" layout="sizes, prev, pager, next, total" @current-change="load" @size-change="search" /></div>
    </el-card>

    <el-dialog v-model="detailOpen" :title="detail ? `${detail.team_no} · 队伍档案` : '队伍档案'" width="min(820px, calc(100vw - 28px))" :close-on-click-modal="false">
      <el-skeleton v-if="detailLoading" :rows="5" animated />
      <template v-else-if="detail">
        <div class="detail-summary"><span>{{ detail.academic_year_name }}</span><span>成员 {{ detail.active_member_count }}/5</span><span>{{ statusText(detail.status) }}</span><span>版本 {{ detail.version }}</span></div>
        <el-alert v-if="detail.assignment_issue" type="warning" :closable="false" :title="detail.assignment_issue.reason" />
        <h3>当前成员</h3>
        <el-table :data="detail.members" size="small"><el-table-column prop="name" label="姓名"/><el-table-column prop="student_number" label="学号"/><el-table-column prop="class_name" label="班级"/><el-table-column prop="role_display" label="身份"/></el-table>
        <h3 class="detail-section-title">志愿历史</h3>
        <el-table :data="detail.applications" size="small" empty-text="暂无志愿记录"><el-table-column prop="round_display" label="轮次" width="100"/><el-table-column prop="teacher_name" label="导师"/><el-table-column prop="member_count" label="提交人数" width="100"/><el-table-column prop="status_display" label="状态" width="110"/><el-table-column prop="submitted_at" label="提交时间" min-width="180"/></el-table>
        <h3 class="detail-section-title">邀请历史</h3>
        <el-table :data="detail.invitations" size="small" empty-text="暂无邀请记录"><el-table-column prop="inviter__name" label="邀请人"/><el-table-column prop="invitee__name" label="受邀学生"/><el-table-column label="状态"><template #default="{ row }">{{ inviteStatus(row.status) }}</template></el-table-column><el-table-column prop="created_at" label="发送时间" min-width="180"/></el-table>
        <h3 class="detail-section-title">队伍操作记录</h3>
        <el-table :data="detail.operation_logs" size="small" empty-text="暂无操作记录"><el-table-column label="操作"><template #default="{ row }">{{ logLabel(row.action) }}</template></el-table-column><el-table-column prop="actor_user_id" label="操作人 ID" width="110"/><el-table-column prop="target_student_id" label="目标学生 ID" width="120"/><el-table-column prop="created_at" label="时间" min-width="180"/></el-table>
      </template>
      <template #footer><el-button @click="detailOpen = false">关闭</el-button></template>
    </el-dialog>

    <el-dialog v-model="assignmentOpen" :title="assignment ? `${assignment.team_no} · 最终分配` : '整队最终分配'" width="min(680px, calc(100vw - 28px))" :close-on-click-modal="false">
      <el-skeleton v-if="assignmentLoading" :rows="5" animated />
      <template v-else-if="assignment">
        <el-alert v-if="!assignment.eligible" type="warning" :closable="false" :title="assignment.reason || '当前队伍不符合最终分配条件'" />
        <el-alert v-if="assignment.assigned" type="info" :closable="false" :title="`该队伍已分配给 ${assignment.assignment_teacher || '导师'}`" />
        <div class="assignment-roster"><strong>队长：{{ assignment.leader_name }} · {{ assignment.member_count }} 名队员</strong><span>{{ assignment.members.map((member) => `${member.name}（${member.class_name || '未填写班级'}）`).join('、') }}</span></div>
        <el-form label-position="top"><el-form-item label="选择导师"><el-select v-model="selectedTeacherId" class="full-width" placeholder="请选择导师" :disabled="!assignment.eligible"><el-option v-for="teacher in assignment.teachers" :key="teacher.teacher_id" :value="teacher.teacher_id" :disabled="!teacher.eligible" :label="`${teacher.teacher_name} · 剩余 ${teacher.remaining_quota} / ${assignment.member_count} 人所需${teacher.eligible ? '' : ' · 名额不足'}`" /></el-select></el-form-item></el-form>
        <p class="assignment-note">名额将在服务端以 MySQL 当前数据再次核验；仅当导师剩余名额不少于全队人数时才能分配。</p>
      </template>
      <template #footer><el-button @click="assignmentOpen = false">关闭</el-button><el-button type="primary" :loading="assignmentBusy" :disabled="!assignment?.eligible || selectedTeacherId === null" @click="assignTeam">确认整队分配</el-button></template>
    </el-dialog>
  </main>
</template>

<style scoped>
.admin-team-page { display: grid; gap: 18px; }
.admin-team-heading { display: flex; justify-content: space-between; align-items: flex-end; gap: 16px; }
.admin-team-heading h1 { margin: 6px 0; }
.eyebrow { color: var(--color-primary); font-size: 12px; font-weight: 700; letter-spacing: .08em; }
.team-total { display: grid; justify-items: end; color: var(--color-ink-muted); font-size: 13px; }
.team-total strong { color: var(--color-ink); font-size: 28px; }
.team-filter-card, .team-list-card { border-color: var(--color-hairline); border-radius: 18px; }
.team-filters { display: grid; grid-template-columns: minmax(220px, 1.5fr) repeat(3, minmax(140px, .7fr)) auto; gap: 10px; }
.team-page-footer { display: flex; justify-content: space-between; align-items: center; gap: 14px; margin-top: 18px; color: var(--color-ink-muted); font-size: 13px; }
.detail-summary { display: flex; flex-wrap: wrap; gap: 10px; margin-bottom: 18px; color: var(--color-ink-muted); }
.detail-summary span { padding: 6px 10px; border-radius: 999px; background: var(--color-surface-2); }
.team-row-actions { display: flex; flex-wrap: wrap; gap: 4px; }
.assignment-roster { display: grid; gap: 8px; margin: 18px 0; padding: 14px; background: var(--color-surface-2); border-radius: 12px; color: var(--color-ink); }
.assignment-ok { color: var(--color-ink-subtle); font-size: 12px; }
.assignment-roster span, .assignment-note { color: var(--color-ink-muted); font-size: 13px; line-height: 1.6; }
.full-width { width: 100%; }
.detail-section-title { margin-top: 24px; }
@media (max-width: 900px) { .team-filters { grid-template-columns: repeat(2, minmax(0, 1fr)); } .team-filters .el-input { grid-column: 1 / -1; } }
@media (max-width: 640px) { .admin-team-heading { align-items: flex-start; flex-direction: column; } .team-filters { grid-template-columns: minmax(0, 1fr); } .team-filters .el-input { grid-column: auto; } .team-page-footer { align-items: flex-start; flex-direction: column; } .team-page-footer .el-pagination { max-width: 100%; overflow-x: auto; } }
</style>
