"""Layer IV Risk Management — 风险辩论 Agent + Risk Judge。

3 个风险辩论者（aggressive/conservative/neutral）并行产出 DebateMessage，
Risk Judge 综合辩论给出最终 TradeDecision。
"""

from __future__ import annotations

import json
import logging
import math
import re
from typing import cast

from finance_agent.debate_anchors import anchor_stats, check_argument_anchors
from finance_agent.execution.hysteresis import evaluate_direction_hysteresis
from finance_agent.langfuse_tracing import update_current_span
from finance_agent.memory import append_memory_block
from finance_agent.metrics.decision_price_check import check_decision_prices
from finance_agent.models import DebateMessage, TradeDecision
from finance_agent.nodes._llm_utils import (
    call_llm_for_json,
    focus_hint,
    holdings_context_line,
    holdings_holds,
    kline_staleness_line,
)
from finance_agent.nodes.validate import apply_payout_self_check as _apply_payout_self_check
from finance_agent.nodes.validate import final_price_missing, inaction_rationale_missing
from finance_agent.outcome.track_record.model import recent_directions
from finance_agent.prompts.loader import load_prompt_with_meta

logger = logging.getLogger(__name__)


def _risk_debater(state: dict, role: str, prompt_name: str, node_name: str = "") -> dict:
    """风险辩论者通用逻辑。"""
    context = _build_risk_context(state)
    _pinfo = load_prompt_with_meta(prompt_name)
    system = _pinfo.template.replace("{role}", role)
    if role == "aggressive":
        system = system.replace("{perspective}", "激进收益")
    elif role == "conservative":
        system = system.replace("{perspective}", "保守风控")
    else:
        system = system.replace("{perspective}", "中性平衡")
    api_key = state.get("api_key")

    data = call_llm_for_json(
        context,
        system=system,
        api_key=api_key,
        node_name=node_name,
        llm_config=state.get("llm_config"),
        stock_code=state.get("stock_code"),
        prompt_name=_pinfo.prompt_name,
        prompt_version=_pinfo.prompt_version,
    )
    msg = DebateMessage.model_validate(data)

    # 论点锚点校验（add-debate-argument-anchors）：只落通道与 span stats，
    # fail-open 不改路由；resolved 仅表示锚存在，不代表锚支持论点
    checks = check_argument_anchors(msg, state)
    update_current_span(metadata={"anchor_stats": anchor_stats(checks)})

    return {"risk_debate_history": [msg], "debate_anchor_checks": checks}


def aggressive_debater(state: dict) -> dict:
    """Layer IV 激进型风险辩论者。"""
    return _risk_debater(state, "aggressive", "risk_debater", node_name="aggressive_debater")


def conservative_debater(state: dict) -> dict:
    """Layer IV 保守型风险辩论者。"""
    return _risk_debater(state, "conservative", "risk_debater", node_name="conservative_debater")


def neutral_debater(state: dict) -> dict:
    """Layer IV 中性型风险辩论者。"""
    return _risk_debater(state, "neutral", "risk_debater", node_name="neutral_debater")


# 增量事实词表（add-decision-hysteresis，首版从严窄词表）：新报告期披露 /
# 重大公告事件 / 技术形态破位确认三类——reasoning 含任一即视为申报了翻转或
# 均衡带执行所需的证据增量；漏放优于误拦（漏放走重申二次申报兜底）
_INCREMENTAL_MARKERS: tuple[str, ...] = (
    "披露",
    "季报",
    "中报",
    "年报",
    "财报",
    "业绩预告",
    "业绩快报",
    "公告",
    "中标",
    "回购",
    "减持",
    "增持",
    "质押",
    "解禁",
    "定增",
    "分红",
    "放量",
    "死叉",
    "金叉",
    "破位",
    "收复",
)

_ACTION_DIRECTION = {"buy": "long", "sell": "short", "hold": "neutral", "watch": "neutral"}
_DIRECTION_ACTION = {"long": "buy", "short": "sell", "neutral": "watch"}

# fix-analysis-pipeline-gaps 9.x：否定语境排除 + 可核验性记账
_TECHNICAL_MARKERS: frozenset[str] = frozenset({"放量", "死叉", "金叉", "破位", "收复"})
_NEGATION_CUES: tuple[str, ...] = (
    "未",
    "无",
    "没有",
    "不见",
    "暂无",
    "尚未",
    "并未",
    "缺乏",
    "未见",
)
_CLAUSE_BOUNDARY_RE = re.compile(r"[。；;，,\n]")
_EVENT_CROSS_CHECK_NOTE = "事件类首版不做交叉核对"


def _affirmative_claims(reasoning: object) -> list[tuple[str, str]]:
    """肯定语境命中的增量标记 [(标记词, 分句原文), ...]（否定分句内的出现不计）。"""
    if not isinstance(reasoning, str) or not reasoning:
        return []
    claims: list[tuple[str, str]] = []
    for raw_clause in _CLAUSE_BOUNDARY_RE.split(reasoning):
        clause = raw_clause.strip()
        if not clause:
            continue
        for marker in _INCREMENTAL_MARKERS:
            start = 0
            while True:
                idx = clause.find(marker, start)
                if idx == -1:
                    break
                # 「未来」不是否定词（防「未」误伤「未来业绩预告」）
                prefix = clause[:idx].replace("未来", "")
                if not any(cue in prefix for cue in _NEGATION_CUES):
                    claims.append((marker, clause))
                    break
                start = idx + len(marker)
    return claims


def _has_incremental_claim(reasoning: object) -> bool:
    """reasoning 是否申报了证据增量（肯定语境窄词表判定；fix-analysis-pipeline-gaps 9.x）。"""
    return bool(_affirmative_claims(reasoning))


def _technical_cross_check(marker: str, state: dict) -> tuple[str, str]:
    """技术类标记的确定性交叉核对：返回 (result, detail)。

    result ∈ verified / contradicted / unverifiable。当前覆盖 金叉/死叉（MA5 对 MA20
    已验证末值与前值）；其余技术标记无对应已验证指标 → unverifiable；异常 fail-open。
    """
    try:
        if marker in ("金叉", "死叉"):
            ma = (state.get("technical_indicators") or {}).get("MA") or {}
            fast = ma.get("5") or []
            slow = ma.get("20") or []
            if len(fast) < 2 or len(slow) < 2:
                return "unverifiable", "无 MA5/MA20 已验证序列"
            f_now, f_prev = fast[-1], fast[-2]
            s_now, s_prev = slow[-1], slow[-2]
            if f_now is None or s_now is None or f_prev is None or s_prev is None:
                return "unverifiable", "MA 末值缺失"
            if marker == "金叉":
                if f_now < s_now:
                    return "contradicted", f"MA5({f_now}) < MA20({s_now})，非金叉形态"
                if f_prev <= s_prev and f_now > s_now:
                    return "verified", "MA5 上穿 MA20"
                return "unverifiable", "MA5 已在 MA20 上方（非当次金叉）"
            if f_now > s_now:
                return "contradicted", f"MA5({f_now}) > MA20({s_now})，非死叉形态"
            if f_prev >= s_prev and f_now < s_now:
                return "verified", "MA5 下穿 MA20"
            return "unverifiable", "MA5 已在 MA20 下方（非当次死叉）"
    except Exception:  # noqa: BLE001 - 交叉核对异常 fail-open（按申报计）
        return "unverifiable", "交叉核对异常"
    return "unverifiable", "无对应已验证指标"


