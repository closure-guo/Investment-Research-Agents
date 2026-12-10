import { useEffect, useState } from 'react'
import ReactECharts from 'echarts-for-react'
import { getChartTheme } from '../../Charts'

/**
 * L2 前向记账面板（delta add-l2-forward-scorecard；spec frontend「L2 前向记账」）。
 *
 * - 取数 ``GET /api/screening/forward-scorecard?pool=&horizon=1&days=90``：
 *   逐日 Top-100 相对随机/全市场的累计超额曲线 + 汇总（均值 / t / 胜率 / n）；
 * - 空态与样本不足（n<5）→ 「样本积累中（n=X）」，MUST NOT 输出显著性结论措辞；
 * - 五条口径脚注常驻（等权不计成本 / t 收盘入场 / 缺收益剔除 / 窗口重叠 /
 *   滚动回补），与接口 ``caveats`` 同源；
 * - 只读：无任何写操作或可切换参数（horizon 固定 T+1，档位随页面 poolTier）。
 */

type PoolTier = 'main' | 'microcap'

interface ForwardSeriesRow {
  trade_date: string
  pool: string
  horizon: number
  n_codes: number
  top100_mean: number | null
  bottom100_mean: number | null
  random100_mean: number | null
  universe_mean: number | null
  rank_ic: number | null
  deciles_json: string | null
  computed_at: string
}

interface ForwardSummary {
  n: number
  start: string | null
  end: string | null
  insufficient: boolean
  mean_top_minus_random: number | null
  mean_top_minus_universe: number | null
  mean_rank_ic: number | null
  win_rate_top_minus_random: number | null
  t_top_minus_random: number | null
}

interface ForwardPayload {
  pool: string
  horizon: number
  series: ForwardSeriesRow[]
  summary: ForwardSummary
  caveats: string[]
}

function formatPct(value: number | null, digits = 3): string {
  return value === null || !Number.isFinite(value) ? '—' : `${(value * 100).toFixed(digits)}%`
}

function formatNum(value: number | null, digits = 2): string {
  return value === null || !Number.isFinite(value) ? '—' : value.toFixed(digits)
}

function cumulativeExcess(series: ForwardSeriesRow[]) {
  const random: (number | null)[] = []
  const universe: (number | null)[] = []
  let accRandom = 0
  let accUniverse = 0
  for (const row of series) {
    const hasRandom = row.top100_mean !== null && row.random100_mean !== null
    const hasUniverse = row.top100_mean !== null && row.universe_mean !== null
    if (hasRandom) accRandom += (row.top100_mean! - row.random100_mean!) * 100
    if (hasUniverse) accUniverse += (row.top100_mean! - row.universe_mean!) * 100
    random.push(hasRandom ? Number(accRandom.toFixed(4)) : null)
    universe.push(hasUniverse ? Number(accUniverse.toFixed(4)) : null)
  }
  return { random, universe }
}

function buildChartOption(series: ForwardSeriesRow[]) {
  const theme = getChartTheme()
  const cumulative = cumulativeExcess(series)
  return {
    textStyle: { color: theme.textColor, fontSize: 10 },
    tooltip: {
      trigger: 'axis',
      backgroundColor: theme.tooltipBg,
      borderColor: theme.tooltipBorder,
      textStyle: { color: theme.tooltipTextColor },
      valueFormatter: (value: number | null) =>
        value === null || !Number.isFinite(value) ? '—' : `${value.toFixed(3)}%`,
    },
    legend: {
      data: ['相对随机 100', '相对全市场'],
      textStyle: { color: theme.textColor, fontSize: 9 },
      top: 0,
    },
    grid: { left: 44, right: 16, top: 30, bottom: 24 },
    xAxis: {
      type: 'category',
      data: series.map(row => row.trade_date),
      axisLabel: { color: theme.axisLabelColor, fontSize: 9 },
      axisLine: { lineStyle: { color: theme.splitLine } },
    },
    yAxis: {
      type: 'value',
      axisLabel: {
        color: theme.axisLabelColor,
        fontSize: 9,
        formatter: (value: number) => `${value.toFixed(1)}%`,
      },
      splitLine: { lineStyle: { color: theme.splitLine } },
    },
    series: [
      {
        name: '相对随机 100',
        type: 'line',
        showSymbol: false,
        connectNulls: false,
        data: cumulative.random,
        lineStyle: { color: theme.brand, width: 1.5 },
        itemStyle: { color: theme.brand },
      },
      {
        name: '相对全市场',
        type: 'line',
        showSymbol: false,
        connectNulls: false,
        data: cumulative.universe,
        lineStyle: { color: theme.coral, width: 1.5 },
        itemStyle: { color: theme.coral },
      },
    ],
  }
}

