<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { useStudentStore } from '@/stores/student'
import { useSharedStore } from '@/stores/shared'
import { SystemState } from '@/types'
import { AccountStatus } from '@/types'
import { teamApi, type RoundTwoClassmate, type StudentTeam, type TeamInvitation, type TeamInvitee } from '@/api/teams'

const studentStore = useStudentStore()
const sharedStore = useSharedStore()
const loading = ref(false)
const busy = ref(false)
const team = ref<StudentTeam | null>(null)
const received = ref<TeamInvitation[]>([])
const sent = ref<TeamInvitation[]>([])
const history = ref<import('@/api/teams').TeamApplication[]>([])
const classmates = ref<RoundTwoClassmate[]>([])
const classmateCount = ref(0)
const classmatePage = ref(1)
const classmateLoading = ref(false)
const inviteDialog = ref(false)
const submitDialog = ref(false)
const inviteSearch = ref('')
const invitees = ref<TeamInvitee[]>([])
const inviteeCount = ref(0)
const inviteePage = ref(1)
const selectedTeacherId = ref<number | null>(null)

const yearId = computed(() => sharedStore.currentAcademicYearId || sharedStore.academicYears.find((item) => item.status === 'ACTIVE')?.id || 0)
const round = computed<1 | 2 | null>(() => {
  if (studentStore.systemState === SystemState.FIRST_ROUND_OPEN) return 1
  if (studentStore.systemState === SystemState.SECOND_ROUND_OPEN) return 2
  return null
})
const currentApplications = computed(() => team.value?.applications ?? [])
const pendingOrApproved = (status: number) => status === 1 || status === 2
const activeApplication = computed(() => currentApplications.value.find((item) => pendingOrApproved(item.status)))
const teacherOptions = computed(() => sharedStore.teachers.filter((teacher) => teacher.status === AccountStatus.ACTIVE))
const canEditMembership = computed(() => Boolean(round.value && !activeApplication.value))
const canManageTeam = computed(() => Boolean(team.value?.is_leader && canEditMembership.value))

function teacherId(item: { teacherPk?: number; id: number }) {
  return item.teacherPk ?? item.id
}

function displayError(error: unknown, fallback: string) {
  ElMessage.error(error instanceof Error && error.message ? error.message : fallback)
}

function invitationTime(item: TeamInvitation) {
  if (item.status === 5 || item.is_expired || item.remaining_seconds <= 0) return '已过期'
  const hours = Math.floor(item.remaining_seconds / 3600)
  const minutes = Math.floor((item.remaining_seconds % 3600) / 60)
  return `剩余 ${hours} 小时 ${minutes} 分钟`
}

async function loadClassmates() {
  if (!yearId.value || round.value !== 2 || team.value) return
  classmateLoading.value = true
  try {
    const classResults = await teamApi.roundTwoClassmates(yearId.value, classmatePage.value, 20)
    classmates.value = classResults.results
    classmateCount.value = classResults.count
  } catch (error) {
    displayError(error, '同班学生录取结果加载失败')
  } finally {
    classmateLoading.value = false
  }
}

async function reload() {
  if (!yearId.value) return
  loading.value = true
  try {
    const [mine, inbox, pastApplications] = await Promise.all([
      teamApi.mine(yearId.value), teamApi.received(), teamApi.studentHistory(yearId.value),
    ])
    team.value = mine
    received.value = inbox
    history.value = pastApplications
    sent.value = mine?.is_leader ? await teamApi.sent() : []
    if (!mine && round.value === 2) {
      await loadClassmates()
    } else {
      classmates.value = []
      classmateCount.value = 0
    }
  } catch (error) {
    displayError(error, '队伍信息加载失败')
  } finally {
    loading.value = false
  }
}

async function runAction(action: () => Promise<unknown>, success: string) {
  if (busy.value) return
  busy.value = true
  try {
    await action()
    ElMessage.success(success)
    await reload()
  } catch (error) {
    displayError(error, '操作失败，请刷新后重试')
  } finally {
    busy.value = false
  }
}

async function createTeam() {
  if (!yearId.value) return ElMessage.warning('当前没有可用学年')
  await runAction(async () => { team.value = await teamApi.create(yearId.value) }, '队伍已创建，你现在是队长')
}

