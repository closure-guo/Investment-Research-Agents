"""方向分拆胜率（metrics.md §1.25；delta update-track-record-executable-caliber）。"""

from __future__ import annotations

from finance_agent.outcome.track_record.model import (
    direction_win_rate,
    init_track_record_tables,
    insert_prediction,
)


def _pred(db, pid: str, direction: str, status: str) -> None:
    insert_prediction(
        {
            "prediction_id": pid,
            "source_type": "live",
            "symbol": "600000",
            "direction": direction,
            "entry_price": 10.0,
            "horizon_days": 20,
            "confidence": 0.6,
            "benchmark": "000300",
            "created_at": "2026-12-01T18:00:00",
        },
        db_path=db,
        status=status,
    )


def test_direction_win_rate_splits_and_gates(tmp_path):
    """long 2 条（1 胜 1 负）→ 门槛不足置 null；short 12 条（10 胜）→ 10/12。"""
    db = tmp_path / "t.db"
    init_track_record_tables(db_path=db)
    _pred(db, "p_l1", "long", "resolved_win")
    _pred(db, "p_l2", "long", "resolved_loss")
    for i in range(10):
        _pred(db, f"p_s{i:02d}", "short", "resolved_win")
    for i in range(2):
        _pred(db, f"p_x{i:02d}", "short", "resolved_loss")
    # neutral / unresolvable / duplicate 一律不进任何方向分母
    _pred(db, "p_n1", "neutral", "avoidance")
    _pred(db, "p_u1", "long", "unresolvable")
    _pred(db, "p_d1", "long", "duplicate_of_day")

    out = direction_win_rate(db_path=db)

    assert out["long"]["wins"] == 1
    assert out["long"]["losses"] == 1
    assert out["long"]["settled"] == 2
    assert out["long"]["win_rate"] is None, "方向 settled < 10 → 不报噪声胜率"
    assert out["short"]["settled"] == 12
    assert out["short"]["win_rate"] == round(10 / 12, 4)


def test_direction_win_rate_empty_db(tmp_path):
    db = tmp_path / "t.db"
    init_track_record_tables(db_path=db)
    out = direction_win_rate(db_path=db)
    assert out["long"]["settled"] == 0 and out["long"]["win_rate"] is None
    assert out["short"]["settled"] == 0 and out["short"]["win_rate"] is None