function SummaryGrid({ summary }: { summary: ForwardSummary }) {
  const items = [
    { key: 'n', label: '样本', value: `${summary.n} 日` },
    {
      key: 'top-random',
      label: 'Top−随机',
      value: `${formatPct(summary.mean_top_minus_random)}（t=${formatNum(summary.t_top_minus_random)}）`,
    },
    {
      key: 'top-universe',
      label: 'Top−全市场',
      value: formatPct(summary.mean_top_minus_universe),
    },
    { key: 'rank-ic', label: '平均 RankIC', value: formatNum(summary.mean_rank_ic, 3) },
    {
      key: 'win-rate',
      label: '超额胜率',
      value: formatPct(summary.win_rate_top_minus_random, 1),
    },
  ]
  return (
    <div
      data-testid="l2-forward-summary"
      className="grid grid-cols-2 gap-x-4 gap-y-1 text-xs sm:grid-cols-5"
    >
      {items.map(item => (
        <div key={item.key} data-testid={`l2-forward-summary-${item.key}`}>
          <div className="text-[10px]" style={{ color: 'var(--text-tertiary)' }}>
            {item.label}
          </div>
          <div className="tabular-nums text-foreground">{item.value}</div>
        </div>
      ))}
    </div>
  )
}

export function L2ForwardScorecardCard({ poolTier }: { poolTier: PoolTier }) {
  // null = 加载中；failed = 取数/载荷畸形（与「样本积累中」空态严格区分）
  const [data, setData] = useState<ForwardPayload | null>(null)
  const [failed, setFailed] = useState(false)

  useEffect(() => {
    let alive = true
    setData(null)
    setFailed(false)
    fetch(`/api/screening/forward-scorecard?pool=${poolTier}&horizon=1&days=90`)
      .then(resp => (resp.ok ? resp.json() : Promise.reject(new Error(String(resp.status)))))
      .then((payload: ForwardPayload) => {
        if (!alive) return
        // 畸形 200 体守卫：缺 series/summary/caveats → 失败态，不炸整页
        if (
          !payload ||
          !Array.isArray(payload.series) ||
          typeof payload.summary !== 'object' ||
          payload.summary === null ||
          !Array.isArray(payload.caveats)
        ) {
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
  }, [poolTier])

  const summary = data?.summary ?? null
  const hasSeries = (data?.series.length ?? 0) > 0
  const showChart = hasSeries && summary !== null && !summary.insufficient

  return (
    <div
      data-testid="l2-forward-card"
      className="rounded-lg border p-4"
      style={{ borderColor: 'var(--border-neutral-l1)' }}
    >
      <div className="mb-2 flex flex-wrap items-baseline justify-between gap-2">
        <div className="flex items-center gap-2">
          <i className="fas fa-chart-line text-sm" style={{ color: 'var(--primary)' }} aria-hidden="true"></i>
          <span className="text-sm font-medium text-foreground">L2 前向记账</span>
        </div>
        {summary?.start && summary.end && (
          <span
            data-testid="l2-forward-range"
            className="text-[10px] tabular-nums"
            style={{ color: 'var(--text-tertiary)' }}
          >
            {summary.start} ~ {summary.end} · 样本 {summary.n} 日
          </span>
        )}
      </div>

      {failed && (
        <div data-testid="l2-forward-error" className="text-xs" style={{ color: 'var(--status-error-default)' }}>
          L2 前向记账加载失败
        </div>
      )}

      {!failed && data === null && (
        <div data-testid="l2-forward-loading" className="text-xs" style={{ color: 'var(--text-tertiary)' }}>
          加载中…
        </div>
      )}

      {!failed && data !== null && !hasSeries && (
        <div data-testid="l2-forward-empty" className="text-xs" style={{ color: 'var(--text-tertiary)' }}>
          样本积累中（n=0）—— 等待日批记账
        </div>
      )}

      {!failed && data !== null && hasSeries && summary?.insufficient && (
        <div
          data-testid="l2-forward-insufficient"
          className="text-xs"
          style={{ color: 'var(--text-tertiary)' }}
        >
          样本积累中（n={summary.n}）—— 满 5 个交易日后展示汇总与累计超额曲线
        </div>
      )}

      {!failed && data !== null && showChart && (
        <>
          <SummaryGrid summary={summary!} />
          <div data-testid="l2-forward-chart" className="mt-3">
            <ReactECharts option={buildChartOption(data.series)} style={{ height: 220 }} notMerge />
          </div>
        </>
      )}

      {!failed && data !== null && (
        <ul
          data-testid="l2-forward-caveats"
          className="mt-3 list-disc space-y-0.5 pl-4 text-[10px]"
          style={{ color: 'var(--text-tertiary)' }}
        >
          {data.caveats.map(caveat => (
            <li key={caveat}>{caveat}</li>
          ))}
        </ul>
      )}
    </div>
  )
}
