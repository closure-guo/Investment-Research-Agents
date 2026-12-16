"""fix-analysis-pipeline-gaps 8.x：池内重分析节流（主档 / 小票通道）。"""

from __future__ import annotations

from finance_agent.outcome.track_record.model import (
    insert_prediction,
    update_prediction_status,
)
from finance_agent.screening import pool_analysis
from finance_agent.screening.pool_analysis import POOL_MICROCAP
from finance_agent.screening.store import record_screening_batch


def _row(symbol: str, rank: int, consecutive_days: int = 3) -> dict:
    return {
        "symbol": symbol,
        "composite_score": 100.0 - rank,
        "rank": rank,
        "consecutive_days": consecutive_days,
        "l3_verdict": "keep",
        "l3_reason": "测试",
        "factor_contribs": [],
        "stock_name": "",
    }


def _seed(db, trade_date: str, rows: list[dict], *, pool: str = "main") -> None:
    record_screening_batch(
        trade_date,
        status="ok",
        started_at=f"{trade_date}T15:40:00",
        finished_at=f"{trade_date}T16:09:00",
        l1_passed=100,
        l2_top=100,
        l3_keep=len(rows),
        pool_rows=rows,
        pool=pool,
        db_path=db,
    )


def _prior_completed(db, trade_date: str, symbol: str, session_id: str, *, pool: str = "main"):
    pool_analysis.record_pool_analysis_run(
        trade_date, symbol, session_id, "completed", None, pool=pool, db_path=db
    )


def _prediction(session_id: str, *, status: str = "open", symbol: str = "600519.SH") -> str:
    pid = insert_prediction(
        {
            "source_type": "live",
            "symbol": symbol,
            "symbol_name": "X",
            "direction": "long",
            "entry_price": 10.0,
            "horizon_days": 20,
            "confidence": 0.6,
            "rationale_snapshot": {"action": "buy"},
            "created_at": "2026-10-19T16:30:00",
            "session_id": session_id,
        }
    )
    if status != "open":
        update_prediction_status(
            pid,
            {
                "status": status,
                "raw_return": 0.1,
                "excess_return": 0.05,
                "resolved_at": "2026-10-20",
            },
        )
    return pid


def _patch(monkeypatch, events=None):
    monkeypatch.setattr(
        "finance_agent.screening.freshness.fetch_key_events",
        lambda symbol, name="": [] if events is None else events,
    )
    monkeypatch.setattr(
        pool_analysis,
        "screening_freshness_removals",
        lambda rows, batch_date, **kwargs: [],
    )


def _run(db, *, max_symbols=2, started=None, pool="main"):
    if started is None:
        started = []
    out = pool_analysis.prepare_pool_analysis_batch(
        as_of="2026-10-20",
        max_symbols=max_symbols,
        enqueue=lambda s, sid: started.append(s) or True,
        db_path=db,
        screening_db_path=db,
        pool=pool,
    )
    return out, started


def test_throttle_skips_stable_symbol_and_backfills(tmp_path, monkeypatch):
    db = tmp_path / "screening.db"
    _seed(db, "2026-10-20", [_row("600519", 1), _row("000001", 2), _row("300750", 3)])
    _prior_completed(db, "2026-10-19", "600519", "sess-prev")
    _prediction("sess-prev")
    _patch(monkeypatch)
    out, started = _run(db)
    assert out["status"] == "ok"
    assert out["throttled"] == [
        {"symbol": "600519", "last_analysis_date": "2026-10-19", "consecutive_days": 3}
    ]
    assert started == ["000001", "300750"]
    assert out["selected"] == 2 and out["skipped_existing"] == 0


def test_view_not_open_is_not_throttled(tmp_path, monkeypatch):
    db = tmp_path / "screening.db"
    _seed(db, "2026-10-20", [_row("600519", 1), _row("000001", 2), _row("300750", 3)])
    _prior_completed(db, "2026-10-19", "600519", "sess-prev")
    _prediction("sess-prev", status="resolved_win")
    _patch(monkeypatch)
    out, started = _run(db)
    assert out["throttled"] == []
    assert started == ["600519", "000001"]


def test_new_event_is_not_throttled(tmp_path, monkeypatch):
    db = tmp_path / "screening.db"
    _seed(db, "2026-10-20", [_row("600519", 1), _row("000001", 2), _row("300750", 3)])
    _prior_completed(db, "2026-10-19", "600519", "sess-prev")
    _prediction("sess-prev")
    _patch(monkeypatch, events=[{"date": "2026-10-20", "title": "重大公告"}])
    out, started = _run(db)
    assert out["throttled"] == []
    assert started == ["600519", "000001"]


def test_unavailable_events_fail_open(tmp_path, monkeypatch):
    db = tmp_path / "screening.db"
    _seed(db, "2026-10-20", [_row("600519", 1), _row("000001", 2), _row("300750", 3)])
    _prior_completed(db, "2026-10-19", "600519", "sess-prev")
    _prediction("sess-prev")
    _patch(
        monkeypatch,
        events=[
            {"date": "", "type": "数据状态", "title": "事件数据暂时不可用", "source": "system"}
        ],
    )
    out, started = _run(db)
    assert out["throttled"] == []
    assert started == ["600519", "000001"]


def test_short_listing_is_not_throttled(tmp_path, monkeypatch):
    db = tmp_path / "screening.db"
    _seed(
        db,
        "2026-10-20",
        [_row("600519", 1, consecutive_days=2), _row("000001", 2), _row("300750", 3)],
    )
    _prior_completed(db, "2026-10-19", "600519", "sess-prev")
    _prediction("sess-prev")
    _patch(monkeypatch)
    out, started = _run(db)
    assert out["throttled"] == []
    assert started == ["600519", "000001"]


def test_switch_off_keeps_legacy_selection(tmp_path, monkeypatch):
    db = tmp_path / "screening.db"
    _seed(db, "2026-10-20", [_row("600519", 1), _row("000001", 2), _row("300750", 3)])
    _prior_completed(db, "2026-10-19", "600519", "sess-prev")
    _prediction("sess-prev")
    _patch(monkeypatch)
    monkeypatch.setenv("POOL_ANALYSIS_THROTTLE", "0")
    out, started = _run(db)
    assert "throttled" not in out
    assert started == ["600519", "000001"]


def test_today_failed_run_still_redispatched(tmp_path, monkeypatch):
    db = tmp_path / "screening.db"
    _seed(db, "2026-10-20", [_row("600519", 1), _row("000001", 2), _row("300750", 3)])
    _prior_completed(db, "2026-10-19", "600519", "sess-prev")
    _prediction("sess-prev")
    pool_analysis.record_pool_analysis_run(
        "2026-10-20", "600519", "sess-failed", "failed", "boom", pool="main", db_path=db
    )
    _patch(monkeypatch)
    out, started = _run(db)
    assert out["throttled"] == []
    assert started == ["600519", "000001"]


def test_microcap_lane_also_throttled(tmp_path, monkeypatch):
    db = tmp_path / "screening.db"
    _seed(
        db,
        "2026-10-20",
        [_row("002749", 1), _row("000001", 2), _row("300750", 3)],
        pool=POOL_MICROCAP,
    )
    _prior_completed(db, "2026-10-19", "002749", "sess-mc", pool=POOL_MICROCAP)
    _prediction("sess-mc", symbol="002749.SZ")
    _patch(monkeypatch)
    out, started = _run(db, max_symbols=2, pool=POOL_MICROCAP)
    assert out["throttled"] == [
        {"symbol": "002749", "last_analysis_date": "2026-10-19", "consecutive_days": 3}
    ]
    assert started == ["000001", "300750"]
