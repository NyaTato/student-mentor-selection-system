<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { useAdminStore } from '@/stores/admin'
import AppCard from '@/components/base/AppCard.vue'
import StatusBadge from '@/components/base/StatusBadge.vue'
import { getSystemMonitoring, type AsyncWorkerMetric, type MonitoringSnapshot, type MonitorService } from '@/api/monitoring'

const adminStore = useAdminStore()
const snapshot = ref<MonitoringSnapshot | null>(null)
const sampleError = ref(false)
const loading = ref(false)
let timer: ReturnType<typeof setTimeout> | null = null
let mounted = false

const overallBadge = computed(() => {
  if (!snapshot.value) return { variant: 'default' as const, label: sampleError.value ? '监控不可用' : '加载中' }
  if (snapshot.value.overall_status === 'healthy') return { variant: 'success' as const, label: '运行正常' }
  if (snapshot.value.overall_status === 'degraded') return { variant: 'warning' as const, label: '部分服务异常' }
  return { variant: 'error' as const, label: '监控不可用' }
})

const resources = computed(() => {
  if (!snapshot.value) return []
  return [
    { key: 'cpu', label: 'CPU 使用率', metric: snapshot.value.cpu },
    { key: 'memory', label: '内存使用率', metric: snapshot.value.memory },
    { key: 'disk', label: '磁盘使用率', metric: snapshot.value.disk },
  ]
})

function formatUptime(seconds: number | null): string {
  if (seconds === null) return '暂无数据'
  const days = Math.floor(seconds / 86400)
  const hours = Math.floor((seconds % 86400) / 3600)
  const minutes = Math.floor((seconds % 3600) / 60)
  return `${days}天 ${hours}小时 ${minutes}分`
}

function formatNumber(value: number | null | undefined): string {
  return value === null || value === undefined ? '暂无数据' : new Intl.NumberFormat('zh-CN').format(value)
}

function formatBytes(value: number | null | undefined): string {
  if (value === null || value === undefined) return '暂无数据'
  const units = ['B', 'KiB', 'MiB', 'GiB', 'TiB']
  let amount = value
  let index = 0
  while (amount >= 1024 && index < units.length - 1) {
    amount /= 1024
    index += 1
  }
  return `${amount.toFixed(index === 0 ? 0 : 1)} ${units[index]}`
}

function formatSampleTime(value: string): string {
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? '时间不可用' : date.toLocaleString('zh-CN', { hour12: false })
}

function serviceBadge(service: MonitorService) {
  if (service.status === 'running') return { variant: 'success' as const, label: '运行中' }
  if (service.status === 'stopped') return { variant: 'error' as const, label: '已停止' }
  return { variant: 'warning' as const, label: '监控不可用' }
}

function barWidth(value: number | null): string {
  return value === null ? '0%' : `${Math.max(0, Math.min(100, value))}%`
}

function workerBadge(status: string) {
  if (status === 'running') return { variant: 'success' as const, label: '运行中' }
  if (status === 'stopped') return { variant: 'error' as const, label: '已停止' }
  return { variant: 'warning' as const, label: '监控不可用' }
}

function taskStatusLabel(status: string): string {
  if (status === 'idle') return '空闲'
  if (status === 'unavailable') return '监控不可用'
  const labels: Record<string, string> = {
    PENDING: '等待执行', RUNNING: '执行中', RETRY: '等待重试',
    SUCCESS: '成功', PARTIAL: '部分成功', FAILED: '失败', CANCELLED: '已取消',
  }
  return labels[status] ?? status
}

function workerMemory(value: number | null): string {
  return value === null ? '暂无数据' : formatBytes(value)
}

function asyncResult(worker: AsyncWorkerMetric): string {
  if (!worker.last_result) return '暂无执行记录'
  return `任务 #${worker.last_result.task_id} · ${taskStatusLabel(worker.last_result.status)} · ${formatSampleTime(worker.last_result.finished_at)}`
}

function scheduleRefresh() {
  if (!mounted) return
  if (timer) clearTimeout(timer)
  const seconds = Math.max(5, snapshot.value?.refresh_interval_seconds ?? 30)
  timer = setTimeout(() => void refreshMonitoring(), seconds * 1000)
}

async function refreshMonitoring() {
  if (loading.value) return
  loading.value = true
  try {
    snapshot.value = await getSystemMonitoring()
    sampleError.value = false
  } catch {
    sampleError.value = true
  } finally {
    loading.value = false
    scheduleRefresh()
  }
}

function refreshWhenVisible() {
  if (document.visibilityState !== 'visible') return
  if (timer) clearTimeout(timer)
  void refreshMonitoring()
}

