# Track-Record Executable Caliber Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 战绩页新增「只做多可执行净值」并把它作为赚钱头条；原「虚拟结算」改名「多空判断力记分卡」；「执行损耗」拆为口径差与真实执行差；新增方向分拆胜率。

**Architecture:** 后端在 `metrics.py` 新增只做多序列（按需从 `daily_marks` 计算，不落表），`model.py` 新增按方向胜率，`api.py` 总览新增 `executable` / `paper.gap_split` / `portfolio.caliber` / `win_rate_by_direction`；`testing_seed` 增加 `daily_marks` 造数供 E2E；前端战绩页新增可落袋口径面板（三线图 + 拆分读数 + 样本门槛）并改名图例/损耗标注；E2E 更新既有断言并新增口径拆分场景。

**Tech Stack:** Python 3.12 / FastAPI / SQLite（`daily_marks` 只读计算）/ React 18 + TS + ECharts / Playwright。

## Global Constraints

- 口径先改 `docs/evals/metrics.md` §1.25（已登记）。
- 不改：结算/判定状态机、`equity_curve` 持久化口径、paper broker、合并 `win_rate` 口径。
- 只做多口径：仅 `direction='long'`，排除 `neutral` 与 `duplicate_of_day`；沿用标的去重 + 等权 + 首盯市日贡献 0；首盯市日归一 1.0。
- 只做多交易日数 < 30 → `sufficient_for_metrics=false`，不展示年化/夏普。
- 拆分（同一共同窗口，均按窗口首日归一）：口径差 = 记分卡 − 只做多；真实执行差 = 仿真成交 − 只做多；总差 = 记分卡 − 仿真成交。gap 字段保留 1 位小数，其余百分比 2 位。
- E2E 红线：禁止 mock 业务接口；测试数据经 `TESTING=1` 的 `/api/test/seed` 落库。

---

### Task 1: 只做多净值序列（metrics.py）

**Files:**
- Modify: `src/finance_agent/outcome/track_record/metrics.py`（在 `build_equity_curve_points` 之后新增）
- Test: `tests/outcome/test_track_record_long_only_nav.py`（新建）

**Interfaces:**
- Produces: `build_long_only_nav_points(db_path: Any = None) -> list[dict[str, Any]]`，元素 `{"date": str, "agent_nav": float}`，首点 1.0。

- [ ] **Step 1: 写失败测试**

```python
"""只做多可执行净值序列（metrics.md §1.25）。"""
from finance_agent.outcome.track_record.model import (
    init_track_record_tables, insert_daily_mark, insert_prediction,
)
from finance_agent.outcome.track_record.metrics import build_long_only_nav_points


def _pred(db, pid, symbol, direction, status="open"):
    insert_prediction(
        prediction_id=pid, symbol=symbol, direction=direction, status=status,
        created_at="2026-12-01T18:00:00", horizon_days=20, confidence=0.6,
        benchmark="000300", entry_price=10.0, source_type="live", db_path=db,
    )


def test_long_only_series_excludes_short_and_neutral(tmp_path):
    db = tmp_path / "t.db"
    init_track_record_tables(db_path=db)
    _pred(db, "p_long", "600000", "long")
    _pred(db, "p_short", "600001", "short")
    _pred(db, "p_neu", "600002", "neutral")
    insert_daily_mark("p_long", "2026-12-01", 10.0, 0.0, 0.0, None, db_path=db)
    insert_daily_mark("p_short", "2026-12-01", 10.0, 0.0, 0.0, None, db_path=db)
    insert_daily_mark("p_neu", "2026-12-01", 10.0, 0.0, 0.0, None, db_path=db)
    insert_daily_mark("p_long", "2026-12-02", 11.0, 0.10, 0.10, None, db_path=db)
    insert_daily_mark("p_short", "2026-12-02", 9.0, 0.10, 0.10, None, db_path=db)

    pts = build_long_only_nav_points(db_path=db)

    assert [p["date"] for p in pts] == ["2026-12-01", "2026-12-02"]
    assert pts[0]["agent_nav"] == 1.0
    assert pts[1]["agent_nav"] == 1.1  # 只吃 long 的 +10%，short 的 +10% 不进
```

