"""会话级 LLM usage 记账公共层（composer-stat-pills + cohort 真值）。

两条路径共用同一计量器与落库规则：

- deep 管线（``call_llm_streaming`` 的 finished 事件）经 ``usage_scope()`` 上下文
  收集 provider usage，退出/收尾调 ``flush_session_usage`` 累加进 sessions；
- quick/chat 的 ReAct ``Agent`` 不经管线节点，在 Agent 层用 ``UsageMeter`` 累计。

``UsageMeter.record(usage, *, count_missing)`` 显式区分两条路径的缺失语义：
deep 流式事件缺失 usage 时仍计一次调用（``count_missing=True``，provider 未回计数
保持 calls 真值、tokens 记 0）；Agent 层缺失/空 usage 直接跳过（``count_missing=False``，
不制造「0 已记账」假象）。``flush_session_usage`` 统一「calls == 0 不写库、不造数、
失败只 WARN」的旁路铁律。
"""

from __future__ import annotations

import contextlib
import contextvars
import logging
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

from finance_agent import session_store

logger = logging.getLogger("finance_agent.usage_accounting")


def _coerce_int(value: Any) -> int:
    """usage 计数 → int；None / 畸形值（非数值字符串、容器、对象、inf）记 0。"""
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return 0


@dataclass
class UsageMeter:
    """provider usage 累加器（真值，非估算）。

    **并发安全**：实例级 ``threading.Lock``，``record``/``add`` 全程持锁。LangGraph
    的并行分支（如 4 分析师 fan-out）经 executor 的 ``copy_context`` 把本
    contextvar 传播到 worker 线程，多个分支会**并发**调用同一实例的 ``record``
    ——无锁时 ``calls`` / token 计数会丢失（读-改-写竞态）。

    **层级记账（parent 链）**：``usage_scope`` 嵌套时，内层计量器把每次记录同时
    转发给外层（parent）。内层 = 本层子树真值；外层 = 本层直接事件 + 全部嵌套
    子树（2026-12-07 修复：内层遮蔽外层会让 api 快路径吃掉 cohort runner 外层
    收集器——跑批 token 全 NULL、3 只后 budget_unknown 熔断）。
    """

    calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    # 单次请求 prompt_tokens 峰值（add-composer-stat-pills）：上下文已用控件的分子。
    # 与累计量不同，多次调用取最大值——表示「这个会话曾把窗口用满到什么程度」。
    max_prompt_tokens: int = 0
    # 外层累加器（嵌套收集器时由 usage_scope 注入；不参与构造/相等/repr）
    parent: UsageMeter | None = field(default=None, repr=False, compare=False)
    # 实例级互斥（并发 fan-out 下保护读-改-写；不参与构造/相等/repr）
    _lock: Any = field(default_factory=threading.Lock, init=False, repr=False, compare=False)

    def record(self, usage: dict | None, *, count_missing: bool) -> None:
        """汇入一次 LLM 调用；``count_missing`` 决定缺失 usage 是否计入 calls。

        usage 为 ``CanonicalEvent.usage``（dict | None）。None、空 dict 或形态违约
        （非 dict）：``count_missing=True`` 只计 ``calls``（deep 路径 provider 未返回
        计数时保持 calls 真值、tokens 记 0，**不估算填充**）；``count_missing=False``
        直接跳过（Agent 路径不记缺失调用）。计数项不可解析为整数时该项记 0
        （``_coerce_int`` 吞 ``TypeError`` / ``ValueError`` / ``OverflowError``，
        含 ``float('inf')`` 的 ``int()`` 溢出）；``total_tokens`` 缺失/为 0 时按
        prompt+completion 兜底——与 gateway ``_canonical_usage`` 的
        ``int(total or (p + c))`` 逐字同语义。

        **层级转发**：先记本层，再转发 parent（在锁外转发，避免父子锁序问题；
        转发顺序无关——两层都是累加/取 max）。内层因此既独立成账、又计入外层。

        记账是旁路观测：调用点位于只捕 LLM 错误的 try 内且另有 ``except
        Exception`` 兜底，任何记账异常都不得中断业务节点。
        """
        parsed = isinstance(usage, dict) and bool(usage)
        if not count_missing and not parsed:
            return
        with self._lock:
            self.calls += 1
            if isinstance(usage, dict) and usage:
                prompt = _coerce_int(usage.get("prompt_tokens"))
                completion = _coerce_int(usage.get("completion_tokens"))
                self.prompt_tokens += prompt
                self.completion_tokens += completion
                self.total_tokens += _coerce_int(usage.get("total_tokens")) or (prompt + completion)
                # 峰值：缺 prompt 键时 prompt=0，max 保持原值（不造数）
                self.max_prompt_tokens = max(self.max_prompt_tokens, prompt)
        parent = self.parent
        if parent is not None:
            parent.record(usage, count_missing=count_missing)

    def add(self, usage: dict | None) -> None:
        """兼容既有调用名：等价 ``record(usage, count_missing=True)``。"""
        self.record(usage, count_missing=True)


