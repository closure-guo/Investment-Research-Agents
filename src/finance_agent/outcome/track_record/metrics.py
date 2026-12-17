"""add-track-record-stage-b：组合净值与风险收益指标引擎（P4 收益与风险成对）。

输入为 daily_marks（每观点每日累计收益 cum_return + 基准价），产出：
- 组合日收益：等权 1/N（当日有盯市的 N 条观点日收益均值；空仓记 0；
  缺数据观点当日不计入 N —— 停牌/无行情不按 0 惩罚）
- 净值曲线：agent 净值（自 1.0 累积）与基准净值（同日期序列）
- 指标：年化收益/波动率/夏普（逐日 rf：中债国债 1Y 库内序列，回退链
  carry-forward → 常数 TRACK_RISK_FREE_RATE，默认 2%；见 risk_free.py）/
  最大回撤/风险分 clip(round(0.6*dd% + 0.4*vol%), 1, 10)（映射表配置化）
"""

from __future__ import annotations

import logging
import math
import os
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)

RISK_FREE_RATE = float(os.getenv("TRACK_RISK_FREE_RATE", "0.02"))

# 风险分 → 标签 映射表（配置化：改此处即可调整分档）
RISK_LABELS: tuple[tuple[tuple[int, int], str], ...] = (
    ((1, 3), "低"),
    ((4, 6), "中"),
    ((7, 8), "高"),
    ((9, 10), "极高"),
)

_TRADING_DAYS = 252


def risk_score_from(
    max_drawdown: float | None,
    volatility: float | None,
) -> int | None:
    """风险分 = clip(round(0.6*d% + 0.4*v%), 1, 10)。输入为小数。"""
    if max_drawdown is None or volatility is None:
        return None
    score = round(0.6 * max_drawdown * 100 + 0.4 * volatility * 100)
    return max(1, min(10, score))


def risk_label_from(score: int | None) -> str | None:
    if score is None:
        return None
    for (lo, hi), label in RISK_LABELS:
        if lo <= score <= hi:
            return label
    return None


@dataclass
class PortfolioMetrics:
    """指标计算结果；缺数据字段为 None。"""

    annual_return: float | None = None
    volatility: float | None = None
    sharpe: float | None = None
    max_drawdown: float | None = None
    risk_score: int | None = None
    risk_label: str | None = None
    beta: float | None = None
    jensen_alpha: float | None = None
    nav_points: list[dict[str, Any]] = field(default_factory=list)


def daily_portfolio_returns(
    marks: list[dict[str, Any]],
    calendar_dates: list[str] | None = None,
    exclude_prediction_ids: set[str] | None = None,
    symbol_by_prediction: Mapping[str, str] | None = None,
) -> dict[str, float]:
    """按日聚合组合收益：每观点日收益 = 当日 cum_return - 前一盯市日 cum_return。

    首盯市日贡献 0（现金口径）：入场→首盯市日的漂移不进组合净值（incident 032
    根因 C），组合日收益纯盯市差分、对坏参考价免疫。

    仓位单位是**标的**不是观点（update-track-record-symbol-aggregation，
    metrics.md §1.12② 2026-11-04 修订）：同一标的多条观点先取当日收益算术平均
    （一只票只占一个仓位），再按当日有盯市的去重标的数等权。传
    ``symbol_by_prediction`` 时启用该口径；缺省退化为按观点聚合（既有调用与
    测试的兼容路径）。

    传入 calendar_dates（基准交易日历）时序列覆盖首个盯市日以来全部交易日，无盯市
    交易日（空仓/整体缺数据）记 0；缺省维持 marks-only 口径。
    exclude_prediction_ids 把 neutral 方向观点排除出组合聚合（根因 A）。
    """
    excl = exclude_prediction_ids or set()
    by_pred: dict[str, list[tuple[str, float]]] = defaultdict(list)
    for m in marks:
        if m.get("cum_return") is None:
            continue
        if m["prediction_id"] in excl:
            continue
        by_pred[m["prediction_id"]].append((str(m["mark_date"]), float(m["cum_return"])))
    for pts in by_pred.values():
        pts.sort()

    per_pred: dict[str, dict[str, float]] = {}
    for pid, pts in by_pred.items():
        daily: dict[str, float] = {}
        prev: float | None = None
        for d, cum in pts:
            daily[d] = cum - prev if prev is not None else 0.0
            prev = cum
        per_pred[pid] = daily

    if calendar_dates:
        all_marked = [d for dd in per_pred.values() for d in dd]
        if not all_marked:
            return {}
        first_mark = min(all_marked)
        # 日历骨架之外保留 mark 日期：基准日 K 滞后/截断时个股新鲜 mark 不得静默丢弃
        dates = sorted({d for d in calendar_dates if d >= first_mark} | set(all_marked))
    else:
        dates = sorted({d for dd in per_pred.values() for d in dd})

    symbol_map = symbol_by_prediction or {}
    out: dict[str, float] = {}
    for d in dates:
        by_symbol: dict[str, list[float]] = defaultdict(list)
        for pid in per_pred:
            if d in per_pred[pid]:
                # 映射缺失时以 prediction_id 充当标的：退化为逐观点聚合，不静默丢仓位
                by_symbol[symbol_map.get(pid) or pid].append(per_pred[pid][d])
        if by_symbol:
            out[d] = sum(sum(v) / len(v) for v in by_symbol.values()) / len(by_symbol)
        else:
            out[d] = 0.0
    return out


