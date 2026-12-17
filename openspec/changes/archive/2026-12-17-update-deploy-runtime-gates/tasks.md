# Tasks: update-deploy-runtime-gates

## 1. deploy 门禁（TDD：先写失败测试）
- [x] 1.1 `tests/test_deploy_script.py`：新增 `TestCheckRunningJobs`（4 例）、`TestCheckBlackoutWindow`（6 例）、`TestJobsAndWindowGates`（4 例，含 deploy 集成拒绝/放行/不可达）并扩展 `FakeStack` 注入面（`fetch_jobs` / `now` / `trade_calendar`）——先跑确认红（ImportError）
- [x] 1.2 `scripts/deploy.py`：`check_running_jobs` / `check_blackout_window` / `is_trading_day` + `fetch_jobs` / `now_beijing` / `default_trade_calendar`；`deploy()` 在 ① 会话门禁后接入 ①b 作业门禁与 ①c 交易日禁区（命中即 `EXIT_REFUSED`，零变更）
- [x] 1.3 回归：`tests/test_deploy_script.py` 全量 66 passed（含既有 36 例零改动语义）

## 2. 指令文件校准（同一 PR）
- [x] 2.1 AGENTS.md：会话启动改为按任务类型的指针（只读/问答不再强制读 SOP）；常用命令指向 `scripts/deploy.py`；两条重启红线合并为 deploy.py 门禁指针；删除与 SOP §2 重复的「交互类变更判别」段；新增「工具使用：先 Read 再 Edit」
- [x] 2.2 docs/project-workflow.md：E2E 路径 `e2e/` → `tests/e2e/playwright/`（含门禁命令、报告路径、spec 路径）；技能名去 `superpowers:` 前缀；§5.6 换真实目录树 + 15 个 config 分工表

## 3. 验证
- [x] 3.1 `openspec validate update-deploy-runtime-gates --strict` 通过
- [x] 3.2 PR 上 CI 绿（证据：PR #665，run 50071632023 lint-and-test pass 12m58s，run 50071631907 stub pass 18m48s）
- [x] 3.3 验证报告落 `tests/validation/2026-12-17-sop-deploy-gates-validation.md`