_usage_acc: contextvars.ContextVar[UsageMeter | None] = contextvars.ContextVar(
    "llm_usage_acc", default=None
)


@contextlib.contextmanager
def usage_scope() -> Iterator[UsageMeter]:
    """激活后，本上下文内所有 LLM 调用的 provider usage 汇入计量器（默认 noop）。

    用法（runner 包裹一次 deep 分析）::

        with usage_scope() as acc:
            run_pipeline(...)
        flush_session_usage(session_id, acc)

    嵌套 = **层级记账**：内层独立计数，并同时转发给外层（外层 = 本层直接事件 +
    全部嵌套子树）。内层退出后外层继续收集；退出上下文后事件不再累加。

    **上下文传播**：计量器经 ``contextvars`` 传播——包括 LangGraph 并行分支
    （executor 用 ``copy_context`` 把 contextvar 传播进 worker 线程，多线程并发
    调用由 ``UsageMeter`` 的实例级锁保证不丢计数）。真正失效的是**外部**不复制
    上下文地起线程执行整个生成器（``loop.run_in_executor`` / 裸
    ``threading.Thread`` → ``_usage_acc.get()`` 为 None，静默 0）；调用方须在
    同一上下文内激活作用域，或显式把计量器传入线程。runner 因此同线程迭代生成器。
    """
    acc = UsageMeter(parent=_usage_acc.get())
    token = _usage_acc.set(acc)
    try:
        yield acc
    finally:
        _usage_acc.reset(token)


# 兼容旧名（UsageAccumulator 从 _llm_utils 继续可导入）
UsageAccumulator = UsageMeter


def _meter_fields(acc: Any) -> tuple[int, int, int, int, int]:
    """从 UsageMeter 或 duck-typed Agent（usage_* 属性）提取落库五元组。"""
    if isinstance(acc, UsageMeter):
        return (
            int(acc.calls),
            int(acc.prompt_tokens),
            int(acc.completion_tokens),
            int(acc.total_tokens),
            int(acc.max_prompt_tokens),
        )
    return (
        int(getattr(acc, "usage_calls", 0) or 0),
        int(getattr(acc, "usage_prompt_tokens", 0) or 0),
        int(getattr(acc, "usage_completion_tokens", 0) or 0),
        int(getattr(acc, "usage_total_tokens", 0) or 0),
        int(getattr(acc, "usage_max_prompt_tokens", 0) or 0),
    )


def flush_session_usage(session_id: str | None, acc: Any = None) -> None:
    """把一次分析/Agent 的 usage 真值累加进会话；``calls == 0`` 时静默跳过。

    ``acc`` 可为 ``UsageMeter`` 或带 ``usage_*`` 属性的 Agent；缺省取当前
    ``usage_scope`` 上下文内的计量器。``TESTING=1`` 的 stub 不产生 usage
    （``calls == 0``），记账保持 0——MUST NOT 以估算填充。落库失败只记 WARNING，
    不阻断管线/Agent 收尾（旁路铁律）。
    """
    if not session_id:
        return
    if acc is None:
        acc = _usage_acc.get()
    if acc is None:
        return
    calls, prompt, completion, total, context_peak = _meter_fields(acc)
    if calls == 0:
        return
    try:
        session_store.update_session_usage(
            session_id,
            prompt=prompt,
            completion=completion,
            total=total,
            context_peak=context_peak,
        )
    except Exception:  # noqa: BLE001 -- 旁路铁律：记账失败不得影响报告产出
        logger.warning("会话用量落库失败(不阻断): session=%s", session_id, exc_info=True)


def persist_session_usage(session_id: str | None, acc: Any) -> None:
    """兼容旧名（仅接受 UsageMeter 形态）；新代码用 ``flush_session_usage``。"""
    if not isinstance(acc, UsageMeter):
        return
    flush_session_usage(session_id, acc)
