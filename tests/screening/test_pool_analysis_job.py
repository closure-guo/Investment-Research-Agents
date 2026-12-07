"""自动选股分析日批入口与主循环桥接测试（Task 3）。"""

from __future__ import annotations

import asyncio
import threading
import time
from datetime import datetime

from finance_agent import api
from finance_agent.outcome.ops.jobs import JOB_FUNCS, JOB_IDS, JOB_LABELS, SCHEDULES
from finance_agent.screening import pool_analysis


def test_registry_and_schedule():
    assert "auto_pool_analysis_daily" in JOB_IDS
    assert JOB_FUNCS["auto_pool_analysis_daily"] is pool_analysis.run_pool_analysis_daily
    assert JOB_LABELS["auto_pool_analysis_daily"] == "自动选股分析"
    assert SCHEDULES["auto_pool_analysis_daily"] == {
        "day_of_week": "mon-fri",
        "hour": 16,
        "minute": 22,
        "timezone": "Asia/Shanghai",
    }


def test_enqueue_returns_false_without_loop(monkeypatch):
    monkeypatch.setattr(api, "_MAIN_LOOP", None)
    assert api._enqueue_pool_analysis("600519", "sid") is False


def test_enqueue_dispatches_to_queue(monkeypatch):
    calls: list[tuple] = []

    class FakeLoop:
        def is_closed(self) -> bool:
            return False

        def call_soon_threadsafe(self, fn, *args) -> None:
            calls.append((fn, args))

    class FakeQueue:
        def enqueue(self, symbol: str, session_id: str) -> None:
            return None

    queue = FakeQueue()
    monkeypatch.setattr(api, "_MAIN_LOOP", FakeLoop())
    monkeypatch.setattr(api, "_get_analyze_queue", lambda: queue)
    assert api._enqueue_pool_analysis("600519", "sid") is True
    assert len(calls) == 1
    fn, args = calls[0]
    assert fn == queue.enqueue
    assert args == ("600519", "sid")


def test_submit_batch_runs_prepare_on_main_loop(monkeypatch):
    loop = asyncio.new_event_loop()
    ready = threading.Event()

    def _run() -> None:
        asyncio.set_event_loop(loop)
        ready.set()
        loop.run_forever()

    thread = threading.Thread(target=_run, daemon=True)
    thread.start()
    assert ready.wait(2.0)
    try:
        monkeypatch.setattr(api, "_MAIN_LOOP", loop)
        monkeypatch.setattr(
            api,
            "prepare_pool_analysis_batch",
            lambda **kwargs: {"status": "ok", "max_symbols": kwargs.get("max_symbols")},
        )
        out = api.submit_pool_analysis_batch(max_symbols=3, timeout=5.0)
        assert out == {"status": "ok", "max_symbols": 3}
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(2.0)
        loop.close()


def test_submit_batch_raises_without_loop(monkeypatch):
    monkeypatch.setattr(api, "_MAIN_LOOP", None)
    try:
        api.submit_pool_analysis_batch(timeout=1.0)
    except RuntimeError as exc:
        assert "主事件循环不可用" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("expected RuntimeError")


def test_submit_batch_timeout_reports_dispatched_so_far(monkeypatch):
    """等待交付超时 ≠ 派发失败（issue #490）：返回已落库行数摘要，不空手抛错。

    2026-10-26 三连 TimeoutError 时 10 个会话其实都已建好、管线已启动——job 视角
    却是空失败。超时后须查当日 pool_analysis_runs 如实披露「已派发 N 只」。
    """
    loop = asyncio.new_event_loop()
    ready = threading.Event()

    def _run() -> None:
        asyncio.set_event_loop(loop)
        ready.set()
        loop.run_forever()

    thread = threading.Thread(target=_run, daemon=True)
    thread.start()
    assert ready.wait(2.0)
    try:
        monkeypatch.setattr(api, "_MAIN_LOOP", loop)

        def _slow_prepare(**kwargs):  # 交付必晚于 0.1s 超时窗
            time.sleep(0.6)
            return {"status": "ok"}

        monkeypatch.setattr(api, "prepare_pool_analysis_batch", _slow_prepare)
        day = datetime.now().strftime("%Y-%m-%d")
        pool_analysis.record_pool_analysis_run(day, "600150", "sid-600150", "queued")
        pool_analysis.record_pool_analysis_run(day, "600176", "sid-600176", "queued")

        # grace=0 固定走「回退快照」分支（宽限窗口路径由下一个用例覆盖）
        out = api.submit_pool_analysis_batch(timeout=0.1, grace=0)

        assert out["status"] == "timeout_partial"
        assert out["dispatched_so_far"] == 2
        assert out["dispatch_in_progress"] is True
        assert "2" in out["note"]
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(2.0)
        loop.close()


