# L2 前向记账实施计划（add-l2-forward-scorecard）

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 把「L2 综合分的真实前向排序」变成每天自动积累的样本外证据：日批持久化全量打分分布，17:20 作业逐日记账（Top-100 / 底部 100 / 随机 100 / 全市场，h=1/5/20），API 与 `/screening` 面板可读。

**Architecture:** 采集在日批事务内（`rewrite_day_l2_board` 扩一个 `distribution` 参数，与 `l2_candidates` 同事务原子替换）；记账是独立日频作业（只读快照 `?mode=ro` + screening 记账表，纯函数计算）；读取是只读 API + 前端面板。L2 权重/排序/L1/入池/执行全部不动。

**Tech Stack:** Python 3.12 / SQLite / pandas / numpy / FastAPI / React+TS / ECharts / Playwright / vitest。

## Global Constraints

- **打分与准入零改动**：`ranker.py` 权重/排序、`filters.py` L1、`pipeline` 的 L3 与入池门槛一字不改；分布表只写不读（除记账作业与审计），MUST NOT 被 L2/L3/入池读取。
- **写路径唯一**：screening 库的全部 SQL 在 `store.py`；pipeline 不直接执行 SQL。分布与 `l2_candidates` 同事务（`rewrite_day_l2_board` 内），失败整批回滚。
- **记账零 LLM、只读快照**：前向收益用快照 `close_qfq`（`?mode=ro`）；缺失/停牌/退市标的从分组剔除，不补 0；随机基线按 `(trade_date, pool)` 定种子、重跑逐位一致。
- **判据与口径**：入场 t 收盘、出场 t+h 收盘、等权、不计成本；h ∈ {1,5,20}；T+h 未到期跳过、20 日后回补；样本 <5 日不出显著性措辞。
- **排程窗口**：新作业 mon-fri 17:20 Asia/Shanghai（日批 15:30–17:10 之后、cohort 17:55 之前）。部署/重启前查 `GET /api/sessions` 与 `GET /api/v1/ops/jobs` 零 running，且避开交易日 15:30–17:10 / 17:55–20:45。
- **E2E 纪律**：不 mock 业务接口；用 `TESTING=1` + `/api/test/seed`；交互类变更为门禁项。
- **提交与部署**：本计划不自动 commit/push；部署（重启 backend / 重建 frontend）是 Task 8 的**人工闸**，须 owner 确认。
- **TDD**：每个任务先写失败测试；`uv run pytest` / `uv run ruff check` / `ruff format --check` 全绿再进下一任务。

---

## 文件结构

| 文件 | 职责 | 动作 |
|---|---|---|
| `src/finance_agent/data/snapshot.py` | 新增 `read_close_qfq_map` / `read_trade_date_axis`（只读） | Modify |
| `src/finance_agent/screening/store.py` | 两张新表 DDL、分布原子写、记账 upsert/read | Modify |
| `src/finance_agent/screening/pipeline.py` | 因子模式把 `ranked_all` 作为 distribution 传入 | Modify |
| `src/finance_agent/screening/forward.py`（新） | 记账纯函数（分组收益 / RankIC / 十分位 / 随机基线） | Create |
| `src/finance_agent/screening/forward_job.py`（新） | 日频作业：日期轴 + 欠账回补 + upsert | Create |
| `src/finance_agent/outcome/ops/jobs.py` / `scheduler.py` | 注册作业（5 处）+ 17:20 排程 | Modify |
| `src/finance_agent/api.py` | `GET /api/screening/forward-scorecard` | Modify |
| `src/finance_agent/testing_seed.py` | E2E 播种 `screening.forward_scorecard` | Modify |
| `frontend/src/pages/screening/L2ForwardScorecardCard.tsx`（新） | 面板（摘要表 + 累计超额曲线 + 脚注 + 三态） | Create |
| `frontend/src/pages/screening/ScreeningPage.tsx` | 挂载面板、传 poolTier | Modify |
| 测试 | `tests/data`、`tests/screening`、`tests/outcome`、`tests/test_api_screening.py`、前端 vitest、Playwright | Create/Modify |

---

### Task 1: 快照只读取数（close_qfq 映射 + 日期轴）

**Files:**
- Modify: `src/finance_agent/data/snapshot.py`（在 `read_close_map` 之后加两个函数）
- Test: `tests/data/test_snapshot_close_qfq_map.py`（新建）

