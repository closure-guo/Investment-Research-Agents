"""fix-analysis-pipeline-gaps 12.x：数据缺口申诉账本（抽取 / 标签 / 聚合 / 端点）。"""

from fastapi.testclient import TestClient

from finance_agent.api import app
from finance_agent.outcome import data_gap_ledger as ledger
from finance_agent.outcome.track_record import ingest
from finance_agent.outcome.track_record.model import (
    init_track_record_tables,
    insert_prediction,
    list_predictions,
)


def _use_db(monkeypatch, tmp_path):
    db = tmp_path / "t.db"
    init_track_record_tables(db)
    monkeypatch.setattr("finance_agent.outcome.track_record.model._default_db_path", lambda: db)
    return db


def test_extract_claim_clauses_keeps_marker_clauses_only():
    clauses = ledger.extract_claim_clauses(
        "事件/大宗/解禁数据缺失使尾部不可评估。估值合理，方向未变。"
    )
    assert clauses == ["事件/大宗/解禁数据缺失使尾部不可评估"]
    assert ledger.extract_claim_clauses("经营稳健，趋势确认") == []


def test_ingest_records_claim_clauses(monkeypatch, tmp_path):
    db = _use_db(monkeypatch, tmp_path)
    acc = {
        "final_trade_decision": {
            "action": "watch",
            "confidence": 0.5,
            "reasoning": "事件/大宗/解禁数据缺失使尾部不可评估。",
            "inaction_reason": "成交量数据无法获取",
        },
        "stock_quote": {"price": 10.0},
        "fund_manager_decision": "approve",
    }
    ingest.persist_prediction_from_accumulated(acc, "sess-1", "600519", "贵州茅台")
    assert len(list_predictions(db_path=db)) == 1
    out = ledger.aggregate_data_gap_ledger(days=14, db_path=db)
    assert out["ledger_rows"] == 2
    assert out["decisions_with_claims"] == 1


def test_ingest_without_claims_records_nothing(monkeypatch, tmp_path):
    db = _use_db(monkeypatch, tmp_path)
    acc = {
        "final_trade_decision": {
            "action": "buy",
            "confidence": 0.7,
            "reasoning": "趋势确认，估值合理",
        },
        "stock_quote": {"price": 10.0},
        "fund_manager_decision": "approve",
    }
    ingest.persist_prediction_from_accumulated(acc, "sess-2", "600519", "贵州茅台")
    assert ledger.aggregate_data_gap_ledger(days=14, db_path=db)["ledger_rows"] == 0


def test_ingest_fail_open_when_extraction_raises(monkeypatch, tmp_path):
    db = _use_db(monkeypatch, tmp_path)

    def boom(*args, **kwargs):
        raise RuntimeError("ledger down")

    monkeypatch.setattr(ledger, "record_data_gap_claims", boom)
    acc = {
        "final_trade_decision": {"action": "buy", "confidence": 0.7, "reasoning": "数据缺失"},
        "stock_quote": {"price": 10.0},
        "fund_manager_decision": "approve",
    }
    ingest.persist_prediction_from_accumulated(acc, "sess-3", "600519", "贵州茅台")
    assert len(list_predictions(db_path=db)) == 1


def test_label_history_and_latest_wins(monkeypatch, tmp_path):
    db = _use_db(monkeypatch, tmp_path)
    ledger.record_data_gap_claims(
        session_id="s1",
        symbol="600519.SH",
        decision_date="2026-12-10",
        reasoning="数据缺失。",
        db_path=db,
    )
    row = ledger.aggregate_data_gap_ledger(days=14, db_path=db, today="2026-12-15")
    assert row["by_label"] == [{"label": "未分桶", "count": 1}]
    # 找到 ledger_id
    conn = ledger._connect(db)
    try:
        lid = int(conn.execute("SELECT ledger_id FROM data_gap_ledger").fetchone()[0])
    finally:
        conn.close()
    ledger.append_data_gap_label(lid, "other", db_path=db)
    ledger.append_data_gap_label(lid, "leverage_split", db_path=db)
    history = ledger.list_labels(lid, db_path=db)
    assert [h["label"] for h in history] == ["other", "leverage_split"]
    agg = ledger.aggregate_data_gap_ledger(days=14, db_path=db, today="2026-12-15")
    assert agg["by_label"] == [{"label": "leverage_split", "count": 1}]


def test_aggregate_counts_and_share(monkeypatch, tmp_path):
    db = _use_db(monkeypatch, tmp_path)
    for i in range(50):
        insert_prediction(
            {
                "source_type": "live",
                "symbol": f"{i:06d}.SH",
                "symbol_name": "X",
                "direction": "long",
                "entry_price": 10.0,
                "horizon_days": 20,
                "confidence": 0.6,
                "rationale_snapshot": {"action": "buy"},
                "created_at": "2026-12-10T10:00:00",
                "session_id": f"s{i}",
            },
            db_path=db,
        )
    for i in range(5):
        ledger.record_data_gap_claims(
            session_id=f"s{i}",
            symbol=f"{i:06d}.SH",
            decision_date="2026-12-10",
            reasoning="关键数据缺失，无法核验。",
            db_path=db,
        )
    agg = ledger.aggregate_data_gap_ledger(days=14, db_path=db, today="2026-12-15")
    assert agg["decisions_total"] == 50
    assert agg["decisions_with_claims"] == 5
    assert agg["claim_share"] == 0.1
    assert agg["by_label"] == [{"label": "未分桶", "count": 5}]


def test_ops_endpoints_ledger_and_label(monkeypatch, tmp_path):
    db = _use_db(monkeypatch, tmp_path)
    ledger.record_data_gap_claims(
        session_id="s9",
        symbol="600519.SH",
        decision_date="2026-12-10",
        reasoning="关键数据缺席。",
        db_path=db,
    )
    client = TestClient(app)
    data = client.get("/api/v1/ops/data-gap-ledger", params={"days": 30}).json()
    assert data["ledger_rows"] == 1 and "by_label" in data
    conn = ledger._connect(db)
    try:
        lid = int(conn.execute("SELECT ledger_id FROM data_gap_ledger").fetchone()[0])
    finally:
        conn.close()
    resp = client.post(
        f"/api/v1/ops/data-gap-ledger/{lid}/label", params={"label": "bank_asset_quality"}
    )
    assert resp.status_code == 200 and resp.json()["label"] == "bank_asset_quality"
    after = client.get("/api/v1/ops/data-gap-ledger", params={"days": 30}).json()
    assert after["by_label"] == [{"label": "bank_asset_quality", "count": 1}]
