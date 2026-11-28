# 055 Docker Desktop 守护进程反复退出（2026-11-19 ~ 11-28 四次，宿主级）

**状态**：模式确认（10 天内 4 次）；单次恢复 playbook 已固化（2026-11-28 实操 ≈5 分钟）；根因未定位；宿主级外部探活看门狗提案待拍板。

## 模式

宿主级 Docker Desktop 引擎整个退出（`docker info` 报 npipe 不存在、`Docker Desktop.exe` 进程不在）→ 容器随之全灭。栈内一切自愈（看门狗、重试、启动补跑）都运行在引擎**之上**，引擎死亡无人拉起 → backend/frontend 全栈失联（`/api/health` 无响应），直至人工拉起 Docker Desktop。

与 047 不同根因：047 是 WSL VM 内存耗尽（容器内 ENOMEM、引擎仍在）；本模式是引擎本体消失，无 ENOMEM/swap 迹象。

## 时间线（4 次）

| 日期 | 发现 | 影响 | 恢复 |
|---|---|---|---|
| 11-19 | 次日凌晨 | 整夜宕机，31 个日批 run 全漏 | 11-20 05:20 手动链补跑全收口（cohort 10/10、brief ok） |
| 11-25 | 白天 | 全天宕机 | 手动链 31/31 ok（22:36）；客户端超时须 ≥ 作业时长 |
| 11-27 | 当日三次 | 日批断供 | 补跑收口；确认 catchup 白名单只自动补前 3（snapshot/regime/screening） |
| 11-28 19:4x | 会话内 `docker compose exec` 失败 | 周六晚宕机；死亡时点未知，无 running 会话/作业、无批需补 | 引擎 ~20s 起来 → `compose up -d` → `/api/health` 200；全程 ≈5 分钟 |

## 判别

- `curl /api/health` 失败 **且** `docker info` 失败（npipe 不存在）→ 守护进程死亡（本模式）；
- `docker info` 正常而容器异常 → 容器级故障（走 047/053 家族排查）；
- 引擎在而 distro 不可用 → 051 家族（EIO/磁盘）。

## 恢复 playbook（11-28 实操版）

1. `tasklist` 确认 Docker Desktop 未运行 → 启动 `C:\Program Files\Docker\Docker\Docker Desktop.exe`；
2. 轮询 `docker info` 至引擎就绪（实测 ~20s）；
3. `docker compose up -d`（backend healthcheck 通过后 frontend 随起）；
4. `GET /api/health` 200 + `GET /api/sessions` 无 running + `GET /api/v1/ops/jobs` 无 running；
5. 若发生在交易日批窗口：按 11-25/11-27 配方核对缺哪些批——启动补跑只自动补白名单前 3，其余走 `POST /jobs/{id}/run` 手动链（客户端超时 ≥ 作业时长：daily_marking 26min / cohort 2h38m）；`job_runs` 直调不落行属正常。

## 缺口与建议（待拍板）

- **检测缺口**：无常驻外部探活。11-19 整夜、11-25 全天两次都是数小时后人工发现；栈内 watchdog 对引擎死亡天然失明。
- **建议**：宿主计划任务级看门狗——每 5 分钟探 `/api/health`，连续失败 → 拉起 Docker Desktop + `compose up -d` + 通知；实施需先确认不与手动恢复/维护窗口互踩（如维护静默开关）。
- 复盘 11-19/11-25/11-27 三次是否同为引擎退出（vs 容器退出），决定看门狗形态。

## 关联

- 047（WSL ENOMEM，不同根因）、053（9p SQLite，容器级）；
- 运维记忆：docker-outage-recovery-20261119 / 20261125 / 20261127；
- 交易日批窗口红线（AGENTS.md）：重启前后端前查 running 会话与作业。

## 修订记录

### 2026-11-29：宿主级看门狗已实施（owner 授权「你自己决策」）

- **实现**：`scripts/stack_watchdog.py`（纯 stdlib 决策 + I/O，真值表钉死于
  `tests/test_stack_watchdog.py`，CI ubuntu 可跑）+ 无窗口执行壳
  `scripts/FinanceAgentStackWatchdog.cs` + 注册脚本
  `scripts/register-stack-watchdog-task.ps1`（每 5 分钟 + 登录触发，幂等可卸载）。
- **决策状态机**：探活 `/api/health` → 连续 ≥2 次失败确认 → 引擎不在拉 Docker
  Desktop；引擎在 → `compose up -d` →（冷却 8 分钟后仍失败）`restart backend`
  → 交替重试有界。所有动作 8 分钟冷却。
- **红线对齐**：只探 HTTP 与 docker CLI（MUST NOT 直接读 SQLite，WAL 红线）；
  只在 API 不可达时动作（不存在「杀掉运行中分析」路径）；维护静默开关
  `tmp/stack_watchdog.maintenance`（存在即零动作并清零计数）；`--dry-run` 演练模式。
- **通知**：v1 仅状态文件 `data/stack_watchdog/probe.json` + 日志（仓库无 webhook
  基建）；接入通知渠道另立项。
- **当日实录**：注册当天夜间即发生第 5 次引擎退出，由看门狗实弹完成首次自愈
  （见本文末尾验证记录）。
