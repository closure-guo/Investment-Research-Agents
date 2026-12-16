"""标准化 Signal 契约与信号生成入口（add-signal-portfolio-risk-gate G1/G2）。

审批通过（fund_manager approve）的 TradeDecision → Signal 落库；缺字段、非法枚举、
未审批一律拒收（``SignalContractError``，不落库）。映射口径（计划 G1）：

- ``action=buy`` → ``long``；``hold``/``watch`` → ``flat``；
- ``action=sell``：``sell_type=="short"``（做空建仓）→ 非法 direction——A 股信号路径
  不建模做空，SHALL 拒收，消息逐字「direction 非法值: short」；``exit``/未申报 →
  ``flat``（持有者减仓/退出敞口 = 平掉敞口）；
- 显式 ``direction`` 键（spec 场景「一条 direction 为 short 的转换输入」）声明优先：
  枚举内即采用，枚举外拒收（同一消息）；声明为非字符串/空串（评审修正）同样拒收，
  不静默回退 action 映射（``None`` = 未声明才走映射）；
- ``strength = confidence``（0-1 数值校验）；``horizon_days = DEFAULT_HORIZON_DAYS``
  （口径同源 import，禁止本地复制）；
- ``signal_id = f"{symbol}:{trade_date}"``（确定性 → 同日同标的重跑幂等 upsert 不翻倍）。

信号生成路径入口 ``generate_signal``：契约转换 → 共享滞回判定 → 落库
（``execution/hysteresis.apply_signal_hysteresis``，判定被应用时写
``hysteresis_events``）。
"""

from __future__ import annotations

import json
import logging
import math
import os
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal, cast

from finance_agent.execution.contracts import parse_first_batch_ratio, parse_position_tier
from finance_agent.execution.hysteresis import apply_signal_hysteresis
from finance_agent.execution.store import record_hysteresis_event, record_signal
from finance_agent.outcome.track_record.judgment import DEFAULT_HORIZON_DAYS

logger = logging.getLogger(__name__)

SignalDirection = Literal["long", "flat"]

# direction 合法枚举（delta spec trade-execution：限 long/flat，无做空）
SIGNAL_DIRECTIONS: tuple[str, ...] = ("long", "flat")

# 决策动作 → 信号方向（sell 分型语义见模块 docstring；不做空的信号语义）
_ACTION_DIRECTION: dict[str, str] = {"buy": "long", "hold": "flat", "watch": "flat"}


class SignalContractError(ValueError):
    """Signal 契约违规（未审批/缺字段/非法枚举）：转换拒收，不落库。"""


@dataclass(frozen=True)
class Signal:
    """标准化信号（落库单元，delta spec trade-execution 字段逐字）。

    ``direction`` 限 ``long``/``flat``（枚举不变量由 ``signal_from_decision``
    保证；直接构造属调用方编程错误）。尾部 4 个可空字段为
    enforce-decision-contract-at-execution 的决策约束（缺省 None = 既有行为退化）。
    """

    signal_id: str
    symbol: str
    direction: SignalDirection
    strength: float
    horizon_days: int
    source: str
    decision_id: str
    created_at: str
    entry_price: float | None = None
    trigger_high: float | None = None
    position_tier: str | None = None
    exit_first_batch_ratio: float | None = None
    # fix-analysis-pipeline-gaps 7.x：强度来源（confidence / fixed_neutral）
    strength_source: str = "confidence"


def _load_confidence_usable() -> bool | None:
    """读取置信度可用性判定（track-record-calibration 宽度诊断）；判不了 → None。

    取 predictions 最近窗口（list_predictions 缺省 created_at DESC 最近在前）。
    样本不足时诊断本身返回 None → 调用方维持 strength=confidence。
    """
    from finance_agent.outcome.track_record.calibration import confidence_width_diagnostic
    from finance_agent.outcome.track_record.model import list_predictions

    preds = list_predictions(limit=10000)
    return confidence_width_diagnostic(preds).get("confidence_usable")


def _confidence_strength_gate() -> tuple[float, str]:
    """可用性门：判定 False → 中性常量 0.5（fixed_neutral）；否则维持 confidence。

    读取失败 fail-open（记 WARN 日志，MUST NOT 阻断信号生成）；开关
    CONFIDENCE_STRENGTH_GATE=0 可关闭（固定中性改写不生效）。
    """
    if os.getenv("CONFIDENCE_STRENGTH_GATE", "1") == "0":
        return 0.5, "confidence"
    try:
        usable = _load_confidence_usable()
    except Exception:  # noqa: BLE001 - fail-open：判定取数失败不影响信号生成
        logger.warning("置信度可用性判定读取失败，维持 strength=confidence", exc_info=True)
        return 0.5, "confidence"
    if usable is False:
        return 0.5, "fixed_neutral"
    return 0.5, "confidence"


def _coerce_strength(value: object) -> float:
    """strength = confidence：须 0-1 有限数值（bool 视为非法，防 True 当 1）。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise SignalContractError(f"strength 非法值: {value!r}（须 0-1 数值）")
    strength = float(value)
    if not math.isfinite(strength) or not 0.0 <= strength <= 1.0:
        raise SignalContractError(f"strength 非法值: {value!r}（须 0-1 数值）")
    return strength


def _coerce_optional_price(value: object) -> float | None:
    """可空价格清洗：None/非数值/非有限/<=0 → None（约束字段缺失不炸契约）。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, str):
        try:
            value = float(value.strip())
        except ValueError:
            return None
    if not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) and number > 0 else None


