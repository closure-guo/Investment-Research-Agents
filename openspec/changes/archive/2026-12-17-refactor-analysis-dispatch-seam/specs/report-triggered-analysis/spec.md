# Delta for report-triggered-analysis

## ADDED Requirements

### Requirement: 研报触发派发交付超时与宽限窗口

研报触发关联分析的调度入口 SHALL 复用与池分析一致的派生交付等待语义：以 `timeout`（默认 120s）等待 prepare 交付，交付超时 MUST NOT 被当作派发失败。

- 超时后 SHALL 先等待宽限窗口：显式 `grace` 参数优先，否则读环境变量 `REPORT_TRIGGER_DISPATCH_GRACE_SECONDS`（默认 120s）；环境变量非数值或负数 SHALL 告警并回退默认值。
- 宽限窗口内返回 prepare 摘要时 SHALL 原样返回该摘要并标记 `delivered_after_timeout=true`。
- 宽限窗口耗尽仍未返回时 SHALL 取消仍在等待的协程，并返回 `status=timeout_partial`、`dispatch_in_progress=true`，以及当日 `report_analysis_runs` 已落库条数与 `queued` 数的快照（`dispatched_so_far` / `queued`）；`note` SHALL 说明实际数量以 `report_analysis_runs` 为准、勿按失败重跑。
- 既有幂等跳过策略（同一 `(doc_key, symbol)` 仅 `dispatch_failed` 允许重派，其余 skip `duplicate`）、建会话失败 `session_failed` 与投递失败 `dispatch_failed` 留痕语义 SHALL 保持不变。

#### Scenario: 研报触发超时但在宽限窗口内完成

- **GIVEN** 研报触发 prepare 交付超过 `timeout` 但在 `grace` 内返回
- **WHEN** 调度线程入口等待结果
- **THEN** 返回 prepare 真实摘要且 `delivered_after_timeout=true`

#### Scenario: 研报触发超过宽限窗口返回 timeout_partial

- **GIVEN** 研报触发 prepare 交付超过 `timeout + grace`，且当日 `report_analysis_runs` 已有 queued 与 dispatch_failed 行
- **WHEN** 调度线程入口超时回退
- **THEN** 返回 `status=timeout_partial`、`dispatch_in_progress=true`
- **AND** `dispatched_so_far` 等于当日已落库行数、`queued` 等于当日 queued 行数
- **AND** `note` 引用 `report_analysis_runs` 并提示勿按失败重跑

#### Scenario: 研报宽限窗口环境变量非法回退

- **GIVEN** `REPORT_TRIGGER_DISPATCH_GRACE_SECONDS` 为非数值或负数
- **WHEN** 解析宽限窗口
- **THEN** SHALL 告警并回退默认 120s
