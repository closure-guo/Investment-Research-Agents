"""validate_financials: 勾稽校验节点 — 三大报表数据质量验证。

在 compute_metrics 之前执行，硬等式失败时短路终止。
"""

from __future__ import annotations

import re
from typing import cast

from finance_agent.metrics.validate import validate_financials
from finance_agent.models import price_polarity


def validate_node(state: dict) -> dict:
    """执行勾稽校验，结果写入 state。

    Returns
    -------
    dict
        {"validation_result": "PASS" | "FAIL", "validation_warnings": list[str]}
    """
    bs = state.get("balance_sheet")
    inc = state.get("income_statement")
    cf = state.get("cash_flow_statement")

    if bs is None or inc is None or cf is None:
        return {
            "validation_result": "FAIL",
            "validation_warnings": ["勾稽校验跳过：三大报表数据缺失"],
        }

    result = validate_financials(bs, inc, cf)
    return {
        "validation_result": result["result"],
        "validation_warnings": result["warnings"],
    }


# ── toolize-price-levels：交易价位 sanity 校验（确定性，LLM 不参与）──

_ENTRY_DEVIATION_LIMIT = 0.15  # entry 距最新收盘偏差上限（防 LLM 报无关价位）


def _is_missing_price(v: object) -> bool:
    """价位缺失判定（require-trade-price-declaration）：None / ≤0 / 非数值均为缺失。

    0 是 LLM 实际输出的「未提供」形态（比亚迪 sell 0/0 已在报告按未提供渲染），
    与 None 同等对待。
    """
    if v is None:
        return True
    try:
        return float(v) <= 0  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return True


_RATIO_KEYWORDS = ("赔率", "盈亏比")
_RATIO_WINDOW = 40  # 关键词后扫描窗口（字符）
_RATIO_TOL = 0.10  # 相对容差：四舍五入级差异不修正
# 赔率表述形态（extend-payout-self-check-coverage）：`N:1` 与 `N倍`——600030 实证
# 「赔率约1.78倍纸面占优」形态旧正则未命中（risk_judge 改止损后旧赔率残留）
_RATIO_FORM = re.compile(r"(\d+(?:\.\d+)?)\s*(?:[:：]\s*1|倍)")
# 转述护栏（601888 实证）：匹配数字后近距离（12 字符）出现批评语境词 = 转述辩论
# 对方的赔率判断——替换会反转批评指向，跳过仅计数。主语词（激进方/保守方等）不进
# 词表：出现在数字前不进窗口（窗口自「赔率」关键词起算），出现在数字后是新句主语
# （600030「赔率约1.78倍纸面占优。激进方建议…」为自报+后续叙述，须替换）
_TRANSCRIPT_GUARD_WORDS = ("批评", "质疑", "反驳", "驳回")
_GUARD_SPAN = 12  # 数字后护栏检测半径（字符）


def check_and_fix_stated_ratio(
    reasoning: str, derived_ratio: float | None
) -> tuple[str, bool, int]:
    """赔率自检：reasoning 自报赔率与代码计算冲突时原位替换为代码值（确定性，无 LLM）；
    转述窗口（辩论指涉词）跳过替换、计数返回；容差内 / 派生缺失 / 无赔率表述 → 原样。

    返回 (修正后文本, 是否修正, 转述跳过计数)。证据：601899「1.7:1」vs 1.24、
    000333「2.6:1」vs 2.00、600030「1.78倍」vs 1.57（形态盲区）、601888 转述「1.55:1」。"""
    if derived_ratio is None or derived_ratio <= 0 or not reasoning:
        return reasoning, False, 0
    fixed = reasoning
    corrected = False
    skipped = 0
    for kw in _RATIO_KEYWORDS:
        start = 0
        while True:
            i = fixed.find(kw, start)
            if i < 0:
                break
            window = fixed[i : i + len(kw) + _RATIO_WINDOW]
            m = _RATIO_FORM.search(window)
            if not m:
                start = i + len(kw)
                continue
            if any(w in window[m.end(1) : m.end(1) + _GUARD_SPAN] for w in _TRANSCRIPT_GUARD_WORDS):
                # 转述语境（数字后紧跟批评语境词）：不替换（防反转批评语义），计数可见
                skipped += 1
                start = i + m.end(1)
                continue
            stated = float(m.group(1))
            if stated > 0 and abs(stated - derived_ratio) / derived_ratio > _RATIO_TOL:
                new_window = window[: m.start(1)] + f"{derived_ratio:.2f}" + window[m.end(1) :]
                fixed = fixed[:i] + new_window + fixed[i + len(window) :]
                corrected = True
                start = i + len(new_window)
            else:
                start = i + m.end(1)
    return fixed, corrected, skipped


