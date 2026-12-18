"""日批任务单一注册表（JobSpec）——排程/日志/解析/展示/长任务共用。

字段语义：
- ``id``：job_runs.job_id 与状态接口主键；
- ``label``：前端/状态接口展示名（JOB_LABELS）；
- ``log_label``：``_with_retry`` 日志前缀；
- ``schedule``：cron 规格（``SCHEDULES`` 的持久可变视图由它深拷贝构造）；
- ``kind``：``job``（进入 JOB_IDS/状态接口）或 ``long_task``（回测/探针/健康检查，
  只进 job_runs 历史、**不进 JOB_IDS**）；
- ``resolver``/``resolver_module``：任务函数名与其定义模块；jobs.py 据此构造
  JOB_FUNCS，scheduler 在调用期从自身 globals 解析解析名以保留既有 monkeypatch 缝；
- ``register_order``：调度器 add_job 注册顺序（与 JOB_IDS 展示顺序解耦）；
- ``post_step``：主任务成功后执行的附加步骤（``module:function``，失败只 WARN）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

KIND_JOB = "job"
KIND_LONG_TASK = "long_task"


@dataclass(frozen=True)
class JobSpec:
    id: str
    label: str
    log_label: str
    schedule: dict[str, Any] = field(default_factory=dict)
    kind: str = KIND_JOB
    resolver: str = ""
    resolver_module: str = ""
    register_order: int | None = None
    post_step: str | None = None


JOB_SPECS: tuple[JobSpec, ...] = (
    JobSpec(
        id="market_snapshot_daily",
        label="行情快照",
        log_label="market snapshot",
        schedule={"day_of_week": "mon-fri", "hour": 15, "minute": 31, "timezone": "Asia/Shanghai"},
        resolver="run_market_snapshot_batch",
        resolver_module="finance_agent.data.snapshot_job",
        register_order=0,
    ),
    JobSpec(
        id="regime_daily",
        label="市场拥挤度",
        log_label="regime daily",
        schedule={"day_of_week": "mon-fri", "hour": 15, "minute": 35, "timezone": "Asia/Shanghai"},
        resolver="run_regime_daily",
        resolver_module="finance_agent.outcome.regime.job",
        register_order=1,
    ),
    JobSpec(
        id="screening_daily",
        label="选股",
        log_label="screening batch",
        schedule={"day_of_week": "mon-fri", "hour": 15, "minute": 40, "timezone": "Asia/Shanghai"},
        resolver="run_screening_daily",
        resolver_module="finance_agent.screening.pipeline",
        register_order=2,
    ),
    JobSpec(
        id="factor_decay_monitor",
        label="因子衰减监控",
        log_label="factor decay monitor",
        schedule={"day_of_week": "mon-fri", "hour": 15, "minute": 45, "timezone": "Asia/Shanghai"},
        resolver="run_factor_decay_monitor",
        resolver_module="finance_agent.factors.monitor",
        register_order=3,
    ),
    JobSpec(
        id="factor_builtin_register",
        label="内置因子注册",
        log_label="factor builtin register",
        schedule={"day_of_week": "mon-fri", "hour": 15, "minute": 50, "timezone": "Asia/Shanghai"},
        resolver="run_factor_builtin_register",
        resolver_module="finance_agent.factors.builtin",
        register_order=4,
    ),
    JobSpec(
        id="factor_harvest_daily",
        label="因子收割",
        log_label="factor harvest daily",
        schedule={"day_of_week": "*", "hour": 15, "minute": 55, "timezone": "Asia/Shanghai"},
        resolver="run_factor_harvest_until_drained",
        resolver_module="finance_agent.factors.harvest",
        register_order=5,
    ),
    JobSpec(
        id="decision_settle_daily",
        label="判定",
        log_label="prediction settle",
        schedule={"day_of_week": "mon-fri", "hour": 16, "minute": 0, "timezone": "Asia/Shanghai"},
        resolver="settle_open_predictions",
        resolver_module="finance_agent.outcome.track_record.job",
        register_order=6,
    ),
    JobSpec(
        id="earnings_fetch_daily",
        label="业绩预告抓取",
        log_label="earnings fetch daily",
        schedule={"day_of_week": "mon-fri", "hour": 16, "minute": 5, "timezone": "Asia/Shanghai"},
        resolver="run_earnings_fetch_daily",
        resolver_module="finance_agent.outcome.events.job",
        register_order=7,
    ),
    JobSpec(
        id="paper_execute_daily",
        label="仿真执行",
        log_label="paper execute",
        schedule={"day_of_week": "mon-fri", "hour": 16, "minute": 10, "timezone": "Asia/Shanghai"},
        resolver="run_execution_daily",
        resolver_module="finance_agent.execution.driver",
        register_order=8,
    ),
    JobSpec(
        id="paper_execute_microcap",
        label="小票执行",
        log_label="paper execute microcap",
        schedule={"day_of_week": "mon-fri", "hour": 16, "minute": 12, "timezone": "Asia/Shanghai"},
        resolver="run_execution_microcap",
        resolver_module="finance_agent.execution.driver",
        register_order=9,
    ),
    JobSpec(
        id="earnings_triage_daily",
        label="预告分诊",
        log_label="earnings triage daily",
        schedule={"day_of_week": "mon-fri", "hour": 16, "minute": 15, "timezone": "Asia/Shanghai"},
        resolver="run_earnings_triage_daily",
        resolver_module="finance_agent.outcome.events.job",
        register_order=10,
    ),
    JobSpec(
        id="paper_settle_daily",
        label="paper 结算",
        log_label="paper settle",
        schedule={"day_of_week": "mon-fri", "hour": 16, "minute": 20, "timezone": "Asia/Shanghai"},
        resolver="run_paper_settle_daily",
        resolver_module="finance_agent.execution.brokers.paper",
        register_order=11,
    ),
    JobSpec(
        id="auto_pool_analysis_daily",
        label="自动选股分析",
        log_label="auto pool analysis",
        schedule={"day_of_week": "mon-fri", "hour": 16, "minute": 22, "timezone": "Asia/Shanghai"},
        resolver="run_pool_analysis_daily",
        resolver_module="finance_agent.screening.pool_analysis",
        register_order=12,
    ),
    JobSpec(
        id="paper_settle_microcap",
        label="小票结算",
        log_label="paper settle microcap",
        schedule={"day_of_week": "mon-fri", "hour": 16, "minute": 24, "timezone": "Asia/Shanghai"},
        resolver="run_paper_settle_microcap",
        resolver_module="finance_agent.execution.brokers.paper",
        register_order=13,
    ),
    JobSpec(
        id="event_settle_daily",
        label="事件结算",
        log_label="event settle daily",
        schedule={"day_of_week": "mon-fri", "hour": 16, "minute": 25, "timezone": "Asia/Shanghai"},
        resolver="run_event_settle_daily",
        resolver_module="finance_agent.outcome.events.job",
        register_order=14,
    ),
    JobSpec(
        id="daily_marking",
        label="盯市",
        log_label="daily marking",
        schedule={"day_of_week": "mon-fri", "hour": 16, "minute": 30, "timezone": "Asia/Shanghai"},
        resolver="run_daily_marking",
        resolver_module="finance_agent.outcome.track_record.marking",
        register_order=15,
    ),
    JobSpec(
        id="metrics_snapshot",
        label="指标快照",
        log_label="metrics snapshot",
        schedule={"day_of_week": "mon-fri", "hour": 16, "minute": 35, "timezone": "Asia/Shanghai"},
        resolver="persist_metrics_snapshot",
        resolver_module="finance_agent.outcome.track_record.marking",
        register_order=16,
    ),
    JobSpec(
        id="integrity_check",
        label="完整性校验",
        log_label="integrity check",
        schedule={"day_of_week": "mon-fri", "hour": 16, "minute": 40, "timezone": "Asia/Shanghai"},
        resolver="integrity_check",
        resolver_module="finance_agent.outcome.track_record.model",
        register_order=17,
    ),
    JobSpec(
        id="microcap_screening_daily",
        label="小票通道",
        log_label="microcap screening daily",
        schedule={"day_of_week": "mon-fri", "hour": 16, "minute": 45, "timezone": "Asia/Shanghai"},
        resolver="run_microcap_lane",
        resolver_module="finance_agent.screening.pipeline",
        register_order=18,
    ),
    JobSpec(
        id="auto_pool_analysis_microcap",
        label="小票池自动分析",
        log_label="auto pool analysis microcap",
        schedule={"day_of_week": "mon-fri", "hour": 16, "minute": 47, "timezone": "Asia/Shanghai"},
        resolver="run_pool_analysis_microcap_daily",
        resolver_module="finance_agent.screening.pool_analysis",
        register_order=19,
    ),
    JobSpec(
        id="cb_daily",
        label="转债日批",
        log_label="cb daily",
        schedule={"day_of_week": "mon-fri", "hour": 16, "minute": 50, "timezone": "Asia/Shanghai"},
        resolver="run_cb_daily",
        resolver_module="finance_agent.outcome.events.job",
        register_order=20,
    ),
    JobSpec(
        id="research_reports_daily",
        label="研报元数据",
        log_label="research reports",
        schedule={"day_of_week": "mon-fri", "hour": 16, "minute": 52, "timezone": "Asia/Shanghai"},
        resolver="run_reports_daily",
        resolver_module="finance_agent.data.research_reports",
        register_order=21,
    ),
    JobSpec(
        id="rating_changes_daily",
        label="评级变动",
        log_label="rating changes",
        schedule={"day_of_week": "mon-fri", "hour": 16, "minute": 54, "timezone": "Asia/Shanghai"},
        resolver="run_ratings_daily",
        resolver_module="finance_agent.data.research_reports",
        register_order=22,
    ),
    JobSpec(
        id="earnings_forecasts_daily",
        label="一致预期快照",
        log_label="earnings forecasts",
        schedule={"day_of_week": "mon-fri", "hour": 16, "minute": 56, "timezone": "Asia/Shanghai"},
        resolver="run_forecasts_daily",
        resolver_module="finance_agent.data.research_reports",
        register_order=23,
    ),
    JobSpec(
        id="research_report_inbox_daily",
        label="研报投喂",
        log_label="research report inbox",
        schedule={"day_of_week": "mon-fri", "hour": 16, "minute": 58, "timezone": "Asia/Shanghai"},
        resolver="ingest_inbox",
        resolver_module="finance_agent.data.research_reports",
        register_order=24,
        post_step="finance_agent.api:submit_report_trigger_batch",
    ),
    JobSpec(
        id="analyst_claim_settle_daily",
        label="分析师事后检验",
        log_label="analyst claim settle daily",
        schedule={"day_of_week": "mon-fri", "hour": 17, "minute": 0, "timezone": "Asia/Shanghai"},
        resolver="run_analyst_claim_settle_daily",
        resolver_module="finance_agent.outcome.analyst_claims.job",
        register_order=25,
    ),
    JobSpec(
        id="foreign_broker_news_daily",
        label="外资快讯",
        log_label="foreign broker news",
        schedule={"day_of_week": "mon-fri", "hour": 17, "minute": 5, "timezone": "Asia/Shanghai"},
        resolver="run_foreign_broker_news_daily",
        resolver_module="finance_agent.data.foreign_broker_news",
        register_order=26,
    ),
    JobSpec(
        id="factor_revival_daily",
        label="拒绝池复苏",
        log_label="factor revival daily",
        schedule={"day_of_week": "mon-fri", "hour": 17, "minute": 10, "timezone": "Asia/Shanghai"},
        resolver="run_factor_revival",
        resolver_module="finance_agent.factors.revival",
        register_order=27,
    ),
    JobSpec(
        id="factor_diagnostics_daily",
        label="因子诊断读数",
        log_label="factor diagnostics daily",
        schedule={"day_of_week": "*", "hour": 17, "minute": 15, "timezone": "Asia/Shanghai"},
        resolver="run_factor_diagnostics",
        resolver_module="finance_agent.factors.diagnostics",
        register_order=28,
    ),
    JobSpec(
        id="l2_forward_scorecard_daily",
        label="L2 前向记账",
        log_label="l2 forward scorecard daily",
        schedule={"day_of_week": "mon-fri", "hour": 17, "minute": 20, "timezone": "Asia/Shanghai"},
        resolver="run_l2_forward_scorecard",
        resolver_module="finance_agent.screening.forward_job",
        register_order=29,
    ),
    JobSpec(
        id="cohort_batch",
        label="cohort 跑批",
        log_label="cohort batch",
        schedule={"day_of_week": "mon-fri", "hour": 18, "minute": 0, "timezone": "Asia/Shanghai"},
        resolver="run_cohort_batch",
        resolver_module="finance_agent.outcome.cohort.runner",
        register_order=32,
    ),
    JobSpec(
        id="daily_brief_daily",
        label="每日汇报",
        log_label="daily brief",
        schedule={"day_of_week": "mon-fri", "hour": 20, "minute": 30, "timezone": "Asia/Shanghai"},
        resolver="run_daily_brief",
        resolver_module="finance_agent.outcome.daily_brief",
        register_order=33,
    ),
    JobSpec(
        id="memory_extract_monthly",
        label="记忆提炼",
        log_label="memory extract monthly",
        schedule={"day_of_month": 1, "hour": 9, "minute": 0, "timezone": "Asia/Shanghai"},
        resolver="run_memory_extract_monthly",
        resolver_module="finance_agent.memory.monthly",
        register_order=30,
    ),
    JobSpec(
        id="factor_proposal_monthly",
        label="因子提案",
        log_label="factor proposal monthly",
        schedule={"day_of_month": 1, "hour": 10, "minute": 0, "timezone": "Asia/Shanghai"},
        resolver="run_factor_proposal_monthly",
        resolver_module="finance_agent.factors.monthly",
        register_order=31,
    ),
)

LONG_TASK_SPECS: tuple[JobSpec, ...] = (
    JobSpec(
        id="backtest",
        label="回测",
        log_label="backtest",
        kind=KIND_LONG_TASK,
        resolver="run_backtest_task",
        resolver_module="finance_agent.outcome.ops.batches",
    ),
    JobSpec(
        id="probe",
        label="泄漏探针",
        log_label="probe",
        kind=KIND_LONG_TASK,
        resolver="run_probe_task",
        resolver_module="finance_agent.outcome.ops.batches",
    ),
    JobSpec(
        id="health",
        label="健康检查",
        log_label="health",
        kind=KIND_LONG_TASK,
        resolver="run_health_task",
        resolver_module="finance_agent.outcome.ops.batches",
    ),
)

ALL_SPECS: tuple[JobSpec, ...] = JOB_SPECS + LONG_TASK_SPECS
SPEC_BY_ID: dict[str, JobSpec] = {spec.id: spec for spec in ALL_SPECS}


def scheduled_specs_by_register_order() -> tuple[JobSpec, ...]:
    """按 scheduler add_job 注册顺序排列的周期任务（排除 long_task）。"""
    return tuple(
        sorted(
            (spec for spec in ALL_SPECS if spec.kind == KIND_JOB),
            key=lambda spec: spec.register_order or 0,
        )
    )
