"""fix-analysis-pipeline-gaps 9.x：增量事实申报否定语境排除 + 可核验性记账。"""

import json
from unittest.mock import patch

from finance_agent.models import TradeDecision
from finance_agent.nodes.risk import _evaluate_hysteresis, _has_incremental_claim
from finance_agent.outcome.track_record import ingest
from finance_agent.outcome.track_record.model import (
    init_track_record_tables,
    list_predictions,
)


def test_negated_claim_not_counted():
    assert _has_incremental_claim("未见减持公告，近期无放量突破") is False


def test_affirmative_claim_still_counts():
    assert _has_incremental_claim("公司公告中标 12 亿元订单") is True


def test_mixed_clause_affirmative_wins():
    assert _has_incremental_claim("无减持公告；但已披露三季报营收同比转正") is True


def _hy(state: dict, reasoning: str):
    decision = TradeDecision(action="buy", confidence=0.6, reasoning=reasoning)
    history = [{"date": "2026-12-01", "direction": "neutral", "confidence": 0.5}]
    with patch("finance_agent.nodes.risk.recent_directions", return_value=history):
        return _evaluate_hysteresis(
            {"stock_code": "600519", "research_manager_rating": "看多", **state}, decision
        )


def test_negation_scenario_sets_needs_reaffirm():
    hy = _hy({}, "未见减持公告，近期无放量突破")
    assert hy["incremental_claimed"] is False and hy["needs_reaffirm"] is True
    assert hy["incremental_evidence"] == []


def test_technical_marker_contradicted_by_validated_ma():
    state = {"technical_indicators": {"MA": {"5": [9.8, 9.9], "20": [10.0, 10.1]}}}
    hy = _hy(state, "均线金叉确认，趋势反转")
    ev = hy["incremental_evidence"]
    assert ev and ev[0]["marker"] == "金叉" and ev[0]["category"] == "technical"
    assert ev[0]["result"] == "contradicted"
    assert hy["incremental_claimed"] is False and hy["needs_reaffirm"] is True


def test_technical_marker_without_indicator_fail_open():
    hy = _hy({}, "今日金叉确认")
    ev = hy["incremental_evidence"]
    assert ev[0]["category"] == "technical" and ev[0]["result"] == "unverifiable"
    assert hy["incremental_claimed"] is True and hy["needs_reaffirm"] is False


def test_cross_check_exception_fail_open():
    state = {"technical_indicators": {"MA": {"5": "bad", "20": "bad"}}}
    hy = _hy(state, "均线死叉破位")
    assert all(
        e["result"] in ("unverifiable", "contradicted", "verified")
        for e in hy["incremental_evidence"]
    )
    # 异常不得炸管线：死叉金叉类标记按 unverifiable 计为申报
    assert hy["incremental_claimed"] is True


def test_event_marker_recorded_as_unverifiable_and_counts():
    hy = _hy({}, "公司发布重大公告，拟回购股份")
    ev = hy["incremental_evidence"]
    events = [e for e in ev if e["category"] == "event"]
    assert events and all(e["result"] == "unverifiable" for e in events)
    assert any(e["marker"] == "公告" and e["clause"] for e in events)
    assert hy["incremental_claimed"] is True


def test_ingest_freezes_decision_hysteresis_in_snapshot(monkeypatch, tmp_path):
    db = tmp_path / "t.db"
    init_track_record_tables(db)
    monkeypatch.setattr("finance_agent.outcome.track_record.model._default_db_path", lambda: db)
    hysteresis = {
        "flip": True,
        "incremental_claimed": True,
        "incremental_evidence": [
            {"marker": "公告", "clause": "公司公告", "category": "event", "result": "unverifiable"}
        ],
    }
    acc = {
        "final_trade_decision": {"action": "buy", "confidence": 0.55, "reasoning": "公司公告"},
        "stock_quote": {"price": 10.0},
        "fund_manager_decision": "approve",
        "decision_hysteresis": hysteresis,
    }
    ingest.persist_prediction_from_accumulated(acc, "sess-h", "600519", "贵州茅台")
    row = list_predictions(db_path=db)[0]
    snap = (
        json.loads(row["rationale_snapshot"])
        if isinstance(row["rationale_snapshot"], str)
        else row["rationale_snapshot"]
    )
    assert snap["decision_hysteresis"]["incremental_evidence"][0]["marker"] == "公告"
