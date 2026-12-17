import { expect, test, type APIRequestContext } from '@playwright/test'

/**
 * add-screening-pipeline T5：选股页 E2E 门禁（默认 config，8000/5173）。
 *
 * 红线：不 mock 业务接口——批次/池经 TESTING=1 的 /api/test/seed 真实写入
 * screening 库（playwright.config.ts webServer env
 * SCREENING_DB_PATH=data/test-e2e-screening.db，与开发库隔离），前端经真实
 * GET /api/screening/pool 读取渲染。
 *
 * 用例串行（serial）：共享同一 screening 库，seed/reset 互相覆盖，并行会互踩；
 * 每例前后均 reset，避免遗留池行让其他用例的空态前提失效（共享库泄漏）。
 *
 * 分析点击用例的确定性前提：E2E 快照库（data/test-e2e-snapshot.db）无
 * market_snapshot 行（无任何 spec 造快照行情行）→ analyze 端点的时效性校验
 * 以「无最新可得状态」跳过 → 池内标的全部入队（徽标可见）。该前提**已在本用例内
 * 显式断言**：捕获真实 POST /api/screening/analyze 响应并断言 removed === []。
 * 若未来 spec/脚本写入池日期快照行（校验会按最新快照移除不在行内/命中新事件的
 * 标的），本用例以「前提失效」显式失败，而不是徽标不可见的超时误读。
 * （未选「seed 干净快照行」方案：那会让校验真正运行并触发 fetch_key_events 的
 * 真实 WebSearch/litellm 网络调用——前提更脆、更慢，故取显式断言方案。）
 */
test.describe.configure({ mode: 'serial', timeout: 60_000 })

const BATCH_DATE = '2026-10-13'
const FAILED_DATE = '2026-10-14'

// API 造数显式走 IPv4：Windows 上 localhost 可能先解析到 ::1，而 vite dev server
// 绑 0.0.0.0（IPv4），APIRequestContext 只试 ::1 时会 ECONNREFUSED（首轮实测偶发）。
// 端口取 config use.baseURL 并把 localhost 换 127.0.0.1（同 daily-ops/market-regime/
// event-watchlist 处置）：默认套件（5173）下与既有硬编码逐字相同，隔离 config（5174）
// 下不再误打到 5173 上可能存在的其它服务，两套件通用。
function apiBase(): string {
  const base = test.info().project.use.baseURL ?? 'http://localhost:5173'
  return base.replace('//localhost', '//127.0.0.1')
}

// 池行口径：consecutive_days 正整数、l3_verdict ∈ keep/drop、l3_reason 非空、
// factor_contribs 可 JSON 序列化（后端 _pool_row_payload fail loud 校验）；
// stock_name 可选（add-pool-stock-name-display：缺键 → 后端 normalize 空串 → 页面渲染 —）
const POOL = [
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
    stock_name: '平安银行',
    composite_score: 1.204,
    rank: 2,
    consecutive_days: 3,
    l3_verdict: 'keep',
    l3_reason: '无风险事件',
    factor_contribs: [{ factor_id: 5, zscore: 0.2, weight: 0.3, contribution: 0.2 }],
  },
]

async function resetScreening(request: APIRequestContext) {
  const resp = await request.post(`${apiBase()}/api/test/seed`, { data: { screening_reset: true } })
  expect(resp.ok()).toBeTruthy()
}

async function seedPool(request: APIRequestContext) {
  const resp = await request.post(`${apiBase()}/api/test/seed`, {
    data: {
      screening: {
        batch: {
          trade_date: BATCH_DATE,
          status: 'ok',
          started_at: `${BATCH_DATE}T15:30:00`,
          finished_at: `${BATCH_DATE}T15:33:00`,
          l1_passed: 20,
          l2_top: 9,
          l3_keep: 2,
        },
        pool: POOL,
      },
    },
  })
  expect(resp.ok()).toBeTruthy()
}

test.beforeEach(async ({ request }) => {
  await resetScreening(request)
})

test.afterEach(async ({ request }) => {
  await resetScreening(request)
})

test.afterAll(async ({ request }) => {
  await resetScreening(request)
})