def apply_payout_self_check(
    reasoning: str,
    action: object,
    entry: object,
    stop: object,
    target: object,
    sell_type: object = None,
) -> tuple[str, bool, int]:
    """自算派生赔率并对 reasoning 做原位修正（trader / risk_judge 产出路径共用）。

    ``sell_type`` 决定 sell 的极性（update-outcome-band-volatility-scaled 同源修正）：
    exit 惯例 stop<entry<target 下赔率 = (t−e)/(e−s)，与 short 惯例相反；缺省按
    ``price_polarity(action, None)``（sell 未申报 → exit，models 单一权威源）。

    返回 (修正后文本, 是否修正, 转述跳过计数)——跳过计数随节点 state 上报
    （`payout_ratio_conflict_skipped`），供批次归因消费。"""
    normalized = str(action or "")
    derived = _compute_derived_metrics(
        normalized,
        entry,
        stop,
        target,
        polarity=price_polarity(normalized, sell_type if isinstance(sell_type, str) else None),
    )
    return check_and_fix_stated_ratio(reasoning, derived.get("risk_reward_ratio"))


def final_price_missing(decision: object) -> list[str]:
    """终稿（final_trade_decision）buy/sell 的缺失价位清单（None/≤0；watch/hold 无要求）。

    extend-payout-self-check-coverage（601888 实证：buy 价位全 None 直通）——
    完整性校验语义与 Trader 价位必填一致，但只查缺失，不重跑关系/参考带。
    update-sell-action-typing（#188）：sell_type=exit（持有者减仓）豁免三价位
    必填（无新建仓参数），改为 exit_schedule（减仓节奏）必填；short 与未申报
    （None）维持现行价位要求（未申报由 risk_judge 打回申报，仍缺默认 exit——
    add-holdings-context 可执行默认，原为 short）。
    add-fm-price-trio-hard-gate：接受 pydantic 对象与 dict 双形态（state 通道
    携带序列化 dict——FM 硬闸从 state 读终稿，dict 形态此前会静默返回 []），
    risk_judge 终稿检查与 FM approve 硬闸共用同一单一来源。"""
    if isinstance(decision, dict):
        action = str(decision.get("action") or "")
        if action not in ("buy", "sell"):
            return []
        if action == "sell" and str(decision.get("sell_type") or "") == "exit":
            schedule = decision.get("exit_schedule")
            return [] if isinstance(schedule, str) and schedule.strip() else ["exit_schedule"]
        values: tuple[object, ...] = (
            decision.get("entry_price"),
            decision.get("stop_loss"),
            decision.get("target_price"),
        )
    else:
        action = str(getattr(decision, "action", "") or "")
        if action not in ("buy", "sell"):
            return []
        if action == "sell" and str(getattr(decision, "sell_type", "") or "") == "exit":
            schedule = getattr(decision, "exit_schedule", None)
            return [] if isinstance(schedule, str) and schedule.strip() else ["exit_schedule"]
        values = (
            getattr(decision, "entry_price", None),
            getattr(decision, "stop_loss", None),
            getattr(decision, "target_price", None),
        )
    missing: list[str] = []
    for label, value in zip(("entry_price", "stop_loss", "target_price"), values, strict=True):
        if _is_missing_price(value):
            missing.append(label)
    return missing


def inaction_rationale_missing(decision: object) -> list[str]:
    """非执行动作（watch/hold）缺失理由清单（require-watch-hold-rationale）。

    只查缺失、不做形态清洗（模型层负责）：inaction_reason 纯空白视为缺失；
    reeval_triggers 无有效条目视为缺失（str 形态视为已申报，兼容 dict 历史对象）。
    buy/sell 无要求（返回 []）。接受 pydantic 对象与 dict 两种形态。
    """
    if isinstance(decision, dict):
        action = str(decision.get("action") or "")
        reason = decision.get("inaction_reason")
        triggers = decision.get("reeval_triggers")
    else:
        action = str(getattr(decision, "action", "") or "")
        reason = getattr(decision, "inaction_reason", None)
        triggers = getattr(decision, "reeval_triggers", None)
    if action not in ("watch", "hold"):
        return []
    missing: list[str] = []
    if not (isinstance(reason, str) and reason.strip()):
        missing.append("inaction_reason")
    if isinstance(triggers, str):
        triggers = [triggers] if triggers.strip() else []
    if not (isinstance(triggers, list) and any(isinstance(t, str) and t.strip() for t in triggers)):
        missing.append("reeval_triggers")
    return missing


