# Delta for session-persistence

## MODIFIED Requirements

### Requirement: 分析启动流程单一实现

所有立即启动分析入口（`/api/analyze` fast path、`screening_analyze`、`events_watchlist_analyze`、`pool_analysis`/`report_trigger` 自动派发、operator 派单）的启动编排（create_session → append_chat → set_pipeline_anchor → clarify→running → session_created 事件）SHALL 为单一实现（`sessions/lifecycle.begin_analysis`），各入口 SHALL NOT 保留逐行拷贝。入口差异（`display_name`、`user_message`、`stock_code` / `stock_name`、来源 `source` 标注、队列注册）SHALL 以参数或调用方表达；`source` 提供时 SHALL 写入 `session_created` 事件。以下路径显式豁免：`/api/analyze` ReAct 与 `/api/chat` 的任务内 `session_created` 发布（`afterSeq` 时序语义保持现状）、`outcome/cohort/runner` 系统实验会话与 `testing_seed` 造数。落库语义（SESSIONS_DB_PATH、append-only 事件流、状态冻结字段）SHALL 不变。

(Previously: 多入口分析的启动编排（create_session → append_chat → set_pipeline_anchor → clarify→running → session_created 事件）SHALL 为单一实现（`sessions/lifecycle.begin_analysis`），各入口 SHALL NOT 保留逐行拷贝。入口差异（来源标注、队列注册）SHALL 以参数表达。落库语义（SESSIONS_DB_PATH、append-only 事件流、状态冻结字段）SHALL 不变。)

#### Scenario: 两个自动分析入口共享同一启动实现

- **GIVEN** `screening_analyze` 与 `events_watchlist_analyze` 发起分析
- **WHEN** 各自调用 `begin_analysis`
- **THEN** 落库与会话状态结果 SHALL 与各自原有逐行实现完全一致（行为不变，实现归一）
- **AND** 各入口 SHALL NOT 保留逐行拷贝

#### Scenario: 立即启动入口共享同一启动实现

- **GIVEN** `/api/analyze` fast path、operator 派单、`pool_analysis` 或 `report_trigger` 自动派发发起分析
- **WHEN** 调用 `begin_analysis`
- **THEN** 会话创建、chat、pipeline anchor、clarify→running 与 `session_created` 事件 SHALL 与既有落库语义一致
- **AND** 来源标注 SHALL 通过 `source` 参数写入 `session_created` 事件（缺省不写）

#### Scenario: 任务内出生与系统内部会话豁免

- **GIVEN** `/api/analyze` ReAct 新会话、`/api/chat` 新会话、`outcome/cohort/runner` 实验会话或 `testing_seed` 造数
- **WHEN** 创建会话
- **THEN** 上述路径 MAY 不经 `begin_analysis`（保持既有事件时序 / 落库字段）
- **AND** 其余立即启动分析入口 MUST 经 `begin_analysis`；守卫测试 SHALL 仅对这些白名单（或显式 `# session-lifecycle-exempt:` 标记）放行
