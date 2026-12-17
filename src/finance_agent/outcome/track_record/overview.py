"""战绩总览同步构建器（extract from api route；候选 12）。

聚合 predictions 统计、组合指标、只做多可执行口径、paper 仿真对齐块、同窗随机基准
与中性带口径披露。同步纯编排；API 路由经 ``asyncio.to_thread`` 调用避免阻塞事件
循环。所有 DB 路径由下层模型/存储调用期读取（不在 import 期捕获）。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from finance_agent.execution.store import list_paper_equity
from finance_agent.outcome.track_record import readout
from finance_agent.outcome.track_record.baseline import same_window_baseline
from finance_agent.outcome.track_record.judgment import (
    BAND_CUTOVER,
    BAND_FLOOR,
    BAND_VOL_MULTIPLIER,
    BAND_VOL_WINDOW_DAYS,
    DEFAULT_HORIZON_DAYS,
    DEFAULT_NEUTRAL_BAND,
)
from finance_agent.outcome.track_record.metrics import build_long_only_nav_points
from finance_agent.outcome.track_record.model import (
    avoidance_stats,
    direction_win_rate,
    get_agent,
    get_latest_metrics,
    latest_equity_date,
    list_agents,
    list_equity_curve,
    prediction_stats,
)

DISCLAIMER = "历史业绩不代表未来表现"

# update-track-record-executable-caliber（metrics.md §1.25）：三口径净值与拆分标注。
# 「虚拟结算」= 多空判断力记分卡（long+short，short 按做空记）；赚钱头条改只做多。
PAPER_CURVE_NOTE = "同一批决策同一基准期；记分卡与仿真成交的差值为总差（含看空不可执行的口径差）"
EXECUTABLE_MIN_TRADING_DAYS = 30
EXECUTABLE_NOTE = "只做多可执行口径：仅 long 观点（回避/看空不产生仓位），基期为首盯市日"
GAP_SPLIT_NOTE = "口径差 = 多空记分卡 − 只做多（看空不可执行）；真实执行差 = 仿真成交 − 只做多"


class InvalidVersionError(ValueError):
    """version 参数非法（API 层翻 422；文案保持历史逐字）。"""


def track_as_of() -> str:
    """北京时间日期（YYYY-MM-DD），战绩口径 as_of。"""
    return datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d")


def executable_overview_block(as_of: str) -> dict[str, Any] | None:
    """只做多可执行净值块（仅 long 方向；按需从 daily_marks 计算，不落表）。

    样本 < ``EXECUTABLE_MIN_TRADING_DAYS`` 时 ``sufficient_for_metrics=false``——
    调用方不得据短样本产出年化/夏普推论（§1.25）。
    """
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
        "period_return_pct": round((last["agent_nav"] / first["agent_nav"] - 1.0) * 100.0, 2),
        "sufficient_for_metrics": days >= EXECUTABLE_MIN_TRADING_DAYS,
        "note": EXECUTABLE_NOTE,
    }


def gap_split_block(
    virtual: dict[str, float],
    long_only: dict[str, float],
    paper: dict[str, float],
    as_of: str,
) -> dict[str, Any] | None:
    """三口径共同窗口对齐序列 + 拆分读数（均按窗口首日归一；gap 字段 1 位小数）。"""
    dates = sorted(d for d in long_only if d in virtual and d in paper and d <= as_of)
    if len(dates) < 2:
        return None
    base = dates[0]
    v0, l0, p0 = virtual[base], long_only[base], paper[base]
    if not v0 or not l0 or not p0:
        return None
    series: list[dict[str, Any]] = [
        {
            "date": d,
            "virtual_equity": round(virtual[d] / v0, 4),
            "long_only_equity": round(long_only[d] / l0, 4),
            "paper_equity": round(paper[d] / p0, 4),
        }
        for d in dates
    ]
    last = series[-1]
    virtual_pct = (last["virtual_equity"] - 1.0) * 100.0
    long_only_pct = (last["long_only_equity"] - 1.0) * 100.0
    paper_pct = (last["paper_equity"] - 1.0) * 100.0
    return {
        "window_start": base,
        "window_end": dates[-1],
        "series": series,
        "virtual_pct": round(virtual_pct, 2),
        "long_only_pct": round(long_only_pct, 2),
        "paper_pct": round(paper_pct, 2),
        "caliber_gap_pct": round(virtual_pct - long_only_pct, 1),
        "execution_gap_pct": round(paper_pct - long_only_pct, 1),
        "total_gap_pct": round(virtual_pct - paper_pct, 1),
        "note": GAP_SPLIT_NOTE,
    }


def paper_overview_block(
    as_of: str, long_only: dict[str, float] | None = None
) -> dict[str, Any] | None:
    """paper 仿真净值块：equity_curve（多空记分卡）与 paper_equity 共同日期对齐。

    对齐规则（计划 B3）：仅共同日期；两序列都只取 ``≤ as_of`` 的行（基期只向
    过去回退的防前视纪律对两条曲线同样适用）。paper_equity 是绝对权益（cash +
    持仓市值），虚拟序列是归一净值——按共同基期把 paper 缩放到虚拟净值同一
    标尺（基期两线重合），差值才可比；``loss_pct`` = 最新共同日
    ``(paper/virtual − 1) × 100`` 保留 1 位（**总差**，含口径差）。
    ``long_only``（日期→只做多净值）存在时追加 ``gap_split``（三口径共同窗口，
    口径差/真实执行差/总差）；无 paper 数据或无可对齐日期 → None（前端隐藏系列）。
    """
    paper_rows = [r for r in list_paper_equity() if str(r["trade_date"]) <= as_of]
    if not paper_rows:
        return None
    virtual = {
        str(r["curve_date"]): float(r["agent_nav"])
        for r in list_equity_curve()
        if str(r["curve_date"]) <= as_of and r["agent_nav"]
    }
    paper_map = {
        str(r["trade_date"]): float(r["equity"]) for r in paper_rows if float(r["equity"]) != 0.0
    }
    aligned = [
        (date, virtual[date], paper_map[date]) for date in sorted(paper_map) if date in virtual
    ]
    if not aligned:
        return None
    base_date, virtual_base, paper_base = aligned[0]
    series: list[dict[str, Any]] = [
        {
            "date": date,
            "virtual_equity": round(nav, 4),
            "paper_equity": round(equity / paper_base * virtual_base, 4),
        }
        for date, nav, equity in aligned
    ]
    latest = series[-1]
    loss_pct = round((latest["paper_equity"] / latest["virtual_equity"] - 1) * 100, 1)
    return {
        "series": series,
        "loss_pct": loss_pct,
        "base_date": base_date,
        "note": PAPER_CURVE_NOTE,
        "gap_split": (
            gap_split_block(virtual, long_only, paper_map, as_of) if long_only else None
        ),
    }


def resolve_epoch_filter(version: str | None) -> tuple[int | None, bool, bool, str | None]:
    """政策段过滤解析（fix-analysis-pipeline-gaps 1.x）。

    返回 ``(version_seq, epochs_registered, cross_epoch, epoch_label)``。
    ``version`` 语义：缺省 → 当前活跃段（已登记时），未登记/无活跃段 → 全量跨段；
    ``"all"`` → 全量跨段；整数 → 指定段。非法值 ``InvalidVersionError``。
    """
    agents = list_agents()
    registered = bool(agents)
    active = next((a for a in agents if a.get("retired_at") is None), None)
    if version is None:
        if active is not None:
            return (
                int(active["version_seq"]),
                registered,
                False,
                active.get("model_version"),
            )
        return None, registered, True, None
    if str(version).strip().lower() == "all":
        return None, registered, True, None
    try:
        seq = int(str(version).strip())
    except (TypeError, ValueError) as exc:
        raise InvalidVersionError("version 须为整数政策段序号或 'all'") from exc
    agent = get_agent(seq)
    label = agent.get("model_version") if agent else None
    return seq, registered, False, label


def build_track_record_overview(
    source: str | None = None,
    version: str | None = None,
    analysis_track: str | None = None,
) -> dict[str, Any]:
    """同步组装战绩总览载荷（字段/舍入/as_of/note 与历史 API 逐字一致）。"""
    version_seq, epochs_registered, cross_epoch, epoch_label = resolve_epoch_filter(version)
    as_of = track_as_of()
    stats = prediction_stats(
        source_type=source,
        version_seq=version_seq,
        horizon_days=DEFAULT_HORIZON_DAYS,
        analysis_track=analysis_track,
    )
    settled = stats["settled"]
    insufficient = settled < readout.MIN_SETTLED_FOR_WINRATE  # §1.9 红线唯一真相源（C6① 归一）
    avoidance = avoidance_stats(source, None, version_seq, analysis_track)
    legacy_all = prediction_stats(
        source_type=source,
        version_seq=version_seq,
        analysis_track=analysis_track,
    )
    metrics = get_latest_metrics()
    # as_of = 指标所依据净值数据日期，SHALL NOT 用快照写入日期冒充（incident 032）。
    latest_curve_date = latest_equity_date()
    portfolio = {
        "available": metrics is not None and latest_curve_date is not None,
        "annual_return": metrics.get("annual_return") if metrics else None,
        "volatility": metrics.get("volatility") if metrics else None,
        "sharpe": metrics.get("sharpe") if metrics else None,
        "max_drawdown": metrics.get("max_drawdown") if metrics else None,
        "risk_score": metrics.get("risk_score") if metrics else None,
        "risk_label": metrics.get("risk_label") if metrics else None,
        "beta": metrics.get("beta") if metrics else None,
        "jensen_alpha": metrics.get("jensen_alpha") if metrics else None,
        "as_of": latest_curve_date,
        # update-track-record-executable-caliber：本块口径 = long+short 记分卡
        # （short 按做空记），SHALL NOT 被表述为赚钱能力（§1.25）。
        "caliber": "long_short_scorecard",
        "caliber_label": "多空判断力记分卡",
        "includes_short": True,
    }
    # update-outcome-band-volatility-scaled（2026-11-28 拍板）：连续超额主读数 +
    # 同窗随机基准对照 + 波动率自适应带宽披露。三者均为只读观测，不改变判定状态机；
    # 存量 resolved 分类不回填（band_settled 只计切点后带带宽落库的行）。
    baseline = same_window_baseline()
    # 显著性门槛同 §1.9④（settled<10 只披露样本与去重标的数，不报均值/胜率措辞）
    continuous = {
        "n": stats["excess_n"],
        "mean_excess": None if insufficient else stats["avg_excess"],
        "median_excess": None if insufficient else stats["excess_median"],
        "std": None if insufficient else stats["excess_std"],
        "t_stat": None if insufficient else stats["excess_t"],
        "excess_win_rate": None if insufficient else stats["excess_win_rate"],
        "distinct_symbols": stats["distinct_symbols"],
        "population": "long/short 日主已判定（resolved_win/loss/neutral）",
    }
    # update-track-record-executable-caliber：只做多可执行口径先算（paper 的
    # gap_split 需要它的日期→净值序列）。
    executable = executable_overview_block(as_of)
    long_only_map = {
        str(p["date"]): float(p["agent_nav"]) for p in (executable or {}).get("series", [])
    }
    return {
        **stats,
        "source_type": source,
        "insufficient_sample": insufficient,
        "as_of": as_of,
        "disclaimer": DISCLAIMER,
        "win_rate": None if insufficient else stats["win_rate"],
        "portfolio": portfolio,
        # 只做多可执行净值（赚钱口径）+ 方向分拆胜率（判断力口径，§1.25）
        "executable": executable,
        "win_rate_by_direction": direction_win_rate(
            source,
            None,
            version_seq,
            analysis_track=analysis_track,
        ),
        # 三口径净值：记分卡 vs 仿真成交 + 共同窗口拆分（口径差 / 真实执行差 / 总差）
        "paper": paper_overview_block(as_of, long_only_map or None),
        # update-outcome-band-volatility-scaled：连续超额 / 同窗随机基准 / 带宽口径
        "continuous": continuous,
        "baseline": baseline,
        "band": {
            "mode": "vol_scaled",
            "floor": BAND_FLOOR,
            "vol_multiplier": BAND_VOL_MULTIPLIER,
            "vol_window_days": BAND_VOL_WINDOW_DAYS,
            "fallback_band": DEFAULT_NEUTRAL_BAND,
            "settled_with_band": stats["band_settled"],
            "cutover": BAND_CUTOVER,
        },
        "version_seq": version_seq,
        "epochs_registered": epochs_registered,
        "cross_epoch": cross_epoch,
        "epoch_label": epoch_label,
        "analysis_track": analysis_track,
        "versions": list_agents(),
        # Δ2 口径字段：回避正确率独立（门控同胜率）+ 头条窗口 + 跨口径存量披露
        # 门槛 10 唯一真相源：outcome/track_record/readout.MIN_SETTLED_FOR_WINRATE（C6① 归一；
        # evals/outcome/caliber 反向 re-export，口径变更只改 readout 与 metrics.md §1.9④）。
        "avoidance": {
            **avoidance,
            "avoidance_rate": readout.gate_rate(avoidance["avoidance_rate"], avoidance["settled"]),
        },
        "caliber_horizon": DEFAULT_HORIZON_DAYS,
        "legacy_settled": legacy_all["settled"] - stats["settled"],
        # update-track-record-display-clarity：旧口径 open 计数（差值法，与 legacy_settled 对称；
        # 披露行双计数治「无存量」与全部 tab 内旧口径行的观感矛盾）
        "legacy_open": max(0, legacy_all["open"] - stats["open"]),
    }
