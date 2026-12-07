"""只做多可执行净值序列（metrics.md §1.25）。"""

from __future__ import annotations

from finance_agent.outcome.track_record.metrics import build_long_only_nav_points
from finance_agent.outcome.track_record.model import (
    init_track_record_tables,
    insert_daily_mark,
    insert_prediction,
)

_DAY1 = "2026-12-01"
_DAY2 = "2026-12-02"


def _pred(db, pid: str, symbol: str, direction: str) -> None:
    insert_prediction(
        {
            "prediction_id": pid,
            "source_type": "live",
            "symbol": symbol,
            "direction": direction,
            "entry_price": 10.0,
            "horizon_days": 20,
            "confidence": 0.6,
            "benchmark": "000300",
            "created_at": "2026-12-01T18:00:00",
        },
        db_path=db,
    )


def _mark(db, pid: str, day: str, cum: float) -> None:
    insert_daily_mark(pid, day, 10.0 * (1.0 + cum), cum, cum, 1.0, db_path=db)


def test_long_only_series_excludes_short_and_neutral(tmp_path):
    """只做多序列只吃 long 的盯市；short/neutral 一律不进（同日 +10% 也不进）。"""
    db = tmp_path / "t.db"
    init_track_record_tables(db_path=db)
    _pred(db, "p_long", "600000", "long")
    _pred(db, "p_short", "600001", "short")
    _pred(db, "p_neu", "600002", "neutral")
    for pid in ("p_long", "p_short", "p_neu"):
        _mark(db, pid, _DAY1, 0.0)
    _mark(db, "p_long", _DAY2, 0.10)
    _mark(db, "p_short", _DAY2, 0.10)
    _mark(db, "p_neu", _DAY2, -0.05)

    pts = build_long_only_nav_points(db_path=db)

    assert [p["date"] for p in pts] == [_DAY1, _DAY2]
    assert pts[0]["agent_nav"] == 1.0
    assert pts[1]["agent_nav"] == 1.1


def test_long_only_empty_without_long_marks(tmp_path):
    """没有任何 long 盯市 → 空序列（调用方整块不渲染，不伪造 0 收益线）。"""
    db = tmp_path / "t.db"
    init_track_record_tables(db_path=db)
    _pred(db, "p_short", "600001", "short")
    _mark(db, "p_short", _DAY1, 0.0)

    assert build_long_only_nav_points(db_path=db) == []


def test_long_only_same_symbol_averaged_within_day(tmp_path):
    """同一标的两条 long 观点当日收益先平均（仓位单位是标的，不是观点）。"""
    db = tmp_path / "t.db"
    init_track_record_tables(db_path=db)
    _pred(db, "p_a", "600000", "long")
    _pred(db, "p_b", "600000", "long")
    _mark(db, "p_a", _DAY1, 0.0)
    _mark(db, "p_b", _DAY1, 0.0)
    _mark(db, "p_a", _DAY2, 0.10)
    _mark(db, "p_b", _DAY2, 0.30)

    pts = build_long_only_nav_points(db_path=db)

    assert pts[-1]["agent_nav"] == 1.2  # (10% + 30%) / 2，一只票只占一个仓位
