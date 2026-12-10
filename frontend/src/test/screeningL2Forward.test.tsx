import { describe, it, expect, vi, afterEach } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import { L2ForwardScorecardCard } from '../pages/screening/L2ForwardScorecardCard'

// ECharts 以 option 捕获替身断言（jsdom 不渲染 canvas，同 screeningMarketRegime 先例）
const capturedOptions: Array<{ series?: Array<{ name: string; data: unknown[] }> }> = []
vi.mock('echarts-for-react', () => ({
  default: ({ option }: { option: (typeof capturedOptions)[number] }) => {
    capturedOptions.push(option)
    return null
  },
}))

/**
 * L2 前向记账面板单测（add-l2-forward-scorecard）。
 *
 * 四态：loading → 有数据（汇总 + 曲线 + 五条脚注）/ 空态（n=0）/
 * 样本不足（n<5，不输出统计量）/ 取数失败。档位切换重取 microcap。
 * fetch 全 mock（页面契约层单测；真实页面行为由 E2E 门禁覆盖）。
 */

const CAVEATS = ['等权、不计成本', 't 收盘入场', '缺收益剔除', '窗口重叠', '滚动回补']

function forwardBody(overrides: Record<string, unknown> = {}) {
  return {
    pool: 'main',
    horizon: 1,
    series: [
      {
        trade_date: '2026-12-01',
        pool: 'main',
        horizon: 1,
        n_codes: 300,
        top100_mean: 0.01,
        bottom100_mean: -0.01,
        random100_mean: 0.0,
        universe_mean: 0.005,
        rank_ic: 0.05,
        deciles_json: null,
        computed_at: '2026-12-09T17:20:00+08:00',
      },
    ],
    summary: {
      n: 6,
      start: '2026-12-01',
      end: '2026-12-06',
      insufficient: false,
      mean_top_minus_random: 0.035,
      mean_top_minus_universe: 0.03,
      mean_rank_ic: 0.035,
      win_rate_top_minus_random: 1.0,
      t_top_minus_random: 3.2,
    },
    caveats: CAVEATS,
    ...overrides,
  }
}

function mockFetch(body: unknown, status = 200) {
  const fn = vi.fn(() =>
    Promise.resolve(
      new Response(JSON.stringify(body), {
        status,
        headers: { 'Content-Type': 'application/json' },
      })
    )
  )
  vi.stubGlobal('fetch', fn)
  return fn
}

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('L2 前向记账面板（add-l2-forward-scorecard）', () => {
  it('有数据：汇总、曲线与五条口径脚注', async () => {
    mockFetch(forwardBody())
    render(<L2ForwardScorecardCard poolTier="main" />)

    expect(screen.getByTestId('l2-forward-loading')).toBeTruthy()
    await waitFor(() => expect(screen.getByTestId('l2-forward-summary')).toBeTruthy())

    expect(screen.getByTestId('l2-forward-range').textContent).toContain('2026-12-01 ~ 2026-12-06')
    expect(screen.getByTestId('l2-forward-summary-top-random').textContent).toContain('3.500%')
    expect(screen.getByTestId('l2-forward-summary-rank-ic').textContent).toContain('0.035')
    expect(screen.getByTestId('l2-forward-chart')).toBeTruthy()
    expect(screen.getByTestId('l2-forward-caveats').querySelectorAll('li')).toHaveLength(5)
    // 累计超额曲线：两条序列，首点 = 当日 (top−random)/(top−universe) 的百分点
    const lastOption = capturedOptions[capturedOptions.length - 1]
    expect(lastOption?.series?.map((item: { name: string }) => item.name)).toEqual([
      '相对随机 100',
      '相对全市场',
    ])
    expect(lastOption?.series?.[0].data[0]).toBeCloseTo(1.0, 4)
  })

  it('空态：n=0 显示样本积累中', async () => {
    mockFetch(
      forwardBody({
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
      })
    )
    render(<L2ForwardScorecardCard poolTier="main" />)

    await waitFor(() => expect(screen.getByTestId('l2-forward-empty')).toBeTruthy())
    expect(screen.getByTestId('l2-forward-empty').textContent).toContain('样本积累中')
    expect(screen.queryByTestId('l2-forward-summary')).toBeNull()
  })

  it('样本不足（n<5）：只显示积累中，不渲染统计量与曲线', async () => {
    mockFetch(
      forwardBody({
        summary: {
          n: 3,
          start: '2026-12-01',
          end: '2026-12-03',
          insufficient: true,
          mean_top_minus_random: null,
          mean_top_minus_universe: null,
          mean_rank_ic: null,
          win_rate_top_minus_random: null,
          t_top_minus_random: null,
        },
      })
    )
    render(<L2ForwardScorecardCard poolTier="main" />)

    await waitFor(() => expect(screen.getByTestId('l2-forward-insufficient')).toBeTruthy())
    expect(screen.getByTestId('l2-forward-insufficient').textContent).toContain('样本积累中（n=3）')
    expect(screen.queryByTestId('l2-forward-summary')).toBeNull()
    expect(screen.queryByTestId('l2-forward-chart')).toBeNull()
  })

  it('取数失败：错误态而非空态', async () => {
    mockFetch({ detail: 'boom' }, 500)
    render(<L2ForwardScorecardCard poolTier="main" />)

    await waitFor(() => expect(screen.getByTestId('l2-forward-error')).toBeTruthy())
    expect(screen.queryByTestId('l2-forward-empty')).toBeNull()
  })

  it('档位切换重取 microcap', async () => {
    const fn = mockFetch(forwardBody({ pool: 'microcap' }))
    const { rerender } = render(<L2ForwardScorecardCard poolTier="main" />)
    await waitFor(() => expect(fn).toHaveBeenCalled())

    rerender(<L2ForwardScorecardCard poolTier="microcap" />)
    await waitFor(() =>
      expect(fn).toHaveBeenCalledWith('/api/screening/forward-scorecard?pool=microcap&horizon=1&days=90')
    )
  })
})
