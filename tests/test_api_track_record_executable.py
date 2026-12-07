"""总览可落袋口径块（delta update-track-record-executable-caliber / metrics.md §1.25）。"""

from __future__ import annotations

from fastapi.testclient import TestClient

from finance_agent.api import app
from finance_agent.execution.store import upsert_paper_equity
from finance_agent.outcome.track_record.model import (
    init_track_record_tables,
    insert_daily_mark,
    insert_prediction,
    upsert_equity_point,
)

_DAY1 = "2026-09-01"
_DAY2 = "2026-09-30"


def _use_db(monkeypatch, tmp_path):
    db = tmp_path / "t.db"
    init_track_record_tables(db)
    monkeypatch.setattr("finance_agent.outcome.track_record.model._default_db_path", lambda: db)
    return db


def _use_execution_db(monkeypatch, tmp_path):
    db = tmp_path / "execution.db"
    monkeypatch.setenv("EXECUTION_DB_PATH", str(db))
    return db


def _pred(db, pid: str, direction: str, status: str = "open") -> None:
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
            "created_at": f"{_DAY1}T18:00:00",
        },
        db_path=db,
        status=status,
    )


def _mark(db, pid: str, day: str, cum: float) -> None:
    insert_daily_mark(pid, day, 10.0 * (1.0 + cum), cum, cum, 1.0, db_path=db)


def test_overview_executable_and_gap_split(monkeypatch, tmp_path):
    """只做多 +10% / 记分卡 +15% / 仿真 +5% → 口径差 +5.0、执行差 −5.0、总差 +10.0。"""
    db = _use_db(monkeypatch, tmp_path)
    exec_db = _use_execution_db(monkeypatch, tmp_path)
    _pred(db, "p_l", "long")
    _pred(db, "p_s", "short")
    _pred(db, "p_n", "neutral")
    for pid in ("p_l", "p_s", "p_n"):
        _mark(db, pid, _DAY1, 0.0)
    _mark(db, "p_l", _DAY2, 0.10)  # 只做多腿 +10%（唯一进只做多序列的腿）
    _mark(db, "p_s", _DAY2, 0.20)  # 看空腿 +20%（记分卡口径）
    upsert_equity_point(_DAY1, 1.0, benchmark_nav=1.0, db_path=db)
    upsert_equity_point(_DAY2, 1.15, benchmark_nav=1.0, db_path=db)
    upsert_paper_equity(_DAY1, 1_000_000.0, 0.0, 1_000_000.0, db_path=exec_db)
    upsert_paper_equity(_DAY2, 1_050_000.0, 0.0, 1_050_000.0, db_path=exec_db)

    data = TestClient(app).get("/api/v1/track-record/overview").json()

    ex = data["executable"]
    assert ex is not None
    assert ex["first_date"] == _DAY1 and ex["last_date"] == _DAY2
    assert ex["trading_days"] == 2
    assert ex["period_return_pct"] == 10.0
    assert ex["sufficient_for_metrics"] is False
    assert [p["agent_nav"] for p in ex["series"]] == [1.0, 1.1]

    gs = data["paper"]["gap_split"]
    assert gs is not None
    assert gs["window_start"] == _DAY1 and gs["window_end"] == _DAY2
    assert gs["virtual_pct"] == 15.0
    assert gs["long_only_pct"] == 10.0
    assert gs["paper_pct"] == 5.0
    assert gs["caliber_gap_pct"] == 5.0
    assert gs["execution_gap_pct"] == -5.0
    assert gs["total_gap_pct"] == 10.0
    assert [s["long_only_equity"] for s in gs["series"]] == [1.0, 1.1]

    assert data["portfolio"]["caliber"] == "long_short_scorecard"
    assert data["portfolio"]["caliber_label"] == "多空判断力记分卡"
    assert data["portfolio"]["includes_short"] is True


def test_overview_executable_null_without_long_marks(monkeypatch, tmp_path):
    """没有任何 long 盯市 → executable: null、gap_split: null（不伪造 0 收益线）。"""
    db = _use_db(monkeypatch, tmp_path)
    exec_db = _use_execution_db(monkeypatch, tmp_path)
    _pred(db, "p_s", "short")
    _mark(db, "p_s", _DAY1, 0.0)
    upsert_equity_point(_DAY1, 1.0, benchmark_nav=1.0, db_path=db)
    upsert_equity_point(_DAY2, 1.02, benchmark_nav=1.0, db_path=db)
    upsert_paper_equity(_DAY1, 1_000_000.0, 0.0, 1_000_000.0, db_path=exec_db)
    upsert_paper_equity(_DAY2, 1_010_000.0, 0.0, 1_010_000.0, db_path=exec_db)

    data = TestClient(app).get("/api/v1/track-record/overview").json()

    assert data["executable"] is None
    assert data["paper"] is not None
    assert data["paper"]["gap_split"] is None


def test_overview_win_rate_by_direction(monkeypatch, tmp_path):
    """方向分拆：long 2 条 → 门槛不足 null；short 12 条 10 胜 → 10/12。"""
    db = _use_db(monkeypatch, tmp_path)
    _use_execution_db(monkeypatch, tmp_path)
    _pred(db, "p_l1", "long", status="resolved_win")
    _pred(db, "p_l2", "long", status="resolved_loss")
    for i in range(10):
        _pred(db, f"p_s{i:02d}", "short", status="resolved_win")
    for i in range(2):
        _pred(db, f"p_x{i:02d}", "short", status="resolved_loss")

    data = TestClient(app).get("/api/v1/track-record/overview").json()

    by_dir = data["win_rate_by_direction"]
    assert by_dir["long"]["settled"] == 2
    assert by_dir["long"]["win_rate"] is None
    assert by_dir["short"]["settled"] == 12
    assert by_dir["short"]["win_rate"] == round(10 / 12, 4)
    # 合并胜率口径未变：11/14
    assert data["win_rate"] == round(11 / 14, 4)
