# Proposal: update-deploy-runtime-gates

## Why

- 仓库红线（issue #455）要求重建/重启前除查 `GET /api/sessions` 无 `running` 会话外，还要查 `GET /api/v1/ops/jobs` 无 `running` 作业、并避开交易日 15:30–17:10 与 17:55–20:45 两个窗口（2026-10-21~23 连发三例：进程内日批被杀 + 僵尸 running 行无人接管）。
- 但 `scripts/deploy.py` 的安全前置检查只有 ① running 会话门禁：`running` 作业与交易日禁区只存在于 AGENTS.md 红线文字里，靠执行者手工核对；且 AGENTS.md 的「常用命令」列的是裸 `docker compose up -d --build`，根本没指向该脚本（全仓库无一处引用 `deploy.py`）。
- 结果：门禁形同虚设——红线写了两处事故，脚本只拦了第一处。

## What Changes

- `scripts/deploy.py` 新增两条只读前置门禁（与 ① running 会话门禁同级，命中即 `EXIT_REFUSED`、零变更）：
  - ①b **running 作业门禁**：`GET /api/v1/ops/jobs` 的 `jobs[].last_run` / `history` 出现 `status == "running"` → 中止；接口不可达视为栈已停（同 ① 口径），在日志注明。
  - ①c **交易日重启禁区**：Asia/Shanghai 时间落在 `[15:30, 17:10)` 或 `[17:55, 20:45)` 且当日为交易日 → 中止。交易日按快照 meta `trade_calendar`（`load_trade_calendar_days`）判，日历缺覆盖时回退工作日判定。
- 两个新门禁的纯函数 `check_running_jobs(payload)` / `check_blackout_window(now, calendar)` 可注入 fake（`fetch_jobs` / `now` / `trade_calendar`）便于单测。
- AGENTS.md：常用命令改为指向 `scripts/deploy.py`（`--dry-run` 先跑）；两条重启红线合并为一条（门禁已内置，不再靠手工查）。

非目标（Out of scope）：

- 不改 deploy.py 的拉取/探针/重启主流程与 `--dry-run` / `--stash` 语义。
- 不给禁区加密钥开关（`--force`）；偶然绕过场景走人工操作。
- 不改窗口边界（15:30–17:10 / 17:55–20:45 为红线原文）。

## Capabilities

### Modified Capabilities
- `deploy`：修改需求「安全前置检查」——补 ①b running 作业门禁与 ①c 交易日重启禁区。

## Impact

- **仓库**：`scripts/deploy.py`、`tests/test_deploy_script.py`、`AGENTS.md`、`docs/project-workflow.md`（E2E 路径/配置表，同一 PR 的文档校准）
- **测试**：新增 13 例单测（`TestCheckRunningJobs` / `TestCheckBlackoutWindow` / `TestJobsAndWindowGates`）+ FakeStack 注入面扩 3 个参数
- **依赖**：无新增（`zoneinfo` 标准库）
