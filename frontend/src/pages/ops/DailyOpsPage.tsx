import { useCallback, useEffect, useReducer, useState } from 'react'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { Button } from '../../components/ui/button'
import { PageShellD, type ShellBatch } from '../../components/shells/PageShellD'
import { StatusBadge } from '../../components/StatusBadge'
import { FmReviewCard } from './FmReviewCard'
import {
  BATCH_BADGE,
  describeJob,
  fetchDailyBriefLatest,
  fetchOpsJobs,
  fetchScreeningBatches,
  initialOpsRunState,
  opsRunNotice,
  opsRunPendingJobId,
  opsRunReducer,
  scheduleMinutes,
  scheduleText,
  triggerOpsJobRun,
  type DailyBriefRow,
} from '../../lib/ops'
import type { StatusKey } from '../../design/tokens'
import type { OpsJobStatus, ScreeningBatch } from '../../types'

/**
 * 日批运维页（delta add-daily-ops-page T2.1；spec frontend delta「日批运维页」）。
 *
 * 页面形态 PageShellD（运行记录：批次列表 + 步骤级状态图标）——本页把「当日各批」
 * 映射为批次卡（每卡一个日批任务）：
 * - **当日时间线**：GET /api/v1/ops/jobs 的排程时刻升序渲染（数据驱动，不硬编码
 *   任务清单——注册表扩容自动跟随）；每卡 = 任务名/排程时刻 + 状态徽章 + 最近运行
 *   摘要 + 失败原因逐字 + 一键补跑；排程文案两粒度（add-monthly-batch-scheduling）：
 *   日/周 →「HH:MM」、月 →「每月 N 日 HH:MM」（非排程日如实「未到本期排程日」）；
 * - **五态映射**：ok→active（成功）、failed→failed（失败）、今日无运行行→retired
 *   （未跑）、running→running（运行中）、skipped-disabled→degraded（跳过）；
 * - **一键补跑**：POST /api/v1/ops/jobs/{id}/run（复用既有补跑通道）；202 → 刷新
 *   运行历史；409 already_running / cohort_disabled 与其它失败按端点返回如实提示
 *   （文案口径与「设置 → 评估运维」同一套语义）；
 * - **选股批次历史表**：GET /api/screening/batches（日期倒序；各层计数/池数/错误逐字）；
 * - 配置类操作（cohort 时刻/开关、回测、健康检查、预登记）留在评估运维页，本页只
 *   提供跳转（onOpenEvalOps）；两区块空数据各自如实空态。
 *
 * 批次卡的 ``steps`` 留空：ops 任务载荷无子步骤分解，壳的步骤槽无对应事实——
 * 不以臆造步骤填充（同「不把缺失显示成正常」的如实纪律）。
 */

// 批次历史窗口（与后端 DEFAULT_BATCH_HISTORY_LIMIT 对齐；后端再按 [1,100] 钳制）
const BATCH_HISTORY_LIMIT = 20

type BriefState = 'loading' | 'ok' | 'missing' | 'error'