def _evaluate_incremental_evidence(
    reasoning: object, state: dict
) -> tuple[bool, list[dict[str, str]]]:
    """增量事实申报的核验与记账（fix-analysis-pipeline-gaps 9.x）。

    返回 (incremental_claimed, evidence)：逐条记 {marker, clause, category, result, detail}；
    与已验证指标矛盾（contradicted）的条 MUST NOT 计为申报，unverifiable/verified 计为申报。
    """
    claims = _affirmative_claims(reasoning)
    evidence: list[dict[str, str]] = []
    claimed = False
    for marker, clause in claims:
        if marker in _TECHNICAL_MARKERS:
            category = "technical"
            result, detail = _technical_cross_check(marker, state)
        else:
            category = "event"
            result, detail = "unverifiable", _EVENT_CROSS_CHECK_NOTE
        evidence.append(
            {
                "marker": marker,
                "clause": clause,
                "category": category,
                "result": result,
                "detail": detail,
            }
        )
        if result != "contradicted":
            claimed = True
    return claimed, evidence


def _evaluate_hysteresis(state: dict, decision: TradeDecision) -> dict:
    """均衡带观测/滞回判定（纯判定，不改决策）：balanced_zone / prior / flip /
    incremental_claimed / needs_reaffirm。历史查询 fail-open（空序列即不翻转）。

    判定本体为共享纯函数 ``execution/hysteresis.evaluate_direction_hysteresis``
    （add-signal-portfolio-risk-gate G5：决策侧与信号路径同一判定）；T3 收窄后
    ``needs_reaffirm`` 仅由方向翻转触发，均衡带仅落 state 供 trace 观测。
    本函数只做 state/decision → 判定输入的适配与外围字段（prior_date 等）组装。
    fix-analysis-pipeline-gaps 9.x：``incremental_evidence`` 逐条记录被核验的增量
    申报（否定语境不计、技术类与已验证指标交叉核对、事件类 unverifiable）。
    """
    rating = str(state.get("research_manager_rating") or "")
    balanced_zone = "中性" in rating
    history = recent_directions(str(state.get("stock_code") or ""))
    prior = history[-1] if history else None
    prior_direction = str(prior["direction"]) if prior else None
    cur_direction = _ACTION_DIRECTION.get(str(getattr(decision, "action", "")), "neutral")
    incremental, incremental_evidence = _evaluate_incremental_evidence(
        getattr(decision, "reasoning", None), state
    )
    judgment = evaluate_direction_hysteresis(
        prior_direction,
        cur_direction,
        balanced_zone=balanced_zone,
        incremental_claimed=incremental,
    )
    return {
        "balanced_zone": balanced_zone,
        "prior_direction": prior_direction,
        "prior_date": str(prior["date"]) if prior else None,
        "flip": judgment["flip"],
        "incremental_claimed": incremental,
        "incremental_evidence": incremental_evidence,
        "needs_reaffirm": judgment["needs_reaffirm"],
        "applied": judgment["applied"],
    }


def _build_hysteresis_context(state: dict) -> str:
    """近窗决策史 + 均衡带标志注入决策上下文（首次输出即知情，减少无谓翻转）；
    无历史且非均衡带时返回空串（零增量）。"""
    parts: list[str] = []
    if "中性" in str(state.get("research_manager_rating") or ""):
        # T3 收窄（update-decision-buy-gates）：均衡带标志仅要求 reasoning 披露
        # 对峙点，不再约束执行动作（增量义务收窄至方向翻转，见 _reaffirm_decision_semantics）
        parts.append(
            "证据均衡带：是（Research Manager 评级中性）——reasoning 如实披露"
            "多空对峙点（仅披露义务，不约束方向裁决）"
        )
    history = recent_directions(str(state.get("stock_code") or ""))
    if history:
        seq = " → ".join(
            f"{x['date']} {x['direction']}({float(x['confidence']):.0%})" for x in history
        )
        parts.append(f"近窗决策史（旧→新）：{seq}——方向翻转须申报增量事实，未申报将被复核维持前判")
    return ("\n\n【决策滞回上下文】\n" + "\n".join(parts) + "\n") if parts else ""


def _reaffirm_decision_semantics(
    state: dict,
    decision: TradeDecision,
    context: str,
    system: str,
    api_key: str | None,
    llm_config: dict | None,
    pinfo,
) -> tuple[TradeDecision, dict]:
    """滞回复核回路（T3 收窄：仅方向翻转受约束）：无增量的翻转 → 携反馈打回
    重申恰一次；重申仍无 → 维持前判，如实标注落 hysteresis。均衡带内首建/同向
    执行不进入本回路（均衡带标志仅要求披露对峙点，见 _build_hysteresis_context）。"""
    hy = _evaluate_hysteresis(state, decision)
    if not hy["needs_reaffirm"]:
        return decision, hy
    why = "方向翻转未申报证据增量"
    retry_context = (
        f"{context}\n\n【决策滞回复核打回】{why}。滞回约束要求：方向翻转（与近窗"
        "前向方向不同的执行动作）MUST 在 reasoning 中显式申报增量事实（新报告期"
        "披露、重大公告、技术形态破位确认之一或多）。若确有增量请改写 reasoning "
        "显式申报后重新输出完整决策 JSON；若无增量请输出与近窗前向一致的观望决策。"
    )
    data = call_llm_for_json(
        retry_context,
        system=system,
        api_key=api_key,
        node_name="risk_judge",
        llm_config=llm_config,
        stock_code=state.get("stock_code"),
        prompt_name=pinfo.prompt_name,
        prompt_version=pinfo.prompt_version,
    )
    decision = TradeDecision.model_validate(data)
    hy = _evaluate_hysteresis(state, decision)
    if not hy["needs_reaffirm"]:
        hy["applied"] = ""
        hy["reaffirmed"] = True
        return decision, hy
    # 重申仍无增量 → 确定性处置（T3 收窄后 needs_reaffirm 仅由翻转触发：维持前判；
    # 均衡带单独触发的降级观望分支已随增量义务移除而不可达，删除）
    hy["reaffirmed"] = True
    prior_action = _DIRECTION_ACTION.get(str(hy["prior_direction"]), "watch")
    # 维持前判到执行动作时：反方向价位不可信清空（交既有价位完整性打回补报）；
    # sell_type 维持可执行默认 exit（add-holdings-context：原为 short——与生产
    # 分型语义相反，且 A 股散户普遍不可执行）
    update: dict = {
        "action": prior_action,
        "position_size": None,
        "entry_price": None,
        "stop_loss": None,
        "target_price": None,
        "exit_schedule": None,
    }
    if prior_action == "sell":
        update["sell_type"] = "exit"
    else:
        update["sell_type"] = None
    decision = decision.model_copy(update=update)
    if prior_action == "watch":
        decision = decision.model_copy(
            update={
                "inaction_reason": "维持前判（无证据增量）：近窗前向为观望，本次翻转未申报增量事实"
            }
        )
    hy["applied"] = "维持前判（无证据增量）"
    return decision, hy