def _inaction_rationale_check(plan: object, state: dict) -> dict:
    """非执行动作理由完整性检查（trader 侧）：缺一次打回，仍缺放行+如实标注。

    与价位检查同款一次重试语义（require-trade-price-declaration 先例），
    独立 attempts 计数，避免与价位回路互相消耗。
    """
    missing = inaction_rationale_missing(plan)
    if not missing:
        return {"inaction_rationale_check": {"result": "pass"}}
    attempts = int(state.get("inaction_rationale_attempts") or 0)
    if attempts < 1:
        reason = (
            f"watch/hold 决策必须结构化申报不行动理由与再评估触发条件，缺失：{'、'.join(missing)}"
        )
        return {
            "inaction_rationale_check": {"result": "fail", "reason": reason},
            "inaction_rationale_feedback": (
                f"非执行动作理由检查未通过：{reason}。"
                "请补全 inaction_reason（一句话，具体到当前不满足执行条件的点）与 "
                "reeval_triggers（1-3 条可观察、可判定的再评估触发条件）。"
            ),
            "inaction_rationale_attempts": attempts + 1,
        }
    return {
        "inaction_rationale_check": {
            "result": "pass",
            "note": (
                "已打回仍未申报非执行动作理由（watch/hold 必填），放行——"
                "报告按「未申报」渲染，不虚构内容"
            ),
        },
        "inaction_rationale_attempts": attempts,
    }


def _position_size_missing(plan: dict) -> bool:
    """执行动作（buy / sell+short）缺 position_size（None/空白）；其余动作不适用。"""
    action = str(plan.get("action") or "")
    sell_type = str(plan.get("sell_type") or "")
    if not (action == "buy" or (action == "sell" and sell_type == "short")):
        return False
    value = plan.get("position_size")
    if value is None:
        return True
    if isinstance(value, str) and not value.strip():
        return True
    return False


def validate_trade_prices(state: dict) -> dict:
    """校验 trader 方案：价位 sanity（原语义）+ 非执行动作理由完整性。

    require-watch-hold-rationale：watch/hold 的结构化理由缺失同样打回一次。
    两类检查动作互斥（buy/sell vs watch/hold），但理由键在所有路径统一补齐——
    防止上一轮 fail 状态滞留导致路由回跳。
    """
    updates = _validate_price_levels(state)
    plan = state.get("trader_plan") or {}
    if hasattr(plan, "model_dump"):
        plan = plan.model_dump()
    updates.update(_inaction_rationale_check(plan, state))
    return updates


