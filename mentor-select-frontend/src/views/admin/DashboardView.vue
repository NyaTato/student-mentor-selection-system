<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { useAdminStore } from '@/stores/admin'
import { ApplicationStatus } from '@/types'
import { refreshStudentClassSummary, type StudentClassSummary } from '@/api/data-loader'
import { formatTimeShort } from '@/composables/useFormatTime'
import CampusDashboardHeader from '@/components/base/CampusDashboardHeader.vue'

const adminStore = useAdminStore()
const router = useRouter()
const classSummary = ref<StudentClassSummary | null>(null)
const classSummaryError = ref(false)

onMounted(async () => {
  try {
    classSummary.value = await refreshStudentClassSummary()
  } catch {
    classSummaryError.value = true
  }
})

const stats = computed(() => adminStore.stats)
const applications = computed(() => adminStore.currentApplications)
const firstRoundSubmittedIds = computed(() => new Set(
  applications.value
    .filter((application) => application.round === 1 && application.status !== ApplicationStatus.CANCELLED)
    .map((application) => application.studentId),
))
const studentCount = computed(() => stats.value.studentCount)
const submittedCount = computed(() => firstRoundSubmittedIds.value.size)
const submittedRatio = computed(() => studentCount.value ? Math.min(1, submittedCount.value / studentCount.value) : 0)
const progressDots = computed(() => {
  const count = 36
  const activeCount = Math.round(submittedRatio.value * count)
  return Array.from({ length: count }, (_, index) => index < activeCount)
})

const pendingReviewList = computed(() => applications.value
  .filter((application) => application.round === 1 && application.status === ApplicationStatus.PENDING)
  .sort((a, b) => new Date(b.createdAt).getTime() - new Date(a.createdAt).getTime()))
const pendingApplications = computed(() => pendingReviewList.value.slice(0, 5))

const statusCounts = computed(() => ({
  pending: applications.value.filter((application) => application.status === ApplicationStatus.PENDING).length,
  accepted: applications.value.filter((application) => application.status === ApplicationStatus.ACCEPTED).length,
  rejected: applications.value.filter((application) => application.status === ApplicationStatus.REJECTED).length,
}))

const statusTotal = computed(() => Math.max(1, statusCounts.value.pending + statusCounts.value.accepted + statusCounts.value.rejected))
const metrics = computed(() => [
  { label: '学生', value: stats.value.studentCount, tone: 'brand' },
  { label: '导师', value: stats.value.teacherCount, tone: 'brand' },
  { label: '申请', value: stats.value.applicationCount, tone: 'brand' },
  { label: '待审核', value: stats.value.pendingApplicationCount, tone: 'warning' },
  { label: '已录取', value: stats.value.admissionCount, tone: 'success' },
  { label: '未录取', value: statusCounts.value.rejected, tone: 'danger' },
  { label: '尚未匹配', value: stats.value.unmatchedStudentCount, tone: 'muted' },
])

function studentName(id: number): string {
  return adminStore.students.find((student) => student.id === id)?.name ?? `学生 #${id}`
}

function studentNumber(id: number): string {
  return adminStore.students.find((student) => student.id === id)?.studentId ?? '—'
}

function teacherDescription(id: number): string {
  const teacher = adminStore.teachers.find((item) => item.id === id)
  return teacher ? `${teacher.department} · ${teacher.name}` : '导师资料不可用'
}
</script>