test('种子池 → 表格可见（含 L3 理由、连续在榜天数、批次日期）', async ({ page, request }) => {
  await seedPool(request)

  await page.goto('/screening')
  // 首屏取数在 8 并发 worker 的默认套件下偶见 >5s（单进程后端 + 全量并行）：
  // 显式放宽首屏断言超时（与 snapshot-banner.spec 同款处置），不掩盖真实故障
  await expect(page.getByTestId('screening-pool-table')).toBeVisible({ timeout: 15_000 })

  const row = page.getByTestId('screening-row-600519')
  await expect(row).toContainText('600519')
  await expect(row).toContainText('1.823')
  await expect(row).toContainText('无重大风险事件')
  await expect(row).toContainText('5') // 连续在榜天数
  await expect(row).toContainText(BATCH_DATE) // 批次日期列

  // 股票名称列（add-pool-stock-name-display）：名称与代码并存
  await expect(page.getByTestId('screening-stock-name-600519')).toContainText('贵州茅台')
  await expect(page.getByTestId('screening-stock-name-000001')).toContainText('平安银行')

  await expect(page.getByTestId('screening-row-000001')).toContainText('无风险事件')
})

test('hover 综合分 → 浮层展示因子贡献（|contribution| 降序）', async ({ page, request }) => {
  await seedPool(request)

  await page.goto('/screening')
  // 首屏取数在 8 并发 worker 的默认套件下偶见 >5s（单进程后端 + 全量并行）：
  // 显式放宽首屏断言超时（与 snapshot-banner.spec 同款处置），不掩盖真实故障
  await expect(page.getByTestId('screening-pool-table')).toBeVisible({ timeout: 15_000 })
  await expect(page.getByTestId('screening-contribs-tooltip')).toBeHidden()

  await page.getByTestId('screening-score-600519').hover()
  const tooltip = page.getByTestId('screening-contribs-tooltip')
  await expect(tooltip).toBeVisible()
  await expect(tooltip).toContainText('-0.8300')
  await expect(tooltip).toContainText('0.4200')

  // 降序：|−0.83| > |0.42| > |0.11| → 3 → 11 → 7（nth 断言为 web-first 自动重试）
  const items = tooltip.getByTestId(/^screening-contrib-/)
  await expect(items).toHaveCount(3)
  await expect(items.nth(0)).toHaveAttribute('data-testid', 'screening-contrib-3')
  await expect(items.nth(1)).toHaveAttribute('data-testid', 'screening-contrib-11')
  await expect(items.nth(2)).toHaveAttribute('data-testid', 'screening-contrib-7')
})

test('批次失败 → 横幅可见且标注最近成功批次日期（池仍展示）', async ({ page, request }) => {
  await seedPool(request)
  const failed = await request.post(`${apiBase()}/api/test/seed`, {
    data: {
      screening: {
        batch: {
          trade_date: FAILED_DATE,
          status: 'failed',
          error: 'SnapshotNotFreshError: 快照最新数据日期为 2026-10-09',
          started_at: `${FAILED_DATE}T15:30:00`,
          finished_at: `${FAILED_DATE}T15:30:01`,
        },
      },
    },
  })
  expect(failed.ok()).toBeTruthy()

  await page.goto('/screening')
  const banner = page.getByTestId('screening-batch-stale-banner')
  await expect(banner).toBeVisible()
  await expect(banner).toContainText('选股批次失败')
  await expect(banner).toContainText(BATCH_DATE) // 最近成功日期（非失败日）
  // 首屏取数在 8 并发 worker 的默认套件下偶见 >5s（单进程后端 + 全量并行）：
  // 显式放宽首屏断言超时（与 snapshot-banner.spec 同款处置），不掩盖真实故障
  await expect(page.getByTestId('screening-pool-table')).toBeVisible({ timeout: 15_000 })
})

