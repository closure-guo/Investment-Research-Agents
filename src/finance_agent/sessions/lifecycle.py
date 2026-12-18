"""会话状态流转唯一 owner（C5：refactor-session-lifecycle-owner，收口：completion）。

openspec session-streaming「状态流转单一 owner」：clarifying→running→终态的
流转 SHALL 经本模块执行；除 session_store 与本模块外，任何模块 SHALL NOT 直接调用
update_session_status / update_session_for_clarify（只读状态语义除外）。

- ``begin_analysis``：create→chat→anchor→clarify→running→session_created 一段式
  启动（所有立即启动分析入口收编；显式豁免 ReAct/quick 任务内出生、cohort 与
  testing_seed）
- ``mark_running / mark_complete / mark_failed / mark_interrupted``：终态流转统一入口
  （落库/事件/重试语义全部由 session_store 与 publish_terminal 承载，本模块不新增）
- ``update_clarify``：clarify 对话环（focus/代码解析回写）的 owner 透传

前端消费的事件流零变化；SSE 事件类型不增不减。
"""

from __future__ import annotations

from typing import Any

from finance_agent.session_store import (
    append_chat,
    append_session_event,
    create_session,
    set_pipeline_anchor,
    update_session_for_clarify,
    update_session_status,
)


def _now_iso() -> str:
    from datetime import datetime

    return datetime.now().isoformat()


def begin_analysis(
    *,
    display_name: str,
    user_message: str,
    stock_code: str = "",
    stock_name: str = "",
    session_type: str = "analysis",
    source: str | None = None,
) -> str:
    """分析启动一段式：create(clarifying)→chat→anchor→clarify(running)→session_created。

    所有立即启动分析入口的单一实现；入口差异（标题/消息/代码/来源标注）经参数表达。
    ``source`` 提供时写入 ``session_created`` 事件；落库语义与事件形状不变。返回 session_id。
    """
    session_id = create_session(
        stock_code="",
        stock_name="",
        display_name=display_name,
        status="clarifying",
        session_type=session_type,
    )
    append_chat(session_id, "user", user_message)
    set_pipeline_anchor(session_id)
    update_session_for_clarify(
        session_id,
        stock_code=stock_code,
        stock_name=stock_name,
        status="running",
    )
    event: dict[str, Any] = {
        "type": "session_created",
        "session_id": session_id,
        "display_name": display_name,
        "timestamp": _now_iso(),
    }
    if source:
        event["source"] = source
    append_session_event(session_id, event)
    return session_id


def mark_running(session_id: str) -> None:
    update_session_status(session_id, "running")


def mark_complete(session_id: str) -> None:
    update_session_status(session_id, "completed")


def mark_failed(session_id: str, failure_reason: str | None = None, **extra: Any) -> None:
    fields: dict[str, Any] = {"failure_reason": failure_reason, **extra}
    update_session_status(session_id, "failed", **fields)


def mark_interrupted(session_id: str) -> None:
    update_session_status(session_id, "interrupted")


def update_clarify(session_id: str, **fields: Any) -> None:
    """clarify 对话环（focus / 代码解析回写 / clarify→running 带 stock 元数据）透传。"""
    update_session_for_clarify(session_id, **fields)
