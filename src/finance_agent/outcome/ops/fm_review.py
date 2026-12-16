"""FM 审批分布读数（fix-analysis-pipeline-gaps 11.x）。

口径：从 ``predictions.rationale_snapshot`` 读 ``fund_manager_decision``（approve /
reject / return）与 11.x 记账块 ``fund_manager_review``（approve_over_incomplete /
approve_with_unused_return 两个确定性事实）。窗口内样本量 < 门槛（默认 30）→ 占比
null + ``insufficient_sample``。纯读：缺库/坏 JSON 如实跳过，不抛错。
"""

from __future__ import annotations

import json
import os
import sqlite3
from datetime import date, timedelta
from pathlib import Path
from typing import Any

FM_REVIEW_MIN_SAMPLES = int(os.getenv("FM_REVIEW_MIN_SAMPLES", "30"))
_DECISIONS = ("approve", "reject", "return")


def _db_path(db_path: str | Path | None) -> Path:
    return (
        Path(db_path)
        if db_path is not None
        else Path(os.getenv("SESSIONS_DB_PATH", "data/sessions.db"))
    )


def _load_snapshot(raw: object) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        payload = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


def compute_fm_review_mix(
    days: int = 14, db_path: str | Path | None = None, today: str | None = None
) -> dict[str, Any]:
    """窗口内 FM 决策分布与两项橡皮图章指标（只读）。"""
    since: str | None = None
    if days and days > 0:
        ref = date.fromisoformat(today) if today else date.today()
        since = (ref - timedelta(days=days - 1)).isoformat()
    try:
        conn = sqlite3.connect(_db_path(db_path))
        conn.row_factory = sqlite3.Row
        try:
            sql = "SELECT created_at, rationale_snapshot FROM predictions"
            params: tuple[Any, ...] = ()
            if since:
                sql += " WHERE substr(created_at, 1, 10) >= ?"
                params = (since,)
            rows = conn.execute(sql, params).fetchall()
        finally:
            conn.close()
    except sqlite3.OperationalError:
        rows = []
    counts = {"approve": 0, "reject": 0, "return": 0}
    over_incomplete = 0
    unused_return = 0
    total = 0
    for row in rows:
        snap = _load_snapshot(row["rationale_snapshot"])
        decision = str(snap.get("fund_manager_decision") or "").strip().lower()
        if decision not in counts:
            continue
        counts[decision] += 1
        total += 1
        review = snap.get("fund_manager_review")
        if decision == "approve" and isinstance(review, dict):
            if review.get("approve_over_incomplete") is True:
                over_incomplete += 1
            if review.get("approve_with_unused_return") is True:
                unused_return += 1
    insufficient = total < FM_REVIEW_MIN_SAMPLES

    def _block(count: int) -> dict[str, Any]:
        return {
            "count": count,
            "share": None if insufficient or total == 0 else round(count / total, 4),
            "insufficient_sample": insufficient,
        }

    return {
        "window_days": days,
        "since": since,
        "sample_size": total,
        "counts": counts,
        "approve_over_incomplete": _block(over_incomplete),
        "approve_with_unused_return": _block(unused_return),
    }
