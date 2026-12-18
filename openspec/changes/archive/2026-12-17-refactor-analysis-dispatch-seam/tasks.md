# Tasks: refactor-analysis-dispatch-seam

- [x] 新增 `screening/dispatch`：`DispatchOutcome` / `DispatchCandidate` / `DispatchResult` / `DispatchLedger` / `dispatch_candidate`
- [x] 池/研报两套 `DispatchLedger` adapter 与既有跳过策略/upsert/COALESCE 保持
- [x] `pool_analysis` 与 `report_trigger` 改走单候选 primitive；建会话走 `lifecycle.begin_analysis`
- [x] 池运行行存储/对账与 daily_brief 读投影归 `dispatch`（旧 import 面兼容）
- [x] 超时/宽限桥接归 `dispatch.run_dispatch_on_loop`；`api` 保留薄包装
- [x] 研报触发新增 `REPORT_TRIGGER_DISPATCH_GRACE_SECONDS`（默认 120s）与 `timeout_partial` 回退
- [x] 新增测试 + 相关回归通过 + `ruff check`
- [x] `openspec validate refactor-analysis-dispatch-seam --strict` 通过并 sync + archive
