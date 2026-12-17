"""终稿门禁（nodes/final_gates.py）：可重试 Gate 抽象与统一 annotation-only 复核。

终稿校验回路（价位完整性/非行动理由/再评估触发条件/触发位/价位交叉校验）共享
同一语义：缺项 → 携定向反馈打回恰一次 → 重试换代后旧闸结论按新终稿如实改注
（不再打回，避免死循环）。本模块把该语义收成 ``Gate`` + ``run_gates``，
把原散落 risk_judge 的十处手写 recheck/sibling patch 收敛为 gate.annotate。
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from finance_agent.nodes.validate import final_price_missing, inaction_rationale_missing

logger = logging.getLogger("finance_agent.nodes.final_gates")

PRICE_GATE = "final_price"
INACTION_GATE = "final_inaction"
REEVAL_GATE = "final_reeval"
TRIGGER_GATE = "final_trigger"
PRICE_CROSS_CHECK_GATE = "decision_price_cross_check"

_Trigger = Callable[[Any, dict], Any]


@dataclass
class GateOutcome:
    """单闸执行结果（state 键落 ``{"result", "note"}``；extra 留 trace/调用方）。"""

    name: str
    state_key: str
    result: str = "pass"
    note: str = ""
    missing: list[Any] = field(default_factory=list)
    retried: bool = False
    extra: dict[str, Any] = field(default_factory=dict)

    def as_check(self) -> dict[str, Any]:
        return {"result": self.result, "note": self.note}


@dataclass(frozen=True)
class Gate:
    """终稿门禁描述：一次检查 + 至多 ``max_attempts`` 次定向打回 + 换代复核。"""

    name: str
    state_key: str
    applies: _Trigger
    missing: _Trigger
    feedback: Callable[[Any, dict, list[Any]], str]
    recovered_note: Callable[[Any, dict], str]
    exhausted_note: Callable[[Any, dict, list[Any]], str]
    retry_cause: str
    annotate: Callable[[Any, dict, GateOutcome, str], str | None] | None = None
    before_check: Callable[[Any, dict], Any] | None = None
    after_retry: Callable[[Any, dict, list[Any]], Any] | None = None
    resolve: Callable[[Any, dict, list[Any], list[Any], GateOutcome], None] | None = None
    max_attempts: int = 1
    retryable: bool = True
    exhausted_result: str = "pass"
    recovered_result: str = "pass"


def reannotate(
    gates: Sequence[Gate],
    outcomes: dict[str, GateOutcome],
    decision: Any,
    state: dict,
    cause: str,
) -> None:
    """重试换代后按 new decision 重写既有闸的 note（annotation-only，不改 result）。"""
    for gate in gates:
        outcome = outcomes.get(gate.name)
        if outcome is None or gate.annotate is None:
            continue
        new_note = gate.annotate(decision, state, outcome, cause)
        if new_note is not None:
            outcome.note = new_note


def run_gates(
    gates: Sequence[Gate],
    decision: Any,
    state: dict,
    retry: Callable[[Gate, str], Any],
    *,
    seed_notes: dict[str, str] | None = None,
) -> tuple[Any, dict[str, GateOutcome]]:
    """顺序执行终稿门禁；每次打回恰一次，换代后复核此前已跑闸。

    ``retry(gate, feedback_suffix)`` 负责把 suffix 拼进 prompt 并返回新终稿。
    """
    outcomes: dict[str, GateOutcome] = {}
    for index, gate in enumerate(gates):
        outcome = GateOutcome(
            name=gate.name,
            state_key=gate.state_key,
            note=(seed_notes or {}).get(gate.name, ""),
        )
        if gate.before_check is not None:
            decision = gate.before_check(decision, state)
        initial = list(gate.missing(decision, state)) if gate.applies(decision, state) else []
        if not initial:
            outcomes[gate.name] = outcome
            continue
        outcome.missing = list(initial)
        if not gate.retryable or gate.max_attempts <= 0:
            outcome.result = gate.exhausted_result
            outcome.note = gate.exhausted_note(decision, state, initial)
            outcomes[gate.name] = outcome
            continue
        missing = initial
        attempts = 0
        while missing and attempts < gate.max_attempts:
            suffix = gate.feedback(decision, state, missing)
            decision = retry(gate, suffix)
            outcome.retried = True
            attempts += 1
            if gate.after_retry is not None:
                decision = gate.after_retry(decision, state, list(initial))
            missing = (
                list(gate.missing(decision, state)) if gate.applies(decision, state) else []
            )
        outcome.missing = list(missing)
        if gate.resolve is not None:
            gate.resolve(decision, state, list(initial), list(missing), outcome)
        elif missing:
            outcome.result = gate.exhausted_result
            outcome.note = gate.exhausted_note(decision, state, missing)
        else:
            outcome.result = gate.recovered_result
            outcome.note = gate.recovered_note(decision, state)
        outcomes[gate.name] = outcome
        if outcome.retried:
            reannotate(gates[:index], outcomes, decision, state, gate.retry_cause)
    return decision, outcomes


# ── 终稿价位/理由/再评估/触发位门禁 ──────────────────────────────────────


def _price_annotate(
    decision: Any, state: dict, outcome: GateOutcome, cause: str
) -> str | None:
    missing = final_price_missing(decision)
    if missing:
        return f"{cause}后终稿价位缺失：{'、'.join(missing)}（未再次打回，如实标注）"
    if outcome.note:
        if str(getattr(decision, "action", "")) in ("watch", "hold"):
            return f"价位结论已被{cause}覆盖（终稿改为非执行动作，价位不适用，未再次打回）"
        return f"价位结论已被{cause}覆盖（终稿换代后价位齐备，未再次打回）"
    return None


def price_completeness_gate() -> Gate:
    def feedback(decision: Any, state: dict, missing: list[Any]) -> str:
        names = [str(item) for item in missing]
        if "exit_schedule" in names:
            return (
                "【减仓节奏申报打回】终稿 sell_type 为 exit（持有者减仓），"
                "必须申报 exit_schedule 减仓节奏，当前缺失：exit_schedule。请重新输出"
                "补全 exit_schedule（一句话写清批次与触发，如「分两批：现价减半、"
                "跌破600清仓」）的完整决策 JSON。若受众并未持有该标的（无敞口可退），"
                "请改为 watch 并申报 inaction_reason 与 reeval_triggers。"
            )
        action_word = "buy" if str(getattr(decision, "action", "")) == "buy" else "sell"
        return (
            f"【价位完整性打回】{action_word}决策必须结构化申报数值价位，"
            f"缺失：{'、'.join(names)}。"
            "请重新输出补全 entry_price/stop_loss/target_price 的完整决策 JSON"
            "（继承或显式改写 Trader 价位均可，但必须以结构化字段申报）。"
        )

    def recovered_note(decision: Any, state: dict) -> str:
        if str(getattr(decision, "action", "")) in ("watch", "hold"):
            return "打回后改为非执行动作（价位不适用）"
        return "打回后已申报"

    return Gate(
        name=PRICE_GATE,
        state_key="final_price_check",
        applies=lambda decision, state: True,
        missing=lambda decision, state: list(final_price_missing(decision)),
        feedback=feedback,
        recovered_note=recovered_note,
        exhausted_note=lambda decision, state, missing: (
            f"已打回仍未申报：{'、'.join(str(m) for m in missing)}"
        ),
        retry_cause="价位重试",
        annotate=_price_annotate,
    )


def inaction_rationale_gate() -> Gate:
    def annotate(decision: Any, state: dict, outcome: GateOutcome, cause: str) -> str | None:
        if cause not in (
            "再评估重试",
            "触发位重试",
            "价位交叉校验重试",
            "终稿复核降级",
        ):
            return None
        missing = inaction_rationale_missing(decision)
        if not missing:
            return None
        names = "、".join(missing)
        if cause == "再评估重试":
            return (
                "再评估重试后终稿改为非执行动作且理由缺失："
                f"{names}（未再次打回，如实标注）"
            )
        if cause == "触发位重试":
            return f"触发位重试后终稿理由缺失：{names}（未再次打回，如实标注）"
        if cause == "价位交叉校验重试":
            return (
                "价位交叉校验重试后终稿为非执行动作且理由缺失："
                f"{names}（未再次打回，如实标注）"
            )
        return (
            "终稿复核降级后改为非执行动作且理由缺失："
            f"{names}（未再次打回，如实标注）"
        )

    return Gate(
        name=INACTION_GATE,
        state_key="final_inaction_check",
        applies=lambda decision, state: bool(inaction_rationale_missing(decision)),
        missing=lambda decision, state: list(inaction_rationale_missing(decision)),
        feedback=lambda decision, state, missing: (
            "【非执行动作理由打回】watch/hold 终稿必须结构化申报不行动理由"
            f"与再评估触发条件，缺失：{'、'.join(str(m) for m in missing)}。"
            "请重新输出补全 inaction_reason（一句话，具体到当前不满足执行条件的点）与 "
            "reeval_triggers（1-3 条可观察、可判定的再评估触发条件）的完整决策 JSON。"
        ),
        recovered_note=lambda decision, state: "打回后已申报",
        exhausted_note=lambda decision, state, missing: (
            f"已打回仍未申报：{'、'.join(str(m) for m in missing)}"
        ),
        retry_cause="理由重试",
        annotate=annotate,
    )


def reeval_triggers_gate() -> Gate:
    def annotate(decision: Any, state: dict, outcome: GateOutcome, cause: str) -> str | None:
        if decision.reeval_triggers:
            return None
        if cause == "触发位重试":
            return outcome.note or "触发位重试后 reeval_triggers 为空（未再次打回，如实标注）"
        if cause == "价位交叉校验重试":
            return "价位交叉校验重试后终稿未申报再评估触发条件（未再次打回，如实标注）"
        if cause == "终稿复核降级":
            return outcome.note or (
                "终稿复核降级后 reeval_triggers 为空（未再次打回，如实标注）"
            )
        return None

    return Gate(
        name=REEVAL_GATE,
        state_key="final_reeval_check",
        applies=lambda decision, state: (
            str(getattr(decision, "action", "")) in ("buy", "sell")
            and not decision.reeval_triggers
        ),
        missing=lambda decision, state: (
            ["reeval_triggers"] if not decision.reeval_triggers else []
        ),
        feedback=lambda decision, state, missing: (
            "【再评估触发条件打回】buy/sell 终稿必须结构化申报再评估触发条件"
            "（退出后监控机制），当前 reeval_triggers 为空，缺失：reeval_triggers。"
            "可从风险辩论中保守/中性方已提出的触发条件结构化申报"
            "（1-3 条可观察、可判定的再评估触发条件），"
            "请重新输出补全 reeval_triggers 的完整决策 JSON。"
        ),
        recovered_note=lambda decision, state: "打回后已申报",
        exhausted_note=lambda decision, state, missing: "已打回仍未申报再评估触发条件",
        retry_cause="再评估重试",
        annotate=annotate,
    )


def _both_triggers_missing(decision: Any) -> bool:
    return (
        getattr(decision, "trigger_high", None) is None
        and getattr(decision, "trigger_low", None) is None
    )


def watch_trigger_gate() -> Gate:
    def recovered_note(decision: Any, state: dict) -> str:
        if str(getattr(decision, "action", "")) != "watch":
            return "触发位重试后终稿改为非 watch 动作，触发位申报不再适用"
        return "打回后已申报"

    def annotate(decision: Any, state: dict, outcome: GateOutcome, cause: str) -> str | None:
        if not _both_triggers_missing(decision):
            return None
        if cause == "价位交叉校验重试" and str(getattr(decision, "action", "")) == "watch":
            return "价位交叉校验重试后终稿改为 watch 且触发位缺失（未再次打回，如实标注）"
        if cause == "终稿复核降级":
            return "终稿复核降级后改为 watch 且触发位缺失（未再次打回，如实标注）"
        return None

    return Gate(
        name=TRIGGER_GATE,
        state_key="final_trigger_check",
        applies=lambda decision, state: (
            str(getattr(decision, "action", "")) == "watch" and _both_triggers_missing(decision)
        ),
        missing=lambda decision, state: (
            ["trigger_high", "trigger_low"] if _both_triggers_missing(decision) else []
        ),
        feedback=lambda decision, state, missing: (
            "【触发位申报打回】watch 终稿必须结构化申报双向触发位"
            "（trigger_high=上破触发价，须严格高于最新收盘价；trigger_low=下破触发价，"
            "须严格低于最新收盘价），当前两者均缺失。"
            "可从风险辩论与再评估触发条件中的价位线索申报（如「站上 X 重估」→ trigger_high=X）。"
            "请重新输出补全 trigger_high/trigger_low 的完整决策 JSON。"
        ),
        recovered_note=recovered_note,
        exhausted_note=lambda decision, state, missing: "已打回仍未申报触发位",
        retry_cause="触发位重试",
        annotate=annotate,
    )


def decision_price_gate(
    *,
    check_fn: Callable[[Any, dict], list[dict]],
    after_retry: Callable[[Any, dict, list[Any]], Any] | None = None,
    before_check: Callable[[Any, dict], Any] | None = None,
) -> Gate:
    """价位交叉校验门禁：anomaly 打回一次；残留按恶化判据分层（pass 待终裁 / fail）。"""

    def feedback(decision: Any, state: dict, missing: list[Any]) -> str:
        feedback_parts: list[str] = []
        for anomaly in missing:
            if not isinstance(anomaly, dict):
                continue
            sides = [str(anomaly.get("source_text") or ""), str(anomaly.get("message") or "")]
            detail = "：".join(part for part in sides if part)
            if detail:
                feedback_parts.append(detail)
        rendered = "；".join(feedback_parts) or "（无明细）"
        return (
            f"【决策价位交叉校验打回】终稿自由文本价位与已验证技术指标冲突：{rendered}。"
            "请核对相关价位（以已验证指标值为准），修正后重新输出完整决策 JSON。"
            "修正规则：触发条件中的上破类价位 MUST 严格高于最新收盘价、跌破类 MUST "
            "严格低于最新收盘价；等于收盘价的价位（含 entry_ref）MUST NOT 保留在"
            "触发条件中——需要现价语境时以陈述句写入 reasoning（如「现价 23.03」），"
            "不得写成触发条件；上破条件建议附加确认语义（放量突破/收盘站稳）以保留"
            "筛选力。文本价位 MUST 落在 price_levels 参考带内（或等于带边界值）；"
            "带外的回踩/止损 MUST 改写为定性表述（如「回踩至止损参考带下沿附近」）"
            "或改用带内边界值，MUST NOT 保留带外裸数字，否则校验器会再次阻断。"
        )

    def resolve(
        decision: Any,
        state: dict,
        initial: list[Any],
        residual: list[Any],
        outcome: GateOutcome,
    ) -> None:
        outcome.note = "打回后已修正"
        if not residual:
            return
        first_sources = {
            str(item.get("source_text") or "") for item in initial if isinstance(item, dict)
        }
        residual_sources = {
            str(item.get("source_text") or "") for item in residual if isinstance(item, dict)
        }
        worse = len(residual) > len(initial) or any(
            source not in first_sources for source in residual_sources
        )
        if worse:
            outcome.result = "fail"
            outcome.note = (
                f"已打回仍恶化（新增异常文本或条数增加）：{len(residual)} 条残留"
            )
        else:
            outcome.note = (
                f"打回后残留 {len(residual)} 条未清零（未恶化，放行待人工终裁）"
            )

    return Gate(
        name=PRICE_CROSS_CHECK_GATE,
        state_key="decision_price_gate",
        applies=lambda decision, state: True,
        missing=check_fn,
        feedback=feedback,
        recovered_note=lambda decision, state: "打回后已修正",
        exhausted_note=lambda decision, state, missing: "打回后已修正",
        retry_cause="价位交叉校验重试",
        before_check=before_check,
        after_retry=after_retry,
        resolve=resolve,
    )


def build_final_gates(
    *,
    price_check: Callable[[Any, dict], list[dict]],
    after_price_retry: Callable[[Any, dict, list[Any]], Any] | None = None,
    before_price_check: Callable[[Any, dict], Any] | None = None,
) -> list[Gate]:
    """完整终稿门禁序列（与历史执行顺序逐项一致）。"""
    return [
        price_completeness_gate(),
        inaction_rationale_gate(),
        reeval_triggers_gate(),
        watch_trigger_gate(),
        decision_price_gate(
            check_fn=price_check,
            after_retry=after_price_retry,
            before_check=before_price_check,
        ),
    ]
