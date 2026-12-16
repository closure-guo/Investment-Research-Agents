"""fix-analysis-pipeline-gaps 7.x：信号强度置信度可用性门（decision-outcome）。"""

from finance_agent.execution import signals as sig_mod
from finance_agent.execution.signals import signal_from_decision


def _decision(**kw):
    d = {
        "symbol": "600519.SH",
        "action": "buy",
        "confidence": 0.56,
        "fund_manager_verdict": "approve",
    }
    d.update(kw)
    return d


def _make():
    return signal_from_decision(
        _decision(), decision_id="d1", source="live", trade_date="2026-12-01"
    )


def test_unusable_strength_is_fixed_neutral(monkeypatch):
    monkeypatch.setattr(sig_mod, "_load_confidence_usable", lambda: False)
    monkeypatch.delenv("CONFIDENCE_STRENGTH_GATE", raising=False)
    sig = _make()
    assert sig.strength == 0.5 and sig.strength_source == "fixed_neutral"


def test_usable_keeps_confidence(monkeypatch):
    monkeypatch.setattr(sig_mod, "_load_confidence_usable", lambda: True)
    monkeypatch.delenv("CONFIDENCE_STRENGTH_GATE", raising=False)
    sig = _make()
    assert sig.strength == 0.56 and sig.strength_source == "confidence"


def test_insufficient_sample_keeps_confidence(monkeypatch):
    monkeypatch.setattr(sig_mod, "_load_confidence_usable", lambda: None)
    monkeypatch.delenv("CONFIDENCE_STRENGTH_GATE", raising=False)
    sig = _make()
    assert sig.strength == 0.56 and sig.strength_source == "confidence"


def test_loader_error_fail_open_keeps_confidence(monkeypatch):
    def boom():
        raise RuntimeError("db down")

    monkeypatch.setattr(sig_mod, "_load_confidence_usable", boom)
    monkeypatch.delenv("CONFIDENCE_STRENGTH_GATE", raising=False)
    sig = _make()
    assert sig.strength == 0.56 and sig.strength_source == "confidence"


def test_gate_switch_off_keeps_confidence(monkeypatch):
    monkeypatch.setattr(sig_mod, "_load_confidence_usable", lambda: False)
    monkeypatch.setenv("CONFIDENCE_STRENGTH_GATE", "0")
    sig = _make()
    assert sig.strength == 0.56 and sig.strength_source == "confidence"