**Interfaces:**
- Consumes: `_parse_date_param`、`_connect_ro`（既有私有纪律）
- Produces:
  - `read_close_qfq_map(dates: Sequence[str], db_path: str | Path | None = None) -> dict[str, dict[str, float]]`：`{date: {code: close_qfq}}`；空 dates → `{}`；缺库/缺表 → `{}`（`OperationalError` 捕获，同 `read_close_map`）。
  - `read_trade_date_axis(start: str, end: str, *, db_path: str | Path | None = None) -> list[str]`：`market_snapshot` 中 `start <= trade_date <= end` 的去重升序日期；空库 → `[]`。

- [ ] **Step 1: 写失败测试**

```python
# tests/data/test_snapshot_close_qfq_map.py
from __future__ import annotations

from pathlib import Path

import pytest

from finance_agent.data.snapshot import (
    init_snapshot_db,
    read_close_qfq_map,
    read_trade_date_axis,
    write_snapshot_rows,
)


def _seed(db: Path) -> None:
    init_snapshot_db(db)
    rows = [
        {"trade_date": "2026-12-01", "code": "600000", "close_raw": 10.0, "close_qfq": 20.0},
        {"trade_date": "2026-12-02", "code": "600000", "close_raw": 10.5, "close_qfq": 21.0},
        {"trade_date": "2026-12-02", "code": "000001", "close_raw": 8.0, "close_qfq": 16.0},
    ]
    write_snapshot_rows(rows, db_path=db)


def test_close_qfq_map_returns_adjusted_closes(tmp_path: Path) -> None:
    db = tmp_path / "s.db"
    _seed(db)
    out = read_close_qfq_map(["2026-12-02"], db_path=db)
    assert out == {"2026-12-02": {"600000": 21.0, "000001": 16.0}}


def test_close_qfq_map_empty_input_and_missing_db(tmp_path: Path) -> None:
    assert read_close_qfq_map([], db_path=tmp_path / "s.db") == {}
    assert read_close_qfq_map(["2026-12-02"], db_path=tmp_path / "missing.db") == {}


def test_close_qfq_map_rejects_bad_date(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        read_close_qfq_map(["2026/12/02"], db_path=tmp_path / "s.db")


def test_trade_date_axis_is_sorted_unique(tmp_path: Path) -> None:
    db = tmp_path / "s.db"
    _seed(db)
    assert read_trade_date_axis("2026-12-01", "2026-12-02", db_path=db) == [
        "2026-12-01",
        "2026-12-02",
    ]
    assert read_trade_date_axis("2026-12-01", "2026-12-01", db_path=db) == ["2026-12-01"]
    assert read_trade_date_axis("2026-12-03", "2026-12-04", db_path=db) == []
```

- [ ] **Step 2: 运行确认失败** — `uv run pytest tests/data/test_snapshot_close_qfq_map.py -v` → `ImportError`（函数不存在）

- [ ] **Step 3: 写实现**（放在 `read_close_map` 之后，逐字镜像其纪律）

```python
def read_close_qfq_map(
    dates: Sequence[str], db_path: str | Path | None = None
) -> dict[str, dict[str, float]]:
    """批量读取若干交易日的全市场前复权收盘（``close_qfq``）→ ``{date: {code: close}}``。

    与 ``read_close_map`` 同款只读语义（不设 as_of 前视门；空库 → 空 dict）；前向
    记账用它保证分红/拆股不污染跨期收益。
    """
    normalized = [
        _parse_date_param(value, param="date").isoformat() for value in dates
    ]
    if not normalized:
        return {}
    placeholders = ", ".join("?" * len(normalized))
    try:
        conn = _connect_ro(db_path)
    except sqlite3.OperationalError:
        return {}
    try:
        rows = conn.execute(
            f"SELECT trade_date, code, close_qfq FROM market_snapshot "  # noqa: S608
            f"WHERE trade_date IN ({placeholders}) AND close_qfq IS NOT NULL",
            normalized,
        ).fetchall()
    finally:
        conn.close()
    out: dict[str, dict[str, float]] = {}
    for trade_date, code, close in rows:
        out.setdefault(str(trade_date), {})[str(code)] = float(close)
    return out


def read_trade_date_axis(
    start: str, end: str, *, db_path: str | Path | None = None
) -> list[str]:
    """``[start, end]`` 内 ``market_snapshot`` 的去重升序交易日轴；空库 → ``[]``。"""
    start_iso = _parse_date_param(start, param="start").isoformat()
    end_iso = _parse_date_param(end, param="end").isoformat()
    if start_iso > end_iso:
        return []
    try:
        conn = _connect_ro(db_path)
    except sqlite3.OperationalError:
        return []
    try:
        rows = conn.execute(
            "SELECT DISTINCT trade_date FROM market_snapshot "
            "WHERE trade_date >= ? AND trade_date <= ? ORDER BY trade_date",
            (start_iso, end_iso),
        ).fetchall()
    finally:
        conn.close()
    return [str(row[0]) for row in rows]
```

