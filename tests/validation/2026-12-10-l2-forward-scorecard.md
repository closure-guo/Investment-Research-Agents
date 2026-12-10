# 人工验证报告：L2 前向记账（add-l2-forward-scorecard）

- 日期：2026-12-10
- 变更：`openspec/changes/add-l2-forward-scorecard`（stock-screening ADDED ×3）
- 范围：全量打分分布持久化、日频前向记账作业（17:20）、只读 API、`/screening` 面板
- 结论：**实施级验证通过，已部署**；读数验收（≥5 交易日真实记账）待数据积累后再核

## 1. 代码与测试证据

| 项 | 结果 |
|---|---|
| 后端定向套件（`tests/screening` + `tests/data/test_snapshot_close_qfq_map.py` + `tests/outcome/test_ops_jobs.py` + `tests/outcome/test_scheduler.py` + `tests/test_api_screening.py`） | 476 passed |
| 后端 `tests/outcome` 全量 | 1015 passed, 2 skipped |
| 前端 vitest 全量 | 996 passed（111 文件） |
| 前端 `npm run build`（tsc -b + vite build） | 通过 |
| mypy（forward / forward_job / snapshot / store） | Success: no issues in 4 files |
| ruff check / format --check（改动文件） | 全绿 |
| `openspec validate add-l2-forward-scorecard --strict` | 通过 |

新增测试覆盖（26 个后端新用例 + 5 个前端用例 + 3 个 E2E）：

- 分布：与 `l2_candidates` 同事务原子替换；坏值（空 symbol/重复/NaN/rank=0）整批不落且旧行不动；档位隔离；降级批次不写分布；同日重跑无幽灵行。
- 记账纯函数：Top>全市场>底部、RankIC≈1、十分位单调；t+h 未到期跳过并计 pending；缺收益标的从分组剔除（Top-100 中 3 只缺 → 97 只均值，不补 0、不顺延补位）；随机基线同键逐位一致；样本 <30 / <5 桶 → null。
- 作业：2 日×1 档 → 2 行、pending=4；21 日窗口 as_of=第 20 日 → 仅 h=1/5、pending=1；两档各 1 行；空库 noop；快照缺失 pending=3 且零行；注册表 5 处一致（JOB_IDS/LABELS/FUNCS/SCHEDULES/scheduler add_job）。
- API：空态 insufficient；6 行汇总（Top−随机 3.5%、t 有限、胜率 100%）；horizon/pool 过滤；days 取最近 N 行；horizon=2 / pool=foo → 422。
- E2E 面板：空态 / 6 日有数据（汇总+曲线+5 脚注）/ 3 日样本不足。

## 2. E2E 门禁（逐文件独立运行，默认 config）

本机 CI 对齐跑法：停 `backend`/`frontend` 容器腾 8000/5173、`CI=1` 防复用、默认 config；eval-ops 走专属 config（8005/5178，重跑前删 `data/test-e2e-eval-ops.db*`）。

- `screening-page.spec.ts`：**14 passed**（含新增 3 例；0 retry）
- `daily-ops.spec.ts`：**6 passed**（含 17:20 排程位次与 34 项计数更新）
- `eval-ops-console.spec.ts`（专属 config）：**5 passed**（JOB_IDS 33→34）

**并发口径披露**：两个默认套件文件合并跑会互踩（`screening-page` beforeEach reset 共享 screening 测试库，`daily-ops` 的批次历史 seed 同库）。2026-12-10 实测合并跑首例 flaky + serial 后续跳过，各自单独跑全绿。此为既有共享测试库特性（非本次引入），已记入 design「Implementation Note」；门禁按逐文件独立运行记录。

## 3. 部署与手动实跑

- 前置：`GET /api/sessions` 零 running；`GET /api/v1/ops/jobs` 零 running；时间 09:3x，避开 15:30–17:10 / 17:55–20:45 窗口。
- 停/起容器：`docker compose stop backend frontend` → E2E → `docker compose start backend frontend`（src/frontend 均为 bind mount + 热重载，无需 `--build`）。
- `GET /api/health`：全库 ok。
- `GET /api/screening/forward-scorecard`：200，`series=[]`、`insufficient=true`、5 条 caveats（空态符合预期——分布表当日尚未写入）。
- `GET /api/v1/ops/jobs`：`l2_forward_scorecard_daily` 已注册（label「L2 前向记账」，schedule mon-fri 17:20 Asia/Shanghai，`next_fire_time=2026-12-10T17:20:00+08:00`，`scheduler_running=true`）。
- 手动 run：`POST /api/v1/ops/jobs/l2_forward_scorecard_daily/run` → run_id 1282，status=ok，summary `{distribution_dates:0, dates_written:0, rows_written:0, pending:0}`（零分布期 noop，符合设计）。

## 4. 口径核对（与 spec / 面板脚注逐条）

- 入场 t 收盘、出场 t+h 收盘、`close_qfq` 前复权、等权、不计成本。
- 缺失/停牌/退市无前向收盘 → 从对应分组剔除，不补 0；Top-100/底部 100 先按 rank 切片再剔除，不顺延补位。
- 随机 100：`default_rng([20261209, 去横线日期, 0/1])`，同 `(trade_date,pool)` 重跑逐位一致。
- 全市场 = 该日分布全集（非 L1 全集）；RankIC = 综合分秩 × 收益秩 Pearson（<30 → null）；十分位 qcut(10, drop)，<5 桶 → null。
- T+h 未到期跳过、不插值；25 个交易日滚动回补。

## 5. 回补结论（修正设计假设）

设计原设想「用存量 36 日分布回补一部分 T+20」**不可行**：历史库只有 `l2_candidates`（Top-200），从未保存全量打分分布，deciles 与 RankIC 无法重建。记账起点 = 本次上线后首个有分布的交易日（2026-12-10）。

- T+1 首行预计：2026-12-11 17:20 后（前提：12-10 15:40 选股批次成功且 12-11 快照可得）。
- T+5 首行预计：2026-12-17；T+20 首行预计：约 2027-01-08。
- ≥5 个交易日真实读数（含面板序列与 T+1 汇总）待届时补验并勾选 tasks.md 末项。

## 6. 遗留与后续

- [ ] 上线后 ≥5 交易日：面板序列 + 记账行口径抽验（分布行数 = 当日 L1 通过数；Top/随机/全市场与快照收盘抽样复算）。
- [ ] delta 归档（tasks 全勾后）：`openspec` sync + archive。
- [ ] （可选，另立 change）daily-ops E2E 批次造数迁独立库，解除与 screening-page 的共享库并发冲突。
