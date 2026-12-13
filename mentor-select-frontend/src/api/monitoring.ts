import { requestV2 } from './http'

export type MonitorMetricStatus = 'ok' | 'unavailable'

export interface MonitorPercentMetric {
  value_percent: number | null
  used_bytes?: number | null
  total_bytes?: number | null
  status: MonitorMetricStatus
  source: string
}

export interface MonitorService {
  name: string
  status: 'running' | 'stopped' | 'unavailable'
  source: string
}

export interface WebWorkerMetric {
  name: string
  pid: number
  status: 'running' | 'stopped' | 'unavailable'
  cpu_percent: number | null
  memory_bytes: number | null
  uptime_seconds: number | null
  sampled_at: string
  source: string
}

export interface AsyncWorkerMetric {
  name: string
  supervisor_name: string
  pid: number | null
  status: 'running' | 'stopped' | 'unavailable'
  current_task_id: number | null
  current_task_status: string
  last_heartbeat: string | null
  last_result: { task_id: number; status: string; finished_at: string } | null
  source: string
}

export interface MonitoringSnapshot {
  sampled_at: string
  refresh_interval_seconds: number
  overall_status: 'healthy' | 'degraded' | 'unavailable'
  uptime: {
    value_seconds: number | null
    boot_time: string | null
    status: MonitorMetricStatus
    source: string
  }
  active_users: {
    value: number | null
    window_seconds: number
    window_label?: string
    status: MonitorMetricStatus
    source: string
  }
  requests_per_minute: {
    value: number | null
    window_seconds: number
    status: MonitorMetricStatus
    source: string
  }
  cpu: MonitorPercentMetric
  memory: MonitorPercentMetric
  disk: MonitorPercentMetric
  services: MonitorService[]
  supervisor_status: 'ok' | 'unavailable'
  web_workers: WebWorkerMetric[]
  async_workers: AsyncWorkerMetric[]
}

export function getSystemMonitoring(): Promise<MonitoringSnapshot> {
  return requestV2.get<MonitoringSnapshot>('system/monitoring/')
}
