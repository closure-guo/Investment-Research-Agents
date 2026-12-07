import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen } from '@testing-library/react'
import { TrackRecordPage } from '../pages/trackRecord/TrackRecordPage'

// update-track-record-executable-caliber：可落袋口径（只做多）面板 + 三口径拆分
// + 方向分拆胜率。fetch 全量 mock（同 paperCurve.test.tsx 既有先例）；
// ECharts 需 canvas，jsdom 不支持 → stub 并捕获 option。

vi.mock('sonner', () => ({
  toast: { error: vi.fn(), success: vi.fn() },
  Toaster: () => null,
}))

const capturedOptions: unknown[] = []
vi.mock('echarts-for-react', () => ({
  default: (props: { option: unknown }) => {
    capturedOptions.push(props.option)
    return <div data-testid="mock-chart" />
  },
}))

const EXECUTABLE = {
  series: [
    { date: '2026-11-12', agent_nav: 1.0 },
    { date: '2026-12-04', agent_nav: 0.8972 },
  ],
  first_date: '2026-11-12',
  last_date: '2026-12-04',
  trading_days: 17,
  period_return_pct: -10.28,
  sufficient_for_metrics: false,
  note: '只做多可执行口径：仅 long 观点（回避/看空不产生仓位），基期为首盯市日',
}

const GAP_SPLIT = {
  window_start: '2026-11-12',
  window_end: '2026-12-04',
  series: [
    { date: '2026-11-12', virtual_equity: 1.0, long_only_equity: 1.0, paper_equity: 1.0 },
    { date: '2026-12-04', virtual_equity: 1.0609, long_only_equity: 0.8972, paper_equity: 0.9606 },
  ],
  virtual_pct: 6.09,
  long_only_pct: -10.28,
  paper_pct: -3.94,
  caliber_gap_pct: 16.4,
  execution_gap_pct: 6.3,
  total_gap_pct: 10.0,
  note: '口径差 = 多空记分卡 − 只做多（看空不可执行）；真实执行差 = 仿真成交 − 只做多',
}

const PAPER = {
  series: [
    { date: '2026-11-12', virtual_equity: 1.0, paper_equity: 1.0 },
    { date: '2026-12-04', virtual_equity: 1.0609, paper_equity: 0.9606 },
  ],
  loss_pct: 10.0,
  base_date: '2026-11-12',
  note: '同一批决策同一基准期；记分卡与仿真成交的差值为总差（含看空不可执行的口径差）',
  gap_split: GAP_SPLIT,
}

const CURVE = [
  { date: '2026-11-12', agent_nav: 1.0, benchmark_nav: 1.0 },
  { date: '2026-12-04', agent_nav: 1.0609, benchmark_nav: 1.02 },
]

const WIN_RATE_BY_DIRECTION = {
  long: { wins: 0, losses: 1, settled: 1, win_rate: null, avg_excess: null },
  short: { wins: 42, losses: 13, settled: 55, win_rate: 0.7636, avg_excess: null },
}

function overview(extra: Record<string, unknown>) {
  return {
    total: 56, open: 0, settled: 56, win_rate: 0.75, avg_excess: 0.01,
    status_counts: {}, source_type: 'live', insufficient_sample: false,
    as_of: '2026-12-04', disclaimer: '历史业绩不代表未来表现',
    portfolio: { available: true, annual_return: 0.1086, volatility: 0.1796,
      sharpe: 0.598, max_drawdown: 0.05, risk_score: 4, risk_label: '中',
      as_of: '2026-12-04', beta: -0.557, jensen_alpha: -0.284,
      caliber: 'long_short_scorecard', caliber_label: '多空判断力记分卡', includes_short: true },
    win_rate_by_direction: WIN_RATE_BY_DIRECTION,
    ...extra,
  }
}

