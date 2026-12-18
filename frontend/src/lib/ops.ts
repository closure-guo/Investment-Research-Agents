/**
 * ops（运维任务）语义共享 module：任务/运行解释纯函数 + 补跑状态机。
 *
 * 归属：日批运维页（DailyOpsPage）与评估运维面板（EvalOpsPane）共用的
 * 任务身份解释、摘要与排程文案、拒绝文案、补跑 reducer；页面只消费 view model。
 * 约束：不依赖 React；不改变既有事件/载荷/文案语义（两页 skipped-disabled 文案分型保留）。
 */
import type { StatusKey } from '../design/tokens'
import type {
  OpsCaliber,
  OpsJobStatus,
  OpsJobsResponse,
  OpsPreregVersion,
  OpsReportEntry,
  OpsRun,
  OpsSchedule,
  ScreeningBatch,
} from '../types'
import { readResponseDetail } from './api'

/** 响应错误详情读取（原两页本地 detailText 副本归一） */
export const detailText = readResponseDetail

export const pad2 = (n: number): string => String(n).padStart(2, '0')

/** 本机日期 YYYY-MM-DD（不用 toISOString——UTC 换算会把本地晚间算成前一天） */
export function localISODate(d: Date): string {
  return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`
}

export function scheduleMinutes(job: Pick<OpsJobStatus, 'schedule'>): number {
  return job.schedule.hour * 60 + job.schedule.minute
}

/**
 * 今天是否轮到该任务跑：月批看 day_of_month，mon-fri 任务看周末
 * （与后端 missed_today 周末恒 false 的口径一致）。
 */
export function isScheduledToday(job: OpsJobStatus, now: Date): boolean {
  if (job.schedule.day_of_month !== undefined && now.getDate() !== job.schedule.day_of_month) {
    return false
  }
  if (job.schedule.day_of_week === 'mon-fri' && (now.getDay() === 0 || now.getDay() === 6)) {
    return false
  }
  return true
}

export interface ScheduleTextOptions {
  includeTimezone?: boolean
  includeDayOfWeek?: boolean
}

/**
 * 排程文案（日批/月批两粒度；两页既有口径经 options 表达）：
 * - 日/周粒度 →「HH:MM」或（详细版）「day_of_week HH:MM（tz）」；
 * - 月粒度 →「每月 N 日 HH:MM」/「每月 N 日 HH:MM（tz）」。
 */
export function scheduleText(schedule: OpsSchedule, options: ScheduleTextOptions = {}): string {
  const time = `${pad2(schedule.hour)}:${pad2(schedule.minute)}`
  const zone = options.includeTimezone && schedule.timezone ? `（${schedule.timezone}）` : ''
  const withZone = `${time}${zone}`
  if (schedule.day_of_month !== undefined) return `每月 ${schedule.day_of_month} 日 ${withZone}`
  if (options.includeDayOfWeek) return `${schedule.day_of_week ?? ''} ${withZone}`.trim()
  return withZone
}

/** 摘要单值渲染（长对象截断；口径同「评估运维」面板，避免 summary 全量铺开） */
export function shortValue(value: unknown): string {
  if (value === null || value === undefined) return '—'
  if (typeof value === 'object') return JSON.stringify(value).slice(0, 60)
  return String(value)
}

export interface SummaryFormatOptions {
  maxEntries?: number
  maxChars?: number
}

/** 两页既有摘要截断 preset（不擅自统一，显式命名） */
export const SUMMARY_PRESET_DAILY: SummaryFormatOptions = { maxEntries: 4, maxChars: 160 }
export const SUMMARY_PRESET_EVAL: SummaryFormatOptions = { maxEntries: 6, maxChars: 220 }

export function fmtSummary(
  summary: Record<string, any> | null | undefined,
  options: SummaryFormatOptions = {}
): string {
  const maxEntries = options.maxEntries ?? 4
  const maxChars = options.maxChars ?? 160
  if (summary === null || summary === undefined || Object.keys(summary).length === 0) return '（无摘要）'
  const text = Object.entries(summary)
    .slice(0, maxEntries)
    .map(([k, v]) => `${k}=${shortValue(v)}`)
    .join(' · ')
  return text.length > maxChars ? `${text.slice(0, maxChars)}…` : text
}

/** 「最近一次运行」= 最新一条非 config-change 行（后端 last_run 可能是配置变更审计行） */
export function latestRealRun(job: Pick<OpsJobStatus, 'last_run' | 'history'>): OpsRun | null {
  const rows = [job.last_run, ...job.history].filter((row): row is OpsRun => row !== null)
  const unique = [...new Map(rows.map((row) => [row.run_id, row])).values()]
  unique.sort((a, b) =>
    a.started_at === b.started_at ? b.run_id - a.run_id : a.started_at < b.started_at ? 1 : -1
  )
  return unique.find((row) => row.kind !== 'config-change') ?? null
}

/** 最新一行若是配置变更审计行，单独披露（按 kind 标注，不冒充「最近一次运行」） */
export function auditRunOf(job: Pick<OpsJobStatus, 'last_run'>): OpsRun | null {
  return job.last_run !== null && job.last_run.kind === 'config-change' ? job.last_run : null
}

export type RunStatusVariant = 'daily' | 'eval'

const RUN_STATUS_BASE: Record<string, string> = {
  running: '运行中',
  ok: '成功',
  failed: '失败',
}

/** 运行状态文案；skipped-disabled 两页既有文案不同，以 variant 保留（不擅自改 UI 文案） */
export function runStatusLabel(status: string, variant: RunStatusVariant = 'daily'): string {
  if (status === 'skipped-disabled') {
    return variant === 'eval' ? '空转（开关关闭）' : '跳过（开关关闭）'
  }
  return RUN_STATUS_BASE[status] ?? status
}

/** 运行终态 → 徽章（五态映射唯一入口；文案用业务态名） */
const RUN_BADGE: Record<string, { status: StatusKey; label: string }> = {
  running: { status: 'running', label: '运行中' },
  ok: { status: 'active', label: '成功' },
  failed: { status: 'failed', label: '失败' },
  'skipped-disabled': { status: 'degraded', label: '跳过' },
}
/** 今日无运行行 → 未跑 */
export const NOT_RUN_BADGE: { status: StatusKey; label: string } = { status: 'retired', label: '未跑' }
/** 今日漏跑告警位：后端 missed_today=true → degraded 琥珀告警，与 failed 红区分 */
export const MISSED_TODAY_BADGE: { status: StatusKey; label: string } = {
  status: 'degraded',
  label: '今日漏跑',
}
/** 批次历史状态 → 徽章（ok/failed 两态，库内原值） */
export const BATCH_BADGE: Record<string, { status: StatusKey; label: string }> = {
  ok: { status: 'active', label: '成功' },
  failed: { status: 'failed', label: '失败' },
}

export interface TaskState {
  badge: { status: StatusKey; label: string }
  /** 最近运行摘要（含状态与时刻）；未跑时如实区分「今日未跑」/「尚未到排程时刻」 */
  summary: string
  /** 失败原因逐字（仅失败行有） */
  error: string | null
}

/** 任务五态判定 + 摘要文案（纯函数，便于用例钉死日期/时刻） */
export function describeJob(job: OpsJobStatus, now: Date): TaskState {
  const run = latestRealRun(job)
  if (run !== null && run.started_at.slice(0, 10) === localISODate(now)) {
    // 未知状态：灰徽章 + 原状态逐字（不臆造、不把未知读成「未跑」）
    const badge = RUN_BADGE[run.status] ?? { status: 'retired' as StatusKey, label: run.status }
    const when = run.finished_at ?? run.started_at
    const summary =
      run.status === 'failed'
        ? `${badge.label} · ${when}`
        : `${badge.label} · ${when} · ${fmtSummary(run.summary)}`
    return { badge, summary, error: run.status === 'failed' ? run.error : null }
  }
  // 今日无运行行：后端 missed_today=true → 「今日漏跑」告警位（服务器时钟权威）。
  const scheduledToday = isScheduledToday(job, now)
  const due = scheduledToday && now.getHours() * 60 + now.getMinutes() >= scheduleMinutes(job)
  if (job.missed_today === true) {
    const tail =
      run === null
        ? '（尚无运行历史）'
        : `（上次运行：${run.started_at.slice(0, 10)} ${runStatusLabel(run.status)}）`
    return {
      badge: MISSED_TODAY_BADGE,
      summary: `今日漏跑（排程 ${scheduleText(job.schedule)} 已过，当天无任何运行行）${tail}`,
      error: null,
    }
  }
  const head = !scheduledToday
    ? `未到本期排程日（${scheduleText(job.schedule)}）`
    : due
      ? '今日未跑'
      : `尚未到排程时刻（${scheduleText(job.schedule)}）`
  const tail =
    run === null
      ? '（尚无运行历史）'
      : `（上次运行：${run.started_at.slice(0, 10)} ${runStatusLabel(run.status)}）`
  return { badge: NOT_RUN_BADGE, summary: `${head}${tail}`, error: null }
}

/** 评估运维卡片：最近一次运行摘要文案（6 项/220 字截断 + eval 状态文案） */
export function lastRunText(run: OpsRun | null): string {
  if (run === null) return '尚无运行记录'
  const label = runStatusLabel(run.status, 'eval')
  const when = run.finished_at ?? run.started_at
  if (run.status === 'failed' && run.error) return `${label} · ${when} · ${run.error}`
  return `${label} · ${when} · ${fmtSummary(run.summary, SUMMARY_PRESET_EVAL)}`
}

/** 补跑拒绝文案（409 两种业务语义各自明说；两页同一口径） */
export function runRefusalText(status: number, detail: string): string {
  if (status === 409 && detail === 'already_running') {
    return '该任务已在运行（手动与定时互斥，未启动第二个实例）'
  }
  if (status === 409 && detail === 'cohort_disabled') {
    return 'cohort 开关未开启，手动跑批被拒绝（零 LLM 调用）'
  }
  if (status === 404) return '未知任务'
  return detail
}

/* ── ops 读路径 fetchers（页面只消费判别结果/降级视图，不各自拼 fetch） ── */

export interface DailyBriefRow {
  brief_date: string
  status: string
  markdown: string
  model: string | null
  prompt_version: string | null
  error: string | null
  created_at: string
}

export type DailyBriefFetchResult =
  | { state: 'ok'; brief: DailyBriefRow }
  | { state: 'missing' }
  | { state: 'error' }

/** GET /api/v1/ops/jobs；失败（含非 2xx / 网络）→ null */
export async function fetchOpsJobs(): Promise<OpsJobsResponse | null> {
  try {
    const res = await fetch('/api/v1/ops/jobs')
    if (!res.ok) return null
    return (await res.json()) as OpsJobsResponse
  } catch {
    return null
  }
}

/** GET /api/v1/ops/prereg（旁路数据；失败 → null） */
export async function fetchOpsPrereg(): Promise<OpsPreregVersion[] | null> {
  try {
    const res = await fetch('/api/v1/ops/prereg')
    if (!res.ok) return null
    return (await res.json()) as OpsPreregVersion[]
  } catch {
    return null
  }
}

/** GET /api/v1/ops/caliber（旁路数据；失败 → null） */
export async function fetchOpsCaliber(): Promise<OpsCaliber | null> {
  try {
    const res = await fetch('/api/v1/ops/caliber')
    if (!res.ok) return null
    return (await res.json()) as OpsCaliber
  } catch {
    return null
  }
}

/** GET /api/v1/ops/reports；失败 → null */
export async function fetchOpsReports(): Promise<OpsReportEntry[] | null> {
  try {
    const res = await fetch('/api/v1/ops/reports')
    if (!res.ok) return null
    return (await res.json()) as OpsReportEntry[]
  } catch {
    return null
  }
}

/** GET /api/screening/batches?limit=；失败 → null（页面独立展示该区块失败） */
export async function fetchScreeningBatches(limit = 20): Promise<ScreeningBatch[] | null> {
  try {
    const res = await fetch(`/api/screening/batches?limit=${limit}`)
    if (!res.ok) return null
    return (await res.json()) as ScreeningBatch[]
  } catch {
    return null
  }
}

/** GET /api/v1/ops/daily-brief/latest：404=尚未生成，非 2xx/网络/解析错误=取数失败 */
export async function fetchDailyBriefLatest(): Promise<DailyBriefFetchResult> {
  try {
    const res = await fetch('/api/v1/ops/daily-brief/latest')
    if (res.status === 404) return { state: 'missing' }
    if (!res.ok) return { state: 'error' }
    return { state: 'ok', brief: (await res.json()) as DailyBriefRow }
  } catch {
    return { state: 'error' }
  }
}

/* ── 补跑状态机（DailyOps 补跑 / EvalOps 立即运行共用） ── */

export type OpsRunPhase = 'idle' | 'pending' | 'polling'

export type OpsRunOutcome =
  | { kind: 'ok' }
  | { kind: 'refused'; status: number; detail: string }
  | { kind: 'network_error' }

export interface OpsRunState {
  activeJobId: string | null
  phase: OpsRunPhase
  outcomes: Record<string, OpsRunOutcome>
}

export type OpsRunEvent =
  | { type: 'start'; jobId: string }
  | { type: 'accepted' }
  | { type: 'completed' }
  | { type: 'refused'; status: number; detail: string }
  | { type: 'network_error' }

export function initialOpsRunState(): OpsRunState {
  return { activeJobId: null, phase: 'idle', outcomes: {} }
}

export function opsRunReducer(state: OpsRunState, event: OpsRunEvent): OpsRunState {
  switch (event.type) {
    case 'start': {
      const outcomes = { ...state.outcomes }
      delete outcomes[event.jobId]
      return { activeJobId: event.jobId, phase: 'pending', outcomes }
    }
    case 'accepted':
      if (state.phase !== 'pending' || state.activeJobId === null) return state
      return { ...state, phase: 'polling' }
    case 'completed': {
      if (state.activeJobId === null) return state
      const jobId = state.activeJobId
      return {
        activeJobId: null,
        phase: 'idle',
        outcomes: { ...state.outcomes, [jobId]: { kind: 'ok' } },
      }
    }
    case 'refused': {
      if (state.activeJobId === null) return state
      const jobId = state.activeJobId
      return {
        activeJobId: null,
        phase: 'idle',
        outcomes: {
          ...state.outcomes,
          [jobId]: { kind: 'refused', status: event.status, detail: event.detail },
        },
      }
    }
    case 'network_error': {
      if (state.activeJobId === null) return state
      const jobId = state.activeJobId
      return {
        activeJobId: null,
        phase: 'idle',
        outcomes: { ...state.outcomes, [jobId]: { kind: 'network_error' } },
      }
    }
  }
}

/** 当前进行中的任务 id（pending/polling 时禁用/运行中态） */
export function opsRunPendingJobId(state: OpsRunState): string | null {
  return state.phase === 'idle' ? null : state.activeJobId
}

/** 日批运维页每任务补跑 notice 文案（成功/拒绝/网络错误） */
export function opsRunNotice(state: OpsRunState, jobId: string): string | null {
  const outcome = state.outcomes[jobId]
  if (outcome === undefined) return null
  if (outcome.kind === 'ok') return '补跑完成，运行历史已刷新'
  if (outcome.kind === 'network_error') return '补跑请求失败（网络错误）'
  return runRefusalText(outcome.status, outcome.detail)
}

export type OpsJobRunResult =
  | { kind: 'ok' }
  | { kind: 'refused'; status: number; detail: string }
  | { kind: 'network_error' }

/** 发一次补跑 POST，把响应归类成判别结果（不吞业务失败、不伪装成功） */
export async function triggerOpsJobRun(jobId: string): Promise<OpsJobRunResult> {
  try {
    const resp = await fetch(`/api/v1/ops/jobs/${encodeURIComponent(jobId)}/run`, {
      method: 'POST',
    })
    if (!resp.ok) {
      return { kind: 'refused', status: resp.status, detail: await readResponseDetail(resp) }
    }
    return { kind: 'ok' }
  } catch {
    return { kind: 'network_error' }
  }
}


/** 兼容别名：既有页面/测试以 requestOpsJobRun 命名消费同一判别函数 */
export const requestOpsJobRun = triggerOpsJobRun