async function searchInvitees() {
  if (!team.value) return
  try {
    const data = await teamApi.invitees(team.value.id, inviteSearch.value.trim(), inviteePage.value, 20)
    invitees.value = data.results
    inviteeCount.value = data.count
  } catch (error) {
    displayError(error, '同班可邀请学生加载失败')
  }
}

async function sendInvitation(row: TeamInvitee) {
  if (!team.value || row.has_pending_invitation || row.eligible_for_invite === false) return
  await runAction(async () => {
    await teamApi.invite(team.value!.id, row.student_id, team.value!.version)
    inviteDialog.value = false
  }, '邀请已发送')
}

async function respondInvitation(row: TeamInvitation, accept: boolean) {
  await runAction(() => teamApi.respond(row, accept), accept ? '已加入队伍' : '已拒绝邀请')
}

async function revokeInvitation(row: TeamInvitation) {
  await runAction(() => teamApi.revoke(row), '邀请已撤销')
}

async function changeMembers(action: 'leave' | 'dissolve' | 'remove', studentId?: number) {
  if (!team.value) return
  const text = action === 'dissolve' ? '解散后所有成员将恢复可组队状态。' : action === 'leave' ? '退出后你将不再是队伍成员。' : '该成员将退出队伍。'
  try {
    await ElMessageBox.confirm(text, '确认调整队伍', { type: 'warning', confirmButtonText: '确认', cancelButtonText: '取消' })
  } catch { return }
  const current = team.value
  await runAction(() => action === 'dissolve'
    ? teamApi.dissolve(current)
    : action === 'remove' && studentId
      ? teamApi.remove(current, studentId)
      : teamApi.leave(current), action === 'dissolve' ? '队伍已解散' : '队伍成员已更新')
}

async function submitTeamApplication() {
  if (!team.value || !round.value || !selectedTeacherId.value) return
  try {
    await ElMessageBox.confirm(
      `将以 ${team.value.active_member_count} 名成员作为一个整体提交，导师审核将影响全体成员。`,
      '确认提交队伍志愿',
      { type: 'warning', confirmButtonText: '提交志愿', cancelButtonText: '再检查一下' },
    )
  } catch { return }
  const current = team.value
  await runAction(async () => {
    await teamApi.submit(current, selectedTeacherId.value!, round.value!)
    submitDialog.value = false
  }, '队伍志愿已提交')
}

async function cancelApplication(application: StudentTeam['applications'][number]) {
  if (!team.value) return
  try {
    await ElMessageBox.confirm('将取消整队本轮志愿，并释放第二轮已占用名额。', '确认取消整队志愿', { type: 'warning' })
  } catch { return }
  await runAction(() => teamApi.cancel(application), '队伍志愿已取消')
}

onMounted(reload)
</script>

