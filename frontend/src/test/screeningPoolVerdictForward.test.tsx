import { describe, it, expect, vi, afterEach } from 'vitest'
import { render, screen, waitFor, fireEvent } from '@testing-library/react'
import { PoolVerdictForwardCard } from '../pages/screening/PoolVerdictForwardCard'

/** 池分析裁决前向记账卡单测（fix-analysis-pipeline-gaps 13.x）。 */

function body(overrides: Record<string, unknown> = {}) {
  return {
    pool: 'main',
    horizon: 1,
    pass: { n: 42, mean: 0.012, mean_excess: 0.004 },
    reject: { n: 35, mean: 0.002, mean_excess: -0.006 },
    pass_minus_reject: 0.01,
    insufficient_sample: false,
    min_samples: 30,
    ...overrides,
  }
}

function mockFetch(payload: unknown, status = 200) {
  const fn = vi.fn((_url: RequestInfo | URL) =>
    Promise.resolve(
      new Response(JSON.stringify(payload), {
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

describe('池分析裁决前向记账卡（fix-analysis-pipeline-gaps 13.x）', () => {
  it('读数齐全：pass / reject 与差值逐字呈现', async () => {
    mockFetch(body())
    render(<PoolVerdictForwardCard poolTier="main" />)
    await waitFor(() => expect(screen.getByTestId('pool-verdict-forward-pass')).toBeTruthy())
    expect(screen.getByTestId('pool-verdict-forward-pass').textContent).toContain('n=42')
    expect(screen.getByTestId('pool-verdict-forward-pass').textContent).toContain('1.20%')
    expect(screen.getByTestId('pool-verdict-forward-reject').textContent).toContain('n=35')
    expect(screen.getByTestId('pool-verdict-forward-diff').textContent).toContain('1.00%')
    expect(screen.queryByTestId('pool-verdict-forward-insufficient')).toBeNull()
  })

  it('样本不足：差值不渲染为 0%，如实显示门槛', async () => {
    mockFetch(
      body({
        pass: { n: 5, mean: 0.01, mean_excess: 0.001 },
        reject: { n: 3, mean: 0.0, mean_excess: null },
        pass_minus_reject: null,
        insufficient_sample: true,
      })
    )
    render(<PoolVerdictForwardCard poolTier="main" />)
    await waitFor(() => expect(screen.getByTestId('pool-verdict-forward-insufficient')).toBeTruthy())
    expect(screen.getByTestId('pool-verdict-forward-insufficient').textContent).toContain('30')
    expect(screen.getByTestId('pool-verdict-forward-diff').textContent).not.toContain('%')
  })

  it('期限切换重取对应 horizon；取数失败如实报错', async () => {
    const fn = mockFetch(body({ horizon: 5 }))
    render(<PoolVerdictForwardCard poolTier="microcap" />)
    await waitFor(() => expect(fn).toHaveBeenCalled())
    fireEvent.change(screen.getByTestId('pool-verdict-forward-horizon'), { target: { value: '5' } })
    await waitFor(() =>
      expect(fn.mock.calls.some(call => String(call[0]).includes('pool=microcap&horizon=5'))).toBe(true)
    )

    mockFetch({}, 500)
    render(<PoolVerdictForwardCard poolTier="main" />)
    await waitFor(() => expect(screen.getAllByTestId('pool-verdict-forward-error').length).toBeGreaterThan(0))
  })
})
