"""add-track-record-stage-c：置信度校准（分桶 + Brier Score）。

置信度分桶 [0.5,0.6)...[0.9,1.0]，每桶输出 {中值, 实际命中率, 样本数}；
Brier Score = 平均 (prob - outcome)^2，neutral 按 0.5 处理（可配置剔除）。
输入为 predictions 行（需 confidence/status），纯函数可离线测试。

fix-analysis-pipeline-gaps 7.x：附置信度分布宽度诊断 ``confidence_width_diagnostic``
（p10/p50/p90、两端样本占比、confidence_usable），不可用时 Brier/分桶加注区分度不足。
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any

# 分桶边界（含左不含右；0.9-1.0 闭右）
CALIBRATION_BUCKETS: tuple[tuple[float, float], ...] = (
    (0.5, 0.6),
    (0.6, 0.7),
    (0.7, 0.8),
    (0.8, 0.9),
    (0.9, 1.0),
)

NEUTRAL_PROB = 0.5  # neutral 观点在概率口径下的命中值（可配剔除时置 None）

# fix-analysis-pipeline-gaps 7.x：宽度诊断参数（默认值与 spec 一致，可 env 覆盖）
CONFIDENCE_WIDTH_WINDOW = int(os.getenv("CONFIDENCE_WIDTH_WINDOW", "400"))
CONFIDENCE_WIDTH_MIN_SAMPLES = int(os.getenv("CONFIDENCE_WIDTH_MIN_SAMPLES", "50"))
CONFIDENCE_WIDTH_MIN_SPREAD = float(os.getenv("CONFIDENCE_WIDTH_MIN_SPREAD", "0.20"))
CONFIDENCE_TAILS_MIN_SHARE = float(os.getenv("CONFIDENCE_TAILS_MIN_SHARE", "0.10"))
CONFIDENCE_HIGH_CUTOFF = 0.70
CONFIDENCE_LOW_CUTOFF = 0.40
_BRIER_NOTE = "置信度区分度不足，读数仅表征整体命中率"


def outcome_value(p: dict[str, Any], neutral_prob: float | None = NEUTRAL_PROB) -> float | None:
    """观点结果的概率化取值：win=1 / loss=0 / neutral=neutral_prob / 其余 None。

    neutral 方向回避判定终态（`status == "avoidance"`）按 `avoidance_status` 映射：
    avoidance_win→1.0、avoidance_loss→0.0、avoidance_neutral→neutral_prob；
    `avoidance_status IS NULL`（未判定）→ None 不参与。其余行为不变。
    """
    status = p.get("status")
    if status == "avoidance":
        avoidance = p.get("avoidance_status")
        if avoidance == "avoidance_win":
            return 1.0
        if avoidance == "avoidance_loss":
            return 0.0
        if avoidance == "avoidance_neutral" and neutral_prob is not None:
            return float(neutral_prob)
        return None
    if status == "resolved_win":
        return 1.0
    if status == "resolved_loss":
        return 0.0
    if status == "resolved_neutral" and neutral_prob is not None:
        return float(neutral_prob)
    return None


def confidence_width_diagnostic(
    predictions: list[dict[str, Any]],
    window: int = CONFIDENCE_WIDTH_WINDOW,
) -> dict[str, Any]:
    """置信度分布宽度诊断（fix-analysis-pipeline-gaps 7.x）。

    取最近 ``window`` 条带 confidence 的观点（按传入顺序，list_predictions 缺省
    created_at DESC 最近在前）。p90−p10 < 阈值 或 两端（≥0.70 / <0.40）合计占比
    < 阈值 → ``confidence_usable=False`` 并带命中 reason；样本 < 门槛 → None +
    insufficient_sample。
    """
    confs: list[float] = []
    for p in predictions:
        conf = p.get("confidence")
        if isinstance(conf, (int, float)) and not isinstance(conf, bool):
            confs.append(float(conf))
        if len(confs) >= window:
            break
    n = len(confs)
    if n < CONFIDENCE_WIDTH_MIN_SAMPLES:
        return {
            "sample_size": n,
            "p10": None,
            "p50": None,
            "p90": None,
            "share_high": None,
            "share_low": None,
            "confidence_usable": None,
            "reason": ["insufficient_sample"],
        }
    ordered = sorted(confs)

    def _pct(q: float) -> float:
        idx = min(n - 1, max(0, round(q * (n - 1))))
        return round(ordered[idx], 4)

    p10, p50, p90 = _pct(0.10), _pct(0.50), _pct(0.90)
    share_high = round(sum(1 for c in confs if c >= CONFIDENCE_HIGH_CUTOFF) / n, 4)
    share_low = round(sum(1 for c in confs if c < CONFIDENCE_LOW_CUTOFF) / n, 4)
    reasons: list[str] = []
    if round(p90 - p10, 4) < CONFIDENCE_WIDTH_MIN_SPREAD:
        reasons.append("narrow_range")
    if round(share_high + share_low, 4) < CONFIDENCE_TAILS_MIN_SHARE:
        reasons.append("missing_tails")
    return {
        "sample_size": n,
        "p10": p10,
        "p50": p50,
        "p90": p90,
        "share_high": share_high,
        "share_low": share_low,
        "confidence_usable": not reasons,
        "reason": reasons,
    }


@dataclass
class CalibrationResult:
    buckets: list[dict[str, Any]] = field(default_factory=list)
    brier: float | None = None
    sample_size: int = 0
    width: dict[str, Any] = field(default_factory=dict)
    brier_note: str | None = None


def calibration_table(
    predictions: list[dict[str, Any]],
    neutral_prob: float | None = NEUTRAL_PROB,
) -> CalibrationResult:
    """分桶校准表 + Brier Score。未结算/unresolvable 不进桶（outcome None 剔除）。"""
    buckets: dict[tuple[float, float], list[tuple[float, float]]] = {
        b: [] for b in CALIBRATION_BUCKETS
    }
    outcomes: list[tuple[float, float]] = []
    total = 0
    for p in predictions:
        conf = p.get("confidence")
        if conf is None:
            continue
        out = outcome_value(p, neutral_prob)
        if out is None:
            continue
        total += 1
        outcomes.append((float(conf), out))
        for lo, hi in CALIBRATION_BUCKETS:
            if lo <= conf < hi or (hi == 1.0 and conf == 1.0):
                buckets[(lo, hi)].append((float(conf), out))
                break

    rows: list[dict[str, Any]] = []
    for (lo, hi), items in buckets.items():
        n = len(items)
        rows.append(
            {
                "bucket": f"[{lo:.1f},{hi:.1f})",
                "mid": round((lo + hi) / 2, 2),
                "n": n,
                "hit_rate": round(sum(o for _, o in items) / n, 4) if n else None,
            }
        )
    brier = None
    if outcomes:
        brier = round(sum((c - o) ** 2 for c, o in outcomes) / len(outcomes), 4)
    width = confidence_width_diagnostic(predictions)
    brier_note = _BRIER_NOTE if width.get("confidence_usable") is False else None
    return CalibrationResult(
        buckets=rows, brier=brier, sample_size=total, width=width, brier_note=brier_note
    )