def _recheck_price_note_after_retry(
    decision: TradeDecision, final_price_check: dict, cause: str
) -> None:
    """重试使终稿换代后复核价位结论（终审 I-1 模式）：如实改注，不再打回。

    cause 为重试回路名（「理由重试」/「再评估重试」），用于 note 措辞溯源。
    终稿换代为非执行动作时不得声称「价位齐备」（对 watch/hold 是错话）——
    双翻转终态措辞精确化（评审 Minor 收口）。
    """
    _price_after = final_price_missing(decision)
    if _price_after:
        final_price_check["note"] = (
            f"{cause}后终稿价位缺失：{'、'.join(_price_after)}（未再次打回，如实标注）"
        )
    elif final_price_check["note"]:
        # 双翻转终态措辞精确化（评审 Minor 收口）：终稿为非执行动作时不得声称
        # 「价位齐备」（对 watch/hold 是错话）——如实标注改为非执行动作。
        if str(getattr(decision, "action", "")) in ("watch", "hold"):
            final_price_check["note"] = (
                f"价位结论已被{cause}覆盖（终稿改为非执行动作，价位不适用，未再次打回）"
            )
        else:
            final_price_check["note"] = f"价位结论已被{cause}覆盖（终稿换代后价位齐备，未再次打回）"


def _is_not_holding_violation(decision: TradeDecision) -> bool:
    """未持有受众与 exit 并存的语义矛盾判定（add-holdings-context 门禁判据）。"""
    return (
        str(getattr(decision, "action", "")) == "sell"
        and str(getattr(decision, "sell_type", "") or "") == "exit"
    )


def _downgrade_exit_to_watch(decision: TradeDecision) -> TradeDecision:
    """exit 不可执行时的确定性降级：清空分型/节奏/建仓价位，如实标注无敞口可退。

    门禁打回后仍犯（重申）与终稿复核两处共用同一降级语义——单一来源防漂移；
    MUST NOT 编造 exit_schedule 或建仓价位（清空即如实）。
    """
    return decision.model_copy(
        update={
            "action": "watch",
            "sell_type": None,
            "exit_schedule": None,
            "entry_price": None,
            "stop_loss": None,
            "target_price": None,
            "inaction_reason": (
                "未持有无敞口可退，已降级观望：受众已申报未持有该标的，exit（持有者减仓）不可执行"
            ),
        }
    )


def _normalize_exit_price_polarity(decision: TradeDecision) -> tuple[TradeDecision, dict]:
    """sell_type=exit 三价极性归一（#606 终稿残留，2026-11-28）。

    风控席位可能把 exit 叙事写成 short 惯例（stop=失效位在现价上方、target=下行位在
    现价下方）：spec「三价字段极性契约」要求 exit 为 stop<entry<target，且错置须走
    修正回路。本节点打回预算已尽（终稿收口），按确定性「按口径修正」处置——交换
    stop/target（short 的失效位 = exit 的反弹减仓带；short 的兑现位 = exit 的清仓
    位），置 price_level_corrected 并写 correction_reason，同时回报 state 观测键。

    语义等价性：交换不改变业务含义，只把字段放回 exit 惯例槽位（与 #606 实证样本
    601808 / 000429 / 688561 的叙事逐条核对一致）。缺价 / 关系不成立 / 非 exit
    → 零改动（不臆造价位）。
    """
    obs: dict = {"result": "pass", "note": ""}
    if (
        str(getattr(decision, "action", "")) != "sell"
        or str(getattr(decision, "sell_type", "") or "") != "exit"
    ):
        return decision, obs
    entry = decision.entry_price
    stop = decision.stop_loss
    target = decision.target_price
    # 显式数值窄化（不用 assert：生产路径禁用 S101；缺价/非数值一律零改动）
    if not (
        isinstance(entry, (int, float))
        and not isinstance(entry, bool)
        and isinstance(stop, (int, float))
        and not isinstance(stop, bool)
        and isinstance(target, (int, float))
        and not isinstance(target, bool)
    ):
        return decision, obs
    if not (entry > 0 and stop > 0 and target > 0):
        return decision, obs
    if not (stop > entry > target):
        return decision, obs
    reason = "exit 极性错置（stop>entry>target 为 short 惯例）→ 按 exit 惯例交换 stop/target"
    if decision.price_level_correction_reason:
        reason = f"{decision.price_level_correction_reason}；{reason}"
    updated = decision.model_copy(
        update={
            "stop_loss": target,
            "target_price": stop,
            "price_level_corrected": True,
            "price_level_correction_reason": reason,
        }
    )
    return updated, {
        "result": "corrected",
        "note": reason,
        "before": {"stop_loss": stop, "target_price": target},
        "after": {"stop_loss": target, "target_price": stop},
    }


