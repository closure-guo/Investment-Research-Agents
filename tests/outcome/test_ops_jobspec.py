"""JobSpec 单一注册表 + execute_run 共享执行入口测试（候选 11）。"""

from __future__ import annotations

import pytest

from finance_agent.outcome.ops import jobs
from finance_agent.outcome.ops.jobspec import (
    ALL_SPECS,
    JOB_SPECS,
    KIND_JOB,
    KIND_LONG_TASK,
    LONG_TASK_SPECS,
    SPEC_BY_ID,
    scheduled_specs_by_register_order,
)


def test_job_specs_match_jobs_views_and_resolve_funcs():
    assert tuple(spec.id for spec in JOB_SPECS) == jobs.JOB_IDS
    assert {spec.id: spec.label for spec in JOB_SPECS} == jobs.JOB_LABELS
    assert {spec.id: spec.schedule for spec in JOB_SPECS} == jobs.SCHEDULES
    assert all(spec.kind == KIND_JOB for spec in JOB_SPECS)
    for spec in JOB_SPECS:
        assert spec.resolver_module and spec.resolver
        assert jobs.JOB_FUNCS[spec.id].__name__ == spec.resolver
        assert jobs.JOB_FUNCS[spec.id].__module__ == spec.resolver_module
        assert spec.log_label


def test_job_specs_schedule_is_copied_and_schedules_view_mutable_in_place():
    spec = SPEC_BY_ID["decision_settle_daily"]
    view = jobs.SCHEDULES["decision_settle_daily"]
    assert view == spec.schedule
    assert view is not spec.schedule
    old = view["minute"]
    try:
        view["minute"] = 59
        assert jobs.SCHEDULES["decision_settle_daily"]["minute"] == 59
        assert spec.schedule["minute"] == old
    finally:
        view["minute"] = old


def test_register_order_decoupled_from_display_order():
    ordered = [spec.id for spec in scheduled_specs_by_register_order()]
    assert ordered[-2:] == ["cohort_batch", "daily_brief_daily"]
    assert jobs.JOB_IDS[-4:] == (
        "cohort_batch",
        "daily_brief_daily",
        "memory_extract_monthly",
        "factor_proposal_monthly",
    )
    # 月批注册在 cohort 之前（错峰盘前）；展示顺序保持既有尾部次序
    assert ordered.index("memory_extract_monthly") < ordered.index("cohort_batch")


def test_long_task_kind_not_in_job_ids():
    long_ids = {spec.id for spec in LONG_TASK_SPECS}
    assert long_ids == {"backtest", "probe", "health"}
    assert all(spec.kind == KIND_LONG_TASK for spec in LONG_TASK_SPECS)
    assert long_ids.isdisjoint(jobs.JOB_IDS)
    assert set(SPEC_BY_ID) == set(jobs.JOB_IDS) | long_ids
    assert all(spec.register_order is None for spec in LONG_TASK_SPECS)
    assert len(ALL_SPECS) == len(jobs.JOB_IDS) + len(LONG_TASK_SPECS)
    health = SPEC_BY_ID["health"]
    assert health.resolver == "run_health_task"
    assert health.resolver_module == "finance_agent.outcome.ops.batches"


def test_post_step_registered_for_research_report_inbox():
    spec = SPEC_BY_ID["research_report_inbox_daily"]
    assert spec.post_step == "finance_agent.api:submit_report_trigger_batch"
    assert all(
        s.post_step is None for s in JOB_SPECS if s.id != "research_report_inbox_daily"
    )


def test_execute_run_success_failure_and_ownership(tmp_path):
    db = tmp_path / "ops.db"
    seen: list[frozenset[int]] = []

    def ok():
        seen.append(jobs.active_run_ids(db_path=db))
        return {"value": 1}

    out = jobs.execute_run(
        "integrity_check", kind="manual", source="manual", func=ok, db_path=db
    )
    assert out["status"] == "ok" and out["summary"] == {"value": 1}
    assert seen == [frozenset({out["run_id"]})]
    assert jobs.active_run_ids(db_path=db) == frozenset()

    out2 = jobs.execute_run(
        "integrity_check",
        kind="scheduled",
        source="scheduled",
        func=lambda: "2026-12-17",
        db_path=db,
    )
    assert out2["status"] == "ok"
    assert out2["summary"] == {"result": "2026-12-17"}

    def boom():
        raise RuntimeError("db locked")

    out3 = jobs.execute_run(
        "integrity_check", kind="manual", source="manual", func=boom, db_path=db
    )
    assert out3["status"] == "failed"
    assert "db locked" in out3["error"]
    assert jobs.active_run_ids(db_path=db) == frozenset()


def test_execute_run_marks_finished_when_finish_raises(tmp_path, monkeypatch):
    db = tmp_path / "ops.db"
    from finance_agent.outcome.ops import jobs as jobs_mod

    def flaky_finish(*args, **kwargs):
        raise RuntimeError("finish failed")

    monkeypatch.setattr(jobs_mod, "finish_job_run", flaky_finish)
    with pytest.raises(RuntimeError, match="finish failed"):
        jobs.execute_run(
            "integrity_check",
            kind="manual",
            source="manual",
            func=lambda: {"ok": True},
            db_path=db,
        )
    assert jobs.active_run_ids(db_path=db) == frozenset()
