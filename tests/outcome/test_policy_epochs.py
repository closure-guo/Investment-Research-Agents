"""fix-analysis-pipeline-gaps 1.x：政策段登记与 version_seq 回填（model 层）。"""

import pytest

from finance_agent.outcome.track_record.model import (
    backfill_version_seq,
    get_agent,
    init_track_record_tables,
    insert_prediction,
    list_agents,
    list_audit,
    register_policy_epoch,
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


def _db(tmp_path):
    db = tmp_path / "t.db"
    init_track_record_tables(db)
    return db


def _insert(db, **overrides):
    rec = dict(BASE)
    rec.update(overrides)
    return insert_prediction(rec, db_path=db)


def _versions(db):
    import sqlite3

    conn = sqlite3.connect(db)
    try:
        return {
            str(r[0]): r[1]
            for r in conn.execute("SELECT prediction_id, version_seq FROM predictions")
        }
    finally:
        conn.close()


def test_register_policy_epoch_persists_effective_from_and_retires_previous(tmp_path):
    db = _db(tmp_path)
    legacy = register_policy_epoch("2000-01-01", model_version="legacy", note="起点段", db_path=db)
    cur = register_policy_epoch(
        "2026-11-23", model_version="no-short-20261123", note="不做空", db_path=db
    )
    assert legacy["version_seq"] == 1 and cur["version_seq"] == 2
    assert cur["effective_from"] == "2026-11-23"
    agents = list_agents(db)
    assert agents[0]["effective_from"] == "2000-01-01"
    assert agents[0]["retired_at"] == "2026-11-23"
    assert agents[1]["retired_at"] is None
    assert get_agent(2, db)["effective_from"] == "2026-11-23"


def test_register_policy_epoch_rejects_non_monotonic_effective_from(tmp_path):
    db = _db(tmp_path)
    register_policy_epoch("2026-11-23", model_version="a", db_path=db)
    with pytest.raises(ValueError):
        register_policy_epoch("2026-11-23", model_version="b", db_path=db)
    with pytest.raises(ValueError):
        register_policy_epoch("2026-10-01", model_version="b", db_path=db)
    with pytest.raises(ValueError):
        register_policy_epoch("not-a-date", model_version="c", db_path=db)


def test_backfill_assigns_by_created_at_and_is_idempotent(tmp_path):
    db = _db(tmp_path)
    old1 = _insert(db, symbol="000001.SH", created_at="2026-11-10T10:00:00")
    old2 = _insert(db, symbol="000002.SH", created_at="2026-11-22T23:00:00")
    new1 = _insert(db, symbol="000003.SH", created_at="2026-11-23T00:00:00")
    new2 = _insert(db, symbol="000004.SH", created_at="2026-12-01T10:00:00")
    assert set(_versions(db).values()) == {None}  # 登记前插入：version_seq 全 NULL
    register_policy_epoch("2000-01-01", model_version="legacy", db_path=db)
    register_policy_epoch("2026-11-23", model_version="no-short", db_path=db)

    out = backfill_version_seq(db_path=db)
    assert out["assigned"] == {"1": 2, "2": 2}
    assert out["updated"] == 4
    versions = _versions(db)
    assert versions[old1] == 1 and versions[old2] == 1
    assert versions[new1] == 2 and versions[new2] == 2
    assert any(a["action"] == "backfill_version_seq" for a in list_audit(old1, db))

    again = backfill_version_seq(db_path=db)
    assert again["updated"] == 0 and again["assigned"] == {}
    assert _versions(db) == versions


def test_backfill_dry_run_writes_nothing(tmp_path):
    db = _db(tmp_path)
    pid = _insert(db, created_at="2026-11-10T10:00:00")
    register_policy_epoch("2000-01-01", model_version="legacy", db_path=db)
    register_policy_epoch("2026-11-23", model_version="no-short", db_path=db)
    out = backfill_version_seq(db_path=db, dry_run=True)
    assert out["dry_run"] is True
    assert out["assigned"] == {"1": 1}
    assert _versions(db)[pid] is None
    assert list_audit(pid, db) == []


def test_backfill_reports_unassigned_before_first_epoch(tmp_path):
    db = _db(tmp_path)
    pid = _insert(db, created_at="1999-12-31T10:00:00")
    register_policy_epoch("2000-01-01", model_version="legacy", db_path=db)
    out = backfill_version_seq(db_path=db)
    assert out["unassigned"] == 1
    assert _versions(db)[pid] is None


def test_backfill_does_not_overwrite_existing_version_and_reports_mismatch(tmp_path):
    db = _db(tmp_path)
    register_policy_epoch("2000-01-01", model_version="legacy", db_path=db)
    register_policy_epoch("2026-11-23", model_version="no-short", db_path=db)
    # 登记后插入：自动归属当前活跃段（v2），即便 created_at 落在前一段窗口内
    pid = _insert(db, created_at="2026-11-01T10:00:00")
    assert _versions(db)[pid] == 2
    out = backfill_version_seq(db_path=db)
    assert out["updated"] == 0
    assert out["mismatched"] == 1
    assert _versions(db)[pid] == 2
