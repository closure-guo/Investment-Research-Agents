"""日批结算定时任务(design 决策 6:APScheduler in-process,单 worker 无竞争)。

每个工作日 16:00(收盘后)触发 settle_open_decisions。
TESTING=1 或 DECISION_SETTLE_ENABLED=0 时禁用;job 异常不传播(旁路铁律)。

失败重试:意外异常指数退避重试 3 次(5s/20s,time.sleep 低频日批足够),全失败记
ERROR 等下交易日;job 内逻辑幂等,重跑安全。**Task 2(delta add-eval-ops-console)
起,每次尝试都经 ``ops.jobs.run_job`` 统一入口**:单飞锁(与手动补跑共用)+
``job_runs`` 运行历史(每次失败各留一行,最终行记 ``retries``);入口自身故障、
锁占用、开关关闭一律吞在 job 边界内,不抛给 scheduler/API 进程。

cohort 盘后跑批(delta add-forward-paper-trading-cohort;Task 2 改为配置驱动):
工作日触发 ``run_cohort_batch``。开关与时刻的**唯一真源是 ``ops_config`` 表**
(表值 → env → 默认,见 ``ops.model.get_cohort_settings``):关闭时 ``run_job``
记 ``skipped-disabled`` 且**不调用** runner(零 LLM 调用)——不再只看
``COHORT_ENABLED`` env。**per-job 门控**:cohort 不并入本模块顶部那条全局
early-return(TESTING / DECISION_SETTLE_ENABLED 是结算链路的开关,并入会连带禁用
settle/marking/metrics/integrity)。

运行时重排:``reschedule_cohort(hour, minute)`` 经 ``modify_job`` 改 cohort cron
(cohort 页签保存后立即生效,无需重启);未运行时(``TESTING=1`` 或未启动)返回
``False`` 而非抛错——状态接口在 TESTING 下必须可用。

paper 仿真结算(add-paper-broker):工作日 16:20 触发 ``run_paper_settle_daily``
(读快照最新收盘价 mark 持仓 → ``paper_equity`` 曲线),经同一 ``_with_retry``
入口(单飞锁 + 运行历史 + 3 次退避重试);与虚拟结算链互不依赖。

paper 仿真执行(add-execution-chain-driver):工作日 16:10 触发 ``run_execution_daily``
(决策 → 信号 → 组合目标 → 风控门禁 → paper 下单,决策日次一交易日开盘口径),
排在 paper 结算(16:20)之前保证当日成交当日入账;快照不可用时返回跳过摘要
(job 记 ok),经同一 ``_with_retry`` 入口。

业绩预告事件线(add-event-driven-lane):工作日 16:05 抓取（``run_earnings_fetch_daily``）/
16:15 分诊（``run_earnings_triage_daily``）/ 16:25 结算（``run_event_settle_daily``），
按时刻序插在既有日批链空档；经同一 ``_with_retry`` 入口（单飞锁 + 运行历史 + 3 次退避）；
抓取失败上抛 → 记 failed（不静默），结算参考价缺失在 job 内保持 open + 留痕。

拥挤度日批(add-crowding-regime-positioning):工作日 15:35 触发 ``run_regime_daily``
(快照 15:31 之后、选股 15:40 之前;读快照库 + 一次 spot 抓取建流通市值 caps →
四指标 + 历史分位落 ``data/regime.db``,同日重跑幂等),经同一 ``_with_retry``
入口;快照/caps 不可用时返回跳过摘要(job 记 ok)不产伪行,执行链据此降级。

月批(add-monthly-batch-scheduling):每月 1 日 09:00 触发 ``run_memory_extract_monthly``
(已结算决策近窗口 → 候选条款落 pending),10:00 触发 ``run_factor_proposal_monthly``
(快照面板 → LLM 提案批 → 五道闸准入);粒度经 ``SCHEDULES`` 的 ``day_of_month`` 键
表达(``_cron_from_spec`` 二分支),经同一 ``_with_retry`` 入口(单飞锁 + 运行历史 +
3 次退避重试),注册位置在 cohort 之前(cohort 保持末位)。

注:定时任务框架选型建议人工落 ADR(design 决策 6 注),agent 不自建 ADR。
"""

from __future__ import annotations

