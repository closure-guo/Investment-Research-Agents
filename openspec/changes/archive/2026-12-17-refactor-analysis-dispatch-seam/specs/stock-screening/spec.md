# Delta for stock-screening

## ADDED Requirements

### Requirement: 池分析派发交付超时与宽限窗口

精选池自动分析的调度入口 SHALL 以 `timeout`（默认 120s）等待派发 prepare 交付；交付超时 SHALL NOT 判定为派发失败，也 MUST NOT 立即丢弃真实摘要。

- 超时后 SHALL 先等待宽限窗口：显式 `grace` 参数优先，否则读环境变量 `AUTO_POOL_DISPATCH_GRACE_SECONDS`（默认 120s）；环境变量非数值或负数 SHALL 告警并回退默认值。
- 宽限窗口内 prepare 返回摘要时 SHALL 原样返回该摘要并标记 `delivered_after_timeout=true`。
- 宽限窗口耗尽仍未返回时 SHALL 取消仍在等待的协程，并返回 `status=timeout_partial`、`dispatch_in_progress=true`，以及仅统计本池当日 `pool_analysis_runs` 行的 `dispatched_so_far` / `queued` 快照；`note` SHALL 说明实际数量以 `pool_analysis_runs` 为准、勿按失败重跑。
- 单候选幂等跳过（`queued` / `completed` 跳过；失败行以全新会话重派）与 `session_failed` / `dispatch_failed` 留痕语义 SHALL 保持不变。

#### Scenario: 交付超时但在宽限窗口内完成

- **GIVEN** prepare 交付耗时超过 `timeout` 但在 `grace` 内完成
- **WHEN** 调度入口等待派发结果
- **THEN** 返回 prepare 真实摘要且 `delivered_after_timeout=true`
- **AND** MUST NOT 返回 `timeout_partial` 或空结果

#### Scenario: 超过宽限窗口回退本池快照

- **GIVEN** prepare 交付超过 `timeout + grace`，且主池与小票池当日均有运行行
- **WHEN** 小票池调度入口超时回退
- **THEN** 返回 `status=timeout_partial`、`dispatch_in_progress=true`
- **AND** `dispatched_so_far` / `queued` 只统计小票池当日行，主池行不混入
- **AND** `note` 引用 `pool_analysis_runs` 并提示勿按失败重跑

#### Scenario: 宽限窗口环境变量非法回退

- **GIVEN** `AUTO_POOL_DISPATCH_GRACE_SECONDS` 为非数值或负数
- **WHEN** 解析宽限窗口
- **THEN** SHALL 告警并回退默认 120s
