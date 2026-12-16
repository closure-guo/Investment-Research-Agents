"""fix-analysis-pipeline-gaps 5.x：观点分析轨道标签 analysis_track。"""

import pytest
from fastapi.testclient import TestClient

from finance_agent.api import app
from finance_agent.outcome.track_record import ingest
from finance_agent.outcome.track_record.model import (
    FrozenFieldError,
    init_track_record_tables,
    insert_daily_mark,
    insert_prediction,
    list_predictions,
    update_prediction_status,
)

BASE = {
    "source_type": "live",
    "symbol": "600519.SH",
    "symbol_name": "贵州茅台",
    "direction": "long",
    "entry_price": 100.0,
    "horizon_days": 20,
    "confidence": 0.6,
    "rationale_snapshot": {"action": "buy"},
    "created_at": "2026-09-01T10:00:00",
}


def _use_db(monkeypatch, tmp_path):
    db = tmp_path / "t.db"
    init_track_record_tables(db)
    monkeypatch.setattr("finance_agent.outcome.track_record.model._default_db_path", lambda: db)
    return db


def _acc():
    return {
        "final_trade_decision": {"action": "buy", "confidence": 0.55, "reasoning": "r"},
        "stock_quote": {"price": 10.0},
        "fund_manager_decision": "approve",
    }


def test_ingest_pool_session_maps_pool_factor(monkeypatch, tmp_path):
    db = _use_db(monkeypatch, tmp_path)
    monkeypatch.setattr(
        "finance_agent.screening.pool_analysis.get_pool_by_session",
        lambda sid: "main" if sid == "sess-auto" else None,
    )
    ingest.persist_prediction_from_accumulated(_acc(), "sess-auto", "600519", "贵州茅台")
    ingest.persist_prediction_from_accumulated(_acc(), "sess-manual", "600519", "贵州茅台")
    by = {r["session_id"]: r for r in list_predictions(db_path=db)}
    assert by["sess-auto"]["analysis_track"] == "pool_factor"
    assert by["sess-manual"]["analysis_track"] == "user"
    with pytest.raises(FrozenFieldError):
        update_prediction_status(
            by["sess-auto"]["prediction_id"], {"analysis_track": "user"}, db_path=db
        )


def test_list_filter_and_overview_by_track(monkeypatch, tmp_path):
    db = _use_db(monkeypatch, tmp_path)
    insert_prediction(dict(BASE, symbol="000001.SH", analysis_track="pool_factor"), db_path=db)
    insert_prediction(dict(BASE, symbol="000002.SH", analysis_track="user"), db_path=db)
    rows = list_predictions(db_path=db, analysis_track="pool_factor")
    assert [r["symbol"] for r in rows] == ["000001.SH"]
    client = TestClient(app)
    data = client.get(
        "/api/v1/track-record/overview", params={"analysis_track": "pool_factor"}
    ).json()
    assert data["total"] == 1 and data["analysis_track"] == "pool_factor"
    all_data = client.get("/api/v1/track-record/overview").json()
    assert all_data["total"] == 2 and all_data["analysis_track"] is None


def test_equity_curve_by_track(monkeypatch, tmp_path):
    db = _use_db(monkeypatch, tmp_path)
    p1 = insert_prediction(
        dict(
            BASE, symbol="000001.SH", analysis_track="pool_factor", created_at="2026-11-10T10:00:00"
        ),
        db_path=db,
    )
    p2 = insert_prediction(
        dict(BASE, symbol="000002.SH", analysis_track="user", created_at="2026-11-24T10:00:00"),
        db_path=db,
    )
    insert_daily_mark(p1, "2026-11-11", mark_price=10.0, cum_return=0.01, db_path=db)
    insert_daily_mark(p2, "2026-11-25", mark_price=20.0, cum_return=0.01, db_path=db)
    data = (
        TestClient(app)
        .get("/api/v1/track-record/equity-curve", params={"analysis_track": "pool_factor"})
        .json()
    )
    assert [p["date"] for p in data["points"]] == ["2026-11-11"]
    assert data["analysis_track"] == "pool_factor"


def test_scorecards_by_track(monkeypatch, tmp_path):
    db = _use_db(monkeypatch, tmp_path)
    for i in range(11):
        pid = insert_prediction(
            dict(BASE, symbol=f"{i:06d}.SH", analysis_track="pool_factor"), db_path=db
        )
        update_prediction_status(
            pid,
            {
                "status": "resolved_win",
                "raw_return": 0.1,
                "excess_return": 0.05,
                "resolved_at": "2026-12-01",
            },
            db_path=db,
        )
    pid = insert_prediction(dict(BASE, symbol="999999.SH", analysis_track="user"), db_path=db)
    update_prediction_status(
        pid,
        {
            "status": "resolved_win",
            "raw_return": 0.1,
            "excess_return": 0.05,
            "resolved_at": "2026-12-01",
        },
        db_path=db,
    )
    data = TestClient(app).get("/api/scorecards", params={"analysis_track": "user"}).json()
    fam = next(f for f in data["families"] if f["family_id"] == "predictions")
    assert fam["expectancy"] is None and fam["expectancy_reason"] == "insufficient_sample"
    assert data["analysis_track"] == "user"
