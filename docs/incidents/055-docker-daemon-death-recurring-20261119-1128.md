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

### 2026-11-29（续）：看门狗实弹验证——第 5 次宕机全程自愈，另挖出两个新根因

owner 授权自决（「你自己决策」）→ 宿主级看门狗当日立项当日上线（PR #642/#645/#646），
注册当晚即遇**第 5 次引擎退出**，全程实弹：

**自愈时间线（节拍 5 分钟，Start-ScheduledTask 手动触发仅用于加速验证）**

| 时刻 | 节拍 | 动作 |
|---|---|---|
| 夜间 | — | 第 5 次引擎退出（发现时全栈灭、DD 进程不在） |
| 08:17:59 | tick1 | failures=1 → none（失败确认） |
| 08:18:38 | tick2 | failures=2 → **start_engine** → DD 进程被拉起 |
| 08:18~08:31 | — | **根因 A：DD 卡启动**——前端进程在、com.docker.backend 不起，卡 ~13 分钟 |
| 08:46:40 | tick | 失败数达阈值 → **restart_docker_desktop**（taskkill 全部 DD + os.startfile 重拉，PR #646）→ 引擎 ~15s 就绪 |
| 08:5x~09:1x | tick | 引擎在 → **compose_up** → backend healthy + frontend started |
| 09:21:47 | tick | **api_ok=True failures=0 action=none status=200 —— 闭环** |

**根因 A（DD 卡启动）**：DD 前端进程在但 backend 起不来（host 日志无新 backend 行），
Popen 分离启动有概率触发；os.startfile（ShellExecute open）路径人工恢复成功 →
启动方式换 startfile + force-kill 升级梯队（PR #646）。

**根因 B（受限 token，#564 家族新证词）**：注册初版选了仓内 venv python → 其
docker CLI 子进程连 npipe **permission denied** → probe_engine 恒 False（引擎明明
在）→ 状态机永远走不到 compose_up。同参数仓库外 python rc=0 判别；修复=注册 python
门禁（候选逐个跑 docker 探针，venv 排最后；PR #646 同批）。

**运维事实（新）**：

- 引擎恢复后 infra 容器随 restart 策略自动回来，**backend/frontend 不会**
  （Exited 137/0 挂着）→ `compose up -d` 是必要自愈动作；
- 计划任务 NextRun 会卡在过去不触发（本轮 08:18→08:36 漏 3 拍）→ 重注册
  （-Force 重置 Once 触发器）即恢复；`StartWhenAvailable` 未加，后续可加；
- 主检出被并行会话切分支时，看门狗用 LOCALAPPDATA 拷贝 + 显式 --repo-root
  不受影响（PR #645）。

**遗留**：通知渠道仍缺（v1 仅 probe.json + 日志）；backend/frontend 容器 restart
策略是否应改为与 infra 一致（引擎恢复即自启）待评估——能省掉 compose_up 一拍。
