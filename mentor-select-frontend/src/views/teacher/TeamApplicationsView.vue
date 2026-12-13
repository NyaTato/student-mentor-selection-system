<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { useSharedStore } from '@/stores/shared'
import { useTeacherStore } from '@/stores/teacher'
import { SystemState } from '@/types'
import { teamApi, type TeamApplication } from '@/api/teams'

const shared = useSharedStore()
const teacherStore = useTeacherStore()
const rows = ref<TeamApplication[]>([])
const loading = ref(false)
const busyId = ref<number | null>(null)
const details = ref<TeamApplication | null>(null)
const detailsDialog = ref(false)
const yearId = computed(() => shared.currentAcademicYearId)
const canReview = computed(() => teacherStore.systemState === SystemState.TEACHER_REVIEW)
const canReviewRow = (row: TeamApplication) => Boolean(
  canReview.value
  && teacherStore.currentTeacher?.id === row.teacher_id
  && row.round === 1
  && row.status === 1
  && !row.integrity_warning
  && !row.auto_approved,
)
const pendingCount = computed(() => rows.value.filter((item) => item.round === 1 && item.status === 1).length)

async function load() {
  if (!yearId.value) return
  loading.value = true
  try {
    rows.value = await teamApi.teacherApplications(yearId.value)
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '队伍申请加载失败')
  } finally {
    loading.value = false
  }
}

async function review(row: TeamApplication, approve: boolean) {
  if (busyId.value !== null) return
  try {
    await ElMessageBox.confirm(
      `${approve ? '录取' : '拒绝'}后将同时处理 ${row.member_count} 名学生${approve ? '并占用相同数量的导师名额' : ''}。`,
      approve ? '确认整队录取' : '确认整队拒绝',
      { type: 'warning', confirmButtonText: approve ? '整队录取' : '整队拒绝', cancelButtonText: '取消' },
    )
  } catch { return }
  busyId.value = row.id
  try {
    await teamApi.review(row, approve)
    ElMessage.success(approve ? `已整队录取 ${row.member_count} 名学生` : '已整队拒绝')
    details.value = null
    detailsDialog.value = false
    await load()
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '审核失败，请刷新后重试')
    await load()
  } finally {
    busyId.value = null
  }
}

function statusType(status: number) {
  return status === 2 ? 'success' : status === 3 ? 'danger' : status === 4 ? 'info' : 'warning'
}
function memberSummary(members: TeamApplication['members']) {
  return members.map((member) => `${member.student_name}（${member.class_name || '未填写班级'}）`).join('、')
}

onMounted(load)
</script>

<template>
  <main class="team-review-page page-container" :aria-busy="loading">
    <header class="team-review-heading">
      <div><span class="eyebrow">TEACHER WORKSPACE · TEAM REVIEW</span><h1 class="page-title">队伍申请</h1><p class="page-description">整队审核申请。每次审核会影响当前申请快照中的全部学生。</p></div>
      <div class="pending-counter"><strong>{{ pendingCount }}</strong><span>待审核队伍</span></div>
    </header>
    <el-alert v-if="!canReview" type="info" :closable="false" title="当前不是导师筛选阶段，队伍申请仅供查看。" />
    <el-card shadow="never" class="team-review-card">
      <el-table v-loading="loading" :data="rows" row-key="id" empty-text="暂无队伍申请">
        <el-table-column prop="team_no" label="队伍编号" min-width="150" />
        <el-table-column label="轮次" width="100"><template #default="{ row }">{{ row.round_display }}</template></el-table-column>
        <el-table-column label="人数" width="90"><template #default="{ row }">{{ row.member_count }} 人</template></el-table-column>
        <el-table-column label="成员" min-width="250"><template #default="{ row }"><span class="member-summary">{{ memberSummary(row.members) }}</span></template></el-table-column>
        <el-table-column prop="submitted_at" label="提交时间" min-width="175"><template #default="{ row }">{{ new Date(row.submitted_at).toLocaleString() }}</template></el-table-column>
        <el-table-column label="状态" min-width="150"><template #default="{ row }"><div class="status-cell"><el-tag v-if="row.auto_approved && !row.integrity_warning" type="success">已自动录取</el-tag><el-tag v-else :type="statusType(row.status)">{{ row.status_display }}</el-tag><el-text v-if="row.integrity_warning" type="warning" size="small">队伍与成员状态不一致，需核查</el-text></div></template></el-table-column>
        <el-table-column label="操作" width="230" fixed="right"><template #default="{ row }"><div class="row-actions"><el-button link type="primary" @click="details = row; detailsDialog = true">查看成员</el-button><template v-if="canReviewRow(row)"><el-button link type="success" :loading="busyId === row.id" @click="review(row, true)">整队录取</el-button><el-button link type="danger" :loading="busyId === row.id" @click="review(row, false)">整队拒绝</el-button></template></div></template></el-table-column>
      </el-table>
    </el-card>

    <el-dialog v-model="detailsDialog" :title="details ? `${details.team_no} · 成员详情` : '成员详情'" width="min(680px, calc(100vw - 28px))" :close-on-click-modal="false">
      <template v-if="details">
        <el-alert v-if="details.integrity_warning" type="warning" :closable="false" title="队伍申请状态与成员申请记录不一致，已暂停审核操作，请联系管理员核查历史数据。" />
        <el-alert type="info" :closable="false" :title="`本次审核将整体影响 ${details.member_count} 名学生。${details.round === 2 ? '第二轮申请由系统按规则自动占用名额，无需导师审核。' : ''}`" />
        <div class="review-roster"><article v-for="member in details.members" :key="member.student_id"><el-avatar>{{ member.student_name.slice(0, 1) }}</el-avatar><div><strong>{{ member.student_name }}</strong><p>{{ member.student_number }} · {{ member.class_name || '未填写班级' }}</p></div></article></div>
      </template>
      <template #footer><el-button @click="detailsDialog = false; details = null">关闭</el-button><template v-if="details && canReviewRow(details)"><el-button type="danger" plain @click="review(details, false)">整队拒绝</el-button><el-button type="primary" @click="review(details, true)">整队录取</el-button></template></template>
    </el-dialog>
  </main>
</template>

<style scoped>
.team-review-page { display: grid; gap: 18px; }
.team-review-heading { display: flex; justify-content: space-between; align-items: flex-end; gap: 16px; }
.team-review-heading h1 { margin: 6px 0; }
.eyebrow { color: var(--color-primary); font-size: 12px; font-weight: 700; letter-spacing: .08em; }
.pending-counter { display: grid; justify-items: end; color: var(--color-ink-muted); font-size: 13px; }
.pending-counter strong { color: var(--color-primary); font-size: 28px; }
.status-cell { display: grid; justify-items: start; gap: 4px; }
.team-review-card { border-radius: 18px; border-color: var(--color-hairline); }
.member-summary { white-space: normal; line-height: 1.65; }
.row-actions { display: flex; flex-wrap: wrap; gap: 4px; }
.review-roster { display: grid; gap: 8px; margin-top: 18px; }
.review-roster article { display: flex; align-items: center; gap: 12px; padding: 12px; border-bottom: 1px solid var(--color-hairline); }
.review-roster p { margin: 4px 0 0; color: var(--color-ink-muted); font-size: 13px; }
@media (max-width: 640px) { .team-review-heading { align-items: flex-start; flex-direction: column; } .pending-counter { display: flex; align-items: baseline; gap: 8px; } }
</style>
