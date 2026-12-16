import { useEffect, useState } from 'react'

/**
 * FM 审批分布卡（fix-analysis-pipeline-gaps 11.x / spec agent-node-contracts）。
 *
 * - 取数 ``GET /api/v1/ops/fm-review?days=14``：窗口内 FM 决策计数
 *   （approve / reject / return）与两项确定性指标
 *   ``approve_over_incomplete`` / ``approve_with_unused_return``；
 * - 样本不足（``insufficient_sample``）时占比由后端置 null，本卡如实显示
 *   「样本不足」，MUST NOT 把 null 渲染成 0%；
 * - 只读：无任何写操作。
 */

interface ShareBlock {
  count: number
  share: number | null
  insufficient_sample: boolean
}

interface FmReviewPayload {
  window_days: number
  since: string | null
  sample_size: number
  counts: { approve: number; reject: number; return: number }
  approve_over_incomplete: ShareBlock
  approve_with_unused_return: ShareBlock
}

function isShareBlock(v: unknown): v is ShareBlock {
  return (
    typeof v === 'object' &&
    v !== null &&
    typeof (v as ShareBlock).count === 'number' &&
    typeof (v as ShareBlock).insufficient_sample === 'boolean'
  )
}

function isValidPayload(v: unknown): v is FmReviewPayload {
  if (typeof v !== 'object' || v === null) return false
  const p = v as Partial<FmReviewPayload>
  return (
    typeof p.sample_size === 'number' &&
    typeof p.window_days === 'number' &&
    typeof p.counts === 'object' &&
    p.counts !== null &&
    isShareBlock(p.approve_over_incomplete) &&
    isShareBlock(p.approve_with_unused_return)
  )
}

function formatShare(block: ShareBlock): string {
  if (block.insufficient_sample || block.share === null) {
    return `${block.count}（样本不足，占比不披露）`
  }
  return `${block.count}（${(block.share * 100).toFixed(1)}%）`
}

export function FmReviewCard({ days = 14 }: { days?: number }) {
  const [data, setData] = useState<FmReviewPayload | null>(null)
  const [failed, setFailed] = useState(false)

  useEffect(() => {
    let alive = true
    setData(null)
    setFailed(false)
    fetch(`/api/v1/ops/fm-review?days=${days}`)
      .then(resp => (resp.ok ? resp.json() : Promise.reject(new Error(String(resp.status)))))
      .then((payload: unknown) => {
        if (!alive) return
        if (!isValidPayload(payload)) {
          setFailed(true)
          return
        }
        setData(payload)
      })
      .catch(() => {
        if (alive) setFailed(true)
      })
    return () => {
      alive = false
    }
  }, [days])

  return (
    <section data-testid="fm-review-card" className="px-4 pb-4">
      <h2 className="mb-2 text-sm font-medium" style={{ color: 'var(--text-default)' }}>
        基金经理（FM）审批分布
      </h2>
      {failed && (
        <p data-testid="fm-review-error" className="text-xs" style={{ color: 'var(--status-error-default)' }}>
          FM 审批分布加载失败（数据未取到）
        </p>
      )}
      {!failed && data === null && (
        <p data-testid="fm-review-loading" className="text-xs" style={{ color: 'var(--text-tertiary)' }}>
          加载中…
        </p>
      )}
      {!failed && data !== null && (
        <div className="rounded border p-3 text-xs" style={{ borderColor: 'var(--border-default)' }}>
          <div className="mb-2 flex flex-wrap items-center gap-x-3 gap-y-1" style={{ color: 'var(--text-tertiary)' }}>
            <span data-testid="fm-review-window">近 {data.window_days} 日</span>
            {data.since && <span data-testid="fm-review-since">{data.since} 起</span>}
            <span data-testid="fm-review-sample">样本 {data.sample_size} 条</span>
          </div>
          {data.sample_size === 0 ? (
            <p data-testid="fm-review-empty" style={{ color: 'var(--text-tertiary)' }}>
              窗口内暂无 FM 审批记录
            </p>
          ) : (
            <div className="grid grid-cols-2 gap-x-4 gap-y-1 sm:grid-cols-5">
              <div data-testid="fm-review-count-approve">
                <div className="text-[10px]" style={{ color: 'var(--text-tertiary)' }}>批准 approve</div>
                <div className="tabular-nums">{data.counts.approve}</div>
              </div>
              <div data-testid="fm-review-count-return">
                <div className="text-[10px]" style={{ color: 'var(--text-tertiary)' }}>退回 return</div>
                <div className="tabular-nums">{data.counts.return}</div>
              </div>
              <div data-testid="fm-review-count-reject">
                <div className="text-[10px]" style={{ color: 'var(--text-tertiary)' }}>拒绝 reject</div>
                <div className="tabular-nums">{data.counts.reject}</div>
              </div>
              <div data-testid="fm-review-over-incomplete">
                <div className="text-[10px]" style={{ color: 'var(--text-tertiary)' }}>带缺口放行</div>
                <div className="tabular-nums">{formatShare(data.approve_over_incomplete)}</div>
              </div>
              <div data-testid="fm-review-unused-return">
                <div className="text-[10px]" style={{ color: 'var(--text-tertiary)' }}>退回后未改即批</div>
                <div className="tabular-nums">{formatShare(data.approve_with_unused_return)}</div>
              </div>
            </div>
          )}
        </div>
      )}
    </section>
  )
}
