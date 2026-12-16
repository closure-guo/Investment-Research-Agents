"""Layer V Fund Manager Agent — 最终审批交易决策。"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from typing import Any

from pydantic import BaseModel, model_validator

from finance_agent.langfuse_tracing import get_langfuse
from finance_agent.models import FundManagerDecision, PriceCorrection
from finance_agent.nodes._llm_utils import call_llm_for_json, focus_hint
from finance_agent.nodes.validate import final_price_missing
from finance_agent.prompts.loader import load_prompt_with_meta

logger = logging.getLogger("finance_agent.fund_manager")

# 终稿完整性检查的 state 键 → 中文标签（update-decision-integrity-gates Task 4；
# decision_price_gate 为 update-decision-price-gate 追加、final_trigger_check 为
# add-watch-trigger-tracking 追加）。
# report.py 渲染「审批对象结构不完整标注」复用同一收集器，键序/标签单源
FINAL_CHECK_LABELS: tuple[tuple[str, str], ...] = (
    ("final_price_check", "价位"),
    ("final_inaction_check", "非执行动作理由"),
    ("final_reeval_check", "再评估触发条件"),
    # watch 终稿触发位申报检查（「已打回仍未申报触发位」/「打回后已申报」/
    # 门禁翻转注「…触发位缺失…」随完整性标注一并进 FM 上下文）
    ("final_trigger_check", "触发位申报"),
    # buy 入场形态软标注（update-conditional-entry-gate-waiver）：逆势立即入场
    # 未申报条件触发位的建议性注（措辞避开 _FM_INCOMPLETE_MARKERS，report 不渲染）
    ("final_entry_form_check", "buy 入场形态"),
    # 决策价位门禁复核注（「打回后已修正」/「已打回仍未通过：N 条残留」）随完整性
    # 标注一并进 FM 上下文（report 侧经 _FM_INCOMPLETE_MARKERS 过滤，不渲染）
    ("decision_price_gate", "决策价位校验"),
)


def final_integrity_notes(state: dict) -> list[tuple[str, str]]:
    """收集终稿完整性检查的非空 note（键序稳定，返回 [(标签, note 原文), ...]）。

    note 非空即收集——含「打回后已申报」等复核性标注（FM 可见性优先，全量如实进
    上下文；报告侧只挑「结构不完整」标注，见 report._fm_incomplete_integrity_block）。
    噪声形态（check 非 dict / note 非字符串 / 纯空白）静默跳过，MUST NOT 中断构建。
    """
    notes: list[tuple[str, str]] = []
    for key, label in FINAL_CHECK_LABELS:
        check = state.get(key)
        note = check.get("note") if isinstance(check, dict) else None
        if isinstance(note, str) and note.strip():
            notes.append((label, note.strip()))
    return notes


# fix-analysis-pipeline-gaps 11.x：FM 审批结论确定性记账（纯观测，不改变路由）
# 不完整标记与报告侧 report._FM_INCOMPLETE_MARKERS 同口径（「仍未申报」/「缺失」）
_FM_INCOMPLETE_MARKERS: tuple[str, ...] = ("仍未申报", "缺失")


def _build_fund_manager_review(state: dict, decision: str, price_correction: object) -> dict:
    """FM 审批结论的确定性事实（橡皮图章诊断用；MUST NOT 改变路由或自动退回）。"""
    return_count_before = int(state.get("return_count", 0) or 0)
    incomplete_notes = [
        f"{label}——{note}"
        for label, note in final_integrity_notes(state)
        if any(marker in note for marker in _FM_INCOMPLETE_MARKERS)
    ]
    return {
        "decision": decision,
        "return_count_before": return_count_before,
        "incomplete_notes": incomplete_notes,
        "approve_over_incomplete": decision == "approve" and bool(incomplete_notes),
        "approve_with_unused_return": (
            decision == "approve" and return_count_before == 0 and bool(incomplete_notes)
        ),
        "price_correction": price_correction is not None,
    }


class _PriceTrioGateViolation(BaseModel):
    """FM approve 硬闸违约上报载体（add-fm-price-trio-hard-gate）。

    借 pydantic ValidationError 通道把缺口清单带进 call_llm_for_json 的重试后缀
    （validate 钩子抛 ValidationError → 带错误摘要重试一次 → 仍失败上抛，重试
    ≠ 降级）。字段仅用于组装可判读的违约消息，model_validator 恒抛。
    """

    missing: list[str]
    detail: str

    @model_validator(mode="after")
    def _always_violation(self) -> _PriceTrioGateViolation:
        raise ValueError(
            "FM approve 硬闸违约：终稿执行动作可执行价位方案缺失 "
            f"{self.missing}（{self.detail}）。出路：①申报 price_correction 补齐三件套"
            "（条件入场仅豁免 entry_price，stop/target 任何形态必填）；"
            "②改 reject（否决）；③改 return（退回交易层重拟）。"
        )


def _trigger_declared(final: object) -> bool:
    """条件入场豁免判据：终稿申报 trigger_high/trigger_low 任一非空（dict/pydantic 双形态）。

    触发位经 TradeDecision 清洗保证非 0 正值，0/None 均视为未申报。
    """
    if isinstance(final, dict):
        return bool(final.get("trigger_high") or final.get("trigger_low"))
    return bool(getattr(final, "trigger_high", None) or getattr(final, "trigger_low", None))


def _price_trio_gate_validator(state: dict) -> Callable[[dict], Any]:
    """构造带三件套硬闸的 FundManagerDecision 校验钩子（call_llm_for_json validate 位）。

    approve + 执行动作（buy / sell+short）+ 终稿价位缺失（非豁免）→ 经
    _PriceTrioGateViolation 抛 ValidationError（缺口清单随摘要进重试 prompt）；
    重试仍违规 → 上抛中断管线（同枚举校验先例：重试 ≠ 降级）。FM 申报
    price_correction 时按回写后的有效三价复检——三价齐备视为补齐放行。
    条件入场豁免：`missing ⊆ {entry_price}` 且触发位已申报（豁免仅覆盖
    entry_price——申报触发位不能替代 stop/target，#626 评审拍板边界）。
    sell_type=exit 与 reject/return 不适用本闸。
    """

    def _validate(data: dict) -> FundManagerDecision:
        parsed = FundManagerDecision.model_validate(data)
        if parsed.decision != "approve":
            return parsed
        final = state.get("final_trade_decision")
        has_body = hasattr(final, "model_dump") or (isinstance(final, dict) and bool(final))
        if not has_body:
            return parsed  # 终稿缺失非本闸职责（下游既有语义处置）
        effective = final
        if parsed.price_correction is not None:
            effective = _apply_price_correction(final, parsed.price_correction)
        missing = final_price_missing(effective)
        if not missing:
            return parsed
        if isinstance(effective, dict):
            action = str(effective.get("action") or "")
            sell_type = effective.get("sell_type")
        else:
            action = str(getattr(effective, "action", "") or "")
            sell_type = getattr(effective, "sell_type", None)
        is_execution = action == "buy" or (action == "sell" and str(sell_type or "") == "short")
        if not is_execution:
            return parsed
        if set(missing) <= {"entry_price"} and _trigger_declared(effective):
            return parsed  # 条件入场豁免：入场价由触发位承载
        _PriceTrioGateViolation.model_validate(
            {"missing": missing, "detail": f"action={action} sell_type={sell_type}"}
        )
        return parsed  # 不可达：上一行恒抛

    return _validate


def fund_manager(state: dict) -> dict:
    """Layer V Fund Manager — 审批/拒绝/退回。"""
    context = _build_fund_manager_context(state)
    _pinfo = load_prompt_with_meta("fund_manager")
    system = _pinfo.template
    api_key = state.get("api_key")

    data = call_llm_for_json(
        context,
        system=system,
        api_key=api_key,
        node_name="fund_manager",
        llm_config=state.get("llm_config"),
        stock_code=state.get("stock_code"),
        prompt_name=_pinfo.prompt_name,
        prompt_version=_pinfo.prompt_version,
        # approve 缺 action/confidence 带错误摘要重试一次；仍缺向上抛（重试 ≠ 降级）
        # + 三件套硬闸（add-fm-price-trio-hard-gate）：approve 执行动作价位缺失
        # （非豁免）同样经该通道带缺口清单重试一次，重试仍违规上抛中断管线
        validate=_price_trio_gate_validator(state),
    )
    # 枚举强校验：非法值/缺键抛 ValidationError 中断管线，不静默降级为 approve
    # （加固前为 data["decision"] 裸取键，非法值经 routing 的 else 分支被当作批准放行）
    parsed = FundManagerDecision.model_validate(data)
    decision = parsed.decision

    # #111：审批理由不得丢弃——reasoning 落 state，报告渲染 + judge 可见
    result: dict = {
        "fund_manager_decision": decision,
        "fund_manager_decision_reasoning": parsed.reasoning,
        "fund_manager_action": parsed.action,
        "fund_manager_confidence": parsed.confidence,
        # fix-analysis-pipeline-gaps 11.x：审批结论确定性记账（纯观测）
        "fund_manager_review": _build_fund_manager_review(state, decision, parsed.price_correction),
    }
    # 记账口径更正回写（add-price-polarity-contract，#606）：approve 时 FM 可申报
    # price_correction——终稿 declared_prices 按文字口径重写并标注修正来源，
    # 错置值不再作为展示/消费口径（ingest 冻结 / 报告渲染 / 执行消费读回写后的终稿）。
    if decision == "approve" and parsed.price_correction is not None:
        source = state.get("final_trade_decision")
        has_body = hasattr(source, "model_dump") or (isinstance(source, dict) and bool(source))
        if not has_body:
            logger.warning("FM price_correction 已申报但终稿缺失，更正未生效")
        else:
            result["final_trade_decision"] = _apply_price_correction(
                source, parsed.price_correction
            )
    if decision == "return":
        result["return_count"] = state.get("return_count", 0) + 1
    if decision == "approve":
        # 决策落库需要 trace 关联:节点内 OTel 上下文可用(citation_node 同款 get_langfuse 模式)
        try:
            client = get_langfuse()
            trace_id = client.get_current_trace_id() if client else None
            if trace_id:
                result["langfuse_trace_id"] = trace_id
        except Exception:
            logger.warning("trace_id 捕获失败,decision_log 将无 trace 关联", exc_info=True)

    return result


def _apply_price_correction(decision: object, correction: PriceCorrection) -> dict:
    """FM 记账口径更正回写：终稿三价按文字口径重写 + 复用 price_level_corrected 语义。

    pydantic 终稿归一为 dict 返回（state 消费方两种形态都兼容，同 ingest 先例）；
    修正来源标注进 ``price_level_correction_reason``（报告/审计可见）。
    """
    if decision is not None and hasattr(decision, "model_dump"):
        decision = decision.model_dump()
    plan = dict(decision) if isinstance(decision, dict) else {}
    plan["entry_price"] = correction.entry_price
    plan["stop_loss"] = correction.stop_loss
    plan["target_price"] = correction.target_price
    plan["price_level_corrected"] = True
    plan["price_level_correction_reason"] = f"FM 记账口径更正：{correction.reason}"
    return plan


def _anchor_warning_summary(checks: list[dict]) -> str | None:
    """辩论锚点告警汇总（add-fm-grounding-surface）。

    消费 add-anchor-value-grounding 的确定性信号：value_mismatch（文本数字
    不可溯源）、unresolved/missing（锚点未解析，全 kind）、echo_only（field
    形态锚仅回声命中）。逐条上限 5 条，超出计数汇总；全零不出段。
    fail-open：告警不改变路由，仲裁权在 FM。
    """
    offenders: list[str] = []
    for c in checks:
        reasons: list[str] = []
        if c.get("status") == "value_mismatch":
            reasons.append("value_mismatch")
        if c.get("status") in ("unresolved", "missing"):
            reasons.append(str(c.get("status")))
        if c.get("echo_only_field_refs"):
            reasons.append("echo_only")
        if not reasons:
            continue
        offenders.append(
            f"{c.get('role')} R{c.get('round')} #{c.get('index')}：{'+'.join(reasons)}"
            f"（锚点：{'、'.join(c.get('anchors') or [])}）"
        )
    if not offenders:
        return None
    shown = offenders[:5]
    extra = f"\n- 另 {len(offenders) - 5} 条未列示" if len(offenders) > 5 else ""
    return "辩论锚点告警（确定性校验，fail-open）：\n" + "\n".join(f"- {o}" for o in shown) + extra


def _build_fund_manager_context(state: dict) -> str:
    """构建 Fund Manager 的 LLM context。"""
    sections = []

    # 用户关注点（来自深度研究意图澄清环节）
    hint = focus_hint(state)
    if hint:
        sections.append(hint)

    # 最终交易决策（审批对象）。risk_judge 与 trader 同惯例：TradeDecision 对象原样
    # 进 state，此处必须接受对象——曾用 isinstance(dict) 守卫致对象被静默跳过，
    # FM 在看不到方案的情况下审批
    decision = state.get("final_trade_decision")
    if decision is not None and hasattr(decision, "model_dump"):
        decision = decision.model_dump()
    if isinstance(decision, dict) and decision:
        sections.append(f"交易决策: {json.dumps(decision, ensure_ascii=False)}")

    # 终稿完整性标注（update-decision-integrity-gates Task 4；final_trigger_check 为
    # add-watch-trigger-tracking 追加）：终稿完整性检查的 note 非空时如实进上下文——
    # FM 审批前能看到审批对象的结构完整性状态
    # （spec「FM 上下文携带完整性标注」；仲裁权保留：标注不禁止 approve）
    integrity = final_integrity_notes(state)
    if integrity:
        detail = "；".join(f"{label}——{note}" for label, note in integrity)
        sections.append(f"终稿完整性标注：{detail}")

    # add-fm-grounding-surface：三类 grounding 输入（非空才出现，fail-open——
    # 不改路由，仲裁权保留；spec「FM 上下文携带估值完整性标注/辩论锚点告警/数据口径披露原文」）
    vsnap = state.get("valuation_snapshot")
    missing_reasons = (vsnap or {}).get("missing_reasons") or []
    if missing_reasons:
        sections.append(
            "估值完整性标注："
            + "；".join(str(r) for r in missing_reasons)
            + "（估值数据缺席，估值相关论断缺乏确定性数据支撑）"
        )

    anchor_section = _anchor_warning_summary(state.get("debate_anchor_checks") or [])
    if anchor_section:
        sections.append(anchor_section)

    # 函数内导入：report.py 模块级导入本模块的 final_integrity_notes（渲染复用同一
    # 收集器），此处模块级导入会成环；披露节渲染单一实现复用（勿复制）
    from finance_agent.nodes.report import _format_freshness_section

    disclosure = _format_freshness_section(state)
    if disclosure:
        sections.append(f"数据口径披露（确定性渲染，供交叉核对）：\n{disclosure}")

    # 风控指标
    risk = state.get("risk_metrics") or {}
    if risk:
        sections.append(f"风控指标: {json.dumps(risk, ensure_ascii=False)}")

    # 退回次数
    return_count = state.get("return_count", 0)
    sections.append(f"已退回次数: {return_count}（上限 1 次）")

    return "\n\n".join(sections)