- [ ] **Step 2: 运行确认失败** — `pytest ... -k long_only` → ImportError/AttributeError
- [ ] **Step 3: 实现**

```python
def build_long_only_nav_points(db_path: Any = None) -> list[dict[str, Any]]:
    """只做多可执行净值序列（仅 long 方向；回避/看空不产生仓位）。

    口径见 metrics.md §1.25：人口 = direction='long' 的日主观点（排除 neutral 与
    duplicate_of_day）；沿用 §1.12 组合聚合（标的去重 + 当日同标的平均 + 1/M 等权 +
    首盯市日贡献 0）；首盯市日归一 1.0。按需从 daily_marks 计算，不落表、不改
    equity_curve 持久化口径。
    """
    from finance_agent.outcome.track_record.model import (
        duplicate_prediction_ids,
        list_daily_marks,
        prediction_ids_by_direction,
        prediction_symbols,
    )

    marks = list_daily_marks(db_path=db_path)
    excl = (
        prediction_ids_by_direction("neutral", db_path=db_path)
        | prediction_ids_by_direction("short", db_path=db_path)
        | duplicate_prediction_ids(db_path=db_path)
    )
    rets = daily_portfolio_returns(
        marks,
        exclude_prediction_ids=excl,
        symbol_by_prediction=prediction_symbols(db_path=db_path),
    )
    nav = 1.0
    points: list[dict[str, Any]] = []
    for d in sorted(rets):
        nav *= 1.0 + rets[d]
        points.append({"date": d, "agent_nav": round(nav, 6)})
    return points
```

- [ ] **Step 4: 运行确认通过**
- [ ] **Step 5: 提交** `feat(track-record): 只做多可执行净值序列 (#issue)`

---

### Task 2: 方向分拆胜率（model.py）

**Files:**
- Modify: `src/finance_agent/outcome/track_record/model.py`（`avoidance_stats` 之前）
- Test: `tests/outcome/test_track_record_direction_stats.py`（新建）

**Interfaces:**
- Produces: `direction_win_rate(source_type=None, db_path=None, version_seq=None, horizon_days=None) -> dict[str, dict]`，键 `"long"`/`"short"`，值 `{"wins","losses","settled","win_rate"|None,"avg_excess"}`；`settled < MIN_SETTLED_FOR_WINRATE(10)` → `win_rate=None`。

- [ ] **Step 1: 失败测试**（造 2 long（1 胜 1 负）+ 12 short（10 胜 2 负）：long 胜率 None、short 10/12）
- [ ] **Step 2: 运行确认失败**
- [ ] **Step 3: 实现**（单查询按方向聚合，wins=`SUM(status='resolved_win')`；门槛局部导入 `readout.MIN_SETTLED_FOR_WINRATE`）
- [ ] **Step 4: 运行确认通过**
- [ ] **Step 5: 提交**

---

### Task 3: 总览装配（api.py）

**Files:**
- Modify: `src/finance_agent/api.py`（`_PAPER_CURVE_NOTE` / `_paper_overview_block` / `track_record_overview`）
- Test: `tests/test_api_track_record_executable.py`（新建）

**Interfaces:**
- Produces（总览响应新增）：`executable{series,first_date,last_date,trading_days,period_return_pct,sufficient_for_metrics,note}`；`paper.gap_split{window_start,window_end,series[],virtual_pct,long_only_pct,paper_pct,caliber_gap_pct,execution_gap_pct,total_gap_pct,note}|None`；`portfolio.caliber="long_short_scorecard"`、`portfolio.caliber_label="多空判断力记分卡"`、`portfolio.includes_short=true`；`win_rate_by_direction{long,short}`。
- Consumes: Task 1 `build_long_only_nav_points`、Task 2 `direction_win_rate`。

- [ ] **Step 1: 失败测试**（tmp 库 seed：4 个 long/短期看空 predictions + 对应 daily_marks + equity_curve 2 点 + paper_equity 2 行；断言 executable 序列/区间收益/`sufficient_for_metrics=false`、gap_split 三数与两差、`portfolio.caliber`、`win_rate_by_direction` 门槛）
- [ ] **Step 2: 运行确认失败**
- [ ] **Step 3: 实现**

