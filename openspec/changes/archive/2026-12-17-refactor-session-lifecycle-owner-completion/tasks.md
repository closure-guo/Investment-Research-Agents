# Tasks: refactor-session-lifecycle-owner-completion

- [x] `begin_analysis` 增加可选 `source` 参数并写入 `session_created` 事件（缺省不写），单测先红后绿
- [x] 立即启动入口收编：`events_watchlist_analyze`、`pool_analysis`/`report_trigger`、`/api/analyze` fast path、operator 派单改走 `begin_analysis`；删除 `create_analysis_session` 与 `_start_fast_path_pipeline` 启动前奏
- [x] 状态流转收编：`pipeline_runner`、`agent_factory`、`agui/endpoint` 的直调 `session_store.update_session_status` 改经 `lifecycle.mark_*`
- [x] 删除 `_run_graph_streaming` 的 `session_id=None` 隐式建会话分支并改 `session_id` 必填；更新依赖测试
- [x] 新增 AST 守卫测试：禁止白名单外 `update_session_status` / `update_session_for_clarify` / 分析会话 `create_session` 直调，白名单含 `# session-lifecycle-exempt:` 标记
- [x] 全量 `pytest` + `ruff check` + `mypy` 通过（全量 pytest 仅余宿主环境性失败：uv cache 权限 / 无 git remote；本改动相关定向 13+42 全绿；ruff 通过；mypy 无新增）
- [x] E2E 门禁通过（交互类变更；隔离端口全量分片 99 passed / 23 skipped / 0 failed，日志见 `tmp/e2e-session-lifecycle-shard*.log`）
- [x] 人工验证报告落 `tests/validation/`（`2026-12-17-refactor-session-lifecycle-owner-completion-validation.md`）
- [x] `openspec validate refactor-session-lifecycle-owner-completion --strict` 通过并 sync + archive
