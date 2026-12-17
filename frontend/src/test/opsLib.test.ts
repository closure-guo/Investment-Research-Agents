import { describe, it, expect, vi, afterEach } from 'vitest'
import {
  auditRunOf,
  describeJob,
  fmtSummary,
  initialOpsRunState,
  latestRealRun,
  opsRunNotice,
  opsRunPendingJobId,
  opsRunReducer,
  requestOpsJobRun,
  runRefusalText,
  runStatusLabel,
  scheduleText,
  shortValue,
} from '../lib/ops'
import type { OpsJobStatus, OpsRun } from '../types'

function run(over: Partial<OpsRun> = {}): OpsRun {
  return {
    run_id: 1,
    job_id: 'screening_daily',
    kind: 'scheduled',
    source: 'scheduled',
    status: 'ok',
    started_at: '2026-10-14T15:40:00',
    finished_at: '2026-10-14T15:43:00',
    summary: { pool_size: 2 },
    error: null,
    ...over,
  }
}

function job(over: Partial<OpsJobStatus> = {}): OpsJobStatus {
  return {
    job_id: 'screening_daily',
    label: '选股',
    schedule: { day_of_week: 'mon-fri', hour: 15, minute: 40, timezone: 'Asia/Shanghai' },
    next_fire_time: null,
    last_run: null,
    history: [],
    ...over,
  }
}

describe('lib/ops：ops 语义纯函数归一', () => {
  it('scheduleText 保持日批/月批两种展示口径', () => {
    const daily = { day_of_week: 'mon-fri', hour: 16, minute: 0, timezone: 'Asia/Shanghai' }
    const monthly = { day_of_week: '*', day_of_month: 1, hour: 9, minute: 0, timezone: 'Asia/Shanghai' }
    expect(scheduleText(daily)).toBe('16:00')
    expect(scheduleText(monthly)).toBe('每月 1 日 09:00')
    expect(scheduleText(daily, { includeTimezone: true, includeDayOfWeek: true })).toBe(
      'mon-fri 16:00（Asia/Shanghai）'
    )
    expect(scheduleText(monthly, { includeTimezone: true, includeDayOfWeek: true })).toBe(
      '每月 1 日 09:00（Asia/Shanghai）'
    )
  })

  it('runStatusLabel 保留两页既有 skipped-disabled 文案', () => {
    expect(runStatusLabel('running')).toBe('运行中')
    expect(runStatusLabel('ok')).toBe('成功')
    expect(runStatusLabel('failed')).toBe('失败')
    expect(runStatusLabel('skipped-disabled')).toBe('跳过（开关关闭）')
    expect(runStatusLabel('skipped-disabled', 'eval')).toBe('空转（开关关闭）')
    expect(runStatusLabel('custom-status')).toBe('custom-status')
  })

  it('fmtSummary 支持 4/160 与 6/220 两个 preset 且空摘要固定文案', () => {
    const summary = { a: 1, b: 2, c: 3, d: 4, e: 5, f: 6, g: 7 }
    expect(fmtSummary(summary)).toBe('a=1 · b=2 · c=3 · d=4')
    expect(fmtSummary(summary, { maxEntries: 6, maxChars: 220 })).toBe(
      'a=1 · b=2 · c=3 · d=4 · e=5 · f=6'
    )
    expect(fmtSummary(null)).toBe('（无摘要）')
    expect(fmtSummary({})).toBe('（无摘要）')
    expect(shortValue(null)).toBe('—')
    expect(shortValue({ x: 1 })).toBe('{"x":1}')
    const long = fmtSummary({ a: 'x'.repeat(200) })
    expect(long.length).toBe(161)
    expect(long.endsWith('…')).toBe(true)
  })

  it('latestRealRun 去重、取最新、跳过 config-change 审计行', () => {
    const audit = run({ run_id: 9, kind: 'config-change', started_at: '2026-10-14T17:00:00' })
    const oldOk = run({ run_id: 8, status: 'ok', started_at: '2026-10-14T15:00:00' })
    const newerFail = run({ run_id: 7, status: 'failed', started_at: '2026-10-14T16:00:00', error: 'x' })
    const out = latestRealRun({ last_run: audit, history: [audit, oldOk, newerFail, oldOk] })
    expect(out?.run_id).toBe(7)
    expect(auditRunOf({ last_run: audit })).toBe(audit)
    expect(auditRunOf({ last_run: oldOk })).toBeNull()
  })

  it('runRefusalText 覆盖 409 两种业务语义与 404', () => {
    expect(runRefusalText(409, 'already_running')).toContain('该任务已在运行')
    expect(runRefusalText(409, 'cohort_disabled')).toContain('cohort 开关未开启')
    expect(runRefusalText(404, 'missing')).toBe('未知任务')
    expect(runRefusalText(500, 'run_failed（run_id=7）')).toBe('run_failed（run_id=7）')
  })

  it('describeJob 五态与今日漏跑/未到排程日语义不变', () => {
    const now = new Date(2026, 9, 14, 16, 0, 0)
    const ok = describeJob(job({ last_run: run() }), now)
    expect(ok.badge).toEqual({ status: 'active', label: '成功' })
    expect(ok.summary).toContain('成功')
    expect(ok.summary).toContain('2026-10-14T15:43:00')

    const missed = describeJob(
      job({ missed_today: true, last_run: run({ started_at: '2026-10-13T15:40:00' }) }),
      now
    )
    expect(missed.badge).toEqual({ status: 'degraded', label: '今日漏跑' })
    expect(missed.summary).toContain('今日漏跑')

    const future = describeJob(job({ schedule: { day_of_week: 'mon-fri', hour: 18, minute: 0, timezone: 'Asia/Shanghai' } }), now)
    expect(future.badge).toEqual({ status: 'retired', label: '未跑' })
    expect(future.summary).toContain('尚未到排程时刻')
  })
})