function mockFetch(extra: Record<string, unknown>) {
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
    const url = typeof input === 'string' ? input : input.toString()
    const json = (body: unknown) => Promise.resolve(new Response(JSON.stringify(body), { status: 200 }))
    if (url.includes('/api/v1/track-record/overview')) return json(overview(extra))
    if (url.includes('/api/v1/track-record/equity-curve')) {
      return json({ points: CURVE, as_of: '2026-12-04', disclaimer: 'x' })
    }
    if (url.includes('/api/v1/track-record/segments')) return json({ dimensions: [], as_of: 'x', disclaimer: 'x' })
    if (url.includes('/api/v1/track-record/current')) return json({ current: [], total: 0, as_of: 'x', disclaimer: 'x' })
    if (url.includes('/api/v1/track-record/predictions')) {
      return json({ predictions: [], page: 1, page_size: 50, total: 0, as_of: 'x', disclaimer: 'x' })
    }
    if (url.includes('/api/v1/track-record/index-compare')) {
      return json({ span: 'all', window: { start: 'x', end: 'x' }, agent_return: null, indices: [], as_of: 'x', disclaimer: 'x' })
    }
    return Promise.resolve(new Response('', { status: 404 }))
  }))
}

function splitChartOption() {
  return capturedOptions.find(opt => {
    const series = (opt as { series?: Array<{ name: string }> }).series ?? []
    return series.some(s => s.name === '只做多可执行')
  }) as { series: Array<{ name: string; data?: Array<number | null> }> } | undefined
}

describe('可落袋口径与三口径拆分（update-track-record-executable-caliber）', () => {
  beforeEach(() => {
    capturedOptions.length = 0
    localStorage.clear()
    vi.spyOn(window, 'scrollTo').mockImplementation(() => {})
  })
  afterEach(() => {
    localStorage.clear()
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
  })

  it('只做多头条 + 样本不足标注 + 拆分三数 + 三线图 + 方向胜率', async () => {
    mockFetch({ executable: EXECUTABLE, paper: PAPER })
    render(<TrackRecordPage onBack={vi.fn()} />)
    await screen.findByTestId('track-record-executable')

    // 只做多头条：区间收益与样本窗口如实披露
    expect(screen.getByTestId('executable-return')).toHaveTextContent('-10.28%')
    expect(screen.getByTestId('executable-sample-caveat')).toHaveTextContent(
      '样本 17 个交易日（<30），不做年化推论',
    )

    // 拆分读数（后端已算好，前端只展示）
    expect(screen.getByTestId('caliber-gap')).toHaveTextContent('+16.4pp')
    expect(screen.getByTestId('execution-gap')).toHaveTextContent('+6.3pp')
    expect(screen.getByTestId('total-gap')).toHaveTextContent('+10.0pp')

    // 三线图：只做多 / 记分卡 / 仿真
    const opt = splitChartOption()
    expect(opt).toBeDefined()
    expect(opt!.series.map(s => s.name)).toEqual(['只做多可执行', '多空判断力记分卡', '仿真成交'])
    expect(opt!.series[1].data).toEqual([1.0, 1.0609])

    // 方向分拆胜率：看多样本不足、看空 42/55
    const byDir = screen.getByTestId('win-rate-by-direction')
    expect(byDir).toHaveTextContent('看多 0/1（样本不足）')
    expect(byDir).toHaveTextContent('看空 42/55（76.4%）')

    // 组合风险块标注记分卡口径（含看空，不可直接落袋）
    expect(screen.getByTestId('portfolio-caliber')).toHaveTextContent(
      '多空判断力记分卡口径：含看空，不可直接落袋',
    )
    // 主曲线图例改名为「多空判断力记分卡」，总差不再叫执行损耗
    expect(screen.getByTestId('legend-virtual')).toHaveTextContent('多空判断力记分卡')
    expect(screen.getByTestId('exec-loss')).toHaveTextContent('总差（含口径差）: +10.0%')
    expect(screen.getByTestId('exec-loss')).not.toHaveTextContent('执行损耗')
  })

  it('executable 缺省（旧后端）→ 整块不渲染，不伪造读数', async () => {
    mockFetch({ paper: null, win_rate_by_direction: undefined })
    render(<TrackRecordPage onBack={vi.fn()} />)
    await screen.findByTestId('track-record-curve')

    expect(screen.queryByTestId('track-record-executable')).not.toBeInTheDocument()
    expect(screen.queryByTestId('win-rate-by-direction')).not.toBeInTheDocument()
  })

  it('样本足够（>=30 日）→ 不渲染样本不足标注', async () => {
    mockFetch({
      executable: { ...EXECUTABLE, trading_days: 40, sufficient_for_metrics: true },
      paper: null,
    })
    render(<TrackRecordPage onBack={vi.fn()} />)
    await screen.findByTestId('track-record-executable')

    expect(screen.queryByTestId('executable-sample-caveat')).not.toBeInTheDocument()
  })
})