/** 每日汇报区：404=尚未生成、非 2xx=取数失败、failed=LLM 失败，三态严格区分 */
function DailyBriefCard({ brief, state }: { brief: DailyBriefRow | null; state: BriefState }) {
  return (
    <section data-testid="daily-brief" className="px-4 pb-4">
      <h2 className="mb-2 text-sm font-medium" style={{ color: 'var(--text-default)' }}>
        每日汇报
      </h2>
      {state === 'loading' && (
        <p className="text-xs" style={{ color: 'var(--text-tertiary)' }}>
          加载中…
        </p>
      )}
      {state === 'missing' && (
        <p data-testid="daily-brief-empty" className="text-xs" style={{ color: 'var(--text-tertiary)' }}>
          今日汇报尚未生成（20:30 自动生成）
        </p>
      )}
      {state === 'error' && (
        <p data-testid="daily-brief-load-error" className="text-xs" style={{ color: 'var(--status-error-default)' }}>
          日报加载失败（数据未取到，与「尚未生成」不同）
        </p>
      )}
      {state === 'ok' && brief && (
        <div className="rounded border p-3" style={{ borderColor: 'var(--border-default)' }}>
          <div className="mb-2 flex flex-wrap items-center gap-2 text-xs">
            <span data-testid="daily-brief-date">{brief.brief_date}</span>
            <StatusBadge
              status={brief.status === 'ok' ? 'active' : 'failed'}
              label={brief.status === 'ok' ? '已生成' : '生成失败'}
            />
            <span data-testid="daily-brief-model" style={{ color: 'var(--text-tertiary)' }}>
              {brief.model ?? '模型未记录'}
            </span>
          </div>
          {brief.status !== 'ok' && (
            <p
              data-testid="daily-brief-failure"
              className="mb-2 text-xs"
              style={{ color: 'var(--status-error-default)' }}
            >
              生成失败：{brief.error ?? '未知错误'}
            </p>
          )}
          <div
            data-testid="daily-brief-markdown"
            className="text-sm leading-relaxed"
            style={{ color: 'var(--text-default)' }}
          >
            <ReactMarkdown remarkPlugins={[remarkGfm]}>{brief.markdown}</ReactMarkdown>
          </div>
        </div>
      )}
    </section>
  )
}

/** 选股批次历史表（日期倒序；各层计数/池数/错误逐字） */
function BatchHistoryTable({ rows }: { rows: ScreeningBatch[] }) {
  if (rows.length === 0) {
    return (
      <p data-testid="ops-batches-empty" className="text-xs" style={{ color: 'var(--text-tertiary)' }}>
        暂无选股批次历史
      </p>
    )
  }
  return (
    <div className="overflow-x-auto">
      <table data-testid="ops-batches-table" className="w-full text-xs">
        <thead>
          <tr style={{ color: 'var(--text-tertiary)' }}>
            <th className="px-2 py-1.5 text-left font-normal">日期</th>
            <th className="px-2 py-1.5 text-left font-normal">状态</th>
            <th className="px-2 py-1.5 text-right font-normal">L1 通过</th>
            <th className="px-2 py-1.5 text-right font-normal">L2 入榜</th>
            <th className="px-2 py-1.5 text-right font-normal">L3 保留</th>
            <th className="px-2 py-1.5 text-right font-normal">池数</th>
            <th className="px-2 py-1.5 text-left font-normal">错误</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => {
            // 未知状态：灰徽章 + 库内原值逐字（不把未知读成「失败」）
            const badge = BATCH_BADGE[row.status] ?? { status: 'retired' as StatusKey, label: row.status }
            return (
              <tr
                key={row.trade_date}
                data-testid={`ops-batch-row-${row.trade_date}`}
                className="border-t"
                style={{ borderColor: 'var(--border)', color: 'var(--text-secondary)' }}
              >
                <td className="px-2 py-1.5 whitespace-nowrap">{row.trade_date}</td>
                <td className="px-2 py-1.5">
                  <StatusBadge status={badge.status} label={badge.label} />
                </td>
                <td className="px-2 py-1.5 text-right">{row.l1_passed}</td>
                <td className="px-2 py-1.5 text-right">{row.l2_top}</td>
                <td className="px-2 py-1.5 text-right">{row.l3_keep}</td>
                <td className="px-2 py-1.5 text-right">{row.pool_size}</td>
                {/* 失败原因逐字（不改写不归类）；成功行无错误 → 占位「—」 */}
                <td
                  data-testid={`ops-batch-error-${row.trade_date}`}
                  className="px-2 py-1.5 break-all"
                  style={{ color: row.error ? 'var(--status-error-default)' : 'var(--text-tertiary)' }}
                >
                  {row.error ?? '—'}
                </td>
              </tr>
            )
          })}
        </tbody>
      </table>
    </div>
  )
}