describe('opsRunReducer：补跑状态机', () => {
  it('start → accepted → completed：pending 清除→polling→idle，写成功 notice', () => {
    let state = initialOpsRunState()
    expect(opsRunPendingJobId(state)).toBeNull()

    state = opsRunReducer(state, { type: 'start', jobId: 'integrity_check' })
    expect(opsRunPendingJobId(state)).toBe('integrity_check')
    expect(state.phase).toBe('pending')
    expect(opsRunNotice(state, 'integrity_check')).toBeNull()

    state = opsRunReducer(state, { type: 'accepted' })
    expect(state.phase).toBe('polling')
    expect(opsRunPendingJobId(state)).toBe('integrity_check')

    state = opsRunReducer(state, { type: 'completed' })
    expect(state.phase).toBe('idle')
    expect(opsRunPendingJobId(state)).toBeNull()
    expect(opsRunNotice(state, 'integrity_check')).toBe('补跑完成，运行历史已刷新')
  })

  it('refused 与 network_error 各自落 note；start 其他任务保留旧 note；start 同任务清旧 note', () => {
    let state = initialOpsRunState()
    state = opsRunReducer(state, { type: 'start', jobId: 'cohort_batch' })
    state = opsRunReducer(state, { type: 'refused', status: 409, detail: 'cohort_disabled' })
    expect(state.phase).toBe('idle')
    expect(opsRunNotice(state, 'cohort_batch')).toBe('cohort 开关未开启，手动跑批被拒绝（零 LLM 调用）')

    state = opsRunReducer(state, { type: 'start', jobId: 'screening_daily' })
    expect(opsRunNotice(state, 'cohort_batch')).toBe('cohort 开关未开启，手动跑批被拒绝（零 LLM 调用）')
    state = opsRunReducer(state, { type: 'network_error' })
    expect(opsRunNotice(state, 'screening_daily')).toBe('补跑请求失败（网络错误）')

    state = opsRunReducer(state, { type: 'start', jobId: 'screening_daily' })
    expect(opsRunNotice(state, 'screening_daily')).toBeNull()
  })

  it('无 active 任务时迟到事件不改变状态', () => {
    const initial = initialOpsRunState()
    expect(opsRunReducer(initial, { type: 'accepted' })).toBe(initial)
    expect(opsRunReducer(initial, { type: 'completed' })).toBe(initial)
    expect(opsRunReducer(initial, { type: 'refused', status: 409, detail: 'x' })).toBe(initial)
    expect(opsRunReducer(initial, { type: 'network_error' })).toBe(initial)
  })
})