test('降级批次 → 披露横幅可见 + 成交额列语义（add-screening-empty-library-fallback）', async ({ page, request }) => {
  const seeded = await request.post(`${apiBase()}/api/test/seed`, {
    data: {
      screening: {
        batch: {
          trade_date: BATCH_DATE,
          status: 'ok',
          started_at: `${BATCH_DATE}T15:30:00`,
          finished_at: `${BATCH_DATE}T15:33:00`,
          l1_passed: 20,
          l2_top: 9,
          l3_keep: 1,
          selection_mode: 'fallback',
        },
        pool: [
          {
            symbol: '600519',
            composite_score: 102000000, // 降级模式：score = 近 20 日日均成交额（元）
            rank: 1,
            consecutive_days: 5,
            l3_verdict: 'keep',
            l3_reason: '无重大风险事件',
            factor_contribs: [],
          },
        ],
      },
    },
  })
  expect(seeded.ok()).toBeTruthy()

  await page.goto('/screening')
  const banner = page.getByTestId('screening-fallback-banner')
  await expect(banner).toBeVisible({ timeout: 15_000 })
  await expect(banner).toContainText('非因子信号')

  // 列标题与数值口径同步切换（综合分 → 近 20 日日均成交额（亿元））
  await expect(page.getByTestId('screening-pool-table')).toBeVisible({ timeout: 15_000 })
  await expect(page.getByTestId('screening-pool-table')).toContainText('近 20 日日均成交额（亿元）')
  await expect(page.getByTestId('screening-row-600519')).toContainText('1.02')

  // 缺名退化（add-pool-stock-name-display）：seed 行未带 stock_name → 空串 → 渲染 —
  await expect(page.getByTestId('screening-stock-name-600519')).toContainText('—')
})

test('无成功批次 → 空态 + 分析按钮禁用', async ({ page }) => {
  await page.goto('/screening')

  await expect(page.getByTestId('screening-empty')).toBeVisible({ timeout: 15_000 })
  await expect(page.getByTestId('screening-pool-table')).toBeHidden()
  await expect(page.getByTestId('screening-analyze-btn')).toBeDisabled()
})

test('点击批量分析 → 池内标的全量入队，显示排队/运行徽标', async ({ page, request }) => {
  await seedPool(request)

  await page.goto('/screening')
  // 首屏取数在 8 并发 worker 的默认套件下偶见 >5s（单进程后端 + 全量并行）：
  // 显式放宽首屏断言超时（与 snapshot-banner.spec 同款处置），不掩盖真实故障
  await expect(page.getByTestId('screening-pool-table')).toBeVisible({ timeout: 15_000 })

  await expect(page.getByTestId('screening-analyze-btn')).toBeEnabled()
  // 显式断言前提（见文件头「分析点击用例的确定性前提」）：校验若运行并移除标的，
  // removed 非空 → 此处以「前提失效」显式失败，而非徽标不可见的超时误读
  const analyzeResponse = page.waitForResponse(
    (resp) => resp.url().includes('/api/screening/analyze') && resp.request().method() === 'POST',
  )
  await page.getByTestId('screening-analyze-btn').click()
  const analyzeResp = await analyzeResponse
  expect(analyzeResp.ok()).toBeTruthy()
  const payload = (await analyzeResp.json()) as {
    started: { symbol: string }[]
    queued: { symbol: string }[]
    removed: unknown[]
  }
  expect(payload.removed).toEqual([])
  // 队列是进程内共享单例：其它 spec（event-watchlist.spec.ts 第 3 例）可能已入队同源
  // 标的，整快照精确相等会串扰（低频）。改断言「本页两标的都在 started/queued 中」
  // （不排除并存条目），守卫强度不降——时效性路径仍由上面 removed === [] 把守。
  expect([...payload.started, ...payload.queued].map((item) => item.symbol)).toEqual(
    expect.arrayContaining(['000001', '600519']),
  )

  // 入队即渲染徽标（并发上限 2：2 只标的均为 running/queued，必有徽标）
  await expect(page.getByTestId('screening-queue-badge-600519')).toBeVisible()
  await expect(page.getByTestId('screening-queue-badge-600519')).toContainText(/分析中|排队中/)
  await expect(page.getByTestId('screening-queue-badge-000001')).toBeVisible()
})

