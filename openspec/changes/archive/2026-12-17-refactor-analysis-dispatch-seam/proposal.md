# Proposal: refactor-analysis-dispatch-seam

## Why

精选池自动分析与研报触发关联分析各自实现了一遍「幂等判定 → 建会话 → 落派发台账 → 调 enqueue → 失败留痕」；两份实现容易漂移，并且研报触发缺少池分析已有的交付超时/宽限窗口语义（长批次交付超时会被误报为失败或丢失真实摘要）。

## What Changes

- 新增 `screening/dispatch`：单候选派发 primitive `dispatch_candidate`（返回类型化 `DispatchOutcome`：`queued` / `skipped` / `session_failed` / `dispatch_failed`）与 `DispatchLedger` adapter 协议；池分析（`pool_analysis_runs`）与研报触发（`report_analysis_runs`）各一套 adapter，各自保留既有跳过策略与 upsert/COALESCE 口径。
- 建会话统一经 `lifecycle.begin_analysis`；`enqueue` 仍以 callable 注入；池运行行存储/对账与 daily_brief 读投影（`queued`→`enqueued`）归新模块。
- 调度线程到主事件循环的超时/宽限桥接归 `dispatch.run_dispatch_on_loop`；`api` 的池/研报触发入口保留薄包装。
- 行为修复：研报触发新增 `timeout` 之后的宽限窗口（`grace` / `REPORT_TRIGGER_DISPATCH_GRACE_SECONDS`，默认 120s）；仍取不到摘要时回退为当日 `report_analysis_runs` 快照并返回 `timeout_partial`，不再把交付超时丢成异常/空结果。

## Capabilities

- **Modified Capabilities**:
  - `stock-screening`：池分析派发交付超时与宽限窗口、本池快照披露
  - `report-triggered-analysis`：研报触发派发交付超时与宽限窗口、当日触发表快照披露

## Impact

- `src/finance_agent/screening/dispatch.py`（新增）
- `src/finance_agent/screening/pool_analysis.py`
- `src/finance_agent/screening/report_trigger.py`
- `src/finance_agent/api.py`
- `src/finance_agent/outcome/daily_brief.py`
- 测试：`tests/screening/test_dispatch.py`（新增）与既有池/研报/日报回归
