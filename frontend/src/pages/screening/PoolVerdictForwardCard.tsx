import { useEffect, useState } from 'react'

/**
 * 池分析裁决前向记账卡（fix-analysis-pipeline-gaps 13.x / spec stock-screening）。
 *
 * - 取数 ``GET /api/screening/pool-verdict-forward?pool=&horizon=``：
 *   pass / reject 两组前向收益均值与相对全池基准超额，以及 ``pass − reject`` 差值；
 * - 任一组样本量低于门槛（默认 30）→ 后端返回 ``insufficient_sample: true`` 与
 *   ``pass_minus_reject: null``，本卡如实显示「样本不足」，MUST NOT 把 null 读成 0；
 * - horizon 可选 1 / 5 / 20；只读观测，不改变选样/裁决/结算。
 */

type PoolTier = 'main' | 'microcap'
const HORIZONS = [1, 5, 20] as const

interface GroupReading {
  n: number
  mean: number | null
  mean_excess: number | null
}

interface VerdictForwardPayload {
  pool: string
  horizon: number
  pass: GroupReading
  reject: GroupReading
  pass_minus_reject: number | null
  insufficient_sample: boolean
  min_samples: number
}

function isGroup(v: unknown): v is GroupReading {
  return typeof v === 'object' && v !== null && typeof (v as GroupReading).n === 'number'
}

function isValidPayload(v: unknown): v is VerdictForwardPayload {
  if (typeof v !== 'object' || v === null) return false
  const p = v as Partial<VerdictForwardPayload>
  return (
    typeof p.horizon === 'number' &&
    typeof p.insufficient_sample === 'boolean' &&
    typeof p.min_samples === 'number' &&
    isGroup(p.pass) &&
    isGroup(p.reject)
  )
}

function formatPct(value: number | null, digits = 2): string {
  return value === null || !Number.isFinite(value) ? '—' : `${(value * 100).toFixed(digits)}%`
}

function GroupCell({ label, group, testId }: { label: string; group: GroupReading; testId: string }) {
  return (
    <div data-testid={testId}>
      <div className="text-[10px]" style={{ color: 'var(--text-tertiary)' }}>
        {label}（n={group.n}）
      </div>
      <div className="tabular-nums text-foreground">
        均值 {formatPct(group.mean)} · 超额 {formatPct(group.mean_excess)}
      </div>
    </div>
  )
}

export function PoolVerdictForwardCard({ poolTier }: { poolTier: PoolTier }) {
  const [horizon, setHorizon] = useState<number>(1)
  const [data, setData] = useState<VerdictForwardPayload | null>(null)
  const [failed, setFailed] = useState(false)

  useEffect(() => {
    let alive = true
    setData(null)
    setFailed(false)
    fetch(`/api/screening/pool-verdict-forward?pool=${poolTier}&horizon=${horizon}`)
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
  }, [poolTier, horizon])

  return (
    <div
      data-testid="pool-verdict-forward-card"
      className="rounded-lg border p-4"
      style={{ borderColor: 'var(--border-neutral-l1)' }}
    >
      <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <i className="fas fa-scale-balanced text-sm" style={{ color: 'var(--primary)' }} aria-hidden="true"></i>
          <span className="text-sm font-medium text-foreground">池分析裁决前向记账（pass / reject）</span>
        </div>
        <label className="flex items-center gap-1 text-[10px]" style={{ color: 'var(--text-tertiary)' }}>
          期限
          <select
            data-testid="pool-verdict-forward-horizon"
            value={horizon}
            onChange={e => setHorizon(Number(e.target.value))}
            className="rounded border px-1 py-0.5 text-[10px]"
            style={{
              background: 'var(--bg-overlay-l1)',
              color: 'var(--text-default)',
              borderColor: 'var(--border-neutral-l1)',
            }}
          >
            {HORIZONS.map(h => (
              <option key={h} value={h}>
                T+{h}
              </option>
            ))}
          </select>
        </label>
      </div>

      {failed && (
        <div data-testid="pool-verdict-forward-error" className="text-xs" style={{ color: 'var(--status-error-default)' }}>
          池分析裁决前向记账加载失败
        </div>
      )}

      {!failed && data === null && (
        <div data-testid="pool-verdict-forward-loading" className="text-xs" style={{ color: 'var(--text-tertiary)' }}>
          加载中…
        </div>
      )}

      {!failed && data !== null && (
        <div className="space-y-1 text-xs">
          <div className="grid gap-2 sm:grid-cols-2">
            <GroupCell label="pass" group={data.pass} testId="pool-verdict-forward-pass" />
            <GroupCell label="reject" group={data.reject} testId="pool-verdict-forward-reject" />
          </div>
          <div data-testid="pool-verdict-forward-diff" className="tabular-nums">
            pass − reject：
            {data.insufficient_sample || data.pass_minus_reject === null ? (
              <span data-testid="pool-verdict-forward-insufficient" style={{ color: 'var(--text-tertiary)' }}>
                样本不足（每组需 ≥ {data.min_samples}）
              </span>
            ) : (
              formatPct(data.pass_minus_reject)
            )}
          </div>
          <div className="text-[10px]" style={{ color: 'var(--text-tertiary)' }}>
            只读观测：不改变选样、裁决或结算；超额相对同批次同口径 L2 全池基准。
          </div>
        </div>
      )}
    </div>
  )
}
