"""fix-analysis-pipeline-gaps 11.x：FM 审批结论记账 fund_manager_review 与橡皮图章诊断。"""

import json
from datetime import datetime
from unittest.mock import patch

from fastapi.testclient import TestClient

from finance_agent.api import app
from finance_agent.nodes.fund_manager import fund_manager
from finance_agent.outcome.ops.fm_review import compute_fm_review_mix
from finance_agent.outcome.track_record.model import (
    init_track_record_tables,
    insert_prediction,
)


def _base_state(**over):
    state = {
        "final_trade_decision": {
            "action": "buy",
            "confidence": 0.75,
            "reasoning": "...",
            "entry_price": 100.0,
            "stop_loss": 90.0,
            "target_price": 120.0,
            "position_size": "medium",
        },
        "return_count": 0,
    }
    state.update(over)
    return state


def _run(decision="approve", state=None):
    payload = {"decision": decision, "reasoning": "测试理由"}
    if decision == "approve":
        payload.update({"action": "watch", "confidence": 0.55})
    with patch(
        "finance_agent.nodes._llm_utils.call_llm_streaming",
        return_value=json.dumps(payload, ensure_ascii=False),
    ):
        return fund_manager(state if state is not None else _base_state())


def test_approve_over_incomplete_with_unused_return_is_recorded():
    state = _base_state(final_reeval_check={"note": "已打回仍未申报（buy/sell 必填），放行"})
    out = _run("approve", state)
    rev = out["fund_manager_review"]
    assert rev["decision"] == "approve"
    assert rev["return_count_before"] == 0 and rev["incomplete_notes"]
    assert rev["approve_over_incomplete"] is True
    assert rev["approve_with_unused_return"] is True
    assert rev["price_correction"] is False
    assert out["fund_manager_decision"] == "approve"  # 路由不变


def test_return_used_still_incomplete_only_over_incomplete():
    state = _base_state(
        return_count=1,
        final_reeval_check={"note": "已打回仍未申报（buy/sell 必填），放行"},
    )
    rev = _run("approve", state)["fund_manager_review"]
    assert rev["approve_over_incomplete"] is True
    assert rev["approve_with_unused_return"] is False


def test_clean_approve_flags_false():
    rev = _run("approve", _base_state())["fund_manager_review"]
    assert rev["approve_over_incomplete"] is False
    assert rev["approve_with_unused_return"] is False
    assert rev["incomplete_notes"] == []


def test_return_decision_recorded():
    rev = _run("return", _base_state())["fund_manager_review"]
    assert rev["decision"] == "return" and rev["approve_over_incomplete"] is False


def _insert_snapshot(db, idx: int, snap: dict, created_at: str = "2026-12-10T10:00:00") -> None:
    insert_prediction(
        {
            "source_type": "live",
            "symbol": f"{idx:06d}.SH",
            "symbol_name": "X",
            "direction": "long",
            "entry_price": 10.0,
            "horizon_days": 20,
            "confidence": 0.6,
            "rationale_snapshot": snap,
            "created_at": created_at,
        },
        db_path=db,
    )


def test_compute_fm_review_mix_counts_and_shares(tmp_path):
    db = tmp_path / "s.db"
    init_track_record_tables(db)
    for i in range(198):
        approved = i < 150
        snap = {
            "action": "buy",
            "fund_manager_decision": "approve",
            "fund_manager_review": {
                "decision": "approve",
                "return_count_before": 0,
                "incomplete_notes": ["触发位申报——已打回仍未申报"] if approved else [],
                "approve_over_incomplete": approved,
                "approve_with_unused_return": approved,
                "price_correction": False,
            },
        }
        _insert_snapshot(db, i, snap)
    out = compute_fm_review_mix(days=14, db_path=db, today="2026-12-15")
    assert out["sample_size"] == 198
    assert out["counts"] == {"approve": 198, "reject": 0, "return": 0}
    assert out["approve_over_incomplete"]["count"] == 150
    assert out["approve_with_unused_return"]["count"] == 150
    assert out["approve_with_unused_return"]["share"] == round(150 / 198, 4)
    assert out["approve_with_unused_return"]["insufficient_sample"] is False


def test_compute_fm_review_mix_insufficient_sample(tmp_path):
    db = tmp_path / "s.db"
    init_track_record_tables(db)
    for i in range(2):
        _insert_snapshot(
            db,
            i,
            {
                "action": "buy",
                "fund_manager_decision": "approve",
                "fund_manager_review": {
                    "approve_over_incomplete": True,
                    "approve_with_unused_return": True,
                },
            },
        )
    out = compute_fm_review_mix(days=14, db_path=db, today="2026-12-15")
    assert out["sample_size"] == 2
    assert out["approve_with_unused_return"]["share"] is None
    assert out["approve_with_unused_return"]["insufficient_sample"] is True


def test_fm_review_endpoint_reads_default_sessions_db():
    now = datetime.now().isoformat()
    for i in range(31):
        insert_prediction(
            {
                "source_type": "live",
                "symbol": f"{i:06d}.SH",
                "symbol_name": "X",
                "direction": "long",
                "entry_price": 10.0,
                "horizon_days": 20,
                "confidence": 0.6,
                "rationale_snapshot": {
                    "action": "buy",
                    "fund_manager_decision": "approve",
                    "fund_manager_review": {
                        "decision": "approve",
                        "approve_over_incomplete": True,
                        "approve_with_unused_return": True,
                    },
                },
                "created_at": now,
            }
        )
    data = TestClient(app).get("/api/v1/ops/fm-review").json()
    assert data["sample_size"] == 31
    assert data["counts"]["approve"] == 31
    assert data["approve_with_unused_return"]["share"] == 1.0
