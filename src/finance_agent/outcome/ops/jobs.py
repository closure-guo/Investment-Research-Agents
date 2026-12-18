"""任务执行入口(delta add-eval-ops-console Task 2)。

``run_job`` 是**唯一**落运行历史的入口:scheduler 的定时批(``source="scheduled"``)
与运维界面的手动补跑(``source="manual"``)都经它,于是「单飞锁 + 运行历史」天然
覆盖两条来源,手动与定时不会并发跑同一任务。

契约:
- 未知 ``job_id`` → ``ValueError``(端点翻 404);
- 同一 job 已在运行 → ``JobAlreadyRunning``(手动拒绝并发,不排队);
- cohort 开关关闭:手动 → ``CohortDisabled``(端点翻 409);定时 → 返回
  ``status="skipped-disabled"``(定时批没人在等返回值,记历史即完成)。两种来源
  都**不调用** runner(零 LLM 调用);开关真源是 ``ops_config`` 表(表值 → env
  → 默认,见 ``ops.model.get_cohort_settings``),不再只看 ``COHORT_ENABLED`` env;
- 任务函数抛异常 → 历史落 ``failed`` + 错误串,返回 dict **不上抛**(旁路铁律:
  定时批失败不得炸 API 进程;手动补跑的失败经返回值与历史展示);
- 历史层自身故障(``job_runs`` 建行失败)不伪装成任务失败:上抛给调用方
  (scheduler 按失败尝试重试),但单飞锁必在 ``finally`` 释放。
- 运行行的**所有权**:本进程开出的 running 行登记在 ``active_run_ids()``(收尾即注销;
  按库作用域,run_id 只在其所属库内唯一),悬挂行清扫据此跳过——时钟只作次要条件,
  所有权才是「本进程在跑」的硬证据。

``JOB_FUNCS`` 是默认注册表;``run_job`` 的 ``func`` 参数供 scheduler 传入**它自己
模块级**的任务函数引用——既有测试在那里打桩,且保证调用期才解析(不把 env/config
冻结在导入期)。
"""

from __future__ import annotations

import importlib
import logging
import threading
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any, cast

from finance_agent.outcome.ops.jobspec import (
    JOB_SPECS,
    JobSpec,
)
from finance_agent.outcome.ops.model import (
    _default_db_path,
    finish_job_run,
    get_cohort_settings,
    insert_job_run,
    list_job_runs,
)

logger = logging.getLogger(__name__)

# 视图保留既有可变形态：SCHEDULES 必须是持久 dict（_apply_cohort_schedule 原地改）；
# JOB_FUNCS 允许测试 monkeypatch.setitem；任务元数据单一真源是 jobspec.JOB_SPECS。
JOB_IDS: tuple[str, ...] = tuple(spec.id for spec in JOB_SPECS)
JOB_LABELS: dict[str, str] = {spec.id: spec.label for spec in JOB_SPECS}
SCHEDULES: dict[str, dict[str, Any]] = {spec.id: dict(spec.schedule) for spec in JOB_SPECS}


def _resolve_job_func(spec: JobSpec) -> Callable[[], Any]:
    module = importlib.import_module(spec.resolver_module)
    return cast(Callable[[], Any], getattr(module, spec.resolver))


JOB_FUNCS: dict[str, Callable[[], Any]] = {spec.id: _resolve_job_func(spec) for spec in JOB_SPECS}


class JobAlreadyRunning(RuntimeError):  # noqa: N818 —— 名称是实施计划约定的跨任务接口
    """同一 job 已有运行中的实例(单飞锁占用),本次调用不排队。"""


class CohortDisabled(RuntimeError):  # noqa: N818 —— 名称是实施计划约定的跨任务接口
    """cohort 开关关闭时的手动跑批拒绝(端点翻 409;零 LLM 调用)。"""


# 每 job 一把进程内锁。前提:单 uvicorn worker + in-process APScheduler
# (全局约束),互斥只需进程内锁,不得据此假设多 worker 场景。
_LOCKS: dict[str, threading.Lock] = {job_id: threading.Lock() for job_id in JOB_IDS}