def _validate_price_levels(state: dict) -> dict:
    """校验 trader 价位：价格关系 / entry 距现价偏差 / 工具参考带。

    三路结果写入 price_check.result：pass（含跳过）/ fail（打回）/ corrected
    （按工具参考带修正，price_level_corrected 可观测）。校验纯规则，无 LLM。
    """
    plan = state.get("trader_plan") or {}
    if hasattr(plan, "model_dump"):
        plan = plan.model_dump()

    action = str(plan.get("action") or "")
    # 极性契约（add-price-polarity-contract，#606）：sell 按 sell_type 分型取极性，
    # 不再一律按 short 校验——exit 叙事（stop<entry<target）不再被镜像改写。
    polarity = price_polarity(action, plan.get("sell_type"))
    if polarity is None:
        return {"price_check": {"result": "pass", "note": "hold/watch 无价位要求"}}

    entry = plan.get("entry_price")
    stop = plan.get("stop_loss")
    target = plan.get("target_price")
    # buy/sell 价位必填（require-trade-price-declaration）：任一缺失（None/≤0）不再
    # 静默跳过——连续 4 轮真实运行 0 申报的根因即旧「schema 可选，跳过校验」分支。
    # 首次 fail 打回要求申报；已打回仍缺失 → 放行+如实标注（缺失无数值可修，不进
    # 参考带修正路径），报告端按「未提供」渲染，不虚构数值。
    labels = (("entry_price", entry), ("stop_loss", stop), ("target_price", target))
    missing = [label for label, v in labels if _is_missing_price(v)]
    # fix-analysis-pipeline-gaps 10.x：position_size 缺口并入既有同一次打回重试
    # （适用集合与 FM 三件套硬闸一致：buy / sell+short）；重试后仍缺 → 放行+标注。
    position_gap = _position_size_missing(plan)
    if missing or position_gap:
        attempts = int(state.get("price_check_attempts") or 0)
        if attempts < 1:
            parts: list[str] = []
            if missing:
                parts.append(f"缺失/无效价位：{'、'.join(missing)}")
            if position_gap:
                parts.append("缺少 position_size（仓位）")
            reason = "buy/sell 决策执行参数缺口：" + "；".join(parts)
            return {
                "price_check": {"result": "fail", "reason": reason},
                "price_check_feedback": (
                    f"价位/执行参数 sanity 校验未通过：{reason}。"
                    "请按最新收盘与风险逻辑申报全部三价数值"
                    "（entry_price/stop_loss/target_price）与 position_size，"
                    "watch/hold 才可豁免，补全后重出完整决策 JSON。"
                ),
                "price_check_attempts": attempts + 1,
            }
        notes: list[str] = []
        if missing:
            notes.append(
                "已打回仍未申报价位（buy/sell 必填），放行——报告按「未提供」渲染，不虚构数值"
            )
        if position_gap:
            notes.append("已打回仍未申报 position_size（仓位），放行并标注 plan_param_gap")
        update: dict = {
            "price_check": {"result": "pass", "note": "；".join(notes)},
            "price_check_attempts": attempts,
        }
        if position_gap:
            update["plan_param_gap"] = ["position_size"]
        return update

    # missing 检查后 entry 必然齐备（mypy 无法从列表推导窄化，显式 cast）
    entry = cast(float, entry)
    levels = state.get("price_levels") or {}
    # 派生指标只依赖申报价格，与参考带/行情无关——跳过 band 校验也 MUST 计算，
    # 否则风险辩论拿不到代码值、退回 LLM 心算（delta 核心承诺）
    derived = _compute_derived_metrics(action, entry, stop, target, polarity=polarity)
    if not levels.get("available"):
        return {
            "price_check": {
                "result": "pass",
                "note": f"price_levels 不可用（{levels.get('reason', 'unknown')}），跳过校验",
            },
            "derived_metrics": derived,
        }

    kline = state.get("kline")
    if kline is None or len(kline) == 0:
        return {
            "price_check": {"result": "pass", "note": "无行情数据，跳过校验"},
            "derived_metrics": derived,
        }
    close = float(kline["收盘"].iloc[-1])

    reasons: list[str] = []

    # 1. 价格关系（三者齐备才校验关系；exit 与 long 同关系式，short 反向）
    if stop is not None and target is not None:
        if polarity == "short":
            if not (stop > entry > target):
                reasons.append(
                    f"价格关系违规（short 要求 stop>entry>target，实际 {stop}/{entry}/{target}）"
                )
        elif not (stop < entry < target):
            reasons.append(
                f"价格关系违规（{polarity} 要求 stop<entry<target，实际 {stop}/{entry}/{target}）"
            )

    # 2. entry 距最新收盘偏差
    if abs(entry - close) / close > _ENTRY_DEVIATION_LIMIT:
        reasons.append(f"entry {entry} 距最新收盘 {close} 偏差超 {_ENTRY_DEVIATION_LIMIT:.0%}")

    # 3. 放宽带（stop/target 落在近期交易区间 ±2ATR 内）
    full_band = levels.get("full_band") or []
    if len(full_band) == 2 and stop is not None and target is not None:
        lo, hi = float(full_band[0]), float(full_band[1])
        for label, v in (("stop", stop), ("target", target)):
            if not (lo <= v <= hi):
                reasons.append(f"{label} {v} 落在参考带 [{lo}, {hi}] 之外")

    if not reasons:
        return {
            "price_check": {"result": "pass"},
            "derived_metrics": _compute_derived_metrics(
                action, entry, stop, target, polarity=polarity
            ),
        }

    reason = "；".join(reasons)
    attempts = int(state.get("price_check_attempts") or 0)
    if attempts < 1:
        feedback = (
            f"价位 sanity 校验未通过：{reason}。"
            f"请参考价位参考带重出（entry_ref={levels.get('entry_ref')}，"
            f"stop_band_long={levels.get('stop_band_long')}，"
            f"target_band_long={levels.get('target_band_long')}，"
            f"{polarity + ': stop<entry<target' if polarity != 'short' else 'short: stop>entry>target'}）"
        )
        return {
            "price_check": {"result": "fail", "reason": reason},
            "price_check_feedback": feedback,
            "price_check_attempts": attempts + 1,
        }

    # 二次失败：按工具参考带修正（可观测，不静默）；派生指标按修正后价位计算
    corrected = correct_prices(plan, levels, action)
    return {
        "trader_plan": corrected,
        "price_check": {"result": "corrected", "reason": reason},
        "price_level_corrected": True,
        "price_level_correction_reason": reason,
        "derived_metrics": _compute_derived_metrics(
            action,
            corrected.get("entry_price"),
            corrected.get("stop_loss"),
            corrected.get("target_price"),
            polarity=polarity,
        ),
    }