```python
_EXECUTABLE_MIN_TRADING_DAYS = 30
_EXECUTABLE_NOTE = "只做多可执行口径：仅 long 观点（回避/看空不产生仓位），基期为首盯市日"

def _executable_overview_block(as_of: str) -> dict[str, Any] | None:
    from finance_agent.outcome.track_record.metrics import build_long_only_nav_points
    points = [p for p in build_long_only_nav_points() if str(p["date"]) <= as_of]
    if not points:
        return None
    first, last = points[0], points[-1]
    days = len(points)
    return {
        "series": points,
        "first_date": first["date"],
        "last_date": last["date"],
        "trading_days": days,
        "period_return_pct": round((last["agent_nav"] / first["agent_nav"] - 1.0) * 100, 2),
        "sufficient_for_metrics": days >= _EXECUTABLE_MIN_TRADING_DAYS,
        "note": _EXECUTABLE_NOTE,
    }
```

`_paper_overview_block(as_of, long_only: dict[str, float] | None = None)` 增 `gap_split`（共同日 = 三序列交集，首日归一；gap 字段 1 位小数）。总览里先算 `executable`，再传 `{p["date"]: p["agent_nav"] for p in executable["series"]}`；`_PAPER_CURVE_NOTE = "同一批决策同一基准期；记分卡与仿真成交的差值为总差（含看空不可执行的口径差）"`。

- [ ] **Step 4: 运行确认通过**
- [ ] **Step 5: 提交**

---

### Task 4: 造数端点（评估结论：无需改动）

**Files:** 无

`testing_seed.run_test_seed` 的 `track_record.predictions[]` 已支持**行内 `marks`**
（`row.marks` → `insert_daily_mark`），E2E 可直接为每条预测造盯市序列，无需新增
顶层 `daily_marks` 键。原计划的改动取消（不扩面）。


---

### Task 5: 前端（TrackRecordPage / types / vitest）

**Files:**
- Modify: `frontend/src/types.ts`、`frontend/src/pages/trackRecord/TrackRecordPage.tsx`
- Test: `frontend/src/test/paperCurve.test.tsx`（改断言）、`frontend/src/test/executableCaliber.test.tsx`（新建）

**Interfaces:**
- 图例文案：`多空判断力记分卡` / `仿真成交`；`exec-loss` 文案 `总差（含口径差）: -1.2%`；`paper-note` 透传后端 note。
- 新面板 `data-testid="track-record-executable"`：只做多区间收益（`period_return_pct`）+ 窗口/交易日数 + 样本不足标注（`data-testid="executable-sample-caveat"`）+ 三线图（`data-testid="caliber-split-chart"`，series 名 `只做多可执行`/`多空判断力记分卡`/`仿真成交`）+ 拆分行（`data-testid="caliber-gap"` / `execution-gap` / `total-gap`，含窗口）。
- 方向胜率行 `data-testid="win-rate-by-direction"`：`看多 W/L（胜率或—） · 看空 W/L（胜率或—）`。

- [ ] Step 1 改/写失败测试 → Step 2 红 → Step 3 实现 → Step 4 `npm test` 绿 → Step 5 提交。

---

### Task 6: E2E 与门禁

**Files:**
- Modify: `tests/e2e/playwright/tests/paper-broker.spec.ts`
- Create: `tests/e2e/playwright/tests/track-record-executable-caliber.spec.ts`

- [ ] Step 1 更新 `paper-broker.spec.ts` 文案断言（`多空判断力记分卡` / `总差（含口径差）: -1.2%` / note 新措辞）
- [ ] Step 2 新增 spec：seed `predictions`（1 long + 1 short + 1 neutral）+ `daily_marks`（3 日）+ `equity_curve` + `paper_equity` → 断言 `track-record-executable` 可见、三线图 legend、口径差/真实执行差数值、`win-rate-by-direction` 可见
- [ ] Step 3 本机按 CI 对齐跑法跑 track-record 专属套件（非红线窗口；停容器前查 0 running + 作业空闲 + 静默看门狗）
- [ ] Step 4 全绿后落 `tests/validation/2026-12-07-update-track-record-executable-caliber-validation.md`（含 E2E 报告路径与生产读数抽查）
