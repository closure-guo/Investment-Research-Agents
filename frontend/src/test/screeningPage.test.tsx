import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import App from '../App'
import { ScreeningPage } from '../pages/screening/ScreeningPage'
import type { ScreeningPoolResponse, ScreeningQueueEntry } from '../types'

/**
 * 选股页单测（add-screening-pipeline T4；S5 + spec frontend delta）。
 *
 * - 表格列齐（标的/综合分/连续在榜天数/L3 verdict+reason/批次日期）；
 * - 综合分 hover → 浮层（testid screening-contribs-tooltip）按 |contribution| 降序；
 * - 批次 stale → 横幅（testid screening-batch-stale-banner）标注最近成功批次日期；
 * - 空态；「对精选池跑深度分析」→ POST /api/screening/analyze → 排队徽标
 *   （testid screening-queue-badge-{symbol}）+ 移除原因展示 + 2s 轮询刷新徽标；
 * - 路由：/screening 直达与侧边栏入口（App 壳层）。
 *
 * fetch 全 mock（页面契约层单测；真实页面行为由 E2E 门禁覆盖）。
 */

const BATCH_DATE = '2026-10-13'

function poolBody(overrides: Partial<ScreeningPoolResponse> = {}): ScreeningPoolResponse {
  return {
    batch_date: BATCH_DATE,
    batch_status: 'ok',
    stale: false,
    selection_mode: 'factor',
    notice: null,
    factor_signal: {
      selection_mode: 'factor',
      reason: '全部 active 因子 IC 样本达标',
      min_samples: 10,
      expected_factor_mode_date: null,
      factors: [],
    },
    pool: [
      {
        symbol: '600519',
        stock_name: '贵州茅台',
        composite_score: 1.823,
        rank: 1,
        consecutive_days: 5,
        l3_verdict: 'keep',
        l3_reason: '无重大风险事件',
        factor_contribs: [
          { factor_id: 7, zscore: 0.4, weight: 0.5, contribution: 0.11 },
          { factor_id: 3, zscore: -1.2, weight: 0.6, contribution: -0.83 },
          { factor_id: 11, zscore: 0.9, weight: 0.4, contribution: 0.42 },
        ],
      },
      {
        symbol: '000001',
        stock_name: null,
        composite_score: 1.204,
        rank: 2,
        consecutive_days: 3,
        l3_verdict: 'keep',
        l3_reason: '无风险事件',
        factor_contribs: [{ factor_id: 5, zscore: 0.2, weight: 0.3, contribution: 0.2 }],
      },
    ],
    // 小票通道门禁与建议执行约束（add-microcap-pool-ui）：main 档为 null
    frontier_gate: null,
    exec_constraints: null,
    queue: [],
    ...overrides,
  }
}

function queueEntry(symbol: string, state: string): ScreeningQueueEntry {
  return { symbol, session_id: `${symbol}-s`, state }
}

// 小市值档响应体（add-microcap-pool-ui）：观察态门禁 + 建议执行约束
function microcapBody(overrides: Partial<ScreeningPoolResponse> = {}): ScreeningPoolResponse {
  return {
    ...poolBody(),
    batch_date: '2026-10-16',
    pool: [
      {
        symbol: '300001',
        stock_name: '特锐德',
        composite_score: 0.98,
        rank: 1,
        consecutive_days: 4,
        l3_verdict: 'keep',
        l3_reason: '无风险事件',
        factor_contribs: [],
      },
    ],
    frontier_gate: 'observation_only:missing=regime_data',
    exec_constraints: { suggested_single_cap: 0.05, slippage_tier_bump: 1 },
    queue: [],
    ...overrides,
  }
}