def test_submit_batch_returns_prepare_summary_within_grace(monkeypatch):
    """交付超时后宽限窗口内完成 → 返回 prepare 的真实摘要（不丢结果）。

    2026-12-04 实录：prepare 前有实时 WebSearch 事件重校验，10 只批次 146s 才落下
    第一行；120s 超时路径当场采样库快照 → 把随后实际派发的 10 只报成 0。宽限窗口
    用于把「仍在后台跑完的派发」的真实结果取回来（不立刻 cancel 协程）。
    """
    loop = asyncio.new_event_loop()
    ready = threading.Event()

    def _run() -> None:
        asyncio.set_event_loop(loop)
        ready.set()
        loop.run_forever()

    thread = threading.Thread(target=_run, daemon=True)
    thread.start()
    assert ready.wait(2.0)
    try:
        monkeypatch.setattr(api, "_MAIN_LOOP", loop)

        def _late_prepare(**kwargs):  # 晚于 0.1s 交付窗、早于宽限窗口
            time.sleep(0.5)
            return {"status": "ok", "started": 3}

        monkeypatch.setattr(api, "prepare_pool_analysis_batch", _late_prepare)

        out = api.submit_pool_analysis_batch(timeout=0.1, grace=2.0)

        assert out["status"] == "ok"
        assert out["started"] == 3
        assert out["delivered_after_timeout"] is True
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(2.0)
        loop.close()


def test_timeout_fallback_counts_only_requested_pool(monkeypatch, tmp_path):
    """回退快照只统计本池当日行（12-04：小票作业的摘要把主池 10 只算成了自己的）。

    主池与小票同日各有一批行，``timeout_partial`` 的 ``dispatched_so_far`` /
    ``queued`` 必须只含被请求池的行。
    """
    loop = asyncio.new_event_loop()
    ready = threading.Event()

    def _run() -> None:
        asyncio.set_event_loop(loop)
        ready.set()
        loop.run_forever()

    thread = threading.Thread(target=_run, daemon=True)
    thread.start()
    assert ready.wait(2.0)
    try:
        monkeypatch.setattr(api, "_MAIN_LOOP", loop)
        monkeypatch.setenv("SCREENING_DB_PATH", str(tmp_path / "screening.db"))

        def _never_prepare(**kwargs):  # 超出 timeout + grace，走回退快照
            time.sleep(2.0)
            return {"status": "ok"}

        monkeypatch.setattr(api, "prepare_pool_analysis_batch", _never_prepare)
        day = datetime.now().strftime("%Y-%m-%d")
        pool_analysis.record_pool_analysis_run(day, "600150", "sid-a", "queued", pool="main")
        pool_analysis.record_pool_analysis_run(day, "600176", "sid-b", "queued", pool="main")
        pool_analysis.record_pool_analysis_run(day, "000001", "sid-c", "queued", pool="microcap")

        out = api.submit_pool_analysis_batch(pool="microcap", timeout=0.1, grace=0.1)

        assert out["status"] == "timeout_partial"
        assert out["dispatched_so_far"] == 1, "回退快照必须按池过滤（主池 2 行不得混入）"
        assert out["queued"] == 1
        assert out["dispatch_in_progress"] is True
        assert "1" in out["note"]
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(2.0)
        loop.close()
