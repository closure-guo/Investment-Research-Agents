"""L2 前向记账纯函数（add-l2-forward-scorecard）：分组等权收益 / RankIC / 十分位。

口径（与设计文档 / 面板脚注逐字一致）：

- 收益 = ``close_qfq[t+h] / close_qfq[t] - 1``（前复权、等权、不计成本）；
- 缺失/停牌/退市导致无收益的标的从**所有**分组（含全市场）剔除，不补 0；
- Top-100 / 底部 100 按综合分降序（同分 symbol 升序）取前/后 100；
  随机 100 = 从当日有效标的均匀无放回抽 ``min(100, n)``，种子按
  ``(trade_date, pool)`` 派生（``default_rng([SCORECARD_SEED, 去横线日期, 池序号])``），
  同键重跑逐位一致；
- RankIC = 综合分秩与收益秩的 Pearson（公共有效标的 < 30 → None）；
- 十分位 = ``qcut(10, duplicates="drop")``；桶数 < 5 → None。

本模块不读库、不调 LLM、不取时钟（``computed_at`` 由作业注入）。
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from typing import Any, cast

import numpy as np
import pandas as pd

HORIZONS: tuple[int, ...] = (1, 5, 20)
SCORECARD_SEED: int = 20261209
ARREARS_TRADING_DAYS: int = 25

_TOP_N = 100
_RANK_IC_MIN_SAMPLES = 30
_MIN_DECILE_BUCKETS = 5
_POOL_SEED_INDEX: dict[str, int] = {"main": 0, "microcap": 1}


def missing_horizons(trade_date: str, trade_dates: Sequence[str]) -> tuple[int, ...]:
    """``trade_date`` 起 t+h 超出给定交易日轴的 horizon（未到期，等待回补）。"""
    try:
        index = trade_dates.index(trade_date)
    except ValueError:
        return HORIZONS
    return tuple(horizon for horizon in HORIZONS if index + horizon >= len(trade_dates))


def compute_day_scorecard(
    *,
    trade_date: str,
    pool: str,
    distribution: Sequence[tuple[str, float]],
    close_by_date: Mapping[str, Mapping[str, float]],
    trade_dates: Sequence[str],
) -> list[dict[str, Any]]:
    """单日单档记账行（每个前向收盘可得的 horizon 一行；未到期/无收益 → 跳过）。

    ``distribution`` = ``(symbol, composite_score)`` 全量序列（顺序不限，函数内按
    综合分降序 + symbol 升序重排）；``close_by_date`` = ``{date: {code: close_qfq}}``，
    ``trade_dates`` = 含 ``trade_date`` 与 t+h 的升序交易日轴。
    """
    pool_index = _POOL_SEED_INDEX.get(pool)
    if pool_index is None:
        raise ValueError(f"非法池 pool {pool!r}；允许: {sorted(_POOL_SEED_INDEX)}")
    try:
        anchor_index = trade_dates.index(trade_date)
    except ValueError:
        return []
    anchor_close = close_by_date.get(trade_date)
    if not anchor_close:
        return []
    ordered = sorted(
        ((str(symbol), float(score)) for symbol, score in distribution),
        key=lambda item: (-item[1], item[0]),
    )

    rows: list[dict[str, Any]] = []
    for horizon in HORIZONS:
        exit_index = anchor_index + horizon
        if exit_index >= len(trade_dates):
            continue
        exit_date = trade_dates[exit_index]
        exit_close = close_by_date.get(exit_date)
        if not exit_close:
            continue
        returns = _forward_returns(ordered, anchor_close, exit_close)
        if not returns:
            continue
        # Top-100/底部 100 先按 rank 切片再剔除缺收益（不向下顺延补位）：
        # 契约是「Top-100 中缺收益者剔除后取剩余 97 只均值」，不是「凑满 100 只」。
        ranked_codes = [symbol for symbol, _ in ordered]
        top = [symbol for symbol in ranked_codes[:_TOP_N] if symbol in returns]
        bottom = [symbol for symbol in ranked_codes[-_TOP_N:] if symbol in returns]
        deciles = _deciles(ordered, returns)
        rows.append(
            {
                "trade_date": trade_date,
                "pool": pool,
                "horizon": horizon,
                "n_codes": len(returns),
                "top100_mean": _mean([returns[symbol] for symbol in top]),
                "bottom100_mean": _mean([returns[symbol] for symbol in bottom]),
                "random100_mean": _random_mean(returns, trade_date, pool_index),
                "universe_mean": _mean(list(returns.values())),
                "rank_ic": _rank_ic(ordered, returns),
                "deciles_json": (
                    None if deciles is None else json.dumps(deciles, ensure_ascii=False)
                ),
            }
        )
    return rows


def _forward_returns(
    ordered: Sequence[tuple[str, float]],
    anchor_close: Mapping[str, float],
    exit_close: Mapping[str, float],
) -> dict[str, float]:
    """有效前向收益（两端收盘有限且 > 0；否则该标的剔除）。"""
    out: dict[str, float] = {}
    for symbol, _ in ordered:
        start = anchor_close.get(symbol)
        end = exit_close.get(symbol)
        if start is None or end is None:
            continue
        start_value = float(start)
        end_value = float(end)
        if not (math.isfinite(start_value) and math.isfinite(end_value)):
            continue
        if start_value <= 0.0 or end_value <= 0.0:
            continue
        out[symbol] = end_value / start_value - 1.0
    return out


def _mean(values: Sequence[float]) -> float:
    return float(np.mean(np.asarray(values, dtype=float)))


def _random_mean(returns: Mapping[str, float], trade_date: str, pool_index: int) -> float:
    """确定性随机 100：同 ``(trade_date, pool)`` 重跑逐位一致。"""
    candidates = sorted(returns)
    size = min(_TOP_N, len(candidates))
    rng = np.random.default_rng([SCORECARD_SEED, int(trade_date.replace("-", "")), pool_index])
    picked = rng.choice(np.asarray(candidates), size=size, replace=False)
    return _mean([returns[str(symbol)] for symbol in picked])


def _pairs(
    ordered: Sequence[tuple[str, float]], returns: Mapping[str, float]
) -> list[tuple[float, float]]:
    return [(score, returns[symbol]) for symbol, score in ordered if symbol in returns]


def _rank_ic(ordered: Sequence[tuple[str, float]], returns: Mapping[str, float]) -> float | None:
    pairs = _pairs(ordered, returns)
    if len(pairs) < _RANK_IC_MIN_SAMPLES:
        return None
    scores = pd.Series([score for score, _ in pairs], dtype=float)
    rets = pd.Series([ret for _, ret in pairs], dtype=float)
    if scores.nunique() < 2 or rets.nunique() < 2:
        return None
    corr = scores.rank().corr(rets.rank())
    if corr is None or not math.isfinite(float(corr)):
        return None
    return float(corr)


def _deciles(
    ordered: Sequence[tuple[str, float]], returns: Mapping[str, float]
) -> dict[str, float] | None:
    pairs = _pairs(ordered, returns)
    if len(pairs) < _MIN_DECILE_BUCKETS:
        return None
    scores = pd.Series([score for score, _ in pairs], dtype=float)
    rets = pd.Series([ret for _, ret in pairs], dtype=float)
    if scores.nunique() < 2:
        return None
    buckets = pd.qcut(scores, 10, labels=False, duplicates="drop")
    if buckets is None or int(buckets.nunique()) < _MIN_DECILE_BUCKETS:
        return None
    means = rets.groupby(buckets).mean().sort_index()
    # qcut(labels=False) 的分桶标签恒为整数；groupby 的 index 类型被标注为 Hashable
    return {str(cast(int, bucket)): float(value) for bucket, value in means.items()}
