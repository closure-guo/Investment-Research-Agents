# Delta for session-streaming

## MODIFIED Requirements

### Requirement: 会话状态流转单一 owner

全仓运行期模块（含 `api`、`pipeline_runner`、`agent_factory`、`agui/endpoint`）的会话状态流转（clarifying→running→completed/failed/interrupted）SHALL 经统一生命周期模块（`sessions/lifecycle`）的 `mark_running / mark_complete / mark_failed / mark_interrupted / update_clarify` 执行。除 `session_store` 与 `sessions/lifecycle` 外，任何模块 SHALL NOT 直接调用 `update_session_status` / `update_session_for_clarify` 状态 setter 手写 transition；只读状态查询（`stream_registry` 的订阅恢复读语义等）不受限。系统内部造数会话（`testing_seed`）与 `outcome/cohort/runner` 系统实验会话的建会话不在本 owner 范围。流转产生的事件（`session_created` / 终态事件）与既有发布语义 SHALL 保持不变；终态事件优先送达契约（本文件既有 Requirement）不变。前端消费的事件流 SHALL 零变化。

(Previously: 会话状态流转（clarifying→running→completed/failed/interrupted）SHALL 经统一生命周期模块（`sessions/lifecycle`）执行；api/pipeline 层 SHALL NOT 直接调用 session_store 的状态 setter 手写 transition（读取状态做订阅恢复语义的 stream_registry 除外）。流转产生的事件（session_created / 终态事件）与既有发布语义 SHALL 保持不变；终态事件优先送达契约（本文件既有 Requirement）不变。前端消费的事件流 SHALL 零变化。)

#### Scenario: 分析启动一段式

- **GIVEN** 任一立即启动分析入口（`/api/analyze` fast path、`screening_analyze`、`events_watchlist_analyze`、`pool_analysis`/`report_trigger` 自动派发、operator 派单）
- **WHEN** 发起新分析
- **THEN** 会话创建、chat 落库、pipeline anchor、clarify→running 与 `session_created` 事件 SHALL 由 `begin_analysis` 一次调用完成
- **AND** 上述入口的启动序列 SHALL 无逐行重复实现

#### Scenario: 终态流转统一入口

- **GIVEN** 分析管线到达任一终态（completed/failed/interrupted）
- **WHEN** 状态流转
- **THEN** SHALL 经 `mark_complete / mark_failed / mark_interrupted` 执行
- **AND** 落库、终态事件写入与既有重试语义不变

#### Scenario: 运行期状态 setter 不得直调

- **GIVEN** `src/finance_agent` 下除 `session_store.py` 与 `sessions/lifecycle.py` 外的任意运行期模块
- **WHEN** 代码执行状态流转
- **THEN** SHALL 经 `sessions/lifecycle` 的统一入口执行
- **AND** 静态守卫测试 SHALL 断言该范围内不存在 `update_session_status` / `update_session_for_clarify` 的直调或引用