import importlib
import logging
import os
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from finance_agent.data.foreign_broker_news import run_foreign_broker_news_daily
from finance_agent.data.research_reports import (
    ingest_inbox,
    run_forecasts_daily,
    run_ratings_daily,
    run_reports_daily,
)
from finance_agent.data.snapshot_job import run_market_snapshot_batch
from finance_agent.execution.brokers.paper import (
    run_paper_settle_daily,
    run_paper_settle_microcap,
)
from finance_agent.execution.driver import (
    run_execution_daily,
    run_execution_microcap,
)
from finance_agent.factors.builtin import run_factor_builtin_register
from finance_agent.factors.diagnostics import run_factor_diagnostics
from finance_agent.factors.harvest import run_factor_harvest_until_drained
from finance_agent.factors.monitor import run_factor_decay_monitor
from finance_agent.factors.monthly import run_factor_proposal_monthly
from finance_agent.factors.revival import run_factor_revival
from finance_agent.memory.monthly import run_memory_extract_monthly
from finance_agent.outcome.analyst_claims.job import run_analyst_claim_settle_daily
from finance_agent.outcome.cohort.runner import run_cohort_batch
from finance_agent.outcome.daily_brief import run_daily_brief
from finance_agent.outcome.events.job import (
    run_cb_daily,
    run_earnings_fetch_daily,
    run_earnings_triage_daily,
    run_event_settle_daily,
)
from finance_agent.outcome.ops.catchup import catch_up_enabled, catch_up_job
from finance_agent.outcome.ops.jobs import (
    SCHEDULES,
    CohortDisabled,
    JobAlreadyRunning,
    run_job,
)
from finance_agent.outcome.ops.jobspec import (
    JobSpec,
    scheduled_specs_by_register_order,
)
from finance_agent.outcome.ops.model import finish_job_run, get_cohort_settings
from finance_agent.outcome.regime.job import run_regime_daily
from finance_agent.outcome.track_record.job import settle_open_predictions
from finance_agent.outcome.track_record.marking import persist_metrics_snapshot, run_daily_marking
from finance_agent.outcome.track_record.model import integrity_check
from finance_agent.screening.forward_job import run_l2_forward_scorecard
from finance_agent.screening.pipeline import run_microcap_lane, run_screening_daily
from finance_agent.screening.pool_analysis import (
    run_pool_analysis_daily,
    run_pool_analysis_microcap_daily,
)

logger = logging.getLogger(__name__)

# 任务函数导入保留为模块级名字：既有测试 patch("...scheduler.<func>") 依赖该名字；
# JobSpec wrapper 调用期从 globals() 取 resolver，因此打桩在该时点生效。
_RESOLVER_EXPORTS = (
    run_foreign_broker_news_daily,
    ingest_inbox,
    run_forecasts_daily,
    run_ratings_daily,
    run_reports_daily,
    run_market_snapshot_batch,
    run_paper_settle_daily,
    run_paper_settle_microcap,
    run_execution_daily,
    run_execution_microcap,
    run_factor_builtin_register,
    run_factor_diagnostics,
    run_factor_harvest_until_drained,
    run_factor_decay_monitor,
    run_factor_proposal_monthly,
    run_factor_revival,
    run_memory_extract_monthly,
    run_analyst_claim_settle_daily,
    run_cohort_batch,
    run_daily_brief,
    run_cb_daily,
    run_earnings_fetch_daily,
    run_earnings_triage_daily,
    run_event_settle_daily,
    run_regime_daily,
    settle_open_predictions,
    persist_metrics_snapshot,
    run_daily_marking,
    integrity_check,
    run_l2_forward_scorecard,
    run_microcap_lane,
    run_screening_daily,
    run_pool_analysis_daily,
    run_pool_analysis_microcap_daily,
)


_MAX_ATTEMPTS = 3

# #57 子项4:misfire 硬化。默认 misfire_grace_time=1s 下进程被冻结/重建略过
# 触发时刻即整日丢批;job 幂等(次日补结),1h 宽限内补火安全;多次 miss 合并
# 一次(coalesce),防追赶风暴。注:MemoryJobStore 重启后 job 重注册,该参数
# 管的是进程活着但调度 loop 延迟的场景。
_JOB_MISFIRE_KW: dict[str, Any] = {"misfire_grace_time": 3600, "coalesce": True}

# 启动补跑（delta add-ops-missed-run-catchup）：进程重建/冻结会永久丢弃错过的触发点
# （MemoryJobStore 重启后只按 cron 重注册，不回溯）。补偿用**一次性 date job**在启动
# 后 5s 触发，而不是裸线程：测试里被 MagicMock 吸收（不触真实库），生产由调度器线程
# 执行，且与日批共享同一套 misfire/coalesce 语义。白名单、6h 时间窗与上限 3 见
# ``outcome.ops.catchup``。
CATCH_UP_JOB_ID = "ops_catch_up_once"
_CATCH_UP_DELAY = timedelta(seconds=5)
_CATCH_UP_TZ = ZoneInfo("Asia/Shanghai")

# 进程内 scheduler 句柄(单 worker 前提):reschedule_cohort / get_scheduler 用。
_scheduler: BackgroundScheduler | None = None