def _benchmark_returns(marks: list[dict[str, Any]]) -> dict[str, float]:
    """基准日收益：同日期序列上 benchmark_price 的逐日变化（首日为 0 基准）。"""
    by_date: dict[str, float] = {}
    for m in marks:
        if m.get("benchmark_price") is None:
            continue
        d = str(m["mark_date"])
        by_date.setdefault(d, float(m["benchmark_price"]))
    dates = sorted(by_date)
    out: dict[str, float] = {}
    prev: float | None = None
    for d in dates:
        out[d] = by_date[d] / prev - 1.0 if prev else 0.0
        prev = by_date[d]
    return out


def _benchmark_curve(
    dates: list[str], benchmark_by_date: Mapping[str, float]
) -> tuple[dict[str, float], dict[str, float]]:
    """基准净值与日收益（calendar 口径）。

    - 净值：缺口日用前值填充（图线不断点，§1.12④）；
    - 日收益：只在「当日与前一**交易日**都有真实收盘」时产出。缺日当天与其后
      一日都不配对——把前值填充当 0 收益、或让次日产出跨两日收益，都会与组合
      单日收益错配（2026-11-20 事故：基准停在 11-19，当日被记 0 收益，组合
      +3.44% 全额进 α）。
    """
    cum: dict[str, float] = {}
    ret: dict[str, float] = {}
    base: float | None = None
    last: float | None = None
    prev_real_index: int | None = None
    for i, d in enumerate(dates):
        close = benchmark_by_date.get(d)
        has_real = close is not None and close > 0
        if has_real and close is not None:
            value = float(close)
            if base is None:
                base = value
                last = 1.0
            else:
                last = value / base
            if prev_real_index == i - 1 and last is not None:
                prev_level = cum.get(dates[i - 1])
                if prev_level:
                    ret[d] = last / prev_level - 1.0
            prev_real_index = i
        if last is not None:
            cum[d] = last
    return cum, ret


def _cum_nav(daily_returns: dict[str, float]) -> dict[str, float]:
    nav = 1.0
    out: dict[str, float] = {}
    for d in sorted(daily_returns):
        nav *= 1.0 + daily_returns[d]
        out[d] = nav
    return out


_BETA_MIN_PAIRS = 20


def _beta_alpha(
    rets: dict[str, float],
    bench_ret: dict[str, float],
    rf_daily: dict[str, float],
) -> tuple[float | None, float | None]:
    """组合 β（OLS 斜率）与年化 Jensen α；重叠对 < 20 → (None, None)。

    首个共同日期剔除：组合首日收益是相对入场日的口径混合点，基准首日恒 0，
    入对会污染斜率。α = mean(ra_t − rf_t − β×(rb_t − rf_t))×252，rf_t 逐日
    （update-risk-free-rate-source，与夏普同源）。
    """
    dates = sorted(set(rets) & set(bench_ret))[1:]  # 剔除首个共同日
    if len(dates) < _BETA_MIN_PAIRS:
        return None, None
    ra = [rets[d] for d in dates]
    rb = [bench_ret[d] for d in dates]
    n = len(dates)
    mu_a, mu_b = sum(ra) / n, sum(rb) / n
    cov = sum((rb[i] - mu_b) * (ra[i] - mu_a) for i in range(n))
    var = sum((rb[i] - mu_b) ** 2 for i in range(n))
    if var <= 0:
        return None, None
    beta = cov / var
    resid = [
        rets[d] - rf_daily.get(d, 0.0) - beta * (bench_ret[d] - rf_daily.get(d, 0.0)) for d in dates
    ]
    alpha = sum(resid) / len(resid) * 252
    return round(beta, 6), round(alpha, 6)


