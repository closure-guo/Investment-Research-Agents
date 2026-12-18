# 人工验证报告: refactor-session-lifecycle-owner-completion

**日期**: 2026-12-17
**验证人**: agent（owner 复核待办）
**关联 delta**: `openspec/changes/refactor-session-lifecycle-owner-completion/`
**E2E 门禁**: `tests/e2e/playwright`（默认 stub 套件，隔离端口 8010/5183）
- 全量分片 `--shard=1/3`：54 passed / 1 skipped（日志 `tmp/e2e-session-lifecycle-shard1.log`）
- 全量分片 `--shard=2/3`：28 passed（日志 `tmp/e2e-session-lifecycle-shard2.log`）
- 全量分片 `--shard=3/3`：17 passed / 22 skipped（日志 `tmp/e2e-session-lifecycle-shard3.log`）
- 合计覆盖 122 条用例：99 passed / 23 skipped（`@live` / 视觉采集 / 环境不满足），0 failed
- 补充：`agui-chat.spec.ts` 单跑 2 passed（日志 `tmp/e2e-session-lifecycle-agui-chat.log`）

## 验证结果

| Scenario | E2E 已覆盖？ | 预期行为 | 实际结果 | 通过 |
|---|---|---|---|---|
| 会话创建/立即启动入口统一走 `begin_analysis` | 是（`agui-session-switch-isolation` / `streaming` / `session-switch-resumption` / `smoke`） | 新建分析仍完成落库、事件流与页面渲染；`source` 缺省不写、提供时写入事件 | E2E 全绿；单测 `test_lifecycle.py` 覆盖 `source` 写入/缺省与事件形状 | ✅ |
| 终态流转统一经 `mark_*` | 是（`session-switch-resumption` 停止/切回与 `streaming`） | completed/failed/interrupted 落库、终态事件与重试语义不变 | 相关单测与 E2E 全绿；`lifecycle` 13 项通过 | ✅ |
| 运行期模块禁止直调状态 setter | 否（静态守卫覆盖） | 除白名单/豁免标记外无 `update_session_status` / `update_session_for_clarify` 直调 | 新增 AST 守卫测试 `tests/sessions/test_lifecycle_guard.py` 通过 | ✅ |
| 任务内出生与系统内部会话豁免 | 否（守卫白名单覆盖） | ReAct/quick 任务内 `session_created`、cohort runner、testing_seed 不被误拦 | 守卫测试放行白名单，非白名单直调会失败 | ✅ |
| 接口/管线行为回归 | 是（`tests/test_api_blocked_terminal.py`、`tests/test_pipeline_exception_observability.py`、`tests/nodes/test_holdings_context.py`） | 阻塞终态、管线异常可观测性、持仓上下文不变 | 42 passed | ✅ |

## 自动化验证记录

- 定向回归：`tests/sessions/test_lifecycle.py tests/sessions/test_lifecycle_guard.py` → **13 passed**
- 相关接口/管线回归：`tests/test_api_blocked_terminal.py tests/test_pipeline_exception_observability.py tests/nodes/test_holdings_context.py` → **42 passed**
- 全量 pytest（本分支工作树）：**7879 passed / 15 skipped**；另有 3 failed + 25 errors 均为宿主环境问题（`uv` 缓存目录权限、部署脚本测试缺少 git remote），非本次改动引入
- `ruff check`（改动文件）→ `All checks passed!`
- `mypy`（改动模块）：仅报告既有基线错误（`pipeline_runner.py` / `agent_factory.py` / `agui/endpoint.py` / `report_trigger.py`），未新增本次改动相关类型错误；`lifecycle.py` 无报错

## 异常记录

- 全量 E2E 单次长跑（2 workers 或 1 worker）在本机中段出现前端 dev server 进程退出：表现为后续用例 `ERR_CONNECTION_REFUSED 5183` / worker `code=3221226505`，无断言失败；改以 `--shard=1/3..3/3` 三次独立服务运行后，全部 122 条用例覆盖完成且 0 failed。该现象与 2026-12-07 验证报告的「前端 dev server 中途死亡（环境性）」同族。
- E2E 以隔离端口 `E2E_BACKEND_PORT=8010` / `E2E_FRONTEND_PORT=5183` 运行，未触碰生产 Docker 栈。

## 结论

- [x] 全部通过，可 archive（owner 复核待办）