function mockFetch(
  opts: {
    pool?: ScreeningPoolResponse[]
    /** 分析触发后的 pool 响应闸：Promise 未 resolve 前轮询响应不返回（测轮询时序用） */
    poolGateAfterAnalyze?: Promise<void>
    microPool?: ScreeningPoolResponse[]
    analyze?: unknown
    analyzeStatus?: number
    forward?: unknown
  } = {}
) {
  const respond = (body: unknown, status = 200) =>
    Promise.resolve(
      new Response(JSON.stringify(body), {
        status,
        headers: { 'Content-Type': 'application/json' },
      })
    )
  const poolBodies = opts.pool ?? [poolBody()]
  const microPoolBodies = opts.microPool ?? []
  let poolCalls = 0
  let microCalls = 0
  let analyzeCalled = false
  const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === 'string' ? input : input.toString()
    if (url.startsWith('/api/screening/pool') && (!init || !init.method || init.method === 'GET')) {
      if (url.includes('pool=microcap')) {
        const body = microPoolBodies[Math.min(microCalls, Math.max(microPoolBodies.length - 1, 0))]
        microCalls += 1
        return respond(body ?? { ...poolBody(), batch_date: null, pool: [], frontier_gate: null, exec_constraints: null })
      }
      const body = poolBodies[Math.min(poolCalls, poolBodies.length - 1)]
      poolCalls += 1
      const gate = analyzeCalled ? opts.poolGateAfterAnalyze : undefined
      return gate ? gate.then(() => respond(body)) : respond(body)
    }
    if (url === '/api/screening/analyze') {
      analyzeCalled = true
      return respond(opts.analyze ?? { started: [], queued: [], removed: [] }, opts.analyzeStatus ?? 200)
    }
    if (url.startsWith('/api/screening/forward-scorecard')) {
      return respond(
        opts.forward ?? {
          pool: 'main',
          horizon: 1,
          series: [],
          summary: {
            n: 0,
            start: null,
            end: null,
            insufficient: true,
            mean_top_minus_random: null,
            mean_top_minus_universe: null,
            mean_rank_ic: null,
            win_rate_top_minus_random: null,
            t_top_minus_random: null,
          },
          caveats: [],
        }
      )
    }
    if (url === '/api/sessions') return respond({ sessions: [] })
    // 选股页内嵌卡片的真实最小载荷：缺省 {} 会让温度计/事件观察进入错误态
    if (url.startsWith('/api/events/watchlist')) return respond({ items: [] })
    if (url === '/api/regime') return respond({ available: false, reason: 'missing' })
    if (url === '/api/snapshot/status') {
      return respond({ latest_date: null, stale: false, message: null, last_error: null, last_error_date: null })
    }
    return respond({})
  })
  vi.stubGlobal('fetch', fetchMock)
  return fetchMock
}

describe('降级模式披露（add-screening-empty-library-fallback）', () => {
  beforeEach(() => {
    localStorage.clear()
    vi.spyOn(window, 'scrollTo').mockImplementation(() => {})
  })
  afterEach(() => {
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
    window.history.pushState({}, '', '/')
  })

  it('fallback 批次 → 降级横幅（含「非因子信号」）+ 列标题/数值口径切换', async () => {
    const fallbackPool = [
      {
        symbol: '600519',
        stock_name: null,
        composite_score: 102000000, // 1.02 亿元（降级模式下 score = 近 20 日日均成交额）
        rank: 1,
        consecutive_days: 5,
        l3_verdict: 'keep',
        l3_reason: '无重大风险事件',
        factor_contribs: [],
      },
    ]
    mockFetch({
      pool: [
        poolBody({
          selection_mode: 'fallback',
          notice: '因子库无可打分因子：本次为降级模式，按近 20 日日均成交额排序（非因子信号）',
          pool: fallbackPool,
        }),
      ],
    })
    render(<ScreeningPage onBack={() => {}} />)

    const banner = await screen.findByTestId('screening-fallback-banner')
    expect(banner.textContent).toContain('非因子信号')

    const table = await screen.findByTestId('screening-pool-table')
    within(table).getByText('近 20 日日均成交额（亿元）')
    expect(within(table).queryByText('综合分')).toBeNull()
    within(screen.getByTestId('screening-row-600519')).getByText('1.02')
  })

  it('factor 批次 → 无降级横幅（回归钉死）', async () => {
    mockFetch()
    render(<ScreeningPage onBack={() => {}} />)

    await screen.findByTestId('screening-pool-table')
    expect(screen.queryByTestId('screening-fallback-banner')).toBeNull()
    screen.getByText('综合分')
  })
})