- [ ] **Step 4: 通过 + lint** — 目标测试全绿；`ruff check`/`format --check` 两文件无输出。

---

### Task 2: 存储层（两张表 + 分布原子写 + 记账读写）

**Files:**
- Modify: `src/finance_agent/screening/store.py`
- Test: `tests/screening/test_screening_forward_store.py`（新建）

**Interfaces:**
- Consumes: `_parse_trade_date`、`_connect`、`init_screening_db`、`POOLS`、`_run_statements_in_transaction`
- Produces:
  - DDL：`l2_score_distribution(trade_date, pool, symbol, composite_score, rank, PK(trade_date,pool,symbol))` + `idx_l2_score_dist_date_rank(trade_date,pool,rank)`；`l2_forward_scorecard(trade_date, pool, horizon, n_codes, top100_mean, bottom100_mean, random100_mean, universe_mean, rank_ic, deciles_json, computed_at, PK(trade_date,pool,horizon))`。
  - `rewrite_day_l2_board(trade_date, candidates, db_path=None, *, pool=POOL_MAIN, distribution: Sequence[tuple[str, float, int]] = ()) -> int`：扩展参数；同一事务内 DELETE 两张表当日该档 → 写 l2_candidates → 写 distribution。坏值（symbol 空/score 非有限/rank 非正整数）→ 整批不落且不清旧行。
  - `list_score_distribution(trade_date, *, db_path=None, pool=POOL_MAIN) -> list[dict]`：按 `rank, symbol` 升序，键 `trade_date/pool/symbol/composite_score/rank`。
  - `list_score_distribution_dates(*, limit: int, db_path=None) -> list[str]`：去重降序（`limit` 正整数）。
  - `upsert_forward_scorecard(rows: Sequence[dict], *, db_path=None) -> int`：单事务，按主键 upsert；行键 `trade_date/pool/horizon/n_codes/top100_mean/bottom100_mean/random100_mean/universe_mean/rank_ic/deciles_json/computed_at`；坏值 fail loud。
  - `list_forward_scorecard(*, pool=POOL_MAIN, horizon: int | None = None, limit: int | None = None, db_path=None) -> list[dict]`：按日期升序。

- [ ] **Step 1: 写失败测试**（要点）

```python
def test_distribution_written_and_replaced_atomically(tmp_path):
    db = tmp_path / "screening.db"
    board = [_candidate("600000", 1.0, 1), _candidate("000001", 0.5, 2)]
    dist = [("600000", 1.0, 1), ("000001", 0.5, 2)]
    rewrite_day_l2_board("2026-12-08", board, db_path=db, distribution=dist)
    assert [r["symbol"] for r in list_score_distribution("2026-12-08", db_path=db)] == ["600000", "000001"]
    # 重跑更小集合：旧分布行必须消失
    rewrite_day_l2_board("2026-12-08", board[:1], db_path=db, distribution=dist[:1])
    assert [r["symbol"] for r in list_score_distribution("2026-12-08", db_path=db)] == ["600000"]
    # 空分布（fallback 语义）→ 清空
    rewrite_day_l2_board("2026-12-08", board[:1], db_path=db, distribution=[])
    assert list_score_distribution("2026-12-08", db_path=db) == []

def test_distribution_bad_value_rolls_back_and_keeps_old_rows(tmp_path):
    # 先写一批好行；再用 rank=0 触发；断言旧行仍在（整批回滚）
    ...

def test_distribution_is_pool_namespaced(tmp_path):
    # main 与 microcap 同日互不覆盖
    ...

def test_forward_scorecard_upsert_is_idempotent_and_filtered(tmp_path):
    rows = [{"trade_date": "2026-12-08", "pool": "main", "horizon": 1, "n_codes": 100,
             "top100_mean": 0.001, "bottom100_mean": -0.001, "random100_mean": 0.0,
             "universe_mean": 0.0005, "rank_ic": 0.05, "deciles_json": "[]",
             "computed_at": "2026-12-09T17:20:00+08:00"}]
    assert upsert_forward_scorecard(rows, db_path=db) == 1
    assert upsert_forward_scorecard(rows, db_path=db) == 1  # 幂等
    assert len(list_forward_scorecard(pool="main", horizon=1, db_path=db)) == 1
    assert list_forward_scorecard(pool="microcap", db_path=db) == []
```