def get_scheduler() -> BackgroundScheduler | None:
    """当前进程内的 scheduler;未启动(含 TESTING=1)→ None。"""
    return _scheduler


def _with_retry(job_id: str, label: str, fn: Callable[[], Any]) -> None:
    """日批统一入口:经 ``ops.jobs.run_job`` 落运行历史;保留 3 次退避重试语义。

    每次尝试各留一行 ``job_runs``(失败也留痕);全失败时最终行标注 ``retries``,
    下交易日再试。**旁路铁律**:任何异常都不得传播——入口自身故障按失败计数重试,
    单飞锁被手动补跑占用与 cohort 开关关闭则**不重试**(不是失败,直接放弃本轮)。
    """
    outcome: dict[str, Any] | None = None
    for attempt in range(_MAX_ATTEMPTS):
        try:
            outcome = run_job(job_id, source="scheduled", func=fn)
        except (JobAlreadyRunning, CohortDisabled) as exc:
            logger.info("%s job 本轮跳过(%s): %s", label, type(exc).__name__, exc)
            return
        except Exception as exc:  # noqa: BLE001 - 入口自身故障(如落库失败)也不得上抛
            logger.warning("%s job 入口异常(%s)", label, exc, exc_info=True)
            outcome = {
                "run_id": None,
                "status": "failed",
                "summary": None,
                "error": f"{type(exc).__name__}: {exc}",
            }
        if outcome["status"] != "failed":
            logger.info("%s job 完成: %s", label, outcome.get("summary"))
            return
        if attempt < _MAX_ATTEMPTS - 1:
            backoff = 5 * (4**attempt)  # 5s / 20s
            logger.warning(
                "%s job 第 %d 次失败(%s),%ds 后重试",
                label,
                attempt + 1,
                outcome.get("error"),
                backoff,
            )
            time.sleep(backoff)
    logger.error("%s job 重试 %d 次全部失败(下交易日再试)", label, _MAX_ATTEMPTS)
    _mark_retries(outcome)


def _mark_retries(outcome: dict[str, Any] | None) -> None:
    """最终失败行记 ``retries``(重试发生在 run_job 外层,每次尝试各一行)。"""
    run_id = (outcome or {}).get("run_id")
    if run_id is None:
        return
    try:
        finish_job_run(
            run_id,
            status="failed",
            summary={"attempts": _MAX_ATTEMPTS, "retries": _MAX_ATTEMPTS - 1},
        )
    except Exception:  # noqa: BLE001 - 留痕失败只记日志,不得上抛
        logger.exception("job_runs 重试计数落库失败 run_id=%s", run_id)


def _make_job_wrapper(spec: JobSpec):
    """按 JobSpec 生成调度器 job wrapper。

    resolver 在**调用期**从本模块 globals 解析（不静态捕获函数对象），保留既有
    ``patch("finance_agent.outcome.scheduler.<func>")`` 测试缝；``post_step`` 失败
    只 WARN，不影响主任务历史。
    """

    def _job() -> None:
        target = globals()[spec.resolver]
        _with_retry(spec.id, spec.log_label, target)
        if spec.post_step:
            module_name, _, func_name = spec.post_step.partition(":")
            try:
                module = importlib.import_module(module_name)
                getattr(module, func_name)()
            except Exception as exc:  # noqa: BLE001 - 触发失败不得使投喂 job 失败
                logger.warning("研报触发分析批次失败（投喂结果不受影响）: %s", exc)

    _job.__name__ = f"_job_{spec.id}"
    _job.__qualname__ = _job.__name__
    return _job


_JOB_WRAPPERS: dict[str, Callable[[], None]] = {
    spec.id: _make_job_wrapper(spec) for spec in scheduled_specs_by_register_order()
}


def _cron_from_spec(spec: dict[str, Any]) -> CronTrigger:
    """按 SCHEDULES 规格建 cron(注册与运行时重排共用一种形态)。

    粒度二分支(add-monthly-batch-scheduling):规格含 ``day_of_month`` → 月批
    ``CronTrigger(day=…, hour, minute, timezone)``;否则维持 ``day_of_week`` 分支
    (日批,逐字不变)——同一形态两分支,不引入第二调度器/第二注册表。
    """
    if "day_of_month" in spec:
        return CronTrigger(
            day=spec["day_of_month"],
            hour=spec["hour"],
            minute=spec["minute"],
            timezone=spec["timezone"],
        )
    return CronTrigger(
        day_of_week=spec["day_of_week"],
        hour=spec["hour"],
        minute=spec["minute"],
        timezone=spec["timezone"],
    )


