# 验证报告: update-deploy-runtime-gates + SOP/AGENTS 校准（sop-deploy-gates）

**日期**: 2026-12-17
**验证人**: agent（待 owner 核读）
**关联 delta**: `openspec/changes/update-deploy-runtime-gates/`
**关联 issue**: #455（交易日重启禁区红线）；#564（本机 msys 毒化环境注记）

## 改动范围

- `scripts/deploy.py`：新增 ①b `running` 作业门禁（`GET /api/v1/ops/jobs` 的 `jobs[].last_run` / `history` 出现 `running` → 中止）与 ①c 交易日重启禁区（Asia/Shanghai `[15:30,17:10)` / `[17:55,20:45)`；交易日按快照 meta `trade_calendar` 判，日历缺覆盖回退工作日）。两条门禁与 ① 会话门禁同级：命中即 `EXIT_REFUSED`、零变更。
- `tests/test_deploy_script.py`：+13 例（`TestCheckRunningJobs` ×4、`TestCheckBlackoutWindow` ×6、`TestJobsAndWindowGates` ×4 含集成拒绝/放行/不可达）；`FakeStack` 注入面 + `fetch_jobs` / `now` / `trade_calendar`（默认时钟设周六上午 → 既有 36 例语义不变）。先红后绿：实现前新增用例因 `ImportError` 失败。
- `AGENTS.md` / `docs/project-workflow.md`（同 PR 文档校准）：会话启动改为按任务类型的指针；常用命令指向 `scripts/deploy.py`；两条重启红线合并为 deploy.py 门禁指针；删重复的「交互类变更判别」段；新增「工具使用：先 Read 再 Edit」；E2E 路径 `e2e/` → `tests/e2e/playwright/`、技能名去 `superpowers:` 前缀、§5.6 换真实目录树 + 15 个 config 分工表。

## 验证结果

| 检查 | 结果 |
|---|---|
| `openspec validate update-deploy-runtime-gates --strict` | ✅ valid |
| `pytest tests/test_deploy_script.py`（66 例） | ✅ 66 passed（44–47s） |
| `uv run ruff check src/ tests/` | ✅ All checks passed |
| `ruff format --check` 两改动 py 文件 | ✅ |
| 既有测试改动 | 0 行删除（纯追加 139 行） |

## 环境注记

- 本机 `uv run pytest` 跑含 git 子进程的用例会撞 #564（msys 毒化：`.venv` 的 python.exe 在仓库树内 → git 的 `sh.exe` 被杀，`NtCreateDirectoryObject … 0xC0000022`）。用仓库外解释器 + `PYTHONPATH` 指向 `.venv/Lib/site-packages;src` 跑即全绿；CI（ubuntu）不受影响。
- 本机若 8000/5173 被生产容器占用，E2E 默认 config 会复用生产栈——见 `docs/project-workflow.md` §5.6 config 分工表。

## 结论

- [x] 验证通过（PR CI 绿后回填任务勾选）
