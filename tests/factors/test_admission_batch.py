"""因子批量准入 seam（候选 4）：AdmissionResult 属性 + preflight_candidates + admit_batch。"""

from __future__ import annotations

from finance_agent.factors import validate
from finance_agent.factors.validate import (
    AdmissionResult,
    GateResult,
    admit_batch,
    preflight_candidates,
)


def test_admission_result_reason_and_detail_properties():
    result = AdmissionResult(
        factor_id=None,
        status="rejected",
        gates=(
            GateResult(gate=0, passed=True, reason=None, detail={}),
            GateResult(gate=2, passed=False, reason="WEAK_ICIR", detail={"icir": 0.1}),
        ),
        rejected_gate=2,
    )
    assert result.rejection_reason == "WEAK_ICIR"
    assert result.rejected_gate_detail == {"icir": 0.1}


def test_admission_result_admitted_properties_default():
    result = AdmissionResult(
        factor_id=7,
        status="active",
        gates=(GateResult(gate=0, passed=True, reason=None, detail={}),),
        rejected_gate=None,
    )
    assert result.rejection_reason == "UNKNOWN"
    assert result.rejected_gate_detail == {}


def test_preflight_candidates_positions_and_failures():
    candidates = [
        {"expression": "unknown_op(close)"},
        {"expression": "volume"},
        {"expression": "close"},
    ]
    positions, admissible, failures = preflight_candidates(candidates)
    assert positions == [1, 2]
    assert admissible == [candidates[1], candidates[2]]
    assert list(failures) == [0]
    assert "unknown_op" in failures[0]


def test_admit_batch_position_aligned_outcomes_and_counts(monkeypatch):
    calls: list[list[dict]] = []

    def fake_admit(candidates, panel, *, seed, db_path=None, ledger_source="unknown"):
        calls.append(list(candidates))
        assert seed == 11 and ledger_source == "test"
        return [
            AdmissionResult(
                factor_id=42,
                status="active",
                gates=(GateResult(0, True, None, {}),),
                rejected_gate=None,
            ),
            AdmissionResult(
                factor_id=None,
                status="rejected",
                gates=(
                    GateResult(0, True, None, {}),
                    GateResult(2, False, "WEAK_ICIR", {"icir": 0.05}),
                ),
                rejected_gate=2,
            ),
        ]

    monkeypatch.setattr(validate, "admit_candidates", fake_admit)
    candidates = [
        {"expression": "unknown_op(close)"},
        {"expression": "volume"},
        {"expression": "close"},
    ]
    batch = admit_batch(
        candidates,
        panel=object(),
        seed=11,
        db_path=None,
        ledger_source="test",
    )
    assert len(calls) == 1
    assert len(calls[0]) == 2  # 仅 admissible 进入 admit_candidates（一次调用）
    assert batch.admitted == 1
    assert batch.rejected == 1
    assert batch.errors == 1
    assert batch.positions == [1, 2]
    assert list(batch.failures) == [0]
    assert batch.outcomes[0] is None
    assert batch.outcomes[1] == {"admitted": True, "factor_id": 42}
    assert batch.outcomes[2] == {
        "admitted": False,
        "gate": 2,
        "reason": "WEAK_ICIR",
        "detail": {"icir": 0.05},
    }
    assert [r.factor_id for r in batch.results] == [42, None]