# 本进程正在执行的运行行集合:悬挂行清扫的**所有权**依据(时钟可被回拨/人工回填,
# 不可作为「这行是不是本进程在跑」的证据)。长任务经 ``ops_api._spawn_task`` 亦登记。
#
# 键为 ``(库路径, run_id)``（issue #334）：run_id 只在单个库内唯一自增，进程级裸
# 集合会在多库共进程时串库——测试逐用例新建库 + 后台任务线程跨用例存活，他库同号
# 所有权会把本库悬挂行的清扫挡掉（CI flake 实证签名）。所有权证据顺带按库收窄后，
# 跨库误保护一并消除。
_ACTIVE_RUN_IDS: set[tuple[str, int]] = set()
_ACTIVE_RUNS_LOCK = threading.Lock()


def _active_key(run_id: int, db_path: str | Path | None) -> tuple[str, int]:
    """所有权键：run_id 解析到其所属库（与 ``insert_job_run`` 的落库解析同源）。"""
    path = Path(db_path) if db_path is not None else _default_db_path()
    return (str(Path(path).resolve()), int(run_id))


def mark_run_active(run_id: int, *, db_path: str | Path | None = None) -> None:
    """登记本进程正在执行的运行行(悬挂清扫据此跳过该行)。"""
    with _ACTIVE_RUNS_LOCK:
        _ACTIVE_RUN_IDS.add(_active_key(run_id, db_path))


def mark_run_finished(run_id: int, *, db_path: str | Path | None = None) -> None:
    """注销已收尾的运行行(注销后不再受所有权保护,按时钟判定)。"""
    with _ACTIVE_RUNS_LOCK:
        _ACTIVE_RUN_IDS.discard(_active_key(run_id, db_path))


def active_run_ids(*, db_path: str | Path | None = None) -> frozenset[int]:
    """指定库的当前在跑行 id 快照(清扫时一次取齐,避免逐行加锁)。"""
    db_key = _active_key(0, db_path)[0]
    with _ACTIVE_RUNS_LOCK:
        return frozenset(run_id for key_db, run_id in _ACTIVE_RUN_IDS if key_db == db_key)


def execute_run(
    job_id: str,
    *,
    kind: str,
    source: str,
    func: Callable[[], Any],
    db_path: str | Path | None = None,
    run_id: int | None = None,
    normalize_summary: Callable[[Any], dict[str, Any]] | None = None,
    swallow_finish_error: bool = False,
) -> dict[str, Any]:
    """共享执行入口：开行/登记所有权 → 跑任务 → 终态落库 → 注销所有权。

    ``run_job``（周期任务/手动补跑）与 ``ops_api`` 长任务（已自行开行并通过
    ``run_id`` 传入）共用本函数，保证失败落 ``failed`` + 错误串、旁路铁律与
    所有权注销语义只有一份实现。单飞锁与 cohort 门控由调用方处理。
    """
    if run_id is None:
        run_id = insert_job_run(job_id, kind, "running", source=source, db_path=db_path)
        mark_run_active(run_id, db_path=db_path)
    try:
        try:
            result = func()
        except Exception as exc:  # noqa: BLE001 - 旁路铁律:任务失败落历史,不上抛调用链
            error = f"{type(exc).__name__}: {exc}"
            try:
                finish_job_run(run_id, status="failed", error=error, db_path=db_path)
            except Exception:  # noqa: BLE001 - 终态落库失败只记日志(不得盖住真错误)
                logger.exception("job_runs 失败终态落库失败 job_id=%s run_id=%s", job_id, run_id)
            logger.warning("%s job 失败(%s)", job_id, error, exc_info=True)
            return {"run_id": run_id, "status": "failed", "summary": None, "error": error}
        if normalize_summary is not None:
            summary = normalize_summary(result)
        else:
            summary = result if isinstance(result, dict) else {"result": str(result)}
        try:
            finish_job_run(run_id, status="ok", summary=summary, db_path=db_path)
        except Exception:  # noqa: BLE001 - 长任务收尾落库失败按调用方策略
            if not swallow_finish_error:
                raise
            logger.exception("长任务终态落库失败 run_id=%s", run_id)
        return {"run_id": run_id, "status": "ok", "summary": summary, "error": None}
    finally:
        mark_run_finished(run_id, db_path=db_path)


# 本进程启动时刻(模块首次导入即计):悬挂清扫的时钟判据——上一进程开出的行
# started_at 必早于此;启动补跑在规划前调用清扫(issue #455),依赖同一判据。
_PROCESS_STARTED_AT = datetime.now().isoformat()


