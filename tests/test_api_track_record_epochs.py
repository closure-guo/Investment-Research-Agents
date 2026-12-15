"""fix-analysis-pipeline-gaps 1.x：总览 / 净值曲线 / 成绩单的政策段过滤（API 层）。"""

from fastapi.testclient import TestClient

from finance_agent.api import app
from finance_agent.outcome.track_record.model import (
    backfill_version_seq,
    init_track_record_tables,
    insert_daily_mark,
    insert_prediction,
    register_policy_epoch,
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


def _insert(db, **overrides):
    rec = dict(BASE)
    rec.update(overrides)
    return insert_prediction(rec, db_path=db)


def _settle(db, pid, status):
    update_prediction_status(
        pid,
        {"status": status, "raw_return": 0.1, "excess_return": 0.05, "resolved_at": "2026-12-01"},
        db_path=db,
    )


def _seed_two_epochs(db):
    """前一段 10 条已结算方向观点；当前段 2 条已结算方向观点。"""
    legacy_ids = [
        _insert(db, symbol=f"{i:06d}.SH", created_at=f"2026-11-0{i + 1}T10:00:00")
        for i in range(10)
    ]
    cur_ids = [
        _insert(db, symbol=f"{i:06d}.SH", created_at=f"2026-12-0{i + 1}T10:00:00") for i in range(2)
    ]
    for pid in legacy_ids:
        _settle(db, pid, "resolved_win")
    for pid in cur_ids:
        _settle(db, pid, "resolved_loss")
    register_policy_epoch("2000-01-01", model_version="legacy", note="起点段", db_path=db)
    register_policy_epoch(
        "2026-11-23", model_version="no-short-20261123", note="不做空", db_path=db
    )
    backfill_version_seq(db_path=db)
    return legacy_ids, cur_ids


def test_overview_unregistered_discloses_cross_epoch(monkeypatch, tmp_path):
    db = _use_db(monkeypatch, tmp_path)
    _insert(db, symbol="000001.SH", created_at="2026-11-10T10:00:00")
    data = TestClient(app).get("/api/v1/track-record/overview").json()
    assert data["epochs_registered"] is False
    assert data["cross_epoch"] is True
    assert data["version_seq"] is None
    assert data["epoch_label"] is None


def test_overview_defaults_to_current_epoch(monkeypatch, tmp_path):
    db = _use_db(monkeypatch, tmp_path)
    _seed_two_epochs(db)
    data = TestClient(app).get("/api/v1/track-record/overview").json()
    assert data["epochs_registered"] is True
    assert data["cross_epoch"] is False
    assert data["version_seq"] == 2
    assert data["epoch_label"] == "no-short-20261123"
    assert data["settled"] == 2  # 只含当前段 2 条
    assert data["total"] == 2


def test_overview_version_all_returns_cross_epoch_total(monkeypatch, tmp_path):
    db = _use_db(monkeypatch, tmp_path)
    _seed_two_epochs(db)
    data = TestClient(app).get("/api/v1/track-record/overview", params={"version": "all"}).json()
    assert data["epochs_registered"] is True
    assert data["cross_epoch"] is True
    assert data["version_seq"] is None
    assert data["settled"] == 12
    assert data["total"] == 12


def test_overview_explicit_version_selects_epoch(monkeypatch, tmp_path):
    db = _use_db(monkeypatch, tmp_path)
    _seed_two_epochs(db)
    data = TestClient(app).get("/api/v1/track-record/overview", params={"version": "1"}).json()
    assert data["version_seq"] == 1 and data["cross_epoch"] is False
    assert data["settled"] == 10
    assert data["epoch_label"] == "legacy"


def test_overview_invalid_version_is_422(monkeypatch, tmp_path):
    _use_db(monkeypatch, tmp_path)
    resp = TestClient(app).get("/api/v1/track-record/overview", params={"version": "abc"})
    assert resp.status_code == 422


def test_equity_curve_filters_to_current_epoch_and_restarts_at_first_mark(monkeypatch, tmp_path):
    db = _use_db(monkeypatch, tmp_path)
    legacy = _insert(db, symbol="000001.SH", created_at="2026-11-10T10:00:00")
    cur = _insert(db, symbol="000002.SH", created_at="2026-11-24T10:00:00")
    insert_daily_mark(legacy, "2026-11-11", mark_price=10.0, cum_return=0.01, db_path=db)
    insert_daily_mark(legacy, "2026-11-12", mark_price=10.1, cum_return=0.02, db_path=db)
    insert_daily_mark(cur, "2026-11-25", mark_price=20.0, cum_return=0.01, db_path=db)
    insert_daily_mark(cur, "2026-11-26", mark_price=20.4, cum_return=0.02, db_path=db)
    register_policy_epoch("2000-01-01", model_version="legacy", db_path=db)
    register_policy_epoch("2026-11-23", model_version="no-short-20261123", db_path=db)
    backfill_version_seq(db_path=db)

    client = TestClient(app)
    data = client.get("/api/v1/track-record/equity-curve").json()
    assert data["version_seq"] == 2 and data["cross_epoch"] is False
    assert data["epochs_registered"] is True
    dates = [p["date"] for p in data["points"]]
    assert dates == ["2026-11-25", "2026-11-26"]
    assert data["points"][0]["agent_nav"] == 1.0

    everything = client.get("/api/v1/track-record/equity-curve", params={"version": "all"}).json()
    assert everything["cross_epoch"] is True


def test_scorecards_filter_by_current_epoch(monkeypatch, tmp_path):
    db = _use_db(monkeypatch, tmp_path)
    _seed_two_epochs(db)  # 前一段 10 条 + 当前段 2 条，raw_return 均非空
    client = TestClient(app)
    data = client.get("/api/scorecards").json()
    assert data["epochs_registered"] is True
    assert data["cross_epoch"] is False
    assert data["version_seq"] == 2
    assert data["epoch_label"] == "no-short-20261123"
    fam = next(f for f in data["families"] if f["family_id"] == "predictions")
    assert fam["expectancy"] is None
    assert fam["expectancy_reason"] == "insufficient_sample"

    everything = client.get("/api/scorecards", params={"version": "all"}).json()
    assert everything["cross_epoch"] is True
    fam_all = next(f for f in everything["families"] if f["family_id"] == "predictions")
    assert fam_all["expectancy"] is not None
    assert fam_all["expectancy"]["n"] == 12
