"""分析派发台账 seam：单候选 primitive + 两表 adapter + 超时桥接（候选 2）。"""

from __future__ import annotations

import asyncio
import threading
import time

from finance_agent import api, session_store
from finance_agent.screening import dispatch


def test_pool_dispatch_ledger_skips_queued_and_completed_only(tmp_path):
    ledger = dispatch.PoolDispatchLedger("2026-10-20", "main", db_path=tmp_path / "screening.db")
    assert ledger.allows_dispatch(None)
    assert ledger.allows_dispatch({"status": "failed"})
    assert ledger.allows_dispatch({"status": "dispatch_failed"})
    assert ledger.allows_dispatch({"status": "session_failed"})
    assert not ledger.allows_dispatch({"status": "queued"})
    assert not ledger.allows_dispatch({"status": "completed"})


def test_report_dispatch_ledger_allows_only_dispatch_failed_retry(tmp_path):
    ledger = dispatch.ReportDispatchLedger(db_path=tmp_path / "screening.db")
    assert ledger.allows_dispatch(None)
    assert ledger.allows_dispatch({"status": "dispatch_failed"})
    for status in ("queued", "completed", "session_failed", "failed"):
        assert not ledger.allows_dispatch({"status": status})


def test_dispatch_candidate_queued_uses_lifecycle_begin_analysis(tmp_path):
    ledger = dispatch.PoolDispatchLedger("2026-10-20", "main", db_path=tmp_path / "screening.db")
    enqueued: list[tuple[str, str]] = []
    result = dispatch.dispatch_candidate(
        dispatch.DispatchCandidate(
            symbol="600519",
            display_name="贵州茅台(600519) 自动选股分析",
            source="auto_pool",
        ),
        ledger,
        enqueue=lambda symbol, session_id: enqueued.append((symbol, session_id)) or True,
    )
    assert result.outcome == "queued"
    assert result.session_id
    assert enqueued == [("600519", result.session_id)]
    row = ledger.lookup(dispatch.DispatchCandidate(symbol="600519", display_name="x"))
    assert row is not None and row["status"] == "queued"
    assert row["session_id"] == result.session_id
    session = session_store.get_session(result.session_id)
    assert session is not None
    assert session["display_name"] == "贵州茅台(600519) 自动选股分析"
    assert session["stock_code"] == "600519"
    assert session["status"] == "running"
    events = [
        __import__("json").loads(e["event_json"])
        for e in session_store.list_session_events(result.session_id)
    ]
    created = [e for e in events if e.get("type") == "session_created"]
    assert len(created) == 1
    assert created[0].get("source") == "auto_pool"


def test_dispatch_candidate_skips_when_ledger_disallows(tmp_path):
    ledger = dispatch.PoolDispatchLedger("2026-10-20", "main", db_path=tmp_path / "screening.db")
    ledger.mark_queued(
        dispatch.DispatchCandidate(symbol="600519", display_name="x"), "existing-sid"
    )
    called: list[str] = []
    result = dispatch.dispatch_candidate(
        dispatch.DispatchCandidate(symbol="600519", display_name="x"),
        ledger,
        enqueue=lambda s, sid: called.append(s) or True,
    )
    assert result.outcome == "skipped"
    assert result.session_id == "existing-sid"
    assert called == []


def test_dispatch_candidate_session_failed_updates_ledger(tmp_path, monkeypatch):
    ledger = dispatch.PoolDispatchLedger("2026-10-20", "main", db_path=tmp_path / "screening.db")

    def boom(**kwargs):
        raise RuntimeError("建会话炸了")

    monkeypatch.setattr(dispatch.lifecycle, "begin_analysis", boom)
    called: list[str] = []
    result = dispatch.dispatch_candidate(
        dispatch.DispatchCandidate(symbol="600519", display_name="x"),
        ledger,
        enqueue=lambda s, sid: called.append(s) or True,
    )
    assert result.outcome == "session_failed"
    assert result.error == "建会话炸了"
    assert called == []
    row = ledger.lookup(dispatch.DispatchCandidate(symbol="600519", display_name="x"))
    assert row is not None
    assert row["status"] == "session_failed"
    assert "建会话炸了" in str(row["error"])


def test_dispatch_candidate_dispatch_failed_on_false_and_exception(tmp_path, monkeypatch):
    ledger = dispatch.ReportDispatchLedger(db_path=tmp_path / "screening.db")

    def candidate():
        return dispatch.DispatchCandidate(
            symbol="600519",
            display_name="x",
            source="report_trigger",
            doc_key="d1",
        )

    false_result = dispatch.dispatch_candidate(candidate(), ledger, enqueue=lambda s, sid: False)
    assert false_result.outcome == "dispatch_failed"
    assert false_result.error == "enqueue returned false"
    row = ledger.lookup(candidate())
    assert row is not None and row["status"] == "dispatch_failed"
    assert row["session_id"] == false_result.session_id

    def boom(symbol, session_id):
        raise RuntimeError("队列炸了")

    exc_result = dispatch.dispatch_candidate(candidate(), ledger, enqueue=boom)
    assert exc_result.outcome == "dispatch_failed"
    assert exc_result.error == "队列炸了"
    row2 = ledger.lookup(candidate())
    assert row2 is not None and row2["status"] == "dispatch_failed"