describe('选股页（add-screening-pipeline T4）', () => {
  beforeEach(() => {
    localStorage.clear()
    vi.spyOn(window, 'scrollTo').mockImplementation(() => {})
  })
  afterEach(() => {
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
    window.history.pushState({}, '', '/')
  })

  it('表格渲染池行：列齐 + 批次日期 + L3 理由 + 连续在榜天数', async () => {
    mockFetch()
    render(<ScreeningPage onBack={() => {}} />)

    const table = await screen.findByTestId('screening-pool-table')
    within(table).getByText('标的')
    within(table).getByText('股票名称')
    within(table).getByText('综合分')
    within(table).getByText('连续在榜天数')
    within(table).getByText('L3 判定')
    within(table).getByText('批次日期')

    const row = within(screen.getByTestId('screening-row-600519'))
    row.getByText('600519')
    row.getByText('1.823')
    row.getByText('5')
    row.getByText('无重大风险事件')
    row.getByText(BATCH_DATE) // 批次日期列
  })

  it('股票名称列：有名称展示名称，缺名（null/空串）退化 —（add-pool-stock-name-display）', async () => {
    mockFetch()
    render(<ScreeningPage onBack={() => {}} />)

    await screen.findByTestId('screening-pool-table')
    // 名称列与代码列并存（名称不替代代码）
    within(screen.getByTestId('screening-row-600519')).getByText('600519')
    within(screen.getByTestId('screening-stock-name-600519')).getByText('贵州茅台')
    // null → —
    within(screen.getByTestId('screening-stock-name-000001')).getByText('—')
  })

  it('hover 综合分 → 浮层按 |contribution| 降序展示 factor_contribs', async () => {
    mockFetch()
    render(<ScreeningPage onBack={() => {}} />)
    await screen.findByTestId('screening-pool-table')

    expect(screen.queryByTestId('screening-contribs-tooltip')).toBeNull() // 未 hover 不渲染

    fireEvent.mouseEnter(screen.getByTestId('screening-score-600519'))
    const tooltip = await screen.findByTestId('screening-contribs-tooltip')

    // |−0.83| > |0.42| > |0.11| → 3 → 11 → 7
    const items = within(tooltip).getAllByTestId(/^screening-contrib-/)
    expect(items.map(node => node.getAttribute('data-testid'))).toEqual([
      'screening-contrib-3',
      'screening-contrib-11',
      'screening-contrib-7',
    ])
    expect(tooltip.textContent).toContain('因子 3')
    expect(tooltip.textContent).toContain('-0.8300')
    expect(tooltip.textContent).toContain('0.4200')

    fireEvent.mouseLeave(screen.getByTestId('screening-score-600519'))
    await waitFor(() => expect(screen.queryByTestId('screening-contribs-tooltip')).toBeNull())
  })

  it('精选池置顶：池卡片先于温度计/事件观察，且带标题与数量', async () => {
    mockFetch()
    render(<ScreeningPage onBack={() => {}} />)

    const card = await screen.findByTestId('screening-pool-card')
    expect(card.textContent).toContain('精选池')
    expect(screen.getByTestId('screening-pool-count').textContent).toContain('2')
    expect(card.textContent).toContain(BATCH_DATE)

    const regime = await screen.findByTestId('market-regime-card')
    const events = await screen.findByTestId('event-watchlist-card')
    // 页面主体优先：池卡片在上下文卡片之前（DOCUMENT_POSITION_FOLLOWING = 参数节点在后）
    const precedes = (first: HTMLElement, second: HTMLElement) =>
      Boolean(first.compareDocumentPosition(second) & Node.DOCUMENT_POSITION_FOLLOWING)
    expect(precedes(card, regime)).toBe(true)
    expect(precedes(card, events)).toBe(true)
  })

  it('批次 stale → 横幅标注最近成功批次日期', async () => {
    mockFetch({
      pool: [poolBody({ batch_date: '2026-10-09', batch_status: 'failed', stale: true })],
    })
    render(<ScreeningPage onBack={() => {}} />)

    const banner = await screen.findByTestId('screening-batch-stale-banner')
    expect(banner.textContent).toContain('2026-10-09')
    expect(banner.textContent).toContain('选股批次失败')
    await screen.findByTestId('screening-pool-table') // 仍展示最近成功批次池
  })

  it('空态：无成功批次 → 空提示 + 分析按钮禁用', async () => {
    mockFetch({ pool: [poolBody({ batch_date: null, batch_status: null, pool: [] })] })
    render(<ScreeningPage onBack={() => {}} />)

    await screen.findByTestId('screening-empty')
    expect(screen.queryByTestId('screening-pool-table')).toBeNull()
    expect((screen.getByTestId('screening-analyze-btn') as HTMLButtonElement).disabled).toBe(true)
  })

  it('点击批量分析 → POST + 排队徽标 + 移除原因展示，并按轮询刷新徽标', async () => {
    // 轮询响应由测试闸门控制：先冻结在「分析后立即渲染的徽标」，再放行轮询验证刷新。
    // （若不放行，20ms 轮询可能抢在 findByTestId 断言前返回，造成偶发竞态）
    let releasePoll!: () => void
    const pollGate = new Promise<void>((resolve) => {
      releasePoll = resolve
    })
    const fetchMock = mockFetch({
      pool: [
        poolBody(), // 首屏
        poolBody({
          queue: [
            queueEntry('600519', 'done'), // 轮询后：600519 已完成（徽标消失）
            queueEntry('000001', 'running'),
          ],
        }),
      ],
      poolGateAfterAnalyze: pollGate,
      analyze: {
        started: [queueEntry('000001', 'running')],
        queued: [queueEntry('600519', 'queued')],
        removed: [{ symbol: '300750', reason: 'SUSPENDED', detail: '停牌' }],
      },
    })
    render(<ScreeningPage onBack={() => {}} pollIntervalMs={20} />)
    await screen.findByTestId('screening-pool-table')

    fireEvent.click(screen.getByTestId('screening-analyze-btn'))

    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith('/api/screening/analyze', expect.objectContaining({ method: 'POST' }))
    )
    // 排队/运行态徽标（三只标的：600519 排队、000001 运行、300750 移除）
    const queuedBadge = await screen.findByTestId('screening-queue-badge-600519')
    expect(queuedBadge.textContent).toContain('排队中')
    expect(screen.getByTestId('screening-queue-badge-000001').textContent).toContain('分析中')
    // 移除原因展示（symbol + reason）
    const removed = await screen.findByTestId('screening-removed-300750')
    expect(removed.textContent).toContain('300750')
    expect(removed.textContent).toContain('SUSPENDED')

    // 放行轮询响应：600519 终态后徽标消失，运行中保留
    releasePoll()
    await waitFor(() => expect(screen.queryByTestId('screening-queue-badge-600519')).toBeNull())
    expect(screen.getByTestId('screening-queue-badge-000001').textContent).toContain('分析中')
  })

  it('直达 /screening 渲染选股页（刷新保持路由语义）', async () => {
    mockFetch()
    window.history.pushState({}, '', '/screening')
    render(<App />)

    await screen.findByTestId('screening-page')
    await screen.findByTestId('screening-pool-table')
  })

  it('侧边栏入口点击进入 /screening', async () => {
    localStorage.setItem('fa_api_key', 'test-key')
    mockFetch()
    render(<App />)

    const entry = await screen.findByTestId('sidebar-screening')
    fireEvent.click(entry)

    await screen.findByTestId('screening-page')
    expect(window.location.pathname).toBe('/screening')
  })
})

