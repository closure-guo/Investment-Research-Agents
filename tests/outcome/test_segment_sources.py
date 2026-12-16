"""fix-analysis-pipeline-gaps 6.x：切片维度数据源（申万一级行业 / 入库冻结市值 / 未知占比）。"""

import pytest
from fastapi.testclient import TestClient

from finance_agent.api import app
from finance_agent.outcome.track_record import ingest
from finance_agent.outcome.track_record.model import (
    FrozenFieldError,
    init_track_record_tables,
    insert_prediction,
    list_predictions,
    update_prediction_status,
)
from finance_agent.outcome.track_record.segments import (
    segment_by_industry,
    segment_by_market_cap,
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


def _preds():
    return [
        {
            "prediction_id": "p1",
            "symbol": "600519.SH",
            "direction": "long",
            "status": "resolved_win",
            "created_at": "2026-06-01T00:00:00",
            "resolved_at": "2026-06-10",
            "excess_return": 0.1,
        },
        {
            "prediction_id": "p2",
            "symbol": "000001.SZ",
            "direction": "long",
            "status": "resolved_loss",
            "created_at": "2026-06-01T00:00:00",
            "resolved_at": "2026-06-02",
            "excess_return": -0.05,
        },
    ]


def test_industry_uses_explicit_map_and_reports_unknown_ratio():
    dim = segment_by_industry(_preds(), industry_map={"600519": "食品饮料"})
    by = {b.name: b for b in dim.buckets}
    assert by["食品饮料"].sample_size == 1 and by["未知"].sample_size == 1
    assert dim.unknown_ratio == 0.5 and dim.coverage_insufficient is True


def test_industry_without_map_is_all_unknown_no_hardcoded_default():
    dim = segment_by_industry(_preds())
    by = {b.name: b for b in dim.buckets}
    assert by["未知"].sample_size == 2
    assert dim.unknown_ratio == 1.0 and dim.coverage_insufficient is True


def test_market_cap_from_frozen_prediction_field():
    preds = _preds()
    preds[0]["market_cap"] = 320.0
    preds[1]["market_cap"] = None
    dim = segment_by_market_cap(preds)
    by = {b.name: b for b in dim.buckets}
    assert by["100-500亿"].sample_size == 1 and by["未知"].sample_size == 1
    assert dim.unknown_ratio == 0.5


def test_ingest_freezes_market_cap_and_is_frozen(monkeypatch, tmp_path):
    db = tmp_path / "t.db"
    init_track_record_tables(db)
    monkeypatch.setattr("finance_agent.outcome.track_record.model._default_db_path", lambda: db)
    acc = {
        "final_trade_decision": {"action": "buy", "confidence": 0.55, "reasoning": "r"},
        "stock_quote": {"price": 10.0, "market_cap": 3.2e10},
        "fund_manager_decision": "approve",
    }
    ingest.persist_prediction_from_accumulated(acc, "sess-x", "600519", "贵州茅台")
    row = list_predictions(db_path=db)[0]
    assert row["market_cap"] == pytest.approx(320.0)
    with pytest.raises(FrozenFieldError):
        update_prediction_status(row["prediction_id"], {"market_cap": 1.0}, db_path=db)


def test_ingest_missing_market_cap_is_null(monkeypatch, tmp_path):
    db = tmp_path / "t.db"
    init_track_record_tables(db)
    monkeypatch.setattr("finance_agent.outcome.track_record.model._default_db_path", lambda: db)
    acc = {
        "final_trade_decision": {"action": "buy", "confidence": 0.55, "reasoning": "r"},
        "stock_quote": {"price": 10.0},
        "fund_manager_decision": "approve",
    }
    ingest.persist_prediction_from_accumulated(acc, "sess-y", "600519", "贵州茅台")
    assert list_predictions(db_path=db)[0]["market_cap"] is None


def test_api_segments_uses_industry_map_and_discloses_unknown_ratio(monkeypatch, tmp_path):
    db = tmp_path / "t.db"
    init_track_record_tables(db)
    monkeypatch.setattr("finance_agent.outcome.track_record.model._default_db_path", lambda: db)
    monkeypatch.setattr(
        "finance_agent.api._load_segment_industry_map", lambda: {"600519": "食品饮料"}
    )
    insert_prediction(dict(BASE), db_path=db)
    data = TestClient(app).get("/api/v1/track-record/segments").json()
    dims = {d["dimension"]: d for d in data["dimensions"]}
    assert "unknown_ratio" in dims["行业"] and "coverage_insufficient" in dims["行业"]
    by = {b["name"]: b for b in dims["行业"]["buckets"]}
    assert by["食品饮料"]["sample_size"] == 1
