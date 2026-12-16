"""fix-analysis-pipeline-gaps 10.x：position_size 缺口并入既有 plan 层一次重试。"""

import pandas as pd

from finance_agent.models import TradeDecision
from finance_agent.nodes.validate import validate_trade_prices


def _levels(base=100.0, atr=2.0):
    return {
        "available": True,
        "entry_ref": base,
        "atr": atr,
        "recent_high": base + 5,
        "recent_low": base - 5,
        "stop_band_long": {"low": base - 2 * atr, "high": base - atr},
        "target_band_long": {"low": base + 2 * atr, "high": base + 4 * atr},
        "full_band": [base - 5 - 2 * atr, base + 5 + 2 * atr],
    }


def _state(plan, attempts=0):
    kline = pd.DataFrame({"日期": ["2026-06-02"], "收盘": [100.0]})
    return {
        "trader_plan": plan.model_dump() if hasattr(plan, "model_dump") else plan,
        "price_levels": _levels(),
        "kline": kline,
        "price_check_attempts": attempts,
    }


def _plan(**kwargs):
    base = {
        "action": "buy",
        "confidence": 0.8,
        "reasoning": "r",
        "entry_price": 100.0,
        "stop_loss": 95.0,
        "target_price": 108.0,
    }
    base.update(kwargs)
    return TradeDecision(**base)


def test_position_size_missing_merges_into_existing_retry():
    out = validate_trade_prices(_state(_plan()))
    assert out["price_check"]["result"] == "fail"
    assert out["price_check_attempts"] == 1
    assert "position_size" in out["price_check_feedback"]


def test_position_size_and_price_missing_single_retry():
    out = validate_trade_prices(_state(_plan(entry_price=None)))
    assert out["price_check"]["result"] == "fail" and out["price_check_attempts"] == 1
    feedback = out["price_check_feedback"]
    assert "position_size" in feedback and "entry_price" in feedback


def test_retry_still_missing_passes_with_plan_param_gap():
    out = validate_trade_prices(_state(_plan(), attempts=1))
    assert out["price_check"]["result"] == "pass"
    assert out["plan_param_gap"] == ["position_size"]
    assert "position_size" in out["price_check"]["note"]


def test_filled_position_size_passes_without_gap():
    out = validate_trade_prices(_state(_plan(position_size="medium")))
    assert out["price_check"]["result"] == "pass"
    assert not out.get("plan_param_gap")


def test_watch_not_affected():
    plan = TradeDecision(
        action="watch",
        confidence=0.6,
        reasoning="r",
        inaction_reason="缺数据",
        reeval_triggers=["站上 110"],
        trigger_high=110.0,
    )
    out = validate_trade_prices(_state(plan))
    assert out["price_check"]["result"] == "pass"
    assert not out.get("plan_param_gap")


def test_sell_exit_not_affected():
    plan = TradeDecision(
        action="sell",
        sell_type="exit",
        confidence=0.6,
        reasoning="r",
        exit_schedule="现价减半",
        entry_price=100.0,
        stop_loss=95.0,
        target_price=108.0,
    )
    out = validate_trade_prices(_state(plan))
    assert out["price_check"]["result"] == "pass"
    assert not out.get("plan_param_gap")


def test_sell_short_is_affected():
    plan = TradeDecision(
        action="sell",
        sell_type="short",
        confidence=0.6,
        reasoning="r",
        entry_price=100.0,
        stop_loss=105.0,
        target_price=90.0,
    )
    out = validate_trade_prices(_state(plan))
    assert out["price_check"]["result"] == "fail"
    assert "position_size" in out["price_check_feedback"]