def compute_metrics_from_marks(
    marks: list[dict[str, Any]],
    risk_free_rate: float = RISK_FREE_RATE,
    rf_series: dict[str, float] | None = None,
    calendar_dates: list[str] | None = None,
    benchmark_by_date: dict[str, float] | None = None,
    exclude_prediction_ids: set[str] | None = None,
    symbol_by_prediction: Mapping[str, str] | None = None,
) -> PortfolioMetrics:
    """由 daily_marks 计算组合指标与双净值曲线。

    净值口径（incident 032 后）：agent 与 benchmark 双线以首个盯市日为基日归一
    1.0；观点首盯市日贡献 0，组合日收益纯盯市差分（入场参考价不进净值）。
    传入 calendar_dates（基准交易日历）时序列覆盖首个盯市日以来全部交易日，
    空仓日记 0，年化/波动 n = 交易日数；基准净值取 benchmark_by_date 按日历推进
    （缺失日沿用前值持平）；缺省退化为 marks-only 口径（基准取 marks 内
    benchmark_price）。

    无风险利率口径（update-risk-free-rate-source）：rf_series 为 date→年化小数
    的逐日序列（risk_free_series 已做库内回退链）；夏普 = mean(r_t − rf_t/252)
    /std_pop(r_t − rf_t/252)×√252，α 逐日 rf_t。rf_series 缺省/未覆盖日期 →
    常数 risk_free_rate 兜底。
    """
    excl = exclude_prediction_ids or set()
    if excl:
        marks = [m for m in marks if m["prediction_id"] not in excl]
    rets = daily_portfolio_returns(
        marks,
        calendar_dates=calendar_dates,
        symbol_by_prediction=symbol_by_prediction,
    )
    if not rets:
        return PortfolioMetrics()

    agent_cum = _cum_nav(rets)
    # 双线统一基日：agent 首个盯市日归一 1.0（真实累积/首日累积）
    dates = sorted(agent_cum)
    first_agent = agent_cum[dates[0]]
    agent_nav = {d: agent_cum[d] / first_agent for d in dates}
    bench_cum: dict[str, float] = {}
    bench_ret: dict[str, float] = {}
    if benchmark_by_date:
        # 净值缺口前值填充（图线）；β/α 只用相邻两日都有真实收盘的配对
        bench_cum, bench_ret = _benchmark_curve(dates, benchmark_by_date)
        bench_last = max(benchmark_by_date) if benchmark_by_date else None
        if bench_last is not None and bench_last < dates[-1]:
            logger.warning(
                "基准序列末日 %s 落后于组合末日 %s：β/α 跳过未覆盖日历日的配对",
                bench_last,
                dates[-1],
            )
    else:
        bench_ret = _benchmark_returns(marks)
        bench_cum = _cum_nav(bench_ret) if bench_ret else {}
    # rf 逐日解析：序列未覆盖日期 → 常数兜底（库内回退链在 risk_free_series）
    rf_annual = {
        d: (rf_series[d] if rf_series is not None and d in rf_series else risk_free_rate)
        for d in dates
    }
    rf_daily = {d: v / _TRADING_DAYS for d, v in rf_annual.items()}
    beta, jensen_alpha = _beta_alpha(rets, bench_ret, rf_daily)

    n = len(dates)
    final_nav = agent_cum[dates[-1]]
    annual = (final_nav ** (_TRADING_DAYS / n)) - 1.0 if n > 0 and final_nav > 0 else None

    ret_values = [rets[d] for d in dates]
    vol = (
        (sum((r - sum(ret_values) / n) ** 2 for r in ret_values) / n) ** 0.5
        * math.sqrt(_TRADING_DAYS)
        if n > 1
        else None
    )

    # 夏普：标准逐日超额定义 mean/std（总体）×√252（update-risk-free-rate-source）
    sharpe = None
    if n > 1:
        excess = [rets[d] - rf_daily[d] for d in dates]
        mu_e = sum(excess) / n
        sd_e = (sum((e - mu_e) ** 2 for e in excess) / n) ** 0.5
        if sd_e > 0:
            sharpe = mu_e / sd_e * math.sqrt(_TRADING_DAYS)

    drawdown = 0.0
    peak = 0.0
    for d in dates:
        peak = max(peak, agent_cum[d])
        if peak > 0:
            drawdown = min(drawdown, agent_cum[d] / peak - 1.0)
    max_dd = abs(drawdown) if n > 0 else None

    risk_score = risk_score_from(max_dd, vol)

    nav_points = [
        {
            "date": d,
            "agent_nav": round(agent_nav[d], 6),
            "benchmark_nav": round(bench_cum[d], 6) if d in bench_cum else None,
        }
        for d in dates
    ]
    return PortfolioMetrics(
        annual_return=round(annual, 6) if annual is not None else None,
        volatility=round(vol, 6) if vol is not None else None,
        sharpe=round(sharpe, 6) if sharpe is not None else None,
        max_drawdown=round(max_dd, 6) if max_dd is not None else None,
        risk_score=risk_score,
        risk_label=risk_label_from(risk_score),
        beta=beta,
        jensen_alpha=jensen_alpha,
        nav_points=nav_points,
    )