<template>
  <main class="campus-admin-dashboard">
    <CampusDashboardHeader
      eyebrow="YANGJIANG VOCATIONAL COLLEGE · ADMIN"
      title="双选运行"
      description="学生导师双选 · 运行概览"
    />

    <section class="submission-ledger" aria-label="学生申请提交进度">
      <div class="submission-title">
        <div>
          <span class="section-kicker">APPLICATION PROGRESS</span>
          <h2>进度场 <span>/ 学生申请提交进度</span></h2>
        </div>
        <span class="submission-year">{{ adminStore.currentAcademicYear?.name ?? '学年未设置' }}</span>
      </div>

      <div class="submission-content">
        <div class="progress-visual">
          <div class="progress-dots" role="img" :aria-label="`第一轮已提交 ${submittedCount} 人，共 ${studentCount} 人`">
            <span v-for="(active, index) in progressDots" :key="index" :class="{ active }" />
          </div>
          <span class="progress-dot-note">{{ studentCount ? '每格表示约 2.8% 提交进度' : '暂无学生数据' }}</span>
        </div>
        <div class="submission-totals">
          <strong><span>{{ submittedCount }}</span><i>/ {{ studentCount }}</i></strong>
          <span>学生已提交第一轮申请</span>
          <b>{{ Math.round(submittedRatio * 100) }}%</b>
        </div>

        <dl class="metric-ledger">
          <div v-for="item in metrics" :key="item.label" :class="`metric-${item.tone}`">
            <dt>{{ item.label }}</dt>
            <dd>{{ item.value }}</dd>
          </div>
        </dl>
      </div>

      <div class="status-flow" aria-label="申请状态流转统计">
        <h3>申请状态流转</h3>
        <div class="status-flow-track">
          <div class="flow-state flow-pending"><strong>{{ statusCounts.pending }}</strong><span>待审核</span></div>
          <span class="flow-arrow" aria-hidden="true">→</span>
          <div class="flow-state flow-accepted"><strong>{{ statusCounts.accepted }}</strong><span>已录取</span></div>
          <span class="flow-arrow" aria-hidden="true">→</span>
          <div class="flow-state flow-rejected"><strong>{{ statusCounts.rejected }}</strong><span>未录取</span></div>
        </div>
        <div class="flow-bar" aria-hidden="true">
          <span class="bar-pending" :style="{ width: `${statusCounts.pending / statusTotal * 100}%` }" />
          <span class="bar-accepted" :style="{ width: `${statusCounts.accepted / statusTotal * 100}%` }" />
          <span class="bar-rejected" :style="{ width: `${statusCounts.rejected / statusTotal * 100}%` }" />
        </div>
      </div>
    </section>

    <section class="class-audit-section" aria-labelledby="class-audit-title">
      <header class="class-audit-heading">
        <div>
          <span class="section-kicker">ROSTER RECONCILIATION</span>
          <h2 id="class-audit-title">班级人数核对</h2>
          <p>{{ classSummary?.scope ?? '学生档案为全局数据，不按学年归属统计' }}</p>
        </div>
      </header>
      <p v-if="classSummaryError" class="class-audit-message" role="status">班级统计加载失败，请刷新页面重试。</p>
      <template v-else-if="classSummary">
        <div class="class-audit-metrics">
          <div><span>学生账号总数</span><strong>{{ classSummary.total_student_accounts }}</strong></div>
          <div><span>启用账号</span><strong>{{ classSummary.active_student_accounts }}</strong></div>
          <div><span>有班级档案</span><strong>{{ classSummary.students_with_class }}</strong></div>
          <div><span>无班级信息</span><strong>{{ classSummary.students_without_class }}</strong></div>
          <div><span>缺少学生档案账号</span><strong>{{ classSummary.student_accounts_without_profile }}</strong></div>
        </div>
        <div
          class="class-audit-reconciliation"
          :class="{ mismatch: !classSummary.class_total_matches_account_total }"
          role="status"
        >
          班级人数 {{ classSummary.students_with_class }} + 无班级 {{ classSummary.students_without_class }}
          = 档案学生 {{ classSummary.profiled_student_accounts }}；
          与学生账号总数相差 {{ classSummary.difference_from_account_total }} 人
          <span>{{ classSummary.class_total_matches_account_total ? '核对一致' : '存在差异，请检查缺失档案或无效账号' }}</span>
        </div>
        <p class="class-audit-message">
          异常角色档案 {{ classSummary.invalid_role_profile_count }} · 已删除学生账号 {{ classSummary.deleted_student_accounts }} ·
          已删除档案 {{ classSummary.deleted_student_profiles }} · 重复学号组 {{ classSummary.duplicate_student_number_groups }}
        </p>
        <div class="class-audit-list" aria-label="各班级学生人数">
          <div v-for="item in classSummary.classes" :key="item.class_name" class="class-audit-row">
            <span>{{ item.class_name }}</span><strong>{{ item.student_count }} 人</strong>
          </div>
          <p v-if="!classSummary.classes.length" class="class-audit-message">暂无已登记班级</p>
        </div>
      </template>
      <p v-else class="class-audit-message" role="status">班级统计加载中…</p>
    </section>

    <section class="review-section">
      <header class="review-heading">
        <div>
          <span class="section-kicker">FIRST ROUND · REVIEW QUEUE</span>
          <h2>待导师审核 <span>({{ pendingReviewList.length }})</span></h2>
          <p>此列表为只读概览，审核操作由对应导师完成。</p>
        </div>
        <el-button class="quota-link" text type="primary" @click="router.push('/admin/teachers')">管理导师档案与名额 <span aria-hidden="true">→</span></el-button>
      </header>

      <div class="review-table-wrap">
        <table class="review-table">
          <thead>
            <tr>
              <th>申请学生</th>
              <th>学号</th>
              <th>所选导师 / 院系</th>
              <th>提交时间</th>
              <th>处理角色</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="application in pendingApplications" :key="application.id">
              <td><strong>{{ studentName(application.studentId) }}</strong></td>
              <td class="student-code">{{ studentNumber(application.studentId) }}</td>
              <td>{{ teacherDescription(application.teacherId) }}</td>
              <td class="review-time">{{ formatTimeShort(application.createdAt) }}</td>
              <td><span class="review-owner"><i />导师审核</span></td>
            </tr>
            <tr v-if="pendingApplications.length === 0">
              <td colspan="5" class="review-empty">当前没有第一轮待审核申请</td>
            </tr>
          </tbody>
        </table>
      </div>
      <p class="queue-footnote">仅显示当前学年最近 5 条待导师处理申请；业务审核权限保持在导师端。</p>
    </section>
  </main>