test('因子信号状态卡：可见并如实披露样本进度口径', async ({ page, request }) => {
  await seedPool(request)

  await page.goto('/screening')

  const card = page.getByTestId('factor-signal-card')
  await expect(card).toBeVisible({ timeout: 15_000 })
  await expect(card).toContainText('因子信号状态')

  // 因子库在 E2E 独立库中由 factor-library.spec 重置：状态取决于真实库内容。
  // 从同一真实接口读取 factor_signal，按读数逐项核对 UI 渲染（不锁定具体样本数）。
  const poolResp = await request.get(`${apiBase()}/api/screening/pool`)
  expect(poolResp.ok()).toBeTruthy()
  const signal = ((await poolResp.json()) as {
    factor_signal: {
      reason: string
      min_samples: number
      expected_factor_mode_date: string | null
      factors: Array<{ id: number; ic_samples: number; eligible: boolean }>
    }
  }).factor_signal
  await expect(card).toContainText(signal.reason)
  if (signal.factors.length === 0) {
    await expect(card.getByTestId('factor-signal-empty')).toHaveText(signal.reason)
    return
  }
  for (const factor of signal.factors) {
    const row = card.getByTestId(`factor-signal-${factor.id}`)
    await expect(row).toContainText(`${factor.ic_samples}/${signal.min_samples}`)
    await expect(row).toContainText(factor.eligible ? '已达标' : '未达标')
  }
  if (signal.factors.every((factor) => factor.eligible)) {
    await expect(card.getByTestId('factor-signal-ok')).toBeVisible()
  } else if (signal.expected_factor_mode_date) {
    await expect(card.getByTestId('factor-signal-expected')).toContainText(
      signal.expected_factor_mode_date,
    )
  }
})

const MICROCAP_DATE = '2026-10-16'
const MICROCAP_POOL = [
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
]

// 两档并存种子（Task 2 的 tier/frontier_gate/exec_constraints 透传；既有 pool 键=池行列表）
async function seedTwoTiers(request: APIRequestContext, frontierGate: string) {
  const resp = await request.post(`${apiBase()}/api/test/seed`, {
    data: {
      screening: {
        batches: [
          {
            trade_date: BATCH_DATE,
            status: 'ok',
            started_at: `${BATCH_DATE}T15:30:00`,
            finished_at: `${BATCH_DATE}T15:33:00`,
            l1_passed: 20,
            l2_top: 9,
            l3_keep: 2,
            pool: POOL,
            tier: 'main',
          },
          {
            trade_date: MICROCAP_DATE,
            status: 'ok',
            started_at: `${MICROCAP_DATE}T16:45:00`,
            finished_at: `${MICROCAP_DATE}T16:47:00`,
            l1_passed: 30,
            l2_top: 12,
            l3_keep: 1,
            pool: MICROCAP_POOL,
            tier: 'microcap',
            frontier_gate: frontierGate,
            exec_constraints: { suggested_single_cap: 0.05, slippage_tier_bump: 1 },
          },
        ],
      },
    },
  })
  expect(resp.ok()).toBeTruthy()
}

test('种子两档 → 切小市值：行 + 观察横幅（缺失要点映射）+ 约束 + 声明 + 无分析按钮', async ({ page, request }) => {
  await seedTwoTiers(request, 'observation_only:missing=delist_pool,regime_data')

  await page.goto('/screening')
  await expect(page.getByTestId('screening-row-600519')).toBeVisible({ timeout: 15_000 })

  await page.getByTestId('screening-tier-microcap').click()
  const row = page.getByTestId('screening-microcap-row-300001')
  await expect(row).toBeVisible()
  await expect(row).toContainText('特锐德')
  const gate = page.getByTestId('screening-microcap-gate-observation')
  await expect(gate).toContainText('退市股池')
  await expect(gate).toContainText('拥挤度数据')
  await expect(gate).toContainText('不产生订单')
  await expect(page.getByTestId('screening-microcap-constraints')).toContainText('单票上限 5%')
  await expect(page.getByTestId('screening-microcap-constraints')).toContainText('滑点档位提升 1 档')
  await expect(page.getByTestId('screening-microcap-observation-note')).toContainText('不向执行链产生订单')
  await expect(page.getByTestId('screening-analyze-btn')).toHaveCount(0)
})

test('小市值门禁 ready → 「可执行候选」横幅（与观察态可区分）', async ({ page, request }) => {
  await seedTwoTiers(request, 'ready')

  await page.goto('/screening')
  await expect(page.getByTestId('screening-row-600519')).toBeVisible({ timeout: 15_000 })
  await page.getByTestId('screening-tier-microcap').click()

  const banner = page.getByTestId('screening-microcap-gate-ready')
  await expect(banner).toContainText('可执行候选')
  await expect(banner).toContainText('不自动产生订单')
  await expect(page.getByTestId('screening-microcap-gate-observation')).toHaveCount(0)
})