实现要点：新增 `_DIST_DELETE_SQL` / `_DIST_UPSERT_SQL` / `_DIST_ROW` 校验函数；`rewrite_day_l2_board` 在现有事务内先 DELETE `l2_score_distribution`，再在 `if payload:` 后 `if dist_payload: conn.executemany(...)`；`_dist_payload` 在事务**之前**算好（坏值直接抛，旧行不动）。

- [ ] **Step 2/3/4: red → 实现 → green + lint**（同上）。

---

### Task 3: 日批写入全量分布

**Files:**
- Modify: `src/finance_agent/screening/pipeline.py`（约 475–511 行）
- Test: `tests/screening/test_pipeline.py`（追加 3 个用例）

**变更：**
```python
        candidates = ranked_all[:l2_top_n]
        distribution = [(c.symbol, c.composite_score, c.rank) for c in ranked_all]
    else:
        ...
        candidates = liquidity_fallback_rank(...)
        distribution = []

    ...
    rewrite_day_l2_board(
        trade_date, candidates, db_path=db_path, pool=pool, distribution=distribution
    )
```
（注意：`ranked_all` 的 `rank` 由 `rank_universe(top_n=len(passed))` 赋为 1..N，正是全量名次。）

- [ ] **Test 1**：因子模式批次 ok → `list_score_distribution` 行数 == 返回的 `l1_passed`，rank 连续 1..N；`l2_candidates` 行数 == `l2_top`（≤ Top-N）。
- [ ] **Test 2**：fallback 模式批次（无可打分因子）→ 分布为空。
- [ ] **Test 3**：同日重跑更小集合 → 分布无幽灵行（与 l2_candidates 一致）。
- [ ] 实现 → 全绿 + `tests/screening` 全量回归。

---

### Task 4: 记账纯函数（`screening/forward.py`）

**Files:**
- Create: `src/finance_agent/screening/forward.py`
- Test: `tests/screening/test_screening_forward.py`（新建）

**Interfaces:**
```python
HORIZONS: tuple[int, ...] = (1, 5, 20)
SCORECARD_SEED: int = 20261209
ARREARS_TRADING_DAYS: int = 25

def compute_day_scorecard(
    *,
    trade_date: str,
    pool: str,
    distribution: Sequence[tuple[str, float]],  # (symbol, composite_score) 已按 rank 升序
    close_by_date: Mapping[str, Mapping[str, float]],
    trade_dates: Sequence[str],
) -> list[dict[str, Any]]:
    """单日单档：对每个 h（t+h 在 trade_dates 内且收盘可得）产出一行；否则跳过该 h。"""
```
实现要点：
- `idx = trade_dates.index(trade_date)`；`t+h` 不存在 → 跳过该 h。
- 每 h：`ret[code] = close[t+h][code]/close[t][code] - 1`，仅两者均有限且 >0；无收益的 code 从该 h 的所有分组剔除。
- Top-100：score 降序、symbol 升序取前 100；底部 100：取最后 100；随机 100：`default_rng([SCORECARD_SEED, int(trade_date.replace("-","")), 0 if pool=="main" else 1]).choice(sorted(codes), size=min(100, n), replace=False)`；全市场 = 共同有效 codes。
- `rank_ic`：score 秩 vs ret 秩的 Pearson（共同有效；<30 → None）。
- deciles：`qcut(scores, 10, duplicates="drop")`；桶数 <5 → `None`；否则 `{"0": mean, ...}`。
- 返回行含 `n_codes`（全市场有效数）、四个均值（float 或 None）、`rank_ic`、`deciles_json`（`json.dumps` 或 None）。
- 确定性：同输入两次调用逐位一致（含随机基线）。

- [ ] 测试：构造 300 只、分数=排名、收益=分数×0.001（加噪声 0）→ top>uni>bottom、rank_ic≈1、十分位单调；缺 20 日收盘 → 只出 1/5；缺部分代码收益 → 该 code 从分组剔除（n 减少）、不补 0；同输入两次相等；桶数 4 → deciles None。

---

### Task 5: 日频作业 + 注册