export function DailyOpsPage({ onBack, onOpenEvalOps }: { onBack: () => void; onOpenEvalOps: () => void }) {
  // jobs === null = 加载中；loadFailed = 取数失败（与「今日无排程任务」空态严格区分）
  const [jobs, setJobs] = useState<OpsJobStatus[] | null>(null)
  const [batches, setBatches] = useState<ScreeningBatch[]>([])
  const [batchesFailed, setBatchesFailed] = useState(false)
  const [loadFailed, setLoadFailed] = useState(false)
  const [degraded, setDegraded] = useState<string | null>(null)
  const [schedulerRunning, setSchedulerRunning] = useState(true)
  const [runState, dispatchRun] = useReducer(opsRunReducer, undefined, initialOpsRunState)
  const pendingJobId = opsRunPendingJobId(runState)
  const [brief, setBrief] = useState<DailyBriefRow | null>(null)
  const [briefState, setBriefState] = useState<BriefState>('loading')

  const load = useCallback(async () => {
    setLoadFailed(false)
    try {
      const [body, batchRows] = await Promise.all([
        fetchOpsJobs(),
        fetchScreeningBatches(BATCH_HISTORY_LIMIT),
      ])
      if (body === null) throw new Error('ops jobs load failed')
      setJobs(body.jobs ?? [])
      // 降级载荷（读运行历史/配置失败）带顶层 error：必须披露，否则「库读失败」与
      // 「从未跑过」在界面上不可分（types.ts OpsJobsResponse 契约）
      setDegraded(body.error ?? null)
      setSchedulerRunning(body.scheduler_running !== false)
      // 批次历史通道独立：失败只让该区块如实报错，不拖垮时间线；也不得把它
      // 读成「暂无历史」（缺失败与真空集在界面上必须可分）
      if (batchRows !== null) {
        setBatches(batchRows)
        setBatchesFailed(false)
      } else {
        setBatches([])
        setBatchesFailed(true)
      }
      // 每日汇报独立取数：404=尚未生成（空态）、非 2xx=取数失败、200=渲染；
      // 失败不得拖垮时间线，也不得把失败读成「尚未生成」。
      const briefResult = await fetchDailyBriefLatest()
      if (briefResult.state === 'ok') {
        setBrief(briefResult.brief)
        setBriefState('ok')
      } else {
        setBrief(null)
        setBriefState(briefResult.state)
      }
    } catch {
      setLoadFailed(true)
    }
  }, [])

  useEffect(() => {
    void load()
  }, [load])

  const rerun = useCallback(
    async (jobId: string) => {
      dispatchRun({ type: 'start', jobId })
      const result = await triggerOpsJobRun(jobId)
      // 无论 2xx / 409 / 500 都刷新：补跑（含失败尝试）会落新运行行；
      // 网络错误时请求未到达，无需刷新。不刷新会让「最近运行」停留在旧读数。
      if (result.kind !== 'network_error') await load()
      if (result.kind === 'ok') {
        dispatchRun({ type: 'completed' })
      } else if (result.kind === 'refused') {
        dispatchRun({ type: 'refused', status: result.status, detail: result.detail })
      } else {
        dispatchRun({ type: 'network_error' })
      }
    },
    [load]
  )

  const now = new Date()
  // 排程时刻升序（数据驱动；同刻按载荷原始顺序稳定），不硬编码任务清单
  const timeline = (jobs ?? [])
    .map((job, index) => ({ job, index, state: describeJob(job, now) }))
    .sort((a, b) => scheduleMinutes(a.job) - scheduleMinutes(b.job) || a.index - b.index)

  const shellBatches: ShellBatch[] = timeline.map(({ job, state }) => {
    const notice = opsRunNotice(runState, job.job_id)
    return {
      id: job.job_id,
      title: (
        <span data-testid={`ops-job-title-${job.job_id}`}>
          {scheduleText(job.schedule)} · {job.label}
        </span>
      ),
      subtitle: (
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
          <span data-testid={`ops-job-summary-${job.job_id}`}>{state.summary}</span>
          {state.error && (
            <span data-testid={`ops-job-error-${job.job_id}`} className="break-all" style={{ color: 'var(--status-error-default)' }}>
              {state.error}
            </span>
          )}
          <Button
            size="sm"
            variant="outline"
            data-testid={`ops-job-run-${job.job_id}`}
            disabled={pendingJobId !== null}
            onClick={() => void rerun(job.job_id)}
          >
            {pendingJobId === job.job_id ? '补跑中…' : '补跑'}
          </Button>
          {notice && (
            <span data-testid={`ops-job-notice-${job.job_id}`} style={{ color: 'var(--status-warning-default)' }}>
              {notice}
            </span>
          )}
        </div>
      ),
      status: state.badge.status,
      statusLabel: state.badge.label,
      steps: [],
    }
  })

  return (
    <div data-testid="daily-ops-page" className="flex h-full flex-col overflow-y-auto">
      <header className="flex items-center gap-3 px-4 py-3">
        <Button variant="ghost" size="sm" onClick={onBack} data-testid="ops-back">
          <i className="fas fa-arrow-left mr-1"></i>返回
        </Button>
        <h1 className="text-sm font-medium" style={{ color: 'var(--text-default)' }}>
          日批运维
        </h1>
        <span className="text-xs" style={{ color: 'var(--text-tertiary)' }}>
          当日各批状态一目了然；配置类操作见评估运维
        </span>
        <div className="flex-1" />
        {/* 全量控制台（cohort / 回测 / 健康检查 / 预登记）跳转：本页只读聚合 + 补跑 */}
        <Button variant="outline" size="sm" data-testid="ops-open-eval-ops" onClick={onOpenEvalOps}>
          评估运维
        </Button>
      </header>

      {schedulerRunning === false && !loadFailed && (
        <p data-testid="ops-scheduler-note" className="px-4 pb-2 text-xs" style={{ color: 'var(--status-warning-default)' }}>
          调度器未运行（TESTING 或显式禁用）：定时触发不会执行，任务可手动补跑。
        </p>
      )}
      {degraded && (
        <p data-testid="ops-degraded-note" className="px-4 pb-2 text-xs" style={{ color: 'var(--status-warning-default)' }}>
          状态读数不完整（降级披露）：{degraded}
        </p>
      )}

      {loadFailed ? (
        <div data-testid="ops-load-error" className="flex flex-col items-center gap-3 py-16">
          <i className="fas fa-triangle-exclamation text-2xl" style={{ color: 'var(--status-error-default)' }}></i>
          <p className="text-sm" style={{ color: 'var(--text-secondary)' }}>
            日批状态加载失败（与「今日无排程任务」不同：数据未取到）
          </p>
          <Button size="sm" onClick={() => void load()} data-testid="ops-retry">
            重试
          </Button>
        </div>
      ) : (
        <>
          <DailyBriefCard brief={brief} state={briefState} />
          <FmReviewCard />
          <PageShellD
            batches={shellBatches}
            loading={jobs === null}
            emptyMessage="今日无排程任务"
            emptyIcon="fa-list-check"
          />
          <section className="px-4 pb-6">
            <h2 className="mb-2 text-sm font-medium" style={{ color: 'var(--text-default)' }}>
              选股批次历史（近 {BATCH_HISTORY_LIMIT} 批次）
            </h2>
            {batchesFailed ? (
              <p data-testid="ops-batches-error" className="text-xs" style={{ color: 'var(--status-error-default)' }}>
                批次历史加载失败（数据未取到，与「暂无历史」不同）
              </p>
            ) : (
              <BatchHistoryTable rows={batches} />
            )}
          </section>
        </>
      )}
    </div>
  )
}
