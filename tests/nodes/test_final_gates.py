"""final_gates：Gate/run_gates 通用终稿门禁运行器测试（候选 8）。"""

from __future__ import annotations

from finance_agent.nodes.final_gates import Gate, GateOutcome, reannotate, run_gates


def _gate(**overrides) -> Gate:
    base = {
        "name": "sample",
        "state_key": "sample_check",
        "applies": lambda decision, state: True,
        "missing": lambda decision, state: list(decision.get("missing", [])),
        "feedback": lambda decision, state, missing: f"retry:{','.join(missing)}",
        "recovered_note": lambda decision, state: "打回后已申报",
        "exhausted_note": lambda decision, state, missing: f"已打回仍未申报：{','.join(missing)}",
        "retry_cause": "样本重试",
    }
    base.update(overrides)
    return Gate(**base)


def test_run_gates_passes_without_retry_and_preserves_seed_note():
    decision = {"missing": []}
    calls = []
    decision, outcomes = run_gates(
        [_gate()],
        decision,
        {},
        lambda gate, suffix: calls.append((gate.name, suffix)) or decision,
        seed_notes={"sample": "种子注"},
    )
    assert calls == []
    assert outcomes["sample"].as_check() == {"result": "pass", "note": "种子注"}
    assert outcomes["sample"].retried is False


def test_run_gates_retries_once_and_recovered_note():
    responses = iter(
        [
            {"missing": ["entry_price"]},
            {"missing": []},
        ]
    )
    calls = []
    decision = next(responses)

    def retry(gate, suffix):
        calls.append((gate.name, suffix))
        return next(responses)

    decision, outcomes = run_gates([_gate()], decision, {}, retry)
    assert calls == [("sample", "retry:entry_price")]
    assert decision == {"missing": []}
    assert outcomes["sample"].retried is True
    assert outcomes["sample"].as_check() == {"result": "pass", "note": "打回后已申报"}
    assert outcomes["sample"].missing == []


def test_run_gates_exhausted_note_uses_residual_missing():
    decision = {"missing": ["entry_price"]}
    decision, outcomes = run_gates([_gate()], decision, {}, lambda gate, suffix: dict(decision))
    outcome = outcomes["sample"]
    assert outcome.retried is True
    assert outcome.as_check() == {
        "result": "pass",
        "note": "已打回仍未申报：entry_price",
    }
    assert outcome.missing == ["entry_price"]


def test_retry_annotates_prior_gates_with_cause_and_keeps_their_result():
    seen = []

    def annotate(decision, state, prior: GateOutcome, cause: str) -> str | None:
        seen.append((prior.name, cause, decision["value"]))
        return f"已被{cause}覆盖"

    prior = _gate(
        name="prior",
        state_key="prior_check",
        missing=lambda decision, state: list(decision.get("prior_missing", [])),
        annotate=annotate,
    )
    later = _gate(
        name="later",
        state_key="later_check",
        retry_cause="理由重试",
        missing=lambda decision, state: list(decision.get("later_missing", [])),
    )

    def retry(gate, suffix):
        return {"value": "new", "prior_missing": [], "later_missing": []}

    _, outcomes = run_gates(
        [prior, later],
        {"value": "old", "prior_missing": [], "later_missing": ["y"]},
        {},
        retry,
    )
    # prior 初版通过；later 重试换代后按 cause 触发 prior 的 annotation-only 重写，不改 result。
    assert outcomes["prior"].result == "pass"
    assert outcomes["prior"].note == "已被理由重试覆盖"
    assert seen == [("prior", "理由重试", "new")]


def test_reannotate_runs_all_gates_for_final_collapse():
    prior = _gate(annotate=lambda decision, state, outcome, cause: f"final:{cause}")
    outcomes = {"sample": GateOutcome(name="sample", state_key="sample_check")}
    reannotate([prior], outcomes, {"missing": []}, {}, "终稿复核降级")
    assert outcomes["sample"].note == "final:终稿复核降级"