def test_report_dispatch_ledger_preserves_upsert_and_coalesce(tmp_path):
    db = tmp_path / "screening.db"
    ledger = dispatch.ReportDispatchLedger(db_path=db)
    cand = dispatch.DispatchCandidate(
        symbol="600519", display_name="x", source="report_trigger", doc_key="d1"
    )
    ledger.mark_session_failed(cand, "boom")
    row = ledger.lookup(cand)
    assert row is not None
    assert row["status"] == "session_failed"
    assert row["reason"] == "boom"
    # dispatch_failed 允许重试 → 回写新会话
    ledger.mark_dispatch_failed(cand, "sid-new", "enqueue returned false")
    row2 = ledger.lookup(cand)
    assert row2 is not None
    assert row2["session_id"] == "sid-new"
    assert row2["status"] == "dispatch_failed"
    assert row2["reason"] == "enqueue returned false"
    # queued 后重复 upsert 不回退既有 session_id（COALESCE 语义）
    ledger.mark_queued(cand, "sid-queued")
    row3 = ledger.lookup(cand)
    assert row3 is not None and row3["status"] == "queued"
    assert row3["session_id"] == "sid-queued"


def test_project_pool_dispatch_rows_maps_queued_to_enqueued():
    rows = dispatch.project_pool_dispatch_rows(
        [
            {"symbol": "600519", "session_id": "s1", "status": "queued", "error": None},
            {"symbol": "000001", "session_id": "s2", "status": "dispatch_failed", "error": "x"},
        ]
    )
    assert rows == [
        {"symbol": "600519", "session_id": "s1", "dispatch_status": "enqueued", "error": None},
        {
            "symbol": "000001",
            "session_id": "s2",
            "dispatch_status": "dispatch_failed",
            "error": "x",
        },
    ]


def test_resolve_dispatch_grace_env_defaults_and_fallback(monkeypatch):
    monkeypatch.delenv("REPORT_TRIGGER_DISPATCH_GRACE_SECONDS", raising=False)
    assert (
        dispatch.resolve_dispatch_grace(None, env_name="REPORT_TRIGGER_DISPATCH_GRACE_SECONDS")
        == 120.0
    )
    monkeypatch.setenv("REPORT_TRIGGER_DISPATCH_GRACE_SECONDS", "30")
    assert (
        dispatch.resolve_dispatch_grace(None, env_name="REPORT_TRIGGER_DISPATCH_GRACE_SECONDS")
        == 30.0
    )
    monkeypatch.setenv("REPORT_TRIGGER_DISPATCH_GRACE_SECONDS", "not-a-number")
    assert (
        dispatch.resolve_dispatch_grace(None, env_name="REPORT_TRIGGER_DISPATCH_GRACE_SECONDS")
        == 120.0
    )
    assert (
        dispatch.resolve_dispatch_grace(-1, env_name="REPORT_TRIGGER_DISPATCH_GRACE_SECONDS") == 0.0
    )
    assert (
        dispatch.resolve_dispatch_grace(5, env_name="REPORT_TRIGGER_DISPATCH_GRACE_SECONDS") == 5.0
    )


def _start_loop():
    loop = asyncio.new_event_loop()
    ready = threading.Event()

    def _run():
        asyncio.set_event_loop(loop)
        ready.set()
        loop.run_forever()

    thread = threading.Thread(target=_run, daemon=True)
    thread.start()
    assert ready.wait(2.0)
    return loop, thread


def test_submit_report_trigger_returns_summary_within_grace(monkeypatch):
    from finance_agent.screening import report_trigger as rt

    loop, thread = _start_loop()
    try:
        monkeypatch.setattr(api, "_MAIN_LOOP", loop)

        def late(**kwargs):
            time.sleep(0.5)
            return {"status": "dry_run", "triggered": 0}

        monkeypatch.setattr(rt, "prepare_report_analysis_batch", late)
        out = api.submit_report_trigger_batch(dry_run=True, timeout=0.1, grace=2.0)
        assert out["status"] == "dry_run"
        assert out["delivered_after_timeout"] is True
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(2.0)
        loop.close()


def test_submit_report_trigger_timeout_partial_snapshot(monkeypatch, tmp_path):
    from finance_agent.screening import report_trigger as rt

    loop, thread = _start_loop()
    try:
        monkeypatch.setattr(api, "_MAIN_LOOP", loop)
        db = tmp_path / "screening.db"
        monkeypatch.setenv("SCREENING_DB_PATH", str(db))

        def never(**kwargs):
            time.sleep(2.0)
            return {"status": "dry_run"}

        monkeypatch.setattr(rt, "prepare_report_analysis_batch", never)
        rt.record_run("d1", "600519", "sid-1", "queued", None, db_path=db)
        rt.record_run("d2", "000001", "sid-2", "dispatch_failed", "enqueue unavailable", db_path=db)

        out = api.submit_report_trigger_batch(dry_run=True, timeout=0.1, grace=0.1)

        assert out["status"] == "timeout_partial"
        assert out["dispatched_so_far"] == 2
        assert out["queued"] == 1
        assert out["dispatch_in_progress"] is True
        assert "report_analysis_runs" in out["note"]
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(2.0)
        loop.close()