def risk_judge(state: dict) -> dict:
    """Layer IV Risk Judge — 最终交易决策。"""
    context = _build_risk_context(state)
    # 滞回上下文注入（add-decision-hysteresis）：均衡带标志 + 近窗决策史随
    # context 下发，首次输出即知情；空串零增量
    context += _build_hysteresis_context(state)
    _pinfo = load_prompt_with_meta("risk_judge")
    system = _pinfo.template
    api_key = state.get("api_key")

    data = call_llm_for_json(
        context,
        system=system,
        api_key=api_key,
        node_name="risk_judge",
        llm_config=state.get("llm_config"),
        stock_code=state.get("stock_code"),
        prompt_name=_pinfo.prompt_name,
        prompt_version=_pinfo.prompt_version,
    )
    decision = TradeDecision.model_validate(data)
    # 方向滞回复核（add-decision-hysteresis；update-decision-buy-gates T3 收窄）：
    # 无增量的方向翻转打回重申恰一次，重申仍无 → 维持前判（均衡带不再单独触发
    # 打回/降级，决策语义最先定型，后续 sell_type/价位回路在其上验参数）
    decision, decision_hysteresis = _reaffirm_decision_semantics(
        state, decision, context, system, api_key, state.get("llm_config"), _pinfo
    )
    # sell 分型申报（update-sell-action-typing，#188）：sell 缺 sell_type → 打回申报
    # 一次；申报 exit → 价位豁免（final_price_missing 分型分支生效，免去无意义价位
    # 打回）；仍缺 → 默认 exit（add-holdings-context 可执行默认：原为 short，与
    # 生产分型语义相反且 A 股散户普遍不可执行）+ 如实标注。
    # 判定在价位完整性检查之前（design：打回预算不叠加，先定型再验参数）
    if (
        str(getattr(decision, "action", "")) == "sell"
        and getattr(decision, "sell_type", None) is None
    ):
        retry_context = (
            f"{context}\n\n【sell 分型申报打回】sell 决策必须申报 sell_type："
            "exit=持有者减仓/退出敞口（申报 exit_schedule 减仓节奏，无需 entry/stop/target，"
            "重新介入条件写入 reeval_triggers）；short=做空建仓（沿用 entry/stop/target "
            "必填模板）。请重新输出补全 sell_type 的完整决策 JSON。"
        )
        data = call_llm_for_json(
            retry_context,
            system=system,
            api_key=api_key,
            node_name="risk_judge",
            llm_config=state.get("llm_config"),
            stock_code=state.get("stock_code"),
            prompt_name=_pinfo.prompt_name,
            prompt_version=_pinfo.prompt_version,
        )
        decision = TradeDecision.model_validate(data)
        if (
            str(getattr(decision, "action", "")) == "sell"
            and getattr(decision, "sell_type", None) is None
        ):
            decision = decision.model_copy(update={"sell_type": "exit"})
            _sell_type_note = "sell_type 未申报，默认 exit（可执行默认，如实标注）"
        else:
            _sell_type_note = "打回后已申报 sell_type"
    else:
        _sell_type_note = ""
    # 未持有受众的 exit 可执行性门禁（add-holdings-context）：exit 是「持有者减仓/
    # 退出敞口」，受众已申报未持有则无敞口可退——语义矛盾，打回重申恰一次，仍犯
    # 降级 watch（复用滞回「重申仍无 → 降级」模式），判定落 state 供 trace 观测，
    # 报告不渲染。未申报与已申报持有不触发（exit 对二者本就成立或走可执行默认）。
    holdings_check: dict = {"result": "pass", "note": ""}
    if holdings_holds(state) is False and _is_not_holding_violation(decision):
        retry_context = (
            f"{context}\n\n【受众可执行性打回】受众已申报未持有该标的，无敞口可退——"
            "sell_type=exit（持有者减仓/退出敞口）对无持仓受众不可执行。看空请改为 "
            "watch（观望/回避）并申报 inaction_reason 与 reeval_triggers；若受众明确"
            "要求做空研究，可用 sell_type=short（沿用 entry/stop/target 建仓模板）。"
            "请重新输出完整决策 JSON。"
        )
        data = call_llm_for_json(
            retry_context,
            system=system,
            api_key=api_key,
            node_name="risk_judge",
            llm_config=state.get("llm_config"),
            stock_code=state.get("stock_code"),
            prompt_name=_pinfo.prompt_name,
            prompt_version=_pinfo.prompt_version,
        )
        decision = TradeDecision.model_validate(data)
        if _is_not_holding_violation(decision):
            decision = _downgrade_exit_to_watch(decision)
            holdings_check = {"result": "fail", "note": "未持有无敞口可退，已降级观望"}
        else:
            holdings_check = {"result": "pass", "note": "打回后已改判"}
        # 终稿换代：sell_type 定型结论已被门禁重试覆盖，如实清空避免陈旧标注
        _sell_type_note = ""
    # 终稿价位完整性（extend-payout-self-check-coverage，601888 实证：buy 价位全 None
    # 直通）：buy/sell 缺失首次打回重试一次；仍缺放行 + 如实标注（同 Trader 价检语义）
    final_price_check: dict = {"result": "pass", "note": _sell_type_note}
    _missing = final_price_missing(decision)
    if _missing:
        if "exit_schedule" in _missing:
            # 分型分支（add-holdings-context）：exit 形态缺减仓节奏时 MUST 要节奏，
            # 沿用建仓价位措辞会要求补 entry/stop/target 来满足 exit 校验（自相矛盾）
            retry_context = (
                f"{context}\n\n【减仓节奏申报打回】终稿 sell_type 为 exit（持有者减仓），"
                "必须申报 exit_schedule 减仓节奏，当前缺失：exit_schedule。请重新输出"
                "补全 exit_schedule（一句话写清批次与触发，如「分两批：现价减半、"
                "跌破600清仓」）的完整决策 JSON。若受众并未持有该标的（无敞口可退），"
                "请改为 watch 并申报 inaction_reason 与 reeval_triggers。"
            )
        else:
            retry_context = (
                f"{context}\n\n【价位完整性打回】{'buy' if decision.action == 'buy' else 'sell'}"
                f"决策必须结构化申报数值价位，缺失：{'、'.join(_missing)}。"
                "请重新输出补全 entry_price/stop_loss/target_price 的完整决策 JSON（继承或显式改写 Trader 价位均可，但必须以结构化字段申报）。"
            )
        data = call_llm_for_json(
            retry_context,
            system=system,
            api_key=api_key,
            node_name="risk_judge",
            llm_config=state.get("llm_config"),
            stock_code=state.get("stock_code"),
            prompt_name=_pinfo.prompt_name,
            prompt_version=_pinfo.prompt_version,
        )
        decision = TradeDecision.model_validate(data)
        _missing = final_price_missing(decision)
        if _missing:
            final_price_check["note"] = f"已打回仍未申报：{'、'.join(_missing)}"
        elif str(getattr(decision, "action", "")) in ("watch", "hold"):
            # 终审 I-1：重试输出非执行动作时「已申报」是错话——如实标注价位不适用
            final_price_check["note"] = "打回后改为非执行动作（价位不适用）"
        else:
            final_price_check["note"] = "打回后已申报"
    # 终稿非执行动作理由完整性（require-watch-hold-rationale）：watch/hold 缺理由
    # 首次打回重试一次；仍缺放行 + 如实标注（与 final_price_check 同款一次重试语义）
    final_inaction_check: dict = {"result": "pass", "note": ""}
    _missing_inaction = inaction_rationale_missing(decision)
    if _missing_inaction:
        retry_context = (
            f"{context}\n\n【非执行动作理由打回】watch/hold 终稿必须结构化申报不行动理由"
            f"与再评估触发条件，缺失：{'、'.join(_missing_inaction)}。"
            "请重新输出补全 inaction_reason（一句话，具体到当前不满足执行条件的点）与 "
            "reeval_triggers（1-3 条可观察、可判定的再评估触发条件）的完整决策 JSON。"
        )
        data = call_llm_for_json(
            retry_context,
            system=system,
            api_key=api_key,
            node_name="risk_judge",
            llm_config=state.get("llm_config"),
            stock_code=state.get("stock_code"),
            prompt_name=_pinfo.prompt_name,
            prompt_version=_pinfo.prompt_version,
        )
        decision = TradeDecision.model_validate(data)
        _missing_inaction = inaction_rationale_missing(decision)
        if _missing_inaction:
            final_inaction_check["note"] = f"已打回仍未申报：{'、'.join(_missing_inaction)}"
        else:
            final_inaction_check["note"] = "打回后已申报"
        # I-1（终审）：理由重试使终稿换代，价位块结论作废——复核并如实改注
        _recheck_price_note_after_retry(decision, final_price_check, "理由重试")
    # 终稿执行动作再评估触发条件必填化（update-decision-integrity-gates Task 3，
    # 601818 实证：sell 终稿无任何再评估触发条件，保守/中性方两轮辩论均点名
    # 「reeval_triggers 为空是纪律性缺陷」，FM 仍以「执行安排完备」批准）：buy/sell
    # 清洗后 reeval_triggers 为空 → 打回一次（与 final_price_check 同款一次重试语义），
    # feedback 提示可从风险辩论共识结构化申报；仍空放行 + 如实标注，MUST NOT 虚构
    # 条目。Trader 侧 plan 的 buy/sell 维持现状直通（缺口在终稿层收口，避免双点位
    # 校验叠加打回循环）。
    final_reeval_check: dict = {"result": "pass", "note": ""}
    if str(getattr(decision, "action", "")) in ("buy", "sell") and not decision.reeval_triggers:
        retry_context = (
            f"{context}\n\n【再评估触发条件打回】buy/sell 终稿必须结构化申报再评估触发条件"
            "（退出后监控机制），当前 reeval_triggers 为空，缺失：reeval_triggers。"
            "可从风险辩论中保守/中性方已提出的触发条件结构化申报"
            "（1-3 条可观察、可判定的再评估触发条件），"
            "请重新输出补全 reeval_triggers 的完整决策 JSON。"
        )
        data = call_llm_for_json(
            retry_context,
            system=system,
            api_key=api_key,
            node_name="risk_judge",
            llm_config=state.get("llm_config"),
            stock_code=state.get("stock_code"),
            prompt_name=_pinfo.prompt_name,
            prompt_version=_pinfo.prompt_version,
        )
        decision = TradeDecision.model_validate(data)
        if not decision.reeval_triggers:
            final_reeval_check["note"] = "已打回仍未申报再评估触发条件"
        else:
            final_reeval_check["note"] = "打回后已申报"
        # 重试使终稿换代，按既有「重试后复核前序结论」模式复核价位/理由结论
        # （不再触发新一轮打回，MUST NOT 死循环）
        _recheck_price_note_after_retry(decision, final_price_check, "再评估重试")
        _missing_inaction_after = inaction_rationale_missing(decision)
        if _missing_inaction_after:
            final_inaction_check["note"] = (
                "再评估重试后终稿改为非执行动作且理由缺失："
                f"{'、'.join(_missing_inaction_after)}（未再次打回，如实标注）"
            )
    # add-watch-trigger-tracking：watch 终稿双向触发位申报检查（同 final_reeval_check
    # 一次打回语义）。触发位是 watch 唯一的可执行承诺，必须结构化可追踪；两个均缺失
    # 打回一次，仍缺放行 + 如实标注（MUST NOT 死循环/虚构）。buy/sell/hold 不约束。
    final_trigger_check: dict = {"result": "pass", "note": ""}
    if str(getattr(decision, "action", "")) == "watch" and (
        getattr(decision, "trigger_high", None) is None
        and getattr(decision, "trigger_low", None) is None
    ):
        retry_context = (
            f"{context}\n\n【触发位申报打回】watch 终稿必须结构化申报双向触发位"
            "（trigger_high=上破触发价，须严格高于最新收盘价；trigger_low=下破触发价，"
            "须严格低于最新收盘价），当前两者均缺失。"
            "可从风险辩论与再评估触发条件中的价位线索申报（如「站上 X 重估」→ trigger_high=X）。"
            "请重新输出补全 trigger_high/trigger_low 的完整决策 JSON。"
        )
        data = call_llm_for_json(
            retry_context,
            system=system,
            api_key=api_key,
            node_name="risk_judge",
            llm_config=state.get("llm_config"),
            stock_code=state.get("stock_code"),
            prompt_name=_pinfo.prompt_name,
            prompt_version=_pinfo.prompt_version,
        )
        decision = TradeDecision.model_validate(data)
        if str(getattr(decision, "action", "")) != "watch":
            # 打回使终稿换代翻转了动作（如 watch→buy）：触发位申报对非 watch 终稿
            # 不再适用（buy/sell/hold 不约束触发位），「已打回仍未申报触发位」即
            # 错话且含完整性标记词（仍未申报）会误渲染「审批对象结构不完整标注」。
            # 如实降级备注——措辞避开 _FM_INCOMPLETE_MARKERS（report.py 仍未申报/缺失）。
            final_trigger_check["note"] = "触发位重试后终稿改为非 watch 动作，触发位申报不再适用"
        elif (
            getattr(decision, "trigger_high", None) is None
            and getattr(decision, "trigger_low", None) is None
        ):
            final_trigger_check["note"] = "已打回仍未申报触发位"
        else:
            final_trigger_check["note"] = "打回后已申报"
        # 重试使终稿换代，复核前序结论（不再触发新一轮打回，MUST NOT 死循环）
        _recheck_price_note_after_retry(decision, final_price_check, "触发位重试")
        _missing_inaction_after = inaction_rationale_missing(decision)
        if _missing_inaction_after:
            final_inaction_check["note"] = (
                "触发位重试后终稿理由缺失："
                f"{'、'.join(_missing_inaction_after)}（未再次打回，如实标注）"
            )
        if not decision.reeval_triggers:
            final_reeval_check["note"] = (
                final_reeval_check["note"]
                or "触发位重试后 reeval_triggers 为空（未再次打回，如实标注）"
            )
    # 赔率自检（任务 6 + extend-payout-self-check-coverage）：终稿 reasoning 自报赔率
    # vs 自身价位代码计算——冲突原位修正；转述窗口跳过（计数上报）
    _reasoning, _payout_fixed, _payout_skipped = _apply_payout_self_check(
        decision.reasoning,
        decision.action,
        decision.entry_price,
        decision.stop_loss,
        decision.target_price,
        decision.sell_type,
    )
    if _payout_fixed:
        decision = decision.model_copy(update={"reasoning": _reasoning})

    # 决策文本价位交叉校验门禁（update-decision-integrity-gates Task 1 →
    # update-decision-price-gate）：reeval_triggers/inaction_reason/reasoning 的
    # 自由文本价位 vs state 已验证技术指标。anomaly 非空 → 携明细定向打回重试一次 →
    # 重放 payout self-check → 复检；修正放行（note「打回后已修正」），仍异常 gate fail
    # （after_risk_judge 据此阻断，不进 FM 审批）。校验器自身异常 fail-open（放行 + 告警）。
    def _run_price_check(dec: TradeDecision) -> list[dict]:
        try:
            return check_decision_prices(
                dec,
                state.get("technical_indicators") or {},
                state.get("price_levels") or {},
                _latest_close_for_price_check(state),
            )
        except Exception:  # noqa: BLE001 -- fail-open：校验器自身异常不得阻断决策放行
            logger.warning("decision_price_check 执行失败（fail-open 放行）", exc_info=True)
            return []

    decision_price_anomalies = _run_price_check(decision)
    decision_price_gate: dict = {"result": "pass", "note": ""}
    if decision_price_anomalies:
        # 首次 anomaly 快照（update-decision-price-gate-admission）：重试后残留
        # 与此比较做恶化判据（见下方分层注释）
        first_anomalies: list[dict] = list(decision_price_anomalies)
        # 反馈四要素（delta spec）：原始文本片段（source_text）+ 指标名/已验证值/
        # 偏差幅度（message 携带）。单侧缺失退化为另一侧，两侧皆空不拼入；
        # 全部为空时兜底「（无明细）」，MUST NOT 拼出空反馈打回。
        feedback_parts: list[str] = []
        for anomaly in decision_price_anomalies:
            if not isinstance(anomaly, dict):
                continue
            sides = [str(anomaly.get("source_text") or ""), str(anomaly.get("message") or "")]
            detail = "：".join(part for part in sides if part)
            if detail:
                feedback_parts.append(detail)
        feedback = "；".join(feedback_parts) or "（无明细）"
        retry_context = (
            f"{context}\n\n【决策价位交叉校验打回】终稿自由文本价位与已验证技术指标冲突：{feedback}。"
            "请核对相关价位（以已验证指标值为准），修正后重新输出完整决策 JSON。"
            # 机械可执行规则（601066 10-07 阻断复盘，#254 后继）：无规则时修正 LLM
            # 补了 24.60 门槛却保留「站上 entry_ref 23.03」，改写文本成为新
            # source_text → 恶化判据阻断——规则必须说到「怎么改才算改干净」。
            "修正规则：触发条件中的上破类价位 MUST 严格高于最新收盘价、跌破类 MUST "
            "严格低于最新收盘价；等于收盘价的价位（含 entry_ref）MUST NOT 保留在"
            "触发条件中——需要现价语境时以陈述句写入 reasoning（如「现价 23.03」），"
            "不得写成触发条件；上破条件建议附加确认语义（放量突破/收盘站稳）以保留"
            "筛选力。文本价位 MUST 落在 price_levels 参考带内（或等于带边界值）；"
            "带外的回踩/止损 MUST 改写为定性表述（如「回踩至止损参考带下沿附近」）"
            "或改用带内边界值，MUST NOT 保留带外裸数字，否则校验器会再次阻断。"
        )
        data = call_llm_for_json(
            retry_context,
            system=system,
            api_key=api_key,
            node_name="risk_judge",
            llm_config=state.get("llm_config"),
            stock_code=state.get("stock_code"),
            prompt_name=_pinfo.prompt_name,
            prompt_version=_pinfo.prompt_version,
        )
        decision = TradeDecision.model_validate(data)
        decision_price_gate["note"] = "打回后已修正"
        # 重试换代重放 payout self-check（重试可能再引入自算赔率），计数合并不清零
        _reasoning2, _payout_fixed2, _payout_skipped2 = _apply_payout_self_check(
            decision.reasoning,
            decision.action,
            decision.entry_price,
            decision.stop_loss,
            decision.target_price,
            decision.sell_type,
        )
        if _payout_fixed2:
            decision = decision.model_copy(update={"reasoning": _reasoning2})
        _payout_fixed = _payout_fixed or _payout_fixed2
        _payout_skipped += _payout_skipped2
        # 重试换代复核价位完整性结论（I-1 模式：如实改注，不再打回，MUST NOT 死循环）
        _recheck_price_note_after_retry(decision, final_price_check, "价位交叉校验重试")
        # 重试换代复核兄弟结论（比照再评估重试 I-1 链，评审 Minor 收口）：终稿换代后
        # 理由/触发条件结论可能失真——如实改注，不再打回（MUST NOT 死循环、不得虚报「已申报」）
        _missing_inaction_after = inaction_rationale_missing(decision)
        if _missing_inaction_after:
            final_inaction_check["note"] = (
                "价位交叉校验重试后终稿为非执行动作且理由缺失："
                f"{'、'.join(_missing_inaction_after)}（未再次打回，如实标注）"
            )
        if not decision.reeval_triggers:
            final_reeval_check["note"] = (
                "价位交叉校验重试后终稿未申报再评估触发条件（未再次打回，如实标注）"
            )
        # 重试换代复核触发位结论（add-watch-trigger-tracking 评审收口）：门禁重试可把
        # 终稿翻成 watch 而双向触发位缺失——主块此时已过，空注 pass 是假阳性。打回
        # 预算已被门禁用掉，不再打回（MUST NOT 死循环），如实标注放行
        if (
            str(getattr(decision, "action", "")) == "watch"
            and getattr(decision, "trigger_high", None) is None
            and getattr(decision, "trigger_low", None) is None
        ):
            final_trigger_check["note"] = (
                "价位交叉校验重试后终稿改为 watch 且触发位缺失（未再次打回，如实标注）"
            )
        decision_price_anomalies = _run_price_check(decision)
        if decision_price_anomalies:
            # 门禁准入恶化判据分层（update-decision-price-gate-admission，owner 终裁
            # 已批）：残留 ⊆ 首次（source_text 同源且条数不增）= LLM 坚持原文本的合理
            # 申辩形态（多为校验器语义盲区，incident 034 实证）→ 放行 + 如实标注待
            # 人工终裁；残留恶化（新增 source 或条数增加）= 重试引入新错误 → 阻断。
            # source_text 为校验器提取的原文片段：LLM 改写文本必然产生新片段，
            # 集合精确运算即可刻画「未采纳修正且未引入新错误」，模糊匹配不需要
            # （模糊地带按恶化阻断，保守方向正确）。
            first_sources = {
                str(a.get("source_text") or "") for a in first_anomalies if isinstance(a, dict)
            }
            resid_sources = {
                str(a.get("source_text") or "")
                for a in decision_price_anomalies
                if isinstance(a, dict)
            }
            worse = len(decision_price_anomalies) > len(first_anomalies) or any(
                s not in first_sources for s in resid_sources
            )
            if worse:
                decision_price_gate["result"] = "fail"
                decision_price_gate["note"] = (
                    f"已打回仍恶化（新增异常文本或条数增加）：{len(decision_price_anomalies)} 条残留"
                )
            else:
                decision_price_gate["note"] = (
                    f"打回后残留 {len(decision_price_anomalies)} 条未清零（未恶化，放行待人工终裁）"
                )

    # ── 终稿收口（add-holdings-context T5：打回预算已尽，MUST NOT 再触发 LLM 打回）──
    # 1) sell_type 幂等收口：上方的分型定型块只覆盖「首次输出未申报」；其后各打回
    # （减仓节奏/理由/再评估/触发位/价位交叉校验）换代后 LLM 可能再丢 sell_type，
    # 终稿停在 None 既违反「打回后仍缺默认按 exit 处理」，又让本任务门禁判据失明。
    # 兜底 exit 后按 exit 口径重算价位结论——旧注基于「未申报 → 建仓价位必填」
    # 口径，换代后已成失真结论；exit_schedule 缺失按既有「已打回仍未申报」语义
    # 如实标注，MUST NOT 编造减仓节奏/建仓价位。
    _sell_type_collapse_note = ""
    if (
        str(getattr(decision, "action", "")) == "sell"
        and getattr(decision, "sell_type", None) is None
    ):
        decision = decision.model_copy(update={"sell_type": "exit"})
        _collapse_note = "打回后仍未申报 sell_type，默认 exit（可执行默认，如实标注）"
        _missing_after_collapse = final_price_missing(decision)
        if _missing_after_collapse:
            _collapse_note += f"；终稿仍缺：{'、'.join(_missing_after_collapse)}（已打回仍未申报）"
        final_price_check["note"] = _collapse_note
        _sell_type_collapse_note = _collapse_note
    # 2) 门禁判据终稿复核：后续打回换代可能把门禁已降级的终稿翻回 sell/exit，或
    # 收口默认出的 exit 落在未持有受众上（门禁在主块已过）——打回预算已尽，按同一
    # 确定性降级语义改判并如实改注（MUST NOT 再调用 LLM，避免死循环）。
    if holdings_holds(state) is False and _is_not_holding_violation(decision):
        decision = _downgrade_exit_to_watch(decision)
        holdings_check = {
            "result": "fail",
            "note": "未持有无敞口可退，已降级观望（终稿复核降级）",
        }
        if _sell_type_collapse_note:
            # 收口历史（LLM 打回后仍丢 sell_type、曾按未申报默认 exit）改记本键：
            # 下方换代改注会覆盖 final_price_check 注，该事实仅此处可保留（trace
            # 可观测；本键不进 report/FM 消费链，措辞亦避开 _FM_INCOMPLETE_MARKERS
            # 「仍未申报」/「缺失」）
            holdings_check["note"] += (
                "；历史披露：终稿收口时 sell_type 曾按未申报默认 exit，该结论已被终稿复核降级覆盖"
            )
        # 终稿复核降级换代后价位注须订正（评审 I-1）：注可能仍写着对 sell/exit 的
        # 结论（收口注「默认 exit…」/各重试注），对完整 watch 终稿已成失真陈述——
        # 且注含标记词会经 report._fm_incomplete_integrity_block 渲染用户可见的
        # 「审批对象结构不完整标注」，并进 FM 审批上下文。复用重试回路的换代改注
        # helper（如实标注已被降级覆盖，不再打回）
        _recheck_price_note_after_retry(decision, final_price_check, "终稿复核降级")
        # 价位复核结果（decision_price_anomalies/decision_price_gate）保持降级前
        # sell 终稿的结论不重跑：降级清空的是分型/节奏/建仓价位（非校验器输入），
        # 校验输入 reeval_triggers/reasoning 与触发位均未被降级改动，唯一被替换的
        # inaction_reason 是固定无价位文案（不引入新 anomaly）——既有价位复核结论
        # 对新终稿仍成立
        # 终稿换代改判 watch：复核兄弟结论（同 I-1 链模式，不再打回，不得留空注假阳性）
        _missing_inaction_final = inaction_rationale_missing(decision)
        if _missing_inaction_final:
            final_inaction_check["note"] = (
                "终稿复核降级后改为非执行动作且理由缺失："
                f"{'、'.join(_missing_inaction_final)}（未再次打回，如实标注）"
            )
        if not decision.reeval_triggers:
            final_reeval_check["note"] = (
                final_reeval_check["note"]
                or "终稿复核降级后 reeval_triggers 为空（未再次打回，如实标注）"
            )
        if (
            getattr(decision, "trigger_high", None) is None
            and getattr(decision, "trigger_low", None) is None
        ):
            final_trigger_check["note"] = (
                "终稿复核降级后改为 watch 且触发位缺失（未再次打回，如实标注）"
            )

    # 3) exit 三价极性归一（#606 终稿残留）：风控席位可能写 short 惯例，确定性交换
    #    并留痕（spec「三价字段极性契约」：exit 惯例 stop<entry<target）
    decision, final_price_polarity_check = _normalize_exit_price_polarity(decision)
    if final_price_polarity_check["result"] == "corrected":
        # 交换换了赔率分母方向：归一前 short 公式下赔率缺失（跳过自检），归一后
        # 可算——按既有「换代重放 payout self-check」模式补跑，文本不残留旧口径赔率
        _reasoning3, _payout_fixed3, _payout_skipped3 = _apply_payout_self_check(
            decision.reasoning,
            decision.action,
            decision.entry_price,
            decision.stop_loss,
            decision.target_price,
            decision.sell_type,
        )
        if _payout_fixed3:
            decision = decision.model_copy(update={"reasoning": _reasoning3})
        _payout_fixed = _payout_fixed or _payout_fixed3
        _payout_skipped += _payout_skipped3

    return {
        "final_trade_decision": decision,
        "payout_ratio_corrected": _payout_fixed,
        "payout_ratio_conflict_skipped": _payout_skipped,
        "final_price_check": final_price_check,
        "final_inaction_check": final_inaction_check,
        "final_reeval_check": final_reeval_check,
        "final_trigger_check": final_trigger_check,
        "final_entry_form_check": _entry_form_check(decision, state),
        "decision_price_anomalies": decision_price_anomalies,
        "decision_price_gate": decision_price_gate,
        "decision_hysteresis": decision_hysteresis,
        # exit 三价极性归一判定（#606 终稿残留）：trace 可观测，报告不渲染
        "final_price_polarity_check": final_price_polarity_check,
        # 未持有受众的 exit 可执行性门禁判定（add-holdings-context）：trace 可观测，
        # 报告不渲染（report.py 不消费本键）
        "holdings_executability_check": holdings_check,
    }


