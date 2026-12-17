"""track_record.overview 同步构建器与块 helper 测试（候选 12）。"""

from __future__ import annotations

from finance_agent.outcome.track_record import judgment
from finance_agent.outcome.track_record.model import (
    init_track_record_tables,
    insert_daily_mark,
    insert_prediction,
    upsert_equity_point,
)


def _setup_db(monkeypatch, tmp_path):
    db = tmp_path / "t.db"
    init_track_record_tables(db)
    monkeypatch.setattr("finance_agent.outcome.track_record.model._default_db_path", lambda: db)
    monkeypatch.setenv("EXECUTION_DB_PATH", str(tmp_path / "execution.db"))
    return db


def test_overview_module_is_sync_and_bands_come_from_judgment(monkeypatch, tmp_path):
    import inspect

    from finance_agent.outcome.track_record import overview

    assert not inspect.iscoroutinefunction(overview.build_track_record_overview)
    assert judgment.BAND_CUTOVER == "2026-11-28"

    _setup_db(monkeypatch, tmp_path)
    data = overview.build_track_record_overview()
    assert data["total"] == 0
    assert data["as_of"]
    assert data["band"] == {
        "mode": "vol_scaled",
        "floor": judgment.BAND_FLOOR,
        "vol_multiplier": judgment.BAND_VOL_MULTIPLIER,
        "vol_window_days": judgment.BAND_VOL_WINDOW_DAYS,
        "fallback_band": judgment.DEFAULT_NEUTRAL_BAND,
        "settled_with_band": data["band"]["settled_with_band"],
        "cutover": judgment.BAND_CUTOVER,
    }
    assert overview.track_as_of() == data["as_of"]


def test_overview_block_helpers_preserve_rounding_and_notes(monkeypatch, tmp_path):
    from finance_agent.execution.store import upsert_paper_equity
    from finance_agent.outcome.track_record import overview

    db = _setup_db(monkeypatch, tmp_path)
    insert_prediction(
        {
            "prediction_id": "p_l",
            "source_type": "live",
            "symbol": "600000",
            "direction": "long",
            "entry_price": 10.0,
            "horizon_days": 20,
            "confidence": 0.6,
            "benchmark": "000300",
            "created_at": "2026-09-01T18:00:00",
        },
        db_path=db,
        status="open",
    )
    insert_daily_mark("p_l", "2026-09-01", 10.0, 0.0, 0.0, 1.0, db_path=db)
    insert_daily_mark("p_l", "2026-09-30", 11.0, 0.10, 0.10, 1.0, db_path=db)
    upsert_equity_point("2026-09-01", 1.0, benchmark_nav=1.0, db_path=db)
    upsert_equity_point("2026-09-30", 1.15, benchmark_nav=1.0, db_path=db)
    upsert_paper_equity("2026-09-01", 1_000_000.0, 0.0, 1_000_000.0)
    upsert_paper_equity("2026-09-30", 1_050_000.0, 0.0, 1_050_000.0)

    ex = overview.executable_overview_block("2026-10-01")
    assert ex is not None
    assert ex["period_return_pct"] == 10.0
    assert ex["note"] == overview.EXECUTABLE_NOTE
    paper = overview.paper_overview_block(
        "2026-10-01", {str(p["date"]): float(p["agent_nav"]) for p in ex["series"]}
    )
    assert paper is not None
    assert paper["loss_pct"] == -8.7
    assert paper["note"] == overview.PAPER_CURVE_NOTE
    assert paper["gap_split"]["note"] == overview.GAP_SPLIT_NOTE
