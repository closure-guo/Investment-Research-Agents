"""fix-analysis-pipeline-gaps 4.x：回避依据 avoidance_basis（schema / 入库 / 冻结 / 分桶）。"""

import json

import pytest

from finance_agent.models import TradeDecision
from finance_agent.outcome.track_record import ingest
from finance_agent.outcome.track_record.model import (
    FrozenFieldError,
    avoidance_stats,
    init_track_record_tables,
    insert_prediction,
    list_predictions,
    update_prediction_status,
)

BASE = {
    "source_type": "live",
    "symbol": "600519.SH",
    "symbol_name": "贵州茅台",
    "direction": "neutral",
    "entry_price": 100.0,
    "horizon_days": 20,
    "confidence": 0.5,
    "rationale_snapshot": {"action": "watch"},
    "created_at": "2026-09-01T10:00:00",
}


def _use_db(monkeypatch, tmp_path):
    db = tmp_path / "t.db"
    init_track_record_tables(db)
    monkeypatch.setattr("finance_agent.outcome.track_record.model._default_db_path", lambda: db)
    return db


def test_trade_decision_normalizes_avoidance_basis():
    assert (
        TradeDecision(
            action="watch", confidence=0.5, reasoning="x", avoidance_basis="parameter_gap"
        ).avoidance_basis
        == "parameter_gap"
    )
    assert (
        TradeDecision(
            action="watch", confidence=0.5, reasoning="x", avoidance_basis="bogus"
        ).avoidance_basis
        == "other"
    )
    assert TradeDecision(action="watch", confidence=0.5, reasoning="x").avoidance_basis is None


def _acc(action="watch", **extra):
    d = {"action": action, "confidence": 0.55, "reasoning": "r", "inaction_reason": "缺数据"}
    d.update(extra)
    return {
        "final_trade_decision": d,
        "stock_quote": {"price": 10.0},
        "fund_manager_decision": "approve",
    }


def test_ingest_writes_avoidance_basis_and_freezes(monkeypatch, tmp_path):
    db = _use_db(monkeypatch, tmp_path)
    ingest.persist_prediction_from_accumulated(
        _acc(avoidance_basis="parameter_gap"), "sess-1", "600519", "贵州茅台"
    )
    rows = list_predictions(db_path=db)
    assert len(rows) == 1
    assert rows[0]["avoidance_basis"] == "parameter_gap"
    with pytest.raises(FrozenFieldError):
        update_prediction_status(rows[0]["prediction_id"], {"avoidance_basis": "other"}, db_path=db)


def test_ingest_missing_basis_defaults_other_and_keeps_excerpt(monkeypatch, tmp_path):
    db = _use_db(monkeypatch, tmp_path)
    ingest.persist_prediction_from_accumulated(
        _acc(inaction_reason="估值与赔率不足，数据也缺"), "sess-2", "600519", "贵州茅台"
    )
    row = list_predictions(db_path=db)[0]
    assert row["avoidance_basis"] == "other"
    snap = (
        json.loads(row["rationale_snapshot"])
        if isinstance(row["rationale_snapshot"], str)
        else row["rationale_snapshot"]
    )
    assert "估值与赔率不足" in (snap.get("avoidance_basis_excerpt") or "")


def test_ingest_directional_action_has_no_basis(monkeypatch, tmp_path):
    db = _use_db(monkeypatch, tmp_path)
    ingest.persist_prediction_from_accumulated(
        _acc(action="buy", avoidance_basis="other"), "sess-3", "600519", "贵州茅台"
    )
    row = list_predictions(db_path=db)[0]
    assert row["avoidance_basis"] is None


def test_avoidance_stats_by_basis_bucket(monkeypatch, tmp_path):
    db = _use_db(monkeypatch, tmp_path)
    for i in range(12):
        pid = insert_prediction(
            dict(BASE, symbol=f"a{i}.SH", avoidance_basis="data_insufficient"), db_path=db
        )
        update_prediction_status(
            pid,
            {
                "status": "avoidance",
                "avoidance_status": "avoidance_win" if i < 10 else "avoidance_loss",
            },
            db_path=db,
        )
    for i in range(3):
        pid = insert_prediction(dict(BASE, symbol=f"b{i}.SH", avoidance_basis="other"), db_path=db)
        update_prediction_status(
            pid, {"status": "avoidance", "avoidance_status": "avoidance_win"}, db_path=db
        )
    stats = avoidance_stats(db_path=db)
    by = {b["basis"]: b for b in stats["by_basis"]}
    assert by["data_insufficient"]["settled"] == 12
    assert by["data_insufficient"]["avoidance_rate"] == round(10 / 12, 4)
    assert by["data_insufficient"]["insufficient_sample"] is False
    assert by["other"]["settled"] == 3
    assert by["other"]["avoidance_rate"] is None
    assert by["other"]["insufficient_sample"] is True
    # 总口径不变
    assert stats["settled"] == 15 and stats["avoidance_win"] == 13