describe('requestOpsJobRun：POST 派发结果判别', () => {
  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('2xx → ok，URL/方法与既有契约一致', async () => {
    const fetchMock = vi.fn(() => Promise.resolve(new Response(JSON.stringify({ run_id: 9 }), { status: 202 })))
    vi.stubGlobal('fetch', fetchMock)
    await expect(requestOpsJobRun('screening_daily')).resolves.toEqual({ kind: 'ok' })
    expect(fetchMock).toHaveBeenCalledWith(
      '/api/v1/ops/jobs/screening_daily/run',
      expect.objectContaining({ method: 'POST' })
    )
  })

  it('409 → refused 携带 status/detail；非 JSON 错误 fallback HTTP <status>', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(() => Promise.resolve(new Response(JSON.stringify({ detail: 'already_running' }), { status: 409 })))
    )
    await expect(requestOpsJobRun('cohort_batch')).resolves.toEqual({
      kind: 'refused',
      status: 409,
      detail: 'already_running',
    })

    vi.stubGlobal('fetch', vi.fn(() => Promise.resolve(new Response('bad', { status: 502 }))))
    await expect(requestOpsJobRun('x')).resolves.toEqual({
      kind: 'refused',
      status: 502,
      detail: 'HTTP 502',
    })
  })

  it('网络异常 → network_error（不抛出）', async () => {
    vi.stubGlobal('fetch', vi.fn(() => Promise.reject(new TypeError('Failed to fetch'))))
    await expect(requestOpsJobRun('x')).resolves.toEqual({ kind: 'network_error' })
  })
})

describe('lib/ops 读路径 fetchers / detailText / triggerOpsJobRun', () => {
  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('fetchOpsJobs / fetchScreeningBatches 成功解析、失败返回 null', async () => {
    const { fetchOpsJobs, fetchScreeningBatches } = await import('../lib/ops')
    vi.stubGlobal(
      'fetch',
      vi.fn(() =>
        Promise.resolve(new Response(JSON.stringify({ jobs: [], cohort: null }), { status: 200 }))
      )
    )
    await expect(fetchOpsJobs()).resolves.toMatchObject({ jobs: [] })
    vi.stubGlobal('fetch', vi.fn(() => Promise.resolve(new Response('bad', { status: 500 }))))
    await expect(fetchOpsJobs()).resolves.toBeNull()
    await expect(fetchScreeningBatches(20)).resolves.toBeNull()
  })

  it('fetchDailyBriefLatest 区分 404 未生成与非 2xx 取数失败', async () => {
    const { fetchDailyBriefLatest } = await import('../lib/ops')
    vi.stubGlobal('fetch', vi.fn(() => Promise.resolve(new Response('', { status: 404 }))))
    await expect(fetchDailyBriefLatest()).resolves.toEqual({ state: 'missing' })
    vi.stubGlobal('fetch', vi.fn(() => Promise.resolve(new Response('', { status: 500 }))))
    await expect(fetchDailyBriefLatest()).resolves.toEqual({ state: 'error' })
    vi.stubGlobal(
      'fetch',
      vi.fn(() =>
        Promise.resolve(
          new Response(JSON.stringify({ brief_date: '2026-12-17', status: 'ok', markdown: 'x' }))
        )
      )
    )
    await expect(fetchDailyBriefLatest()).resolves.toMatchObject({ state: 'ok' })
  })

  it('detailText fallback 与 triggerOpsJobRun 判别结果', async () => {
    const { detailText, triggerOpsJobRun } = await import('../lib/ops')
    expect(await detailText(new Response('bad', { status: 502 }))).toBe('HTTP 502')
    vi.stubGlobal(
      'fetch',
      vi.fn(() => Promise.resolve(new Response(JSON.stringify({ detail: 'already_running' }), { status: 409 })))
    )
    await expect(triggerOpsJobRun('screening_daily')).resolves.toEqual({
      kind: 'refused',
      status: 409,
      detail: 'already_running',
    })
  })
})