def _entry_form_check(decision: TradeDecision, state: dict) -> dict:
    """buy 入场形态软标注（update-conditional-entry-gate-waiver，I-1 模式）。

    终稿为 buy、未申报 trigger 双向位、且收盘低于 MA20 与 MA60（技术逆势）→
    如实标注「逆势立即入场」（进 FM 审批上下文；措辞避开 _FM_INCOMPLETE_MARKERS
    「仍未申报」/「缺失」，报告侧不渲染结构不完整块）。不打回、不阻断、MUST NOT
    死循环；条件入场（任一触发位申报）、非逆势、或指标/收盘不可用 → 零注。
    """
    if str(getattr(decision, "action", "")) != "buy":
        return {"result": "pass", "note": ""}
    if (
        getattr(decision, "trigger_high", None) is not None
        or getattr(decision, "trigger_low", None) is not None
    ):
        return {"result": "pass", "note": ""}  # 条件入场已申报
    ma = (state.get("technical_indicators") or {}).get("MA") or {}

    def _latest(series: object) -> float | None:
        try:
            seq = cast("list[object]", series)
            vals = [float(cast(float, v)) for v in seq if v is not None]
            return vals[-1] if vals else None
        except Exception:  # noqa: BLE001 -- 指标形态噪声不阻断观测
            return None

    ma20, ma60 = _latest(ma.get("20") or []), _latest(ma.get("60") or [])
    close = _latest_close_for_price_check(state)
    if close is None or ma20 is None or ma60 is None:
        return {"result": "pass", "note": ""}
    if close >= ma20 or close >= ma60:
        return {"result": "pass", "note": ""}
    return {
        "result": "pass",
        "note": (
            f"逆势立即入场未申报条件触发位（收盘 {close:.2f} 低于 MA20 {ma20:.2f} "
            f"与 MA60 {ma60:.2f}）——技术逆势/窗口错配场景 SHOULD 条件入场，"
            "立即入场理由须在 reasoning 显式申报，待人工复核"
        ),
    }