<template>
  <main class="team-page page-container" :aria-busy="loading">
    <header class="team-page-heading">
      <div>
        <span class="eyebrow">STUDENT WORKSPACE · TEAM SELECTION</span>
        <h1 class="page-title">我的队伍</h1>
        <p class="page-description">邀请同班同学共同选择导师。队伍人数上限按成员专业确定，导师审核将对全体成员生效。</p>
      </div>
      <el-button v-if="!team && round" type="primary" :loading="busy" @click="createTeam">创建队伍</el-button>
    </header>

    <el-skeleton v-if="loading && !team" :rows="5" animated />
    <template v-else>
      <el-card v-if="team" class="team-card" shadow="never">
        <div class="team-card-head">
          <div>
            <span class="team-kicker">{{ team.academic_year_name }} · {{ team.is_leader ? '队长' : '队员' }}</span>
            <h2>{{ team.team_no }}</h2>
            <p>当前成员 {{ team.active_member_count }}/{{ team.max_members }} · {{ team.status_display }}</p>
          </div>
          <div class="team-actions">
            <el-button v-if="canManageTeam" @click="inviteDialog = true; searchInvitees()">邀请同班成员</el-button>
            <el-button v-if="team.is_leader && round && !activeApplication" type="primary" @click="submitDialog = true">填报导师志愿</el-button>
            <el-button v-if="!team.is_leader && canEditMembership" type="danger" plain @click="changeMembers('leave')">退出队伍</el-button>
            <el-button v-if="team.is_leader && canManageTeam" type="danger" plain @click="changeMembers('dissolve')">解散队伍</el-button>
          </div>
        </div>

        <section class="team-section">
          <h3>成员名单 <span>{{ team.members.length }} 人</span></h3>
          <div class="team-members">
            <article v-for="member in team.members" :key="member.student_id" class="team-member">
              <el-avatar>{{ member.name.slice(0, 1) }}</el-avatar>
              <div class="team-member-info">
                <strong>{{ member.name }}</strong>
                <small>{{ member.student_number }} · {{ member.class_name }}</small>
              </div>
              <el-tag v-if="member.role === 1" type="primary" effect="light">队长</el-tag>
              <el-button v-else-if="team.is_leader && canManageTeam" link type="danger" @click="changeMembers('remove', member.student_id)">移除</el-button>
            </article>
          </div>
        </section>

        <section class="team-section">
          <h3>志愿与审核记录</h3>
          <el-empty v-if="!team.applications.length" description="队伍尚未提交志愿" :image-size="64" />
          <div v-else class="team-application-list">
            <article v-for="application in team.applications" :key="application.id" class="team-application-row">
              <div>
                <strong>{{ application.round_display }} · {{ application.teacher_name }}</strong>
                <p>{{ application.member_count }} 名成员 · {{ new Date(application.submitted_at).toLocaleString() }}</p>
                <el-text v-if="application.integrity_warning" type="warning" size="small">队伍状态与成员申请记录不一致，请联系管理员核查</el-text>
              </div>
              <div class="application-state-actions">
                <el-tag :type="application.status === 2 ? 'success' : application.status === 3 ? 'danger' : application.status === 4 ? 'info' : 'warning'">{{ application.status_display }}</el-tag>
                <el-button
                  v-if="!application.integrity_warning && team.is_leader && ((application.round === 1 && studentStore.systemState === SystemState.FIRST_ROUND_OPEN && application.status === 1) || (application.round === 2 && studentStore.systemState === SystemState.SECOND_ROUND_OPEN && (application.status === 1 || application.status === 2)))"
                  link type="danger" @click="cancelApplication(application)"
                >取消整队志愿</el-button>
              </div>
            </article>
          </div>
        </section>
        <el-alert v-if="activeApplication" class="team-lock-note" type="info" :closable="false" title="志愿提交后成员调整已锁定。请先在当前允许的阶段取消整队志愿，再调整成员。" />
      </el-card>
      <el-card v-else class="team-card team-empty-card" shadow="never">
        <el-empty :description="round ? '你尚未加入本学年的队伍' : '当前阶段暂不开放组队操作'">
          <el-button v-if="round" type="primary" :loading="busy" @click="createTeam">创建一人队伍</el-button>
        </el-empty>
      </el-card>

      <el-card v-if="!team && round === 2" class="team-card" shadow="never">
        <div class="team-section-heading"><h2>本班第一轮导师录取结果</h2><el-button text @click="reload">刷新</el-button></div>
        <el-table v-loading="classmateLoading" :data="classmates" empty-text="暂无同班学生记录">
          <el-table-column label="学生" min-width="190"><template #default="{ row }">{{ row.name }}<span v-if="row.is_self">（我）</span></template></el-table-column>
          <el-table-column prop="student_number" label="学号" min-width="140" />
          <el-table-column label="第一轮导师录取结果" min-width="220"><template #default="{ row }"><span v-if="row.first_round_admission_status === 'ADMITTED'">已录取：{{ row.first_round_teacher_names.map((name: string) => `${name}老师`).join('、') }}</span><span v-else-if="row.first_round_admission_status === 'PENDING'">待审核</span><span v-else-if="row.first_round_admission_status === 'UNVERIFIED'">录取结果待核实</span><span v-else>未选到导师</span></template></el-table-column>
          <el-table-column label="第二轮组队资格" min-width="150"><template #default="{ row }"><el-tag :type="row.eligible_for_second_round ? 'success' : 'info'">{{ row.eligible_for_second_round ? '符合条件' : '暂不符合' }}</el-tag></template></el-table-column>
        </el-table>
        <el-pagination v-if="classmateCount > 20" v-model:current-page="classmatePage" class="team-pagination" layout="prev, pager, next" :page-size="20" :total="classmateCount" @current-change="loadClassmates" />
      </el-card>

      <el-card class="team-card" shadow="never">
        <div class="team-section-heading"><h2>收到的邀请</h2><el-button text @click="reload">刷新</el-button></div>
        <el-empty v-if="!received.length" description="暂无待处理邀请" :image-size="56" />
        <div v-else class="team-invitation-list">
          <article v-for="item in received" :key="item.id" class="team-invitation-row">
            <div><strong>{{ item.team_no }}</strong><p>队长 {{ item.leader_name }} · 当前 {{ item.member_count }} 人 · 邀请于 {{ new Date(item.created_at).toLocaleString() }} 发出</p><small v-if="item.status === 1 || item.status === 5" class="invitation-expiry">{{ invitationTime(item) }}（截止 {{ new Date(item.expires_at).toLocaleString() }}）</small></div>
            <div class="team-actions"><el-button :disabled="item.status !== 1" @click="respondInvitation(item, false)">拒绝</el-button><el-button type="primary" :disabled="item.status !== 1" @click="respondInvitation(item, true)">同意加入</el-button></div>
          </article>
        </div>
      </el-card>

      <el-card v-if="team?.is_leader" class="team-card" shadow="never">
        <h2>发出的邀请</h2>
        <el-empty v-if="!sent.length" description="暂无邀请记录" :image-size="56" />
        <div v-else class="team-invitation-list">
          <article v-for="item in sent" :key="item.id" class="team-invitation-row">
            <div><strong>{{ item.invitee_name }}（{{ item.invitee_student_number }}） · {{ item.status === 1 ? '待处理' : item.status === 2 ? '已接受' : item.status === 3 ? '已拒绝' : item.status === 4 ? '已撤销' : '已过期' }}</strong><p>{{ item.team_no }} · 邀请时间 {{ new Date(item.created_at).toLocaleString() }}</p><small v-if="item.status === 1 || item.status === 5" class="invitation-expiry">{{ invitationTime(item) }}（截止 {{ new Date(item.expires_at).toLocaleString() }}）</small></div>
            <el-button v-if="item.status === 1" :disabled="busy" @click="revokeInvitation(item)">撤销邀请</el-button>
          </article>
        </div>
      </el-card>

      <el-card class="team-card" shadow="never">
        <h2>我的队伍志愿历史</h2>
        <el-empty v-if="!history.filter((item) => item.team !== team?.id).length" description="暂无历史队伍志愿" :image-size="56" />
        <div v-else class="team-application-list">
          <article v-for="application in history.filter((item) => item.team !== team?.id)" :key="`${application.id}-${application.version}`" class="team-application-row">
            <div><strong>{{ application.team_no }} · {{ application.round_display }} · {{ application.teacher_name }}</strong><p>{{ application.member_count }} 名成员 · {{ new Date(application.submitted_at).toLocaleString() }}</p><el-text v-if="application.integrity_warning" type="warning" size="small">队伍状态与成员申请记录不一致，请联系管理员核查</el-text></div>
            <el-tag :type="application.status === 2 ? 'success' : application.status === 3 ? 'danger' : application.status === 4 ? 'info' : 'warning'">{{ application.status_display }}</el-tag>
          </article>
        </div>
      </el-card>
    </template>

    <el-dialog v-model="inviteDialog" title="邀请本班学生" width="min(820px, calc(100vw - 28px))" :close-on-click-modal="false" destroy-on-close>
      <div class="invite-search-row"><el-input v-model="inviteSearch" placeholder="搜索姓名或学号" clearable @keyup.enter="inviteePage = 1; searchInvitees()" /><el-button @click="inviteePage = 1; searchInvitees()">搜索</el-button></div>
      <p class="dialog-hint">显示本班学生的第一轮导师录取结果；只有符合当前轮次资格的学生可以受邀。</p>
      <el-table :data="invitees" empty-text="没有可邀请的学生">
        <el-table-column prop="name" label="姓名" />
        <el-table-column prop="student_number" label="学号" min-width="130" />
        <el-table-column prop="class_name" label="班级" min-width="150" />
        <el-table-column v-if="round === 2" label="第一轮导师录取结果" min-width="190"><template #default="{ row }"><span v-if="row.first_round_admission_status === 'ADMITTED'">已录取：{{ row.first_round_teacher_names?.map((name: string) => `${name}老师`).join('、') }}</span><span v-else-if="row.first_round_admission_status === 'PENDING'">待审核</span><span v-else-if="row.first_round_admission_status === 'UNVERIFIED'">录取结果待核实</span><span v-else>未选到导师</span></template></el-table-column>
        <el-table-column label="操作" width="130"><template #default="{ row }"><el-button type="primary" link :disabled="busy || row.has_pending_invitation || row.eligible_for_invite === false" :title="row.invite_disabled_reason || undefined" @click="sendInvitation(row)">{{ row.has_pending_invitation ? '已邀请' : row.eligible_for_invite === false ? '不可邀请' : '邀请' }}</el-button></template></el-table-column>
      </el-table>
      <el-pagination v-if="inviteeCount > 20" v-model:current-page="inviteePage" class="team-pagination" layout="prev, pager, next" :page-size="20" :total="inviteeCount" @current-change="searchInvitees" />
    </el-dialog>

    <el-dialog v-model="submitDialog" title="提交队伍导师志愿" width="min(560px, calc(100vw - 28px))" :close-on-click-modal="false">
      <el-alert v-if="team" type="info" :closable="false" :title="`本次提交将包含 ${team.active_member_count} 名当前成员，审核结果对全体成员生效。`" />
      <el-form label-position="top" class="team-submit-form"><el-form-item label="选择导师" required><el-select v-model="selectedTeacherId" filterable placeholder="请选择一位导师" class="full-width"><el-option v-for="teacher in teacherOptions" :key="teacherId(teacher)" :label="`${teacher.name} · ${teacher.department || teacher.title}`" :value="teacherId(teacher)" /></el-select></el-form-item></el-form>
      <template #footer><el-button @click="submitDialog = false">取消</el-button><el-button type="primary" :loading="busy" :disabled="!selectedTeacherId" @click="submitTeamApplication">确认提交</el-button></template>
    </el-dialog>
  </main>
