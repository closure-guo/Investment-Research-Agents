import { describe, it, expect, vi, afterEach } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import { FmReviewCard } from '../pages/ops/FmReviewCard'

/** FM 审批分布卡单测（fix-analysis-pipeline-gaps 11.x）。 */

function body(overrides: Record<string, unknown> = {}) {
  return {
    window_days: 14,
    since: '2026-12-03',
    sample_size: 40,
    counts: { approve: 30, reject: 7, return: 3 },
    approve_over_incomplete: { count: 4, share: 0.1333, insufficient_sample: false },
    approve_with_unused_return: { count: 2, share: 0.0667, insufficient_sample: false },
    ...overrides,
  }
}

function mockFetch(payload: unknown, status = 200) {
  const fn = vi.fn(() =>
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

describe('FM 审批分布卡（fix-analysis-pipeline-gaps 11.x）', () => {
  it('正常读数：决策计数与两项占比逐字呈现', async () => {
    mockFetch(body())
    render(<FmReviewCard />)
    await waitFor(() => expect(screen.getByTestId('fm-review-count-approve')).toBeTruthy())
    expect(screen.getByTestId('fm-review-sample').textContent).toContain('40')
    expect(screen.getByTestId('fm-review-count-approve').textContent).toContain('30')
    expect(screen.getByTestId('fm-review-count-reject').textContent).toContain('7')
    expect(screen.getByTestId('fm-review-count-return').textContent).toContain('3')
    expect(screen.getByTestId('fm-review-over-incomplete').textContent).toContain('13.3%')
    expect(screen.getByTestId('fm-review-unused-return').textContent).toContain('6.7%')
  })

  it('样本不足：占比不渲染为 0%，如实显示样本不足', async () => {
    mockFetch(
      body({
        sample_size: 12,
        counts: { approve: 10, reject: 2, return: 0 },
        approve_over_incomplete: { count: 1, share: null, insufficient_sample: true },
        approve_with_unused_return: { count: 0, share: null, insufficient_sample: true },
      })
    )
    render(<FmReviewCard />)
    await waitFor(() => expect(screen.getByTestId('fm-review-over-incomplete')).toBeTruthy())
    expect(screen.getByTestId('fm-review-over-incomplete').textContent).toContain('样本不足')
    expect(screen.getByTestId('fm-review-over-incomplete').textContent).not.toContain('%')
  })

  it('取数失败与样本为空各自如实呈现', async () => {
    mockFetch({}, 500)
    const { unmount } = render(<FmReviewCard />)
    await waitFor(() => expect(screen.getByTestId('fm-review-error')).toBeTruthy())
    unmount()

    mockFetch(
      body({
        sample_size: 0,
        counts: { approve: 0, reject: 0, return: 0 },
        approve_over_incomplete: { count: 0, share: null, insufficient_sample: true },
        approve_with_unused_return: { count: 0, share: null, insufficient_sample: true },
      })
    )
    render(<FmReviewCard />)
    await waitFor(() => expect(screen.getByTestId('fm-review-empty')).toBeTruthy())
  })
})