def _load_mark_context(
    db_path: Any = None,
    *,
    exclude_neutral: bool = True,
    exclude_short: bool = False,
    exclude_version_not: int | None = None,
    exclude_track_not: str | None = None,
) -> tuple[list[dict[str, Any]], set[str], dict[str, str]]:
    """统一加载 daily_marks + 排除集合 + 标的映射（调用期读 DB 路径）。"""
    from finance_agent.outcome.track_record.model import (
        duplicate_prediction_ids,
        list_daily_marks,
        prediction_ids_by_direction,
        prediction_ids_not_in_track,
        prediction_ids_not_in_version,
        prediction_symbols,
    )

    marks = list_daily_marks(db_path=db_path)
    excl: set[str] = set()
    if exclude_neutral:
        excl |= prediction_ids_by_direction("neutral", db_path=db_path)
    if exclude_short:
        excl |= prediction_ids_by_direction("short", db_path=db_path)
    excl |= duplicate_prediction_ids(db_path=db_path)
    if exclude_version_not is not None:
        excl |= prediction_ids_not_in_version(exclude_version_not, db_path=db_path)
    if exclude_track_not is not None:
        excl |= prediction_ids_not_in_track(exclude_track_not, db_path=db_path)
    return marks, excl, prediction_symbols(db_path=db_path)


def build_equity_curve_points(
    db_path: Any = None,
    calendar_dates: list[str] | None = None,
    benchmark_by_date: dict[str, float] | None = None,
    exclude_version_not: int | None = None,
    exclude_track_not: str | None = None,
) -> list[dict[str, Any]]:
    """读库内全部 daily_marks → 净值点序列（供 equity_curve 表与 API 共用）。

    calendar_dates/benchmark_by_date 由日批透传（基准交易日历与收盘）；缺省
    退化为 marks-only 口径。neutral 方向观点一律排除（incident 032 根因 A）；
    duplicate_of_day 行部署前残留的 marks 一并排除（§1.9-v2）——superseded
    行读数合法，保留。``exclude_version_not`` 给定时额外排除该政策段以外的
    观点（fix-analysis-pipeline-gaps 1.x：按段起算，净值为段内口径）；
    ``exclude_track_not`` 给定时额外排除该分析轨道以外的观点（5.x 同款）。
    """
    marks, excl, symbols = _load_mark_context(
        db_path,
        exclude_neutral=True,
        exclude_version_not=exclude_version_not,
        exclude_track_not=exclude_track_not,
    )
    return compute_metrics_from_marks(
        marks,
        calendar_dates=calendar_dates,
        benchmark_by_date=benchmark_by_date,
        exclude_prediction_ids=excl,
        symbol_by_prediction=symbols,
    ).nav_points


def build_long_only_nav_points(db_path: Any = None) -> list[dict[str, Any]]:
    """只做多可执行净值序列（仅 long 方向；回避/看空不产生仓位）。

    口径（metrics.md §1.25）：人口 = ``direction='long'`` 的日主观点（排除
    ``neutral`` 与 ``duplicate_of_day``）；沿用 §1.12 组合聚合——标的去重、
    当日同标的收益先平均、1/M 等权、首盯市日贡献 0（现金口径）、入场参考价
    不参与。首盯市日归一 1.0。按需从 ``daily_marks`` 计算，不落表、不改
    ``equity_curve`` 持久化口径（后者仍是多空判断力记分卡）。
    """
    marks, excl, symbols = _load_mark_context(db_path, exclude_neutral=True, exclude_short=True)
    rets = daily_portfolio_returns(
        marks,
        exclude_prediction_ids=excl,
        symbol_by_prediction=symbols,
    )
    nav = 1.0
    points: list[dict[str, Any]] = []
    for d in sorted(rets):
        nav *= 1.0 + rets[d]
        points.append({"date": d, "agent_nav": round(nav, 6)})
    return points


