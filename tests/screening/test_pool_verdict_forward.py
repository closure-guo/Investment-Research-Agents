"""fix-analysis-pipeline-gaps 13.x：池分析裁决前向记账（落账 / 补算 / 聚合 / 端点）。"""

import json
import os
import sqlite3

from fastapi.testclient import TestClient

from finance_agent.api import app
from finance_agent.screening import pool_analysis, verdict_forward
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


def test_reconcile_records_verdict_row(tmp_path, monkeypatch):
    db = tmp_path / "screening.db"
    record_screening_batch(
        "2026-10-20",
        status="ok",
        started_at="2026-10-20T15:40:00",
        finished_at="2026-10-20T16:09:00",
        l1_passed=100,
        l2_top=100,
        l3_keep=1,
        pool_rows=[_row("600519", 3, 5)],
        db_path=db,
    )
    pool_analysis.record_pool_analysis_run(
        "2026-10-20", "600519", "sess-1", "queued", None, pool="main", db_path=db
    )
    monkeypatch.setattr(
        pool_analysis,
        "get_session",
        lambda sid: {
            "status": "completed",
            "session_id": sid,
            "final_trade_decision": json.dumps({"action": "watch"}),
        },
    )
    healed = pool_analysis.reconcile_pool_analysis_runs("2026-10-20", db_path=db)
    assert healed == 1
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    row = dict(conn.execute("SELECT * FROM pool_verdict_forward").fetchone())
    conn.close()
    assert row["symbol"] == "600519" and row["pool"] == "main"
    assert row["llm_verdict"] == "reject" and row["action"] == "watch"
    assert row["rank"] == 3 and row["consecutive_days"] == 5
    assert row["session_id"] == "sess-1"


def test_record_verdict_idempotent_latest_session(tmp_path):
    db = tmp_path / "screening.db"
    verdict_forward.record_verdict_forward(
        "2026-10-20",
        "600519",
        pool="main",
        rank=1,
        consecutive_days=3,
        action="buy",
        session_id="sess-old",
        db_path=db,
    )
    verdict_forward.record_verdict_forward(
        "2026-10-20",
        "600519",
        pool="main",
        rank=2,
        consecutive_days=4,
        action="watch",
        session_id="sess-new",
        db_path=db,
    )
    conn = sqlite3.connect(db)
    rows = conn.execute("SELECT * FROM pool_verdict_forward").fetchall()
    conn.close()
    assert len(rows) == 1
    assert rows[0][7] == "sess-new" and rows[0][6] == "reject"


def _seed_forward(tmp_path, monkeypatch):
    db = tmp_path / "screening.db"
    verdict_forward.init_verdict_forward(db)
    symbols = [f"{i:06d}" for i in range(60)]
    for i, symbol in enumerate(symbols):
        verdict_forward.record_verdict_forward(
            "2026-11-01",
            symbol,
            pool="main",
            rank=i + 1,
            consecutive_days=3,
            action="buy" if i < 30 else "watch",
            session_id=f"s{i}",
            db_path=db,
        )
    axis = ["2026-11-01", "2026-11-02", "2026-11-03", "2026-11-04", "2026-11-05", "2026-11-06"]
    anchor = dict.fromkeys(symbols, 10.0)
    exit1 = {s: (10.1 if i < 30 else 9.9) for i, s in enumerate(symbols)}
    exit5 = {s: (10.5 if i < 30 else 9.5) for i, s in enumerate(symbols)}
    closes = {axis[0]: anchor, axis[1]: exit1, axis[5]: exit5}
    monkeypatch.setattr(verdict_forward, "read_trade_date_axis", lambda *a, **k: axis)
    monkeypatch.setattr(verdict_forward, "read_close_qfq_map", lambda *a, **k: closes)
    out = verdict_forward.run_pool_verdict_forward(db_path=db, as_of="2026-11-06")
    assert out["rows_scanned"] == 60 and out["rows_updated"] == 60
    conn = sqlite3.connect(db)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS l2_forward_scorecard ("
        " trade_date TEXT, pool TEXT, horizon INTEGER, universe_mean REAL)"
    )
    for horizon in (1, 5):
        conn.execute(
            "INSERT OR REPLACE INTO l2_forward_scorecard VALUES ('2026-11-01','main',?,0.0)",
            (horizon,),
        )
    conn.commit()
    conn.close()
    return db


