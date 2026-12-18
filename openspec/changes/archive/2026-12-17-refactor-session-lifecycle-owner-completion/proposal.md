# Proposal: refactor-session-lifecycle-owner-completion

## Why

`refactor-session-lifecycle-owner`（C5）建立了 `sessions/lifecycle`，但它只是浅透传：`events_watchlist_analyze`、`/api/analyze` fast path、operator 派单与 `pool_analysis` / `report_trigger` 仍各写一遍启动序列，`pipeline_runner`、`agent_factory`、`agui/endpoint` 仍直接调用 `session_store.update_session_status`，「状态流转唯一 owner」尚未成立。`/api/analyze` ReAct 与 `/api/chat` 的任务内 `session_created` 发布带 `afterSeq` 时序约束，`outcome/cohort` 实验会话与 `testing_seed` 造数属于系统内部路径，需要显式豁免边界。

## What Changes

- `sessions/lifecycle.begin_analysis` 增加可选 `source` 参数（提供时写入 `session_created` 事件；事件形状与落库语义不变）
- 所有立即启动分析入口（`/api/analyze` fast path、`screening_analyze`、`events_watchlist_analyze`、`pool_analysis`/`report_trigger` 自动派发、operator 派单）收编到 `begin_analysis`；删除 `pool_analysis.create_analysis_session` 与 `_start_fast_path_pipeline` 的启动前奏
- `pipeline_runner`、`agent_factory`、`agui/endpoint` 的状态流转统一改经 `lifecycle.mark_*`
- 删除 `_run_graph_streaming` 的 `session_id=None` 隐式建会话分支，`session_id` 改为必填
- 显式豁免：`/api/analyze` ReAct 与 `/api/chat` 的任务内 `session_created` 出生（事件时序保持现状）、`outcome/cohort/runner` 系统实验会话、`testing_seed` 造数；新增静态守卫测试禁止白名单外直调状态 setter 或分析会话 `create_session`
- 新增 `source` 参数、入口收编、状态 setter 收编与守卫测试

## Capabilities

- **Modified Capabilities**:
  - `session-streaming`：状态流转单一 owner 覆盖全仓运行期模块，禁止白名单外直调状态 setter
  - `session-persistence`：分析启动流程单一实现覆盖所有立即启动入口并以参数表达入口差异，明确任务内出生与系统内部会话豁免

## Impact

- `src/finance_agent/sessions/lifecycle.py`
- `src/finance_agent/api.py`
- `src/finance_agent/screening/pool_analysis.py`
- `src/finance_agent/screening/report_trigger.py`
- `src/finance_agent/pipeline_runner.py`
- `src/finance_agent/agent_factory.py`
- `src/finance_agent/agui/endpoint.py`
- 相关单测：`tests/sessions/test_lifecycle.py`、新增 `tests/sessions/test_lifecycle_guard.py`、依赖 `_run_graph_streaming` 隐式建会话的测试
- **交互类变更判别**：涉及会话状态流转 → 走 §3 完整管线（含 E2E 门禁 + 人工验证报告）