def _compute_derived_metrics(
    action: str, entry: object, stop: object, target: object, polarity: str | None = None
) -> dict:
    """派生风险指标确定性计算（deterministic-derived-metrics）。

    止损距离 = |entry-stop|/entry；赔率 = |reward|/|risk|，**按三价极性分派**
    （add-price-polarity-contract 同源修正）：long/exit 惯例 stop<entry<target →
    (t−e)/(e−s)；short 惯例 stop>entry>target → (e−t)/(s−e)。极性缺省按
    ``price_polarity(action, None)``（sell 未申报 → exit；models 单一权威源）。
    exit 惯例下旧实现（一律 sell 用 short 公式）会把 risk 算成负 → 赔率 None 并
    误报「价位关系非法」，风控辩论拿不到代码值（#606 残留）。
    参与数缺失/为 0 或除零 → 对应值 None 并注明原因，MUST NOT 产出 0/无穷/NaN
    占位。纯规则，无 LLM。
    """
    missing: list[str] = []
    try:
        e = float(entry) if entry is not None else None  # type: ignore[arg-type]
        s = float(stop) if stop is not None else None  # type: ignore[arg-type]
        t = float(target) if target is not None else None  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return {
            "stop_distance_pct": None,
            "risk_reward_ratio": None,
            "missing_reason": "价位参数非数值",
        }
    if not e or e <= 0:
        missing.append("entry 缺失")
    if not s or s <= 0:
        missing.append("stop 缺失")
    if not t or t <= 0:
        missing.append("target 缺失")
    if e and s and e == s:
        missing.append("stop 与 entry 相等，止损距离为零除")
    if missing:
        return {
            "stop_distance_pct": None,
            "risk_reward_ratio": None,
            "missing_reason": "；".join(missing),
        }
    e, s, t = cast(float, e), cast(float, s), cast(float, t)  # missing 守卫已排除 None
    stop_distance = abs(e - s) / e
    effective = polarity if polarity is not None else price_polarity(action, None)
    if effective == "short":
        reward, risk = e - t, s - e
    else:  # long / exit（exit 与 long 同关系式，语义不同）
        reward, risk = t - e, e - s
    ratio = abs(reward) / risk if risk > 0 else None
    if ratio is None:
        missing.append("risk 非正（价位关系非法），赔率不可计算")
    return {
        "stop_distance_pct": stop_distance,
        "risk_reward_ratio": ratio,
        "missing_reason": "；".join(missing) or None,
    }


def correct_prices(plan: dict, levels: dict, action: str) -> dict:
    """按工具参考带修正价位（确定性）：entry=entry_ref，stop/target=参考带中值。

    极性分派（add-price-polarity-contract）：exit/long 用 long 参考带；
    short 镜像——stop=close±ATR 带中值对称外推，target 反向。返回新 dict，
    不修改原 plan（trader_plan 整体替换进 state）。
    """
    polarity = price_polarity(str(plan.get("action") or action), plan.get("sell_type")) or "long"
    close = float(levels.get("entry_ref") or 0)
    atr = float(levels.get("atr") or 0)
    stop_band = levels.get("stop_band_long") or {}
    target_band = levels.get("target_band_long") or {}

    corrected = dict(plan)
    corrected["entry_price"] = close
    if polarity != "short":
        corrected["stop_loss"] = (
            (float(stop_band["low"]) + float(stop_band["high"])) / 2
            if stop_band
            else close - 1.5 * atr
        )
        corrected["target_price"] = (
            (float(target_band["low"]) + float(target_band["high"])) / 2
            if target_band
            else close + 3 * atr
        )
    else:
        # short 镜像：stop 在上方 1-2ATR 带中值，target 在下方 2-4ATR 带中值
        corrected["stop_loss"] = close + 1.5 * atr
        corrected["target_price"] = close - 3 * atr
    corrected["price_level_corrected"] = True
    corrected["price_level_correction_reason"] = "sanity 校验二次未通过，按工具参考带修正"
    return corrected