def _latest_close_for_price_check(state: dict) -> float | None:
    """最新收盘最稳取法：kline 尾行收盘（与 validate 同源）→ price_levels.entry_ref → None。

    形态噪声（空表/缺列/NaN/非数）一律回落下一级，取不到传 None——校验器据此
    跳过空洞检测、仅做偏差核对，MUST NOT 因行情缺位抛异常。
    """
    kline = state.get("kline")
    try:
        if kline is not None and len(kline) > 0:
            value = float(kline["收盘"].iloc[-1])
            if math.isfinite(value) and value > 0:
                return value
    except Exception:  # noqa: BLE001 -- 行情形态噪声回落 entry_ref，不阻断观测
        logger.debug(
            "latest_close 从 kline 尾行取值失败，回落 price_levels.entry_ref", exc_info=True
        )
    entry_ref = (state.get("price_levels") or {}).get("entry_ref")
    converted = float(entry_ref) if isinstance(entry_ref, (int, float)) else None
    if converted is not None and math.isfinite(converted) and converted > 0:
        return converted
    return None


def _build_risk_context(state: dict) -> str:
    """构建风险辩论的 LLM context。"""
    sections = []

    # 用户关注点（D5）：风险谱向用户期限/关注维度倾斜
    hint = focus_hint(state)
    if hint:
        sections.append(hint)

    # 受众持仓上下文（add-holdings-context）：三态均注入（同 Trader 层，两层不得漂移）。
    # 注意本函数由激进/保守/中性三个风险辩论者与 risk_judge 共用——该行会同时进入
    # 三方辩论 context，排查 context 内容时不要只盯着 risk_judge
    sections.append(holdings_context_line(state))

    # K 线软陈旧披露（add-kline-staleness-disclosure，#623）：三方辩论与裁决共用，
    # 缺席零注入；在场时价位口径按数据截止末根日披露
    staleness_line = kline_staleness_line(state)
    if staleness_line:
        sections.append(staleness_line)

    # Trader 方案
    plan = state.get("trader_plan") or {}
    if hasattr(plan, "model_dump"):
        plan = plan.model_dump()
    if isinstance(plan, dict) and plan:
        sections.append(f"交易方案: {json.dumps(plan, ensure_ascii=False)}")

    # 风控指标
    risk = state.get("risk_metrics") or {}
    if risk:
        sections.append(f"风控指标: {json.dumps(risk, ensure_ascii=False)}")

    # 派生指标（deterministic-derived-metrics）：validate 节点代码计算的
    # 止损距离/赔率随 context 下发，辩论方与裁决直接引用，不自行重算
    dm = state.get("derived_metrics") or {}
    if dm.get("stop_distance_pct") is not None and dm.get("risk_reward_ratio") is not None:
        sections.append(
            f"派生指标（代码计算）: 止损距离 {dm['stop_distance_pct']:.1%}、"
            f"赔率 {dm['risk_reward_ratio']:.2f}:1"
            "（算术已由代码完成，直接引用，MUST NOT 自行重算或改写）"
        )

    # 风险辩论历史（第 2 轮参考第 1 轮）
    history = state.get("risk_debate_history") or []
    if history:
        history_lines = []
        for msg in history:
            if hasattr(msg, "content"):
                history_lines.append(f"{msg.role}: {msg.content}")
            elif isinstance(msg, dict):
                history_lines.append(f"{msg.get('role', '?')}: {msg.get('content', '')}")
        sections.append("风险辩论记录:\n" + "\n".join(history_lines))

    # 决策记忆（add-decision-memory）：风控辩论层仅注入**已确认**语义条款
    # （情景记忆只进分析师/Trader；未确认条款结构上不可达）；无条款 → 原上下文
    return append_memory_block(
        "\n\n".join(sections) if sections else "无可用数据", state, semantic_only=True
    )