onMounted(() => {
  mounted = true
  document.addEventListener('visibilitychange', refreshWhenVisible)
  void refreshMonitoring()
})

onUnmounted(() => {
  mounted = false
  if (timer) clearTimeout(timer)
  document.removeEventListener('visibilitychange', refreshWhenVisible)
})
</script>

<template>
  <div class="page-container">
    <div class="page-header">
      <div>
        <h1 class="page-title">系统监控</h1>
      </div>
      <div class="time-display">
        <span class="time-label">最近采样时间</span>
        <span class="time-value" aria-live="polite">{{ snapshot ? formatSampleTime(snapshot.sampled_at) : '暂无数据' }}</span>
        <span class="time-label">{{ loading ? '正在更新…' : `每 ${snapshot?.refresh_interval_seconds ?? 30} 秒自动更新` }}</span>
      </div>
    </div>

    <p v-if="sampleError" class="monitor-warning" role="status">
      本次监控请求失败。{{ snapshot ? '下方保留上次采样，时间已标明。' : '当前监控不可用。' }}
    </p>

    <section class="section">
      <h2 class="section-title">系统概览</h2>
      <div class="overview-grid">
        <AppCard variant="default">
          <div class="metric-item">
            <span class="metric-label">服务器运行时长</span>
            <div class="metric-value-row"><span class="metric-value uptime-value">{{ formatUptime(snapshot?.uptime.value_seconds ?? null) }}</span></div>
            <span v-if="snapshot?.uptime.boot_time" class="metric-source">启动于 {{ formatSampleTime(snapshot.uptime.boot_time) }}</span>
          </div>
        </AppCard>
        <AppCard variant="default">
          <div class="metric-item">
            <span class="metric-label">活跃用户数</span>
            <div class="metric-value-row"><span class="metric-value">{{ formatNumber(snapshot?.active_users.value) }}</span></div>
            <span class="metric-source">{{ snapshot?.active_users.window_label ?? '有效登录会话；统计窗口由服务端配置' }}</span>
          </div>
        </AppCard>
        <AppCard variant="default">
          <div class="metric-item">
            <span class="metric-label">每分钟请求数</span>
            <div class="metric-value-row"><span class="metric-value">{{ formatNumber(snapshot?.requests_per_minute.value) }}</span></div>
            <span class="metric-source">滚动 {{ snapshot?.requests_per_minute.window_seconds ?? 60 }} 秒窗口</span>
          </div>
        </AppCard>
        <AppCard variant="default">
          <div class="metric-item">
            <span class="metric-label">系统状态</span>
            <div class="metric-value-row"><StatusBadge :variant="overallBadge.variant" :label="overallBadge.label" /></div>
          </div>
        </AppCard>
      </div>
    </section>

    <section class="section">
      <h2 class="section-title">服务器资源</h2>
      <AppCard variant="default">
        <div class="resource-list">
          <div v-for="item in resources" :key="item.key" class="resource-row">
            <div class="resource-info">
              <span class="resource-name">{{ item.label }}</span>
              <span class="resource-value" :class="{ 'resource-warning': item.metric.value_percent !== null && item.metric.value_percent >= 80, 'resource-unavailable': item.metric.value_percent === null }">
                {{ item.metric.value_percent === null ? '监控不可用' : `${item.metric.value_percent}%` }}
              </span>
            </div>
            <div class="resource-bar"><div class="resource-fill" :class="{ 'fill-warning': item.metric.value_percent !== null && item.metric.value_percent >= 80 }" :style="{ width: barWidth(item.metric.value_percent) }" /></div>
            <div class="resource-detail" :title="item.metric.source">
              {{ item.key === 'cpu' ? item.metric.source : `${formatBytes(item.metric.used_bytes)} / ${formatBytes(item.metric.total_bytes)} · ${item.metric.source}` }}
            </div>
          </div>
        </div>
      </AppCard>
    </section>

    <section class="section">
      <h2 class="section-title">服务状态</h2>
      <AppCard variant="default">
        <div class="service-table">
          <div class="service-table-header"><div class="col-name">服务</div><div class="col-status">当前状态</div><div class="col-source">检查来源</div></div>
          <div v-for="service in snapshot?.services ?? []" :key="service.name" class="service-table-row">
            <div class="col-name">{{ service.name }}</div>
            <div class="col-status"><StatusBadge :variant="serviceBadge(service).variant" :label="serviceBadge(service).label" /></div>
            <div class="col-source">{{ service.source }}</div>
          </div>
          <div v-if="!snapshot" class="empty-state">{{ sampleError ? '监控不可用' : '正在读取服务器状态…' }}</div>
        </div>
      </AppCard>
    </section>

    <section class="section">
      <h2 class="section-title">Gunicorn Web Workers</h2>
      <p class="worker-section-note">来自服务器进程表；数量按 Gunicorn Master 的实时子进程识别。</p>
      <div v-if="snapshot?.web_workers.length" class="worker-grid">
        <AppCard v-for="worker in snapshot.web_workers" :key="worker.pid" variant="default">
          <div class="worker-card">
            <div class="worker-heading">
              <strong>{{ worker.name }}</strong>
              <StatusBadge :variant="workerBadge(worker.status).variant" :label="workerBadge(worker.status).label" />
            </div>
            <div class="worker-detail"><span>PID</span><span>{{ worker.pid }}</span></div>
            <div class="worker-detail"><span>CPU</span><span>{{ worker.cpu_percent === null ? '暂无数据' : `${worker.cpu_percent}%` }}</span></div>
            <div class="worker-detail"><span>内存</span><span>{{ workerMemory(worker.memory_bytes) }}</span></div>
            <div class="worker-detail"><span>运行时长</span><span>{{ formatUptime(worker.uptime_seconds) }}</span></div>
            <div class="worker-sampled">采样于 {{ formatSampleTime(worker.sampled_at) }}</div>
          </div>
        </AppCard>
      </div>
      <AppCard v-else variant="default"><div class="empty-state">{{ snapshot?.supervisor_status === 'unavailable' ? '监控不可用：无法读取 Supervisor/Gunicorn 进程' : '未发现 Gunicorn Web Worker 进程' }}</div></AppCard>
    </section>

    <section class="section">
      <h2 class="section-title">Supervisor 异步 Workers</h2>
      <p class="worker-section-note">异步任务进程与 Gunicorn Web Workers 分开显示；任务信息来自 MySQL 持久化队列。</p>
      <div v-if="snapshot?.async_workers.length" class="worker-grid">
        <AppCard v-for="worker in snapshot.async_workers" :key="worker.supervisor_name" variant="default">
          <div class="worker-card">
            <div class="worker-heading">
              <strong>{{ worker.name }}</strong>
              <StatusBadge :variant="workerBadge(worker.status).variant" :label="workerBadge(worker.status).label" />
            </div>
            <div class="worker-detail"><span>PID</span><span>{{ worker.pid ?? '暂无数据' }}</span></div>
            <div class="worker-detail"><span>Supervisor</span><span>{{ taskStatusLabel(worker.status) }}</span></div>
            <div class="worker-detail"><span>当前任务</span><span>{{ worker.current_task_id === null ? '无' : `#${worker.current_task_id}` }}</span></div>
            <div class="worker-detail"><span>任务状态</span><span>{{ taskStatusLabel(worker.current_task_status) }}</span></div>
            <div class="worker-detail"><span>最近心跳</span><span>{{ worker.last_heartbeat ? formatSampleTime(worker.last_heartbeat) : '暂无数据' }}</span></div>
            <div class="worker-sampled">最近结果：{{ asyncResult(worker) }}</div>
          </div>
        </AppCard>
      </div>
      <AppCard v-else variant="default"><div class="empty-state">{{ snapshot?.supervisor_status === 'unavailable' ? '监控不可用：无法读取 Supervisor 异步进程' : 'Supervisor 当前没有配置异步 Worker' }}</div></AppCard>
    </section>

    <section class="section">
      <h2 class="section-title">业务状态</h2>
      <AppCard variant="default"><div class="business-info">
        <div class="info-item"><span class="info-label">当前业务阶段</span><StatusBadge variant="success" :label="adminStore.currentStateLabel" /></div>
        <div class="info-item"><span class="info-label">学生总数</span><span class="info-value">{{ adminStore.stats.studentCount }}</span></div>
        <div class="info-item"><span class="info-label">导师总数</span><span class="info-value">{{ adminStore.stats.teacherCount }}</span></div>
        <div class="info-item"><span class="info-label">申请总数</span><span class="info-value">{{ adminStore.stats.applicationCount }}</span></div>
      </div></AppCard>
    </section>
  </div>
