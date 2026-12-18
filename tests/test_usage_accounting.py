# tests/test_usage_accounting.py
"""usage_accounting 公共计量器/作用域/落库测试（候选 9）。"""

from __future__ import annotations

from finance_agent import session_store


def _usage(prompt: int, completion: int) -> dict[str, int]:
    return {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "total_tokens": prompt + completion,
    }


def test_meter_record_count_missing_true_counts_call_without_usage():
    from finance_agent.usage_accounting import UsageMeter

    meter = UsageMeter()
    meter.record(None, count_missing=True)
    meter.record({}, count_missing=True)
    meter.record({"prompt_tokens": 5}, count_missing=True)
    assert meter.calls == 3
    assert meter.prompt_tokens == 5
    assert meter.completion_tokens == 0
    assert meter.total_tokens == 5
    assert meter.max_prompt_tokens == 5


def test_meter_record_count_missing_false_skips_missing_usage():
    """Agent 路径：缺失/空 usage 不记调用（不制造 0 已记账假象）。"""
    from finance_agent.usage_accounting import UsageMeter

    meter = UsageMeter()
    meter.record(None, count_missing=False)
    meter.record({}, count_missing=False)
    meter.record("bad", count_missing=False)
    assert meter.calls == 0
    meter.record({"prompt_tokens": 10, "completion_tokens": 2}, count_missing=False)
    assert meter.calls == 1
    assert meter.total_tokens == 12
    assert meter.max_prompt_tokens == 10


def test_meter_add_alias_equals_count_missing_true():
    from finance_agent.usage_accounting import UsageMeter

    meter = UsageMeter()
    meter.add(None)
    assert meter.calls == 1
    assert meter.total_tokens == 0


def test_nested_usage_scope_chains_to_parent_with_peak():
    from finance_agent.usage_accounting import usage_scope

    with usage_scope() as outer:
        outer.record(_usage(100, 10), count_missing=True)
        with usage_scope() as inner:
            inner.record(_usage(500, 50), count_missing=True)
        outer.record(_usage(40, 5), count_missing=True)
    assert inner.calls == 1
    assert (inner.prompt_tokens, inner.total_tokens, inner.max_prompt_tokens) == (500, 550, 500)
    assert outer.calls == 3
    assert (outer.prompt_tokens, outer.completion_tokens, outer.total_tokens) == (640, 65, 705)
    assert outer.max_prompt_tokens == 500


def test_usage_scope_alias_resets_contextvar():
    from finance_agent.nodes import _llm_utils
    from finance_agent.usage_accounting import UsageMeter

    with _llm_utils.usage_collector() as acc:
        assert isinstance(acc, UsageMeter)
        assert _llm_utils._usage_acc.get() is acc
    assert _llm_utils._usage_acc.get() is None


def test_flush_session_usage_writes_only_with_calls(monkeypatch):
    from finance_agent.usage_accounting import UsageMeter, flush_session_usage

    calls: list[dict[str, object]] = []

    def fake_update(session_id: str, **kwargs: object) -> bool:
        calls.append({"session_id": session_id, **kwargs})
        return True

    monkeypatch.setattr(session_store, "update_session_usage", fake_update)
    flush_session_usage("s0", UsageMeter())  # calls == 0 → 不写库
    flush_session_usage(None, UsageMeter())  # 无会话 → 不写库
    meter = UsageMeter()
    meter.record(_usage(100, 20), count_missing=True)
    meter.record(_usage(500, 30), count_missing=True)
    flush_session_usage("s1", meter)
    assert calls == [
        {
            "session_id": "s1",
            "prompt": 600,
            "completion": 50,
            "total": 650,
            "context_peak": 500,
        }
    ]


def test_flush_session_usage_accepts_agent_usage_shape(monkeypatch):
    """quick 路径兼容既有 duck-typed Agent（usage_* 属性）。"""
    from finance_agent.usage_accounting import flush_session_usage

    class _Agent:
        usage_calls = 2
        usage_prompt_tokens = 600
        usage_completion_tokens = 60
        usage_total_tokens = 660
        usage_max_prompt_tokens = 500

    captured: list[dict[str, object]] = []
    monkeypatch.setattr(
        session_store,
        "update_session_usage",
        lambda session_id, **kwargs: captured.append({"session_id": session_id, **kwargs}) or True,
    )
    flush_session_usage("s1", _Agent())
    assert captured == [
        {
            "session_id": "s1",
            "prompt": 600,
            "completion": 60,
            "total": 660,
            "context_peak": 500,
        }
    ]


def test_flush_session_usage_swallows_db_error(monkeypatch, caplog):
    from finance_agent.usage_accounting import UsageMeter, flush_session_usage

    def boom(*args: object, **kwargs: object) -> bool:
        raise RuntimeError("db down")

    monkeypatch.setattr(session_store, "update_session_usage", boom)
    meter = UsageMeter()
    meter.record(_usage(1, 2), count_missing=True)
    flush_session_usage("s1", meter)  # 旁路铁律：不抛
    assert "会话用量落库失败" in caplog.text


def test_agent_usage_properties_are_read_only():
    from finance_agent.harness import Agent, PermissionMode
    from finance_agent.harness.loop import Agent as LoopAgent

    agent = Agent(model="mock", permission_mode=PermissionMode.YOLO)
    assert isinstance(agent, LoopAgent)
    for name in (
        "usage_calls",
        "usage_prompt_tokens",
        "usage_completion_tokens",
        "usage_total_tokens",
        "usage_max_prompt_tokens",
    ):
        try:
            setattr(agent, name, 1)
        except AttributeError:
            pass
        else:
            raise AssertionError(f"{name} 应只读")
