"""add-track-record Task 3 补丁:预测落库的共享入口(供 api 与 ReAct 深模式共用)。

背景:落库挂点原先只在旧 /api/analyze SSE 路径(api.py:1169);ADR-0017 统一后
深模式经 ReAct 的 run_deep_analysis 工具走 _stream_graph(agent_factory),
该路径无挂点 → 深度分析完成后 predictions 恒为 0(真实线上事故)。
本模块把「accumulated → predictions 全量记录」抽为中立函数,两条路径共用。
"""

from __future__ import annotations

import logging
import math
from typing import Any

from finance_agent.models import AVOIDANCE_BASIS_VALUES, price_polarity
from finance_agent.outcome.track_record.judgment import (
    DEFAULT_HORIZON_DAYS,
    direction_for_action,
)
from finance_agent.outcome.track_record.model import insert_prediction
from finance_agent.outcome.track_record.reference_price import reference_price_ok

logger = logging.getLogger("finance_agent.track_record.ingest")


def persist_prediction_from_accumulated(
    accumulated: dict[str, Any], session_id: str, stock_code: str, stock_name: str
) -> None:
    """观点全量落 predictions(旁路:任何失败仅 ERROR,不阻断业务)。

    approve/reject/hold/watch 均记录;action→direction 映射(buy→long,
    sell→short,hold/watch→neutral);horizon_days 显式写 DEFAULT_HORIZON_DAYS
    (不再依赖插入兜底);rationale_snapshot 冻结申报价位(entry/stop/target);
    entry_price 取 quote 优先、kline 收盘兜底——两者均不可得时仅 WARN,
    状态保持 open(判定不依赖参考价,结算入场价届时由行情派生)。
    """
    try:
        decision = accumulated.get("final_trade_decision")
        if decision is None:
            return
        # 真实管线 state 携带 pydantic TradeDecision 对象（非 dict）——归一化访问。
        # 线上事故：decision.get() 在 pydantic 对象上抛 AttributeError 被旁路吞掉，
        # 深度分析完成后 predictions 恒为 0（历史战绩空）。
        if not isinstance(decision, dict):
            decision = decision.model_dump()
        if not decision.get("action"):
            return
        action = decision["action"]
        # 方向映射带 sell_type 分型（update-exit-avoidance-semantics，#606 影响 3）：
        # sell+exit → neutral 走回避判定（离场后跑输 = 离场正确），根除记分卡与
        # 执行叙事反向；short 型与未申报维持 short
        direction = direction_for_action(action, decision.get("sell_type"))
        # fix-analysis-pipeline-gaps 4.x：回避依据（仅中性/回避类观点；终稿未申报或
        # 枚举外取值 → other，并保留终稿理由原文引用；不打回、不阻断落库）
        avoidance_basis: str | None = None
        avoidance_basis_excerpt: str | None = None
        if direction == "neutral":
            raw_basis = decision.get("avoidance_basis")
            text_basis = raw_basis.strip() if isinstance(raw_basis, str) else ""
            if text_basis in AVOIDANCE_BASIS_VALUES:
                avoidance_basis = text_basis
            else:
                avoidance_basis = "other"
                excerpt_src = decision.get("inaction_reason") or decision.get("reasoning") or ""
                avoidance_basis_excerpt = str(excerpt_src)[:200] or None
        # 参考价护栏（incident 032 根因 B）：quote 与最近 K 线收盘交叉校验，
        # 偏离超阈值 → 拒绝采信 quote、降级 K 线收盘；K 线缺失无法校验 → 保留 quote + WARN。
        quote_price = (accumulated.get("stock_quote") or {}).get("price")
        kline_close = _kline_last_close(accumulated.get("kline"))
        entry_price: float | None = None
        if quote_price is not None and kline_close is not None:
            if reference_price_ok(float(quote_price), float(kline_close)):
                entry_price = float(quote_price)
            else:
                logger.warning(
                    "参考价交叉校验未过（quote=%s vs kline收盘=%s 偏离超阈值）→ 降级采用 K 线收盘",
                    quote_price,
                    kline_close,
                )
                entry_price = float(kline_close)
        elif quote_price is not None:
            logger.warning("参考价保留 quote=%s：K 线缺失无法交叉校验", quote_price)
            entry_price = float(quote_price)
        elif kline_close is not None:
            entry_price = float(kline_close)
        # fix-analysis-pipeline-gaps 6.x：总市值（亿元）入库冻结（quote.market_cap 为元 →
        # ÷1e8；缺失/非法 → NULL，事后不回填）
        raw_market_cap = (accumulated.get("stock_quote") or {}).get("market_cap")
        market_cap: float | None = None
        if (
            isinstance(raw_market_cap, (int, float))
            and not isinstance(raw_market_cap, bool)
            and math.isfinite(float(raw_market_cap))
            and float(raw_market_cap) > 0
        ):
            market_cap = round(float(raw_market_cap) / 1e8, 4)
        status = "open"
        resolution_rule = None
        if entry_price is None:
            logger.warning(
                "参考价不可得（quote 与 kline 均无）: %s；判定时由行情派生结算入场价", stock_code
            )
        symbol = f"{stock_code}.SH" if str(stock_code).startswith("6") else f"{stock_code}.SZ"
        # lane 归属：按会话反查池（add-microcap-lane-analysis）——查不到回退 main，
        # 反查失败不阻断落库（旁路铁律）。fix-analysis-pipeline-gaps 5.x：
        # analysis_track 同源确定性映射（池会话 → pool_factor，其余 → user）。
        try:
            from finance_agent.screening.pool_analysis import (
                POOL_MAIN,
                get_pool_by_session,
            )

            pool_of_session = get_pool_by_session(session_id)
            lane = pool_of_session or POOL_MAIN
            analysis_track = "pool_factor" if pool_of_session else "user"
        except Exception:  # noqa: BLE001 -- 旁路：归属失败不阻断业务落库
            logger.exception("lane 反查失败，回退 main")
            lane = POOL_MAIN
            analysis_track = "user"
        insert_prediction(
            {
                "source_type": "live",
                "symbol": symbol,
                "symbol_name": stock_name,
                "direction": direction,
                "entry_price": float(entry_price) if entry_price is not None else None,
                "target_price": decision.get("target_price"),
                "horizon_days": DEFAULT_HORIZON_DAYS,
                "confidence": decision.get("confidence"),
                "rationale_snapshot": {
                    "action": action,
                    "fund_manager_decision": accumulated.get("fund_manager_decision"),
                    "fund_manager_decision_reasoning": accumulated.get(
                        "fund_manager_decision_reasoning"
                    ),
                    "declared_prices": {
                        "entry_price": decision.get("entry_price"),
                        "stop_loss": decision.get("stop_loss"),
                        "target_price": decision.get("target_price"),
                        # 极性声明（add-price-polarity-contract，#606）：随快照冻结，
                        # 前端/执行消费按声明解释 stop/target；存量行无该键=口径未声明。
                        "polarity": price_polarity(action, decision.get("sell_type")),
                    },
                    "declared_contract": _declared_contract(decision, action),
                    "avoidance_basis_excerpt": avoidance_basis_excerpt,
                    # fix-analysis-pipeline-gaps 9.x：滞回判定与增量申报核验随快照冻结
                    "decision_hysteresis": accumulated.get("decision_hysteresis"),
                    # fix-analysis-pipeline-gaps 11.x：FM 审批结论确定性记账随快照冻结
                    "fund_manager_review": accumulated.get("fund_manager_review"),
                },
                "avoidance_basis": avoidance_basis,
                # fix-analysis-pipeline-gaps 5.x：分析轨道（pool_factor / user）
                "analysis_track": analysis_track,
                # fix-analysis-pipeline-gaps 6.x：入库冻结市值（亿元）
                "market_cap": market_cap,
                "langfuse_trace_id": accumulated.get("langfuse_trace_id"),
                # add-watch-trigger-tracking：会话关联 + watch 双向触发位（写入即冻结）。
                # 触发位仅取终稿决策结构化字段；不解析 reeval_triggers 自由文本。
                "session_id": session_id,
                # add-microcap-lane-analysis：池归属（microcap 池会话反查标注；
                # 查不到/反查失败已在上文回退 main）。
                "lane": lane,
                # 触发位仅 watch 决策落数值；buy/sell/hold 等非 watch 决策强制 NULL
                # （spec: 观点数据模型——未申报或非 watch 决策时为 NULL）。
                "trigger_high": decision.get("trigger_high") if action == "watch" else None,
                "trigger_low": decision.get("trigger_low") if action == "watch" else None,
                "timestamp": _now_iso(),
                "resolution_rule": resolution_rule,
            },
            status=status,
        )
        # fix-analysis-pipeline-gaps 12.x：数据缺口申诉账本（确定性抽取分句；fail-open）
        try:
            from finance_agent.outcome.data_gap_ledger import record_data_gap_claims

            record_data_gap_claims(
                session_id=session_id,
                symbol=symbol,
                decision_date=_now_iso()[:10],
                inaction_reason=decision.get("inaction_reason"),
                reasoning=decision.get("reasoning"),
            )
        except Exception:  # noqa: BLE001 - 抽取异常不阻断决策落库
            logger.warning("数据缺口账本落账失败（不阻断落库）", exc_info=True)
        logger.info("prediction 已落库: %s %s status=%s", stock_code, action, status)
    except Exception:  # noqa: BLE001 - 旁路铁律:失败仅 ERROR 不阻断业务
        logger.exception("prediction 落库失败(不阻断业务)")