test('小市值无批次 → 专用空态（非报错、非主档数据）', async ({ page, request }) => {
  await seedPool(request) // 仅主档

  await page.goto('/screening')
  await expect(page.getByTestId('screening-row-600519')).toBeVisible({ timeout: 15_000 })
  await page.getByTestId('screening-tier-microcap').click()

  await expect(page.getByTestId('screening-microcap-empty')).toContainText('尚无小市值批次')
  await expect(page.getByTestId('screening-error')).toHaveCount(0)
  await expect(page.getByTestId('screening-row-600519')).toHaveCount(0)
})

test('切回主档：既有行与批次内容恢复', async ({ page, request }) => {
  await seedTwoTiers(request, 'observation_only:missing=regime_data')

  await page.goto('/screening')
  await expect(page.getByTestId('screening-row-600519')).toBeVisible({ timeout: 15_000 })
  await page.getByTestId('screening-tier-microcap').click()
  await expect(page.getByTestId('screening-microcap-row-300001')).toBeVisible()
  await page.getByTestId('screening-tier-main').click()

  await expect(page.getByTestId('screening-row-600519')).toBeVisible()
  await expect(page.getByTestId('screening-analyze-btn')).toBeVisible()
  await expect(page.getByTestId('screening-microcap-gate-observation')).toHaveCount(0)
})

// ── L2 前向记账面板（add-l2-forward-scorecard） ─────────────────────────────

function forwardRows(count: number) {
  return Array.from({ length: count }, (_, index) => ({
    trade_date: `2026-12-${String(index + 1).padStart(2, '0')}`,
    pool: 'main',
    horizon: 1,
    n_codes: 300,
    top100_mean: 0.01 * (index + 1),
    bottom100_mean: -0.01 * (index + 1),
    random100_mean: 0.0,
    universe_mean: 0.005,
    rank_ic: 0.01 * (index + 1),
    deciles_json: '{"0": -0.01, "9": 0.01}',
    computed_at: '2026-12-09T17:20:00+08:00',
  }))
}

async function seedForward(request: APIRequestContext, count: number) {
  const resp = await request.post(`${apiBase()}/api/test/seed`, {
    data: { screening: { forward: forwardRows(count) } },
  })
  expect(resp.ok()).toBeTruthy()
}

test('L2 前向记账：无数据 → 样本积累中空态', async ({ page }) => {
  await page.goto('/screening')
  await expect(page.getByTestId('l2-forward-empty')).toBeVisible({ timeout: 15_000 })
  await expect(page.getByTestId('l2-forward-empty')).toContainText('样本积累中')
  await expect(page.getByTestId('l2-forward-summary')).toHaveCount(0)
  await expect(page.getByTestId('l2-forward-error')).toHaveCount(0)
})

test('L2 前向记账：种子 6 日 → 汇总、曲线与五条口径脚注', async ({ page, request }) => {
  await seedForward(request, 6)

  await page.goto('/screening')
  await expect(page.getByTestId('l2-forward-summary')).toBeVisible({ timeout: 15_000 })
  await expect(page.getByTestId('l2-forward-summary-n')).toContainText('6 日')
  await expect(page.getByTestId('l2-forward-summary-top-random')).toContainText('3.500%')
  await expect(page.getByTestId('l2-forward-chart')).toBeVisible()
  await expect(page.getByTestId('l2-forward-range')).toContainText('2026-12-01 ~ 2026-12-06')
  await expect(page.getByTestId('l2-forward-caveats').locator('li')).toHaveCount(5)
})

test('L2 前向记账：种子 3 日 → 样本不足态（不出统计量与曲线）', async ({ page, request }) => {
  await seedForward(request, 3)

  await page.goto('/screening')
  await expect(page.getByTestId('l2-forward-insufficient')).toBeVisible({ timeout: 15_000 })
  await expect(page.getByTestId('l2-forward-insufficient')).toContainText('样本积累中（n=3）')
  await expect(page.getByTestId('l2-forward-summary')).toHaveCount(0)
  await expect(page.getByTestId('l2-forward-chart')).toHaveCount(0)
})