**Files:**
- Create: `src/finance_agent/screening/forward_job.py`
- Modify: `src/finance_agent/outcome/ops/jobs.py`（`JOB_IDS`/`JOB_LABELS`/`JOB_FUNCS`/`SCHEDULES`）、`src/finance_agent/outcome/scheduler.py`（`add_job` + wrapper）
- Test: `tests/screening/test_screening_forward_job.py`（新建）、`tests/outcome/test_ops_jobs.py`、`tests/outcome/test_scheduler.py`（计数 33→34、34→35）

**Interfaces:**
```python
def run_l2_forward_scorecard(
    *,
    db_path: str | Path | None = None,
    snapshot_db_path: str | Path | None = None,
    as_of: str | None = None,
    arrears_days: int = ARREARS_TRADING_DAYS,
) -> dict[str, Any]:
    """对最近 arrears_days 个有分布的 (date,pool) 记账；返回 {dates, rows_written, pending}。"""
```
实现要点：
- `dates = list_score_distribution_dates(limit=arrears_days, db_path=db_path)`；空 → `{"dates": 0, "rows_written": 0, "pending": 0}`。
- `end = as_of or dates[0]`；`axis = read_trade_date_axis(dates[-1], end, db_path=snapshot_db_path)`；`closes = read_close_qfq_map(axis, db_path=snapshot_db_path)`。
- 对每个 date、pool in `("main","microcap")`：`dist = list_score_distribution(date, pool=pool)`；空则跳过；`compute_day_scorecard(...)`；`upsert_forward_scorecard(rows)`（单事务）。
- `pending` = 因 t+h 不可得跳过的 (date,pool,h) 数。
- 异常上抛（run_job 记 failed）；单日行先在内存算完再 upsert（不写部分行）。
- 注册：`JOB_IDS` 在 `factor_diagnostics_daily` 之后插入 `"l2_forward_scorecard_daily"`（monthly 之前）；label `"L2 前向记账"`；`SCHEDULES` `{"day_of_week":"mon-fri","hour":17,"minute":20,"timezone":"Asia/Shanghai"}`；`scheduler.start_scheduler()` 里 `add_job(_l2_forward_job, _cron_for("l2_forward_scorecard_daily"), id=..., replace_existing=True, **_JOB_MISFIRE_KW)`；wrapper 用 `_with_retry`。

- [ ] 测试：合成 snapshot（多日 close_qfq）+ 分布 → 作业写行；T+20 未到期 pending>0 且无 h=20 行；重跑同值；`run_job("l2_forward_scorecard_daily")` 注册可跑；注册表计数更新。

---

### Task 6: 查询 API

**Files:**
- Modify: `src/finance_agent/api.py`（screening 路由段，约 3452 行后）
- Test: `tests/test_api_screening.py`（追加）

**Interfaces:**
```python
ScreeningHorizon = Literal[1, 5, 20]

@app.get("/api/screening/forward-scorecard")
async def screening_forward_scorecard(
    pool: ScreeningPoolTier = "main",
    horizon: ScreeningHorizon = 1,
    days: int = 90,
) -> dict[str, Any]:
```
- `days` clamp `max(1, min(days, 500))`；读 `list_forward_scorecard(pool=pool, horizon=horizon, limit=days)`；`asyncio.to_thread` 包裹。
- 返回 `{"pool","horizon","series":[...],"summary":{"n","mean_top_minus_random","mean_top_minus_universe","mean_rank_ic","win_rate_top_minus_random","t_top_minus_random","start","end"},"caveats":[5 条]}`；`n < 5` 时 summary 的 mean/t/win_rate 置 `None` 并加 `"insufficient": true`。
- 测试：空表 → series=[]、insufficient；播种 6 行 → 汇总数值；`horizon=2` → 422；pool 过滤。

---

### Task 7: 前端面板 + 播种 + E2E + 两处清单

**Files:**
- Create: `frontend/src/pages/screening/L2ForwardScorecardCard.tsx`
- Modify: `frontend/src/pages/screening/ScreeningPage.tsx`（挂在精选池卡片之后，传 `poolTier`）
- Modify: `src/finance_agent/testing_seed.py`（`screening.forward_scorecard` 播种）
- Modify: `frontend/src/test/screeningL2Forward.test.tsx`（新建）
- Modify: `tests/e2e/playwright/tests/screening-page.spec.ts`（新用例）
- Modify: `tests/e2e/playwright/tests/eval-ops-console.spec.ts`（JOB_IDS 33→34）、`daily-ops.spec.ts`（计数 33→34 与顺序索引）