def _declared_contract(decision: dict, action: str) -> dict:
    """决策契约字段冻结（enforce-decision-contract-at-execution）。

    trader 终稿的结构化约束进 ``rationale_snapshot.declared_contract``，供执行链
    信号转换消费（触发门/档位/首批比例）。触发位仅 buy 落值——watch 触发已由
    ``trigger_high``/``trigger_low`` 列承载（写入即冻结的既有语义），sell 无入场
    触发语义。键恒全量（缺省 None），保证快照形状稳定可解析。
    """
    return {
        "sell_type": decision.get("sell_type"),
        "position_size": decision.get("position_size"),
        "exit_schedule": decision.get("exit_schedule"),
        "trigger_high": decision.get("trigger_high") if action == "buy" else None,
        "trigger_low": decision.get("trigger_low") if action == "buy" else None,
    }


def _kline_last_close(kline: Any) -> float | None:
    """kline（DataFrame 或行序列）最新收盘；不可得 → None。"""
    if kline is None or len(kline) == 0:
        return None
    last = kline.iloc[-1] if hasattr(kline, "iloc") else kline[-1]
    try:
        return float(last["收盘"])
    except (KeyError, TypeError, ValueError):
        return None


def _now_iso() -> str:
    from datetime import datetime

    return datetime.now().isoformat()