def _direction_for_action(decision: Mapping[str, Any]) -> str:
    """action（+sell_type 分型）→ direction；未知 action 以其原值代 direction 报错。"""
    action = str(decision.get("action") or "").strip()
    if not action:
        raise SignalContractError("缺少必填字段: action")
    if action == "sell":
        return "short" if str(decision.get("sell_type") or "").strip() == "short" else "flat"
    mapped = _ACTION_DIRECTION.get(action)
    return action if mapped is None else mapped


def signal_from_decision(
    decision: Mapping[str, Any],
    *,
    decision_id: str,
    source: str,
    trade_date: str,
    created_at: str | None = None,
    approved: bool | None = None,
) -> Signal:
    """审批通过的决策 → Signal（纯转换，不落库）。

    审批门禁：``approved is True`` 或 ``decision["fund_manager_verdict"] == "approve"``
    才可转换（delta spec decision-outcome：被拒绝/退回/未审批的决策 SHALL NOT 生成
    Signal）；显式 ``approved=False`` 一律拒收（调用方申报未审批，保守优先）。
    """
    if not isinstance(decision, Mapping):
        raise SignalContractError("决策输入须为映射（dict），拒收")
    verdict_approved = str(decision.get("fund_manager_verdict") or "").strip() == "approve"
    if approved is False or (approved is not True and not verdict_approved):
        raise SignalContractError("未审批通过的决策不得生成信号")

    symbol = str(decision.get("symbol") or "").strip()
    if not symbol:
        raise SignalContractError("缺少必填字段: symbol（标的，含交易所后缀）")
    decision_id_text = str(decision_id or "").strip()
    if not decision_id_text:
        raise SignalContractError("缺少必填字段: decision_id（决策外键）")
    trade_date_text = str(trade_date or "").strip()
    if not trade_date_text:
        raise SignalContractError("缺少必填字段: trade_date")
    strength = _coerce_strength(decision.get("confidence"))
    strength_source = "confidence"
    # fix-analysis-pipeline-gaps 7.x：置信度可用性门（判定 False → 中性常量 0.5）
    gate_fixed, gate_source = _confidence_strength_gate()
    if gate_source == "fixed_neutral":
        strength = gate_fixed
        strength_source = gate_source

    # 显式 direction 声明优先（spec 场景逐字）；否则由 action/sell_type 推导。
    # 申报了（非 None）但不是合法枚举字符串（含非字符串/空串）→ 拒收：静默回退
    # action 映射会把「错值」当成「未声明」，把非法输入洗成合法信号（评审修正）。
    declared = decision.get("direction")
    direction = _direction_for_action(decision) if declared is None else str(declared).strip()
    if direction not in SIGNAL_DIRECTIONS:
        raise SignalContractError(f"direction 非法值: {direction}")

    return Signal(
        signal_id=f"{symbol}:{trade_date_text}",
        symbol=symbol,
        direction=cast(SignalDirection, direction),
        strength=strength,
        horizon_days=DEFAULT_HORIZON_DAYS,
        source=str(source),
        decision_id=decision_id_text,
        created_at=str(created_at).strip() if created_at else trade_date_text,
        entry_price=_coerce_optional_price(decision.get("entry_price")),
        trigger_high=_coerce_optional_price(decision.get("trigger_high")),
        position_tier=parse_position_tier(decision.get("position_tier")),
        exit_first_batch_ratio=parse_first_batch_ratio(decision.get("exit_schedule")),
        strength_source=strength_source,
    )


def generate_signal(
    decision: Mapping[str, Any],
    *,
    decision_id: str,
    source: str,
    trade_date: str,
    created_at: str | None = None,
    approved: bool | None = None,
    prior_direction: str | None = None,
    balanced_zone: bool = False,
    incremental_claimed: bool = False,
    db_path: str | Path | None = None,
) -> Signal:
    """信号生成路径入口：契约转换 → 共享滞回判定 → 落库（幂等 upsert）。

    滞回（delta spec decision-hysteresis；update-decision-buy-gates T3 收窄）：
    信号方向翻转且未申报增量经过与决策侧相同的共享判定；被应用时
    （``keep_prior``）以判定后的方向落库，并把判定记录写入 ``hysteresis_events``。
    均衡带不再单独触发降级（首建/同向执行原样放行）。``prior_direction`` 由
    调用方解析（如前一日 ``list_signals(symbol=...)``）后传入；无翻转时
    判定为 no-op（原样落库，不写判定记录）。

    契约边界（评审修正）：``prior_direction`` 必须落在信号枚举 {long, flat} 内——
    keep-prior 分支会把 prior 原样作为最终方向，若传入决策侧方向（``short``/
    ``neutral``，``nodes/risk.py`` 的历史方向即为此类）则会在落库前拒收
    （``SignalContractError``），信号表不得出现枚举外方向。
    """
    signal = signal_from_decision(
        decision,
        decision_id=decision_id,
        source=source,
        trade_date=trade_date,
        created_at=created_at,
        approved=approved,
    )
    raw_direction = signal.direction
    direction, judgment = apply_signal_hysteresis(
        raw_direction,
        prior_direction,
        balanced_zone=balanced_zone,
        incremental_claimed=incremental_claimed,
    )
    if direction not in SIGNAL_DIRECTIONS:
        raise SignalContractError(f"prior_direction 非法值: {direction}")
    if direction != raw_direction:
        signal = replace(signal, direction=cast(SignalDirection, direction))
    record_signal(signal, db_path=db_path)
    if judgment["applied"]:
        record_hysteresis_event(
            signal.signal_id,
            json.dumps(
                {
                    **judgment,
                    "raw_direction": raw_direction,
                    "source": signal.source,
                    "decision_id": signal.decision_id,
                },
                ensure_ascii=False,
            ),
            signal.created_at,
            db_path=db_path,
        )
    return signal