**面板要求：**
- 根 `data-testid="l2-forward-card"`；标题「L2 前向记账」；副标题含日期范围与 `n`。
- 三态：`l2-forward-loading` / `l2-forward-empty`（`样本积累中（n=X）`，n<5）/ 正常（`l2-forward-summary` 表 + `l2-forward-chart` 累计超额曲线 + `l2-forward-caveats` 五条脚注）。
- 抓取 `/api/screening/forward-scorecard?pool=${poolTier}&horizon=1&days=90`；`useEffect` 随 poolTier 重取；失败 `l2-forward-error`。
- vitest：fetch mock 三态 + 切档重取。
- E2E：seed `screening_forward` 行后断言摘要/脚注；空态断言；不 mock 业务接口。

**两处清单**：`eval-ops-console.spec.ts` 的 `JOB_IDS` 插入 `l2_forward_scorecard_daily`（后端顺序，monthly 之前）；`daily-ops.spec.ts` 的 `toHaveCount` 与 `nth()` 按 **schedule-time 排序**插入 17:20 位置（在 17:15 诊断之后、20:30 日报之前）。

---

### Task 8: 部署与人工验证（人工闸）

**前置（只读检查）**：`GET /api/sessions`、`GET /api/v1/ops/jobs` 零 running；当前时间不在交易日 15:30–17:10 / 17:55–20:45；`git status` 定界改动。

- [ ] 后端验证：`uv run pytest tests/screening tests/data tests/outcome/test_ops_jobs.py tests/outcome/test_scheduler.py tests/test_api_screening.py -v` 全绿；`ruff check` / `format --check` 改动文件；前端 `npm test`、`npm run build` 通过。
- [ ] E2E 门禁：按 `docs/project-workflow.md` §5.6 的本机 CI 对齐跑法跑 `screening-page` + `eval-ops` + `daily-ops`（停 app 容器腾端口、`CI=1`、置空 LLM key 跳 @live）。
- [ ] 部署（**owner 确认后**）：backend `docker compose restart backend`（src 为 bind mount，无需重建）；frontend `docker compose up -d --build frontend`。
- [ ] 手动跑一次：`POST /api/v1/ops/jobs/l2_forward_scorecard_daily/run`；核对 `l2_forward_scorecard` 当日/历史回补行数、`pending` 与 T+20 缺失符合预期；打开 `/screening` 看面板三态。
- [ ] 人工验证报告落 `tests/validation/2026-12-XX-l2-forward-scorecard.md`（≥5 交易日实跑读数 + 存量 36 日回补预览 + 口径核对）。
- [ ] 归档：`openspec` sync + archive（tasks 全勾、验证报告、E2E 门禁通过）。

---

## 附：验收清单

- [ ] `l2_score_distribution` 每日行数 = L1 通过数；`l2_candidates` 仍 Top-N；重跑无幽灵行；降级批次无分布行。
- [ ] 记账：h=1/5/20 按可得性写入；重跑逐位一致；缺失收益不补 0；随机基线确定。
- [ ] 作业注册五处一致；`JOB_IDS` 计数测试、eval-ops JOB_IDS、daily-ops 顺序三处同步。
- [ ] API 过滤/空态/样本不足语义正确；面板三态与五条脚注；E2E 门禁通过。
- [ ] 部署后手动 run 成功；≥5 交易日面板出序列；≥20 交易日 T+20 首行。

---

## 执行结果（2026-12-10）

- Task 1–7 全部完成（TDD：红 → 绿 → lint/format），Task 8 实施级验证与部署完成。
- 证据：后端定向 476 passed / `tests/outcome` 1015 passed；前端 996 passed + build 通过；
  E2E 逐文件独立运行 `screening-page` 14 passed、`daily-ops` 6 passed、eval-ops 5 passed。
- 部署：停/起 backend+frontend（bind mount 热重载），`/api/health` ok；
  作业 `l2_forward_scorecard_daily` 注册 17:20，手动 run run_id 1282 status=ok（零分布期 noop）。
- 修正：存量 36 日无法回补（无全量分布历史）——记账起点 2026-12-10，T+1 首行预计 12-11。
- 遗留：≥5 交易日真实读数核验（tasks.md 末项未勾，delta 暂不归档）。
- 报告：`tests/validation/2026-12-10-l2-forward-scorecard.md`。