</template>

<style scoped>
.campus-admin-dashboard { max-width: 1500px; margin: 0 auto; color: var(--color-ink); }
.submission-ledger { padding: 10px 0 24px; border-bottom: 1px solid var(--color-hairline-strong); }
.submission-title, .review-heading { display:flex; align-items:end; justify-content:space-between; gap:20px; }
.section-kicker { color:var(--color-primary); font-size:10px; line-height:1.4; font-weight:750; letter-spacing:.14em; }
.submission-title h2 { margin-top:5px; font-size:clamp(28px,2.1vw,34px); line-height:1.2; letter-spacing:-.04em; }
.submission-title h2 span { margin-left:8px; color:var(--color-ink-muted); font-size:14px; font-weight:500; letter-spacing:0; }
.submission-year { color:var(--color-ink-subtle); font-size:12px; white-space:nowrap; }
.submission-content { display:grid; grid-template-columns:220px 150px minmax(0,1fr); gap:22px; align-items:center; margin-top:18px; }
.progress-dots { display:grid; grid-template-columns:repeat(6, 19px); gap:12px; justify-content:center; padding:4px; }
.progress-dots span { width:19px; height:19px; border:1px solid #8caed0; border-radius:50%; background:#fff; }
.progress-dots span.active { border-color:var(--color-primary); background:var(--color-primary); box-shadow:inset 0 0 0 2px rgb(255 255 255 / 18%); }
.progress-visual { display:grid; gap:7px; justify-items:center; }
.progress-dot-note { color:var(--color-ink-subtle); font-size:10px; text-align:center; }
.submission-totals { display:grid; gap:5px; padding-left:20px; border-left:1px solid var(--color-primary-border); }
.submission-totals strong { color:var(--color-primary); font-size:40px; line-height:1; font-weight:700; font-variant-numeric:tabular-nums; }
.submission-totals strong i { color:var(--color-ink-muted); font-size:17px; font-style:normal; font-weight:500; }
.submission-totals > span { color:var(--color-ink-muted); font-size:12px; }
.submission-totals b { color:var(--color-primary); font-size:22px; font-weight:650; }
.metric-ledger { display:grid; grid-template-columns:repeat(7,minmax(0,1fr)); border-left:1px solid var(--color-hairline); }
.metric-ledger > div { display:grid; gap:8px; min-width:0; padding:5px 12px; border-right:1px solid var(--color-hairline); text-align:center; }
.metric-ledger dt { color:var(--color-ink-muted); font-size:11px; white-space:nowrap; }
.metric-ledger dd { color:var(--color-ink); font-size:30px; line-height:1; font-weight:650; font-variant-numeric:tabular-nums; }
.metric-ledger .metric-warning dd { color:#c76c12; }
.metric-ledger .metric-success dd { color:#16856f; }
.metric-ledger .metric-danger dd { color:#d84d54; }
.metric-ledger .metric-muted dd { color:var(--color-ink-muted); }
.status-flow { margin-top:22px; padding-top:16px; border-top:1px solid var(--color-hairline); }
.status-flow h3 { margin-bottom:13px; color:var(--color-primary-strong); font-size:16px; font-weight:700; }
.status-flow-track { display:flex; align-items:center; justify-content:space-between; gap:10px; }
.flow-state { display:flex; align-items:center; justify-content:center; gap:10px; width:min(28%,260px); min-height:43px; border-radius:var(--rounded-pill); }
.flow-state strong { font-size:22px; line-height:1; font-weight:700; font-variant-numeric:tabular-nums; }
.flow-state span { color:var(--color-ink); font-size:13px; font-weight:650; }
.flow-pending { background:#fff3e5; color:#c76c12; }
.flow-accepted { background:#e9f5ee; color:#16856f; }
.flow-rejected { background:#fff0ef; color:#d84d54; }
.flow-arrow { color:var(--color-ink-subtle); font-size:21px; }
.flow-bar { display:flex; height:4px; overflow:hidden; margin-top:13px; border-radius:5px; background:var(--color-surface-3); }
.flow-bar span { transition:width var(--motion-medium) var(--ease-standard); }
.bar-pending { background:#e69a43; }.bar-accepted { background:#52a488; }.bar-rejected { background:#df7778; }
.review-section { padding-top:22px; }
.class-audit-section { margin-top:22px; padding-top:18px; border-top:1px solid var(--color-hairline-strong); }
.class-audit-heading { display:flex; justify-content:space-between; margin-bottom:14px; }
.class-audit-heading h2 { margin-top:5px; font-size:24px; line-height:1.25; letter-spacing:-.03em; }
.class-audit-heading p,.class-audit-message { margin-top:6px; color:var(--color-ink-muted); font-size:12px; }
.class-audit-metrics { display:grid; grid-template-columns:repeat(5,minmax(0,1fr)); border-block:1px solid var(--color-hairline); }
.class-audit-metrics > div { display:grid; gap:7px; padding:12px 14px; border-right:1px solid var(--color-hairline); }
.class-audit-metrics > div:last-child { border-right:0; }
.class-audit-metrics span { color:var(--color-ink-muted); font-size:11px; }
.class-audit-metrics strong { color:var(--color-ink); font-size:24px; font-variant-numeric:tabular-nums; }
.class-audit-reconciliation { margin-top:12px; padding:10px 12px; border-radius:10px; background:var(--color-success-bg); color:var(--color-semantic-success); font-size:12px; }
.class-audit-reconciliation.mismatch { background:var(--color-warning-bg); color:var(--color-semantic-warning); }
.class-audit-reconciliation span { margin-left:8px; font-weight:700; }
.class-audit-message { margin:8px 0; }
.class-audit-list { display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); max-height:270px; overflow:auto; margin-top:10px; border-top:1px solid var(--color-hairline); }
.class-audit-row { display:flex; justify-content:space-between; gap:12px; min-width:0; padding:9px 12px; border-bottom:1px solid var(--color-hairline); font-size:12px; }
.class-audit-row span { overflow:hidden; text-overflow:ellipsis; white-space:nowrap; color:var(--color-ink-muted); }
.class-audit-row strong { white-space:nowrap; color:var(--color-ink); }
.review-heading { margin-bottom:15px; }
.review-heading h2 { margin-top:5px; font-size:28px; line-height:1.2; letter-spacing:-.04em; }
.review-heading h2 span { color:var(--color-primary); font-size:18px; font-weight:550; }
.review-heading p { margin-top:6px; color:var(--color-ink-muted); font-size:12px; }
.quota-link { font-weight:650; }
.review-table-wrap { overflow-x:auto; border-top:1px solid var(--color-hairline); border-bottom:1px solid var(--color-hairline); }
.review-table { width:100%; border-collapse:collapse; text-align:left; font-size:14px; }
.review-table th { height:46px; padding:0 14px; background:#eff5fa; color:var(--color-ink-muted); font-size:13px; font-weight:650; white-space:nowrap; }
.review-table td { height:54px; padding:8px 14px; border-top:1px solid var(--color-hairline); color:var(--color-ink); white-space:nowrap; }
.review-table td strong { font-size:14px; font-weight:650; }
.student-code,.review-time { color:var(--color-ink-muted)!important; font-variant-numeric:tabular-nums; }
.review-owner { display:inline-flex; align-items:center; gap:7px; padding:5px 9px; border-radius:var(--rounded-pill); background:var(--color-primary-soft); color:var(--color-primary-strong); font-size:11px; font-weight:620; }
.review-owner i { width:6px; height:6px; border-radius:50%; background:var(--color-primary); }
.review-empty { height:76px!important; color:var(--color-ink-subtle)!important; text-align:center; }
.queue-footnote { margin-top:9px; color:var(--color-ink-subtle); font-size:11px; }
@media(max-width:1180px) { .submission-content { grid-template-columns:190px 130px minmax(0,1fr); gap:16px; } .metric-ledger > div { padding-inline:7px; } .metric-ledger dd { font-size:24px; } }
@media(max-width:900px) { .submission-content { grid-template-columns:160px 130px 1fr; gap:12px; } .progress-dots { grid-template-columns:repeat(6,15px); gap:8px; } .progress-dots span { width:15px; height:15px; } .metric-ledger { grid-template-columns:repeat(3,minmax(0,1fr)); } .metric-ledger > div:nth-child(n+4) { border-top:1px solid var(--color-hairline); padding-top:10px; } }
@media(max-width:640px) { .submission-title,.review-heading { align-items:flex-start; flex-direction:column; gap:9px; } .submission-title h2 { font-size:23px; } .submission-title h2 span { font-size:12px; } .submission-content { grid-template-columns:1fr 1fr; gap:14px; } .progress-dots { justify-content:start; } .submission-totals { padding-left:13px; } .metric-ledger { grid-column:1/-1; } .metric-ledger dd { font-size:22px; } .status-flow { margin-top:17px; } .flow-state { width:auto; flex:1 1 0; min-height:40px; gap:6px; } .flow-state strong { font-size:18px; } .flow-state span { font-size:11px; } .flow-arrow { font-size:16px; } .quota-link { padding-left:0; } .review-table { min-width:680px; } }
@media(max-width:760px) { .class-audit-metrics { grid-template-columns:repeat(2,minmax(0,1fr)); } .class-audit-metrics > div:nth-child(2n) { border-right:0; } .class-audit-list { grid-template-columns:1fr; } .class-audit-reconciliation { line-height:1.7; } .class-audit-reconciliation span { display:block; margin-left:0; } }
</style>