def sweep_stale_running(
    *, db_path: str | Path | None = None, process_started_at: str | None = None
) -> list[int]:
    """清扫上一进程遗留的悬挂 ``running`` 行 → ``failed``(stale_process_restart)。

    判定条件(须同时满足):①该 run_id **不在本进程对该库的在跑集合**内(所有权是硬证据
    ——时钟可被回拨/人工回填,单凭时刻会误杀正在跑的补跑/长任务;集合按库作用域,
    跨库 run_id 撞号不互相干扰,issue #334);②开始时刻早于本进程启动时刻
    (``process_started_at`` 可注入,ops_api 的既有测试从外部patch该值)。

    供两处调用:ops 状态接口的懒清扫、启动补跑规划前的前置清扫(issue #455——
    进程被杀留下的僵尸 running 行会挡住补跑规划的 running-skip,先清扫再规划才能
    让「跑了一半被杀」也进 6h 补跑窗)。清扫失败只记日志(不得阻断调用方)。
    """
    swept: list[int] = []
    cutoff = _PROCESS_STARTED_AT if process_started_at is None else process_started_at
    try:
        active = active_run_ids(db_path=db_path)
        for row in list_job_runs(limit=1000, db_path=db_path):
            run_id = int(row["run_id"])
            if row["status"] != "running" or run_id in active:
                continue
            if str(row["started_at"]) >= cutoff:
                continue
            finish_job_run(
                run_id,
                status="failed",
                summary={"stale": True, "reason": "stale_process_restart"},
                error="stale_process_restart: 进程重启遗留的悬挂运行行,按失败收尾",
                db_path=db_path,
            )
            swept.append(run_id)
    except Exception:  # noqa: BLE001 - 清扫是自愈动作,失败不得阻断调用方
        logger.exception("悬挂 running 行清扫失败(忽略)")
        return swept
    if swept:
        logger.warning("已清扫进程重启遗留的 running 行 %d 条: %s", len(swept), swept)
    # 池分析运行行的终态回写与悬挂行清扫同一时机(issue #489):会话已终结但运行行停在
    # queued/dispatch_failed 的记录不得挂到下一次编排(最长 24h)。幂等、只处理终态会话、
    # 读会话失败只记日志;惰性导入避免 outcome ↔ screening 导入期成环。
    try:
        from finance_agent.screening.pool_analysis import reconcile_pool_analysis_runs

        reconcile_pool_analysis_runs(None)
    except Exception:  # noqa: BLE001 - 回写是自愈动作,失败不得阻断调用方(#455 同纪律)
        logger.exception("池分析运行行终态回写失败(忽略)")
    return swept


def run_job(
    job_id: str,
    *,
    source: str = "manual",
    db_path: str | Path | None = None,
    func: Callable[[], Any] | None = None,
) -> dict[str, Any]:
    """跑一次任务并落运行历史,返回 ``{"run_id","status","summary","error"}``。

    ``source="manual"`` 记 ``kind="manual"``,其余记 ``kind="scheduled"``。
    ``func`` 覆盖注册表(仅供 scheduler 传它自己的模块级引用;默认 ``JOB_FUNCS``)。
    """
    if job_id not in JOB_IDS:
        raise ValueError(f"未知 job_id: {job_id!r}")
    kind = "manual" if source == "manual" else "scheduled"

    # cohort 门控:开关关闭时**不调用** runner(零 LLM 调用),只留一行 skipped-disabled。
    # 手动跑批由端点翻 409,故此处抛;定时批无人等返回值,返回终态结果即可。
    if job_id == "cohort_batch" and not get_cohort_settings(db_path)["enabled"]:
        summary = {"reason": "switch_off"}
        run_id = insert_job_run(
            job_id, kind, "skipped-disabled", source=source, summary=summary, db_path=db_path
        )
        finish_job_run(run_id, status="skipped-disabled", db_path=db_path)
        logger.info("cohort 开关未开启(%s),本次不跑批,记 skipped-disabled", source)
        if source == "manual":
            raise CohortDisabled("cohort 开关未开启,手动跑批被拒绝(零 LLM 调用)")
        return {"run_id": run_id, "status": "skipped-disabled", "summary": summary, "error": None}

    lock = _LOCKS[job_id]
    if not lock.acquire(blocking=False):
        raise JobAlreadyRunning(f"{job_id} 已在运行(本次不排队)")
    try:
        # 历史层故障(建行失败)不伪装成任务失败:上抛给调用方(scheduler 按失败尝试
        # 计数重试);execute_run 的 finally 仍保证本 job 锁被释放。
        return execute_run(
            job_id,
            kind=kind,
            source=source,
            func=func or JOB_FUNCS[job_id],
            db_path=db_path,
        )
    finally:
        lock.release()