</template>

<style scoped>
.page-container { width: 100%; max-width: none; }
.page-header { display: flex; align-items: flex-start; justify-content: space-between; margin-bottom: var(--spacing-lg); gap: var(--spacing-md); }
.page-title { font-size: var(--text-headline); font-weight: var(--text-headline-weight); color: var(--color-ink); margin-bottom: var(--spacing-xs); }
.time-display { display: flex; flex-direction: column; align-items: flex-end; gap: 2px; text-align: right; }
.time-label, .metric-source, .resource-detail { font-size: var(--text-caption); color: var(--color-ink-subtle); }
.time-value { font-size: var(--text-body-sm); color: var(--color-ink); font-weight: 500; font-variant-numeric: tabular-nums; }
.section { margin-bottom: var(--spacing-lg); display: flex; flex-direction: column; gap: var(--spacing-sm); }
.section-title { font-size: var(--text-subhead); font-weight: var(--text-card-title-weight); color: var(--color-ink); }
.overview-grid { display: grid; grid-template-columns: repeat(4, 1fr); gap: var(--spacing-md); }
.metric-item { display: flex; flex-direction: column; gap: var(--spacing-xs); min-height: 100px; }
.metric-label, .info-label { font-size: var(--text-caption); color: var(--color-ink-subtle); }
.metric-label { min-height: 20px; line-height: 20px; }
.metric-value-row { min-height: 40px; display: flex; align-items: center; }
.metric-value, .info-value { font-size: var(--text-headline); font-weight: var(--text-headline-weight); line-height: 1.2; color: var(--color-ink); }
.uptime-value { font-size: clamp(1rem, 1.55vw, 1.5rem); white-space: nowrap; }
.metric-source { line-height: 1.4; }
.resource-list { display: flex; flex-direction: column; gap: var(--spacing-md); }
.resource-row { display: flex; flex-direction: column; gap: var(--spacing-xs); }
.resource-info { display: flex; align-items: center; justify-content: space-between; }
.resource-name { font-size: var(--text-body-sm); color: var(--color-ink); font-weight: 500; }
.resource-value { font-size: var(--text-body); font-weight: 600; color: var(--color-semantic-success); }
.resource-warning { color: var(--color-semantic-warning); }
.resource-unavailable { color: var(--color-ink-subtle); }
.resource-bar { height: 8px; background: var(--color-surface-3); border-radius: var(--rounded-pill); overflow: hidden; }
.resource-fill { height: 100%; background: var(--color-semantic-success); border-radius: var(--rounded-pill); transition: width 0.3s ease; }
.fill-warning { background: var(--color-semantic-warning); }
.service-table { display: flex; flex-direction: column; }
.service-table-header, .service-table-row { display: grid; grid-template-columns: 1.2fr 1fr 2fr; gap: var(--spacing-sm); align-items: center; }
.service-table-header { padding: var(--spacing-sm) 0; border-bottom: 1px solid var(--color-hairline); font-size: var(--text-caption); font-weight: 600; color: var(--color-ink-subtle); }
.service-table-row { padding: var(--spacing-sm) 0; border-bottom: 1px solid var(--color-hairline); }
.service-table-row:last-child { border-bottom: none; }
.col-name { font-size: var(--text-body-sm); color: var(--color-ink); font-weight: 500; }
.col-source { font-size: var(--text-caption); color: var(--color-ink-subtle); overflow-wrap: anywhere; }
.empty-state { padding: var(--spacing-md) 0; color: var(--color-ink-subtle); }
.monitor-warning { margin-bottom: var(--spacing-md); padding: var(--spacing-sm) var(--spacing-md); color: var(--color-semantic-warning); background: var(--color-surface-2); border-radius: var(--rounded-md); }
.business-info { display: grid; grid-template-columns: repeat(4, 1fr); gap: var(--spacing-md); }
.info-item { display: flex; flex-direction: column; gap: var(--spacing-xs); }
.worker-section-note { color: var(--color-ink-subtle); font-size: var(--text-caption); margin-top: calc(var(--spacing-xs) * -1); }
.worker-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 240px), 1fr)); gap: var(--spacing-md); }
.worker-card { display: flex; flex-direction: column; gap: var(--spacing-sm); min-width: 0; }
.worker-heading, .worker-detail { display: flex; align-items: center; justify-content: space-between; gap: var(--spacing-sm); }
.worker-heading strong { color: var(--color-ink); }
.worker-detail { font-size: var(--text-body-sm); }
.worker-detail > span:first-child { color: var(--color-ink-subtle); }
.worker-detail > span:last-child { color: var(--color-ink); text-align: right; overflow-wrap: anywhere; }
.worker-sampled { color: var(--color-ink-subtle); font-size: var(--text-caption); line-height: 1.5; overflow-wrap: anywhere; }
@media (max-width: 900px) { .overview-grid, .business-info { grid-template-columns: repeat(2, 1fr); } .service-table-header, .service-table-row { grid-template-columns: 1fr 1fr; } .col-source { grid-column: 1 / -1; } }
@media (max-width: 560px) { .page-header { flex-direction: column; } .time-display { align-items: flex-start; text-align: left; } }
</style>