def compute_metrics_snapshot(
    db_path: Any = None,
    calendar_dates: list[str] | None = None,
    benchmark_by_date: dict[str, float] | None = None,
) -> dict[str, Any]:
    """聚合 predictions 统计 + 组合指标 → agent_metrics_daily 行内容。

    头条口径按 `horizon_days=DEFAULT_HORIZON_DAYS` 过滤（与 overview 同口径），
    避免日批快照把跨切点的 252 存量行混入同一读数（口径切点分段，metrics.md §1.9）。
    组合指标聚合排除 neutral 方向观点（incident 032 根因 A）与 duplicate_of_day
    行残留 marks（§1.9-v2）。
    """
    from finance_agent.outcome.track_record.judgment import DEFAULT_HORIZON_DAYS
    from finance_agent.outcome.track_record.model import (
        duplicate_prediction_ids,
        list_daily_marks,
        prediction_ids_by_direction,
        prediction_stats,
        prediction_symbols,
    )

    stats = prediction_stats(source_type=None, db_path=db_path, horizon_days=DEFAULT_HORIZON_DAYS)
    excl = prediction_ids_by_direction("neutral", db_path=db_path) | duplicate_prediction_ids(
        db_path=db_path
    )
    marks = list_daily_marks(db_path=db_path)
    # update-risk-free-rate-source：库内 rf 序列（空表 → risk_free_series 内部
    # 回退常数 TRACK_RISK_FREE_RATE，快照照常产出）
    from finance_agent.outcome.track_record.risk_free import risk_free_series

    rf_series = risk_free_series(sorted({str(m["mark_date"]) for m in marks}), db_path=db_path)
    pm = compute_metrics_from_marks(
        marks,
        rf_series=rf_series,
        calendar_dates=calendar_dates,
        benchmark_by_date=benchmark_by_date,
        exclude_prediction_ids=excl,
        symbol_by_prediction=prediction_symbols(db_path=db_path),
    )
    return {
        "sample_size": stats["total"],
        "settled": stats["settled"],
        "win_rate": stats["win_rate"],
        "avg_excess": stats["avg_excess"],
        "annual_return": pm.annual_return,
        "volatility": pm.volatility,
        "sharpe": pm.sharpe,
        "max_drawdown": pm.max_drawdown,
        "risk_score": pm.risk_score,
        "risk_label": pm.risk_label,
        "beta": pm.beta,
        "jensen_alpha": pm.jensen_alpha,
        "segment_json": "{}",
    }


def recompute_rf_metrics_history(db_path: Any = None) -> list[dict[str, Any]]:
    """rf 口径切换后重算 agent_metrics_daily 历史行（update-risk-free-rate-source）。

    as-of 纪律：重算某 metric_date 行只用 mark_date ≤ 该日数据；基准收益取
    marks 内 benchmark_price（marks-only 口径，不拉今日行情——as-of 保真）。
    聚合排除 neutral 方向观点（incident 032 根因 A）与 duplicate_of_day 行
    残留 marks（§1.9-v2）。
    只 UPDATE sharpe/beta/jensen_alpha 三列（rf 相关）；年化/波动/回撤/风险分
    口径未变，保留原值。返回逐行前后对照。
    """
    from finance_agent.outcome.track_record.model import (
        duplicate_prediction_ids,
        list_daily_marks,
        list_metric_dates,
        prediction_ids_by_direction,
        prediction_symbols,
        update_metrics_daily_columns,
    )
    from finance_agent.outcome.track_record.risk_free import risk_free_series

    marks_all = list_daily_marks(db_path=db_path)
    symbols = prediction_symbols(db_path=db_path)
    excl = prediction_ids_by_direction("neutral", db_path=db_path) | duplicate_prediction_ids(
        db_path=db_path
    )
    out: list[dict[str, Any]] = []
    for md in list_metric_dates(db_path=db_path):
        marks = [m for m in marks_all if str(m["mark_date"]) <= md]
        rets = daily_portfolio_returns(
            marks,
            exclude_prediction_ids=excl,
            symbol_by_prediction=symbols,
        )
        bench_ret = _benchmark_returns(marks)
        dates = sorted(rets)
        rf_daily = {
            d: v / _TRADING_DAYS for d, v in risk_free_series(dates, db_path=db_path).items()
        }
        n = len(dates)
        sharpe: float | None = None
        if n > 1:
            excess = [rets[d] - rf_daily[d] for d in dates]
            mu_e = sum(excess) / n
            sd_e = (sum((e - mu_e) ** 2 for e in excess) / n) ** 0.5
            if sd_e > 0:
                sharpe = round(mu_e / sd_e * math.sqrt(_TRADING_DAYS), 6)
        beta, alpha = _beta_alpha(rets, bench_ret, rf_daily)
        out.append(
            update_metrics_daily_columns(
                md, {"sharpe": sharpe, "beta": beta, "jensen_alpha": alpha}, db_path=db_path
            )
        )
    return out