def _cron_for(job_id: str) -> CronTrigger:
    return _cron_from_spec(SCHEDULES[job_id])


def _apply_cohort_schedule(hour: int, minute: int) -> None:
    """把解析出的 cohort 时刻写回 SCHEDULES(cron 与状态接口共用一个快照)。"""
    spec = SCHEDULES["cohort_batch"]
    spec["hour"], spec["minute"] = hour, minute


def start_scheduler() -> BackgroundScheduler | None:
    """启动日批 scheduler;TESTING/禁用时返回 None(不登记句柄)。"""
    global _scheduler
    if os.getenv("TESTING") == "1" or os.getenv("DECISION_SETTLE_ENABLED") == "0":
        return None
    # cohort 时刻在**此处**读配置(ops_config 表 → env → 默认):运维在界面或 env
    # 改动后,重新 start_scheduler 或调 reschedule_cohort 即生效,无需冻结。
    cohort = get_cohort_settings()
    _apply_cohort_schedule(cohort["hour"], cohort["minute"])
    scheduler = BackgroundScheduler()
    # 启动补跑（add-ops-missed-run-catchup）：一次性 date job，注册在日批之前——
    # 补跑逻辑按计划时刻自行排序（快照先于下游），与本处注册顺序无关；
    # ``OPS_CATCHUP_ON_STARTUP=0`` 时不注册（dev 反复重启止血）。
    if catch_up_enabled():
        scheduler.add_job(
            catch_up_job,
            "date",
            run_date=datetime.now(_CATCH_UP_TZ) + _CATCH_UP_DELAY,
            id=CATCH_UP_JOB_ID,
            replace_existing=True,
            **_JOB_MISFIRE_KW,
        )
    # 注册顺序由 JobSpec.register_order 决定（展示顺序 JOB_IDS 独立）；wrapper
    # 调用期从模块 globals 解析任务函数，保留既有 patch 缝。
    for spec in scheduled_specs_by_register_order():
        scheduler.add_job(
            _JOB_WRAPPERS[spec.id],
            _cron_for(spec.id),
            id=spec.id,
            replace_existing=True,
            **_JOB_MISFIRE_KW,
        )
    scheduler.start()
    _scheduler = scheduler
    logger.info(
        "decision settle scheduler 已启动(market snapshot 15:31;regime 15:35;"
        "factor decay monitor 15:45;"
        "factor builtin register 15:50;factor harvest 15:55;"
        "decision settle 16:00;earnings fetch 16:05;paper execute 16:10;"
        "paper execute microcap 16:12;earnings triage 16:15;"
        "paper settle 16:20;paper settle microcap 16:24;event settle 16:25);"
        "daily marking 16:30;metrics snapshot 16:35;integrity check 16:40;"
        "microcap screening 16:45;auto pool analysis microcap 16:47;cb daily 16:50;"
        "monthly: memory extract day-1 09:00 / factor proposal day-1 10:00;"
        "cohort batch %02d:%02d(开关关闭时记 skipped-disabled,零 LLM 调用)",
        cohort["hour"],
        cohort["minute"],
    )
    return scheduler


def reschedule_cohort(hour: int, minute: int) -> bool:
    """运行时改 cohort cron(cohort 页签保存后即时生效,无需重启)。

    未运行调度器(TESTING=1 / 未启动 / 已 shutdown)→ ``False``,不抛(全局约束:
    TESTING 下状态接口不得 500);越界值同样 ``False`` + WARN(端点侧另有 422 校验)。
    """
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        logger.warning("reschedule_cohort 拒绝越界时刻(%s:%s)", hour, minute)
        return False
    scheduler = _scheduler
    if scheduler is None:
        logger.info("reschedule_cohort 忽略:调度器未运行(%02d:%02d 仅落配置)", hour, minute)
        return False
    spec = dict(SCHEDULES["cohort_batch"])
    spec["hour"], spec["minute"] = hour, minute
    try:
        scheduler.modify_job("cohort_batch", trigger=_cron_from_spec(spec))
    except Exception:  # noqa: BLE001 - 重排失败不得炸调用方(配置已落库,重启即生效)
        logger.exception("cohort cron 重排失败(%02d:%02d)", hour, minute)
        return False
    _apply_cohort_schedule(hour, minute)
    logger.info("cohort 跑批时刻已重排为 %02d:%02d", hour, minute)
    return True


def stop_scheduler(scheduler: BackgroundScheduler | None) -> None:
    """关闭 scheduler(None 安全);清进程内句柄(状态接口随即报未运行)。"""
    global _scheduler
    if scheduler is None:
        return
    try:
        scheduler.shutdown(wait=False)
    finally:
        if _scheduler is scheduler:
            _scheduler = None
