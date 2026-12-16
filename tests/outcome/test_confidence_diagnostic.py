"""fix-analysis-pipeline-gaps 7.x：置信度分布宽度诊断（track-record-calibration）。"""

from fastapi.testclient import TestClient

from finance_agent.api import app
from finance_agent.outcome.track_record.calibration import (
    calibration_table,
    confidence_width_diagnostic,
)
from finance_agent.outcome.track_record.model import (
    init_track_record_tables,
    insert_prediction,
    update_prediction_status,
)


def _preds(confs):
    return [{"confidence": c, "status": "resolved_win"} for c in confs]


def test_narrow_distribution_not_usable():
    confs = [0.50 + 0.01 * (i % 13) for i in range(60)]  # 0.50..0.62 → p90-p10≈0.11 < 0.20
    diag = confidence_width_diagnostic(_preds(confs))
    assert diag["confidence_usable"] is False
    assert "narrow_range" in diag["reason"] and "missing_tails" in diag["reason"]
    assert diag["p10"] <= diag["p50"] <= diag["p90"]
    assert diag["share_high"] == 0.0 and diag["share_low"] == 0.0


def test_wide_distribution_usable():
    confs = [0.25 + 0.01 * i for i in range(60)]  # 0.25..0.84 → 尾部占比 ~50%
    diag = confidence_width_diagnostic(_preds(confs))
    assert diag["confidence_usable"] is True and diag["reason"] == []


def test_insufficient_sample_is_null():
    diag = confidence_width_diagnostic(_preds([0.5] * 30))
    assert diag["confidence_usable"] is None
    assert "insufficient_sample" in diag["reason"]


def test_calibration_table_adds_width_and_brier_note():
    res = calibration_table(_preds([0.55] * 60))
    assert res.width["confidence_usable"] is False
    assert res.brier_note and "区分度不足" in res.brier_note
    ok = calibration_table(_preds([0.25 + 0.01 * i for i in range(60)]))
    assert ok.width["confidence_usable"] is True
    assert ok.brier_note is None


def test_calibration_endpoint_exposes_width(monkeypatch, tmp_path):
    db = tmp_path / "t.db"
    init_track_record_tables(db)
    monkeypatch.setattr("finance_agent.outcome.track_record.model._default_db_path", lambda: db)
    for i in range(60):
        pid = insert_prediction(
            {
                "source_type": "live",
                "symbol": f"{i:06d}.SH",
                "symbol_name": "X",
                "direction": "long",
                "entry_price": 10.0,
                "horizon_days": 20,
                "confidence": 0.55,
                "rationale_snapshot": {"action": "buy"},
                "created_at": "2026-09-01T10:00:00",
            },
            db_path=db,
        )
        update_prediction_status(
            pid,
            {"status": "resolved_win", "raw_return": 0.1, "resolved_at": "2026-09-10"},
            db_path=db,
        )
    data = TestClient(app).get("/api/v1/track-record/calibration").json()
    assert data["width"]["confidence_usable"] is False
    assert "narrow_range" in data["width"]["reason"]
    assert data["brier_note"] and "区分度不足" in data["brier_note"]