describe('池档位切换与小市值披露（add-microcap-pool-ui）', () => {
  beforeEach(() => {
    localStorage.clear()
    vi.spyOn(window, 'scrollTo').mockImplementation(() => {})
  })
  afterEach(() => {
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
    window.history.pushState({}, '', '/')
  })

  it('缺省主档；切到小市值 → 观察横幅（缺失要点映射）+ 约束 + 声明 + 无分析按钮', async () => {
    const fetchMock = mockFetch({ microPool: [microcapBody()] })
    window.history.pushState({}, '', '/screening')
    render(<ScreeningPage onBack={() => {}} />)

    // 缺省主档：既有行 testid 与分析按钮在
    await waitFor(() => expect(screen.getByTestId('screening-row-600519')).toBeInTheDocument())
    expect(screen.getByTestId('screening-analyze-btn')).toBeInTheDocument()
    expect(fetchMock).toHaveBeenCalledWith('/api/screening/pool', undefined)

    fireEvent.click(screen.getByTestId('screening-tier-microcap'))

    const row = await waitFor(() => screen.findByTestId('screening-microcap-row-300001'))
    expect(row).toHaveTextContent('300001')
    expect(row).toHaveTextContent('特锐德')
    // 门禁观察横幅：缺失要点映射可读文案（regime_data → 拥挤度数据），两态不混淆
    expect(screen.getByTestId('screening-microcap-gate-observation')).toHaveTextContent('拥挤度数据')
    expect(screen.queryByTestId('screening-microcap-gate-ready')).not.toBeInTheDocument()
    // 约束（建议口径）+ 观察声明
    expect(screen.getByTestId('screening-microcap-constraints')).toHaveTextContent('单票上限 5%')
    expect(screen.getByTestId('screening-microcap-constraints')).toHaveTextContent('滑点档位提升 1 档')
    expect(screen.getByTestId('screening-microcap-observation-note')).toHaveTextContent('不向执行链产生订单')
    // v1 不提供深度分析触发
    expect(screen.queryByTestId('screening-analyze-btn')).not.toBeInTheDocument()
    // 切档请求带档位参数
    expect(fetchMock).toHaveBeenCalledWith('/api/screening/pool?pool=microcap', undefined)
  })

  it('门禁 ready → 「可执行候选」横幅，非观察态', async () => {
    mockFetch({
      microPool: [microcapBody({ frontier_gate: 'ready' })],
    })
    window.history.pushState({}, '', '/screening')
    render(<ScreeningPage onBack={() => {}} />)
    fireEvent.click(await screen.findByTestId('screening-tier-microcap'))

    const banner = await screen.findByTestId('screening-microcap-gate-ready')
    expect(banner).toHaveTextContent('可执行候选')
    expect(banner).toHaveTextContent('不自动产生订单')
    expect(screen.queryByTestId('screening-microcap-gate-observation')).not.toBeInTheDocument()
  })

  it('小市值空态（batch_date null）→ 专用空态，非报错', async () => {
    mockFetch({ microPool: [] })
    window.history.pushState({}, '', '/screening')
    render(<ScreeningPage onBack={() => {}} />)
    fireEvent.click(await screen.findByTestId('screening-tier-microcap'))

    const empty = await screen.findByTestId('screening-microcap-empty')
    expect(empty).toHaveTextContent('尚无小市值批次')
    expect(screen.queryByTestId('screening-error')).not.toBeInTheDocument()
  })

  it('切回主档：既有行 testid 与内容恢复', async () => {
    mockFetch({ microPool: [microcapBody()] })
    window.history.pushState({}, '', '/screening')
    render(<ScreeningPage onBack={() => {}} />)

    fireEvent.click(await screen.findByTestId('screening-tier-microcap'))
    await screen.findByTestId('screening-microcap-row-300001')
    fireEvent.click(screen.getByTestId('screening-tier-main'))

    const row = await screen.findByTestId('screening-row-600519')
    expect(row).toHaveTextContent('600519')
    expect(screen.getByTestId('screening-analyze-btn')).toBeInTheDocument()
    expect(screen.queryByTestId('screening-microcap-gate-observation')).not.toBeInTheDocument()
  })

  it('未知缺失要点码原样列出（不静默丢弃）', async () => {
    mockFetch({
      microPool: [microcapBody({ frontier_gate: 'observation_only:missing=whatever' })],
    })
    window.history.pushState({}, '', '/screening')
    render(<ScreeningPage onBack={() => {}} />)
    fireEvent.click(await screen.findByTestId('screening-tier-microcap'))

    const banner = await screen.findByTestId('screening-microcap-gate-observation')
    expect(banner).toHaveTextContent('whatever')
  })
})