def test_forward_returns_and_aggregate(tmp_path, monkeypatch):
    db = _seed_forward(tmp_path, monkeypatch)
    conn = sqlite3.connect(db)
    pass_row = conn.execute(
        "SELECT fwd_t1, fwd_t5, fwd_t20 FROM pool_verdict_forward WHERE llm_verdict='pass' LIMIT 1"
    ).fetchone()
    conn.close()
    assert pass_row[0] == round(10.1 / 10.0 - 1.0, 6)
    assert pass_row[1] == round(10.5 / 10.0 - 1.0, 6)
    assert pass_row[2] is None  # 未到期保持 NULL
    agg = verdict_forward.aggregate_pool_verdict_forward("main", 1, db_path=db)
    assert agg["pass"]["n"] == 30 and agg["reject"]["n"] == 30
    assert agg["pass"]["mean"] == round(10.1 / 10.0 - 1.0, 6)
    assert agg["reject"]["mean"] == round(9.9 / 10.0 - 1.0, 6)
    assert agg["pass"]["mean_excess"] == agg["pass"]["mean"]  # 基准 0.0
    assert agg["pass_minus_reject"] == round(agg["pass"]["mean"] - agg["reject"]["mean"], 6)
    assert agg["insufficient_sample"] is False
    agg20 = verdict_forward.aggregate_pool_verdict_forward("main", 20, db_path=db)
    assert agg20["pass_minus_reject"] is None and agg20["insufficient_sample"] is True


def test_endpoint_pool_verdict_forward(monkeypatch):
    db = os.environ["SCREENING_DB_PATH"]
    verdict_forward.init_verdict_forward(None)
    conn = sqlite3.connect(db)
    for i in range(31):
        conn.execute(
            "INSERT OR REPLACE INTO pool_verdict_forward"
            " (trade_date, symbol, pool, llm_verdict, fwd_t1) VALUES (?,?,?,?,?)",
            (
                "2026-11-01",
                f"{i:06d}",
                "main",
                "pass" if i < 30 else "reject",
                0.01 if i < 30 else -0.01,
            ),
        )
    conn.commit()
    conn.close()
    data = TestClient(app).get("/api/screening/pool-verdict-forward", params={"horizon": 1}).json()
    assert data["pass"]["n"] == 30 and data["reject"]["n"] == 1
    assert data["pass_minus_reject"] is None and data["insufficient_sample"] is True
    resp = TestClient(app).get("/api/screening/pool-verdict-forward", params={"horizon": 3})
    assert resp.status_code == 422


def test_l2_forward_job_backfills_verdict_forward(tmp_path, monkeypatch):
    """13.3 日批补算接入：既有 L2 前向记账日批同时为裁决前向补算收益（含无新分布时）。"""
    from finance_agent.screening.forward_job import run_l2_forward_scorecard

    db = tmp_path / "screening.db"
    snap = tmp_path / "snapshot.db"
    verdict_forward.record_verdict_forward(
        "2026-11-01",
        "600519",
        pool="main",
        rank=1,
        consecutive_days=3,
        action="buy",
        session_id="s1",
        db_path=db,
    )
    axis = ["2026-11-01", "2026-11-02"]
    monkeypatch.setattr(verdict_forward, "read_trade_date_axis", lambda *a, **k: axis)
    monkeypatch.setattr(
        verdict_forward,
        "read_close_qfq_map",
        lambda *a, **k: {"2026-11-01": {"600519": 10.0}, "2026-11-02": {"600519": 10.5}},
    )
    out = run_l2_forward_scorecard(db_path=db, snapshot_db_path=snap, as_of="2026-11-02")
    assert out["verdict_rows_updated"] == 1
    conn = sqlite3.connect(db)
    row = conn.execute(
        "SELECT fwd_t1, fwd_t5, fwd_t20 FROM pool_verdict_forward WHERE symbol='600519'"
    ).fetchone()
    conn.close()
    assert row == (0.05, None, None)