</template>

<style scoped>
.team-page { display: grid; gap: 20px; }
.team-page-heading, .team-card-head, .team-section-heading, .team-invitation-row, .team-application-row { display: flex; align-items: center; justify-content: space-between; gap: 16px; }
.team-page-heading { align-items: flex-end; }
.team-page-heading h1 { margin: 6px 0; }
.eyebrow, .team-kicker { color: var(--color-primary); font-size: 12px; font-weight: 700; letter-spacing: .08em; }
.team-card { border-radius: 18px; border-color: var(--color-hairline); }
.team-card-head h2 { margin: 8px 0 4px; font-size: 22px; color: var(--color-ink); }
.team-card-head p, .team-invitation-row p, .team-application-row p { margin: 4px 0 0; color: var(--color-ink-muted); font-size: 13px; }
.team-actions { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
.team-section { margin-top: 24px; }
.team-section h3, .team-section-heading h2, .team-card > h2 { margin: 0 0 12px; color: var(--color-ink); font-size: 16px; }
.team-section h3 span { margin-left: 8px; color: var(--color-ink-muted); font-size: 13px; font-weight: 400; }
.team-members, .team-invitation-list, .team-application-list { display: grid; }
.team-member, .team-invitation-row, .team-application-row { min-height: 68px; padding: 12px 2px; border-bottom: 1px solid var(--color-hairline); }
.team-member { display: flex; align-items: center; gap: 12px; }
.team-member-info { display: grid; flex: 1; gap: 4px; min-width: 0; }
.team-member-info strong, .team-invitation-row strong, .team-application-row strong { color: var(--color-ink); }
.team-member-info small { color: var(--color-ink-muted); overflow-wrap: anywhere; }
.application-state-actions { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; justify-content: flex-end; }
.team-lock-note { margin-top: 16px; }
.invitation-expiry { display: inline-block; margin-top: 4px; color: var(--color-ink-muted); font-size: 12px; }
.team-empty-card { min-height: 250px; display: grid; place-items: center; }
.invite-search-row { display: flex; gap: 10px; margin-bottom: 8px; }
.invite-search-row .el-input { min-width: 0; }
.dialog-hint { color: var(--color-ink-muted); font-size: 13px; }
.team-pagination { justify-content: center; margin-top: 14px; }
.team-submit-form { margin-top: 20px; }
.full-width { width: 100%; }
@media (max-width: 640px) {
  .team-page { gap: 14px; }
  .team-page-heading, .team-card-head { align-items: flex-start; flex-direction: column; }
  .team-card-head { width: 100%; }
  .team-actions { width: 100%; }
  .team-actions .el-button { flex: 1 1 auto; }
  .team-invitation-row, .team-application-row { align-items: flex-start; flex-direction: column; }
  .application-state-actions { justify-content: flex-start; }
  .invite-search-row { flex-direction: column; }
}
</style>
