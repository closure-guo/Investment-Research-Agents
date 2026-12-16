# fix-analysis-pipeline-gaps 实现验证报告

**日期**: 2026-12-16
**分支 / worktree**: `fix/analysis-pipeline-gaps`（`D:\WorkSpace\finance_analysis_agent\.worktrees\fix-analysis-pipeline-gaps`）
**范围**: `openspec/changes/fix-analysis-pipeline-gaps/`（P0 尺子与记账 → P1 止血 → P2 决策质量 → 取证工具 → P3 价位校验 + 前端）

## 1. 提交清单（worktree 本地，未 push / 未部署）

| commit | 内容 |
|---|---|
| `8804fd7e` | docs(openspec): add fix-analysis-pipeline-gaps delta |
| `296a103c` | track-record 政策段登记与按段过滤（1.x） |
| `b4eaddd7` | track-record 零持仓 superseded 单列终态 `not_held`（2.x 后端） |
| `bcc2b058` | track-record supersede 结算行情新鲜度门（3.x） |
| `1e560d06` | track-record 回避依据分桶 `avoidance_basis` + 分析轨道 `analysis_track`（4.x/5.x） |
| `3bbfba35` | 切片数据源（申万一级/冻结市值）+ 置信度宽度诊断 + 信号强度门（6.x/7.x） |
| `ab8460b1` | 池内重分析节流（8.x） |
| `c8d3c5fa` | 增量事实申报否定语境排除 + 可核验性记账（9.x） |
| `2d034d73` | `position_size` 缺口并入重试 + FM 审批结论记账（10.x/11.x） |
| `69f9ad5a` | 数据缺口申诉账本 + 池分析裁决前向记账（12.x/13.x） |
| `61a6cf16` | 价位校验量纲归类补比率阈值与百分点变体（14.x） |
| `5561bd20` | 0.x 取证三件 + `docs/evals/metrics.md` §1.26–1.28 口径登记 |
| `fc953d08` | 前端：政策段/轨道筛选、回避依据分桶、未及持仓标签、切片覆盖披露、校准宽度加注、FM 分布与裁决前向卡（1.8/2.5/4.6/5.4/6.5/7.4/11.4/13.4） |

## 2. 自动化验证

### 2.1 后端 pytest（全量分块执行）

全量单进程运行超过命令 10 分钟上限，按目录/文件名分 4 块跑完（同一工作树代码）：

| 块 | 范围 | 结果 |
|---|---|---|
| A | `tests/agui api data e2e evals events execution export` | 2324 passed / 11 skipped（修复 3 处 `test_pilot_runner.py` 合成 buy 决策缺 `position_size` 夹具后） |
| B | `tests/factors llm llm_contracts memory metrics models nodes outcome regression` | 3278 passed / 3 skipped |
| C1 | `tests/screening scripts sessions track_record test_[a-m]*.py` | 1675 passed / 2 skipped（`refresh_eval_index` 索引陈旧 1 例 → 运行 `scripts/refresh_eval_index.py` 刷新后复测通过） |
| C2 | `tests/test_[n-z]*.py` | 823 passed |

合计 **8100 passed / 16 skipped / 0 failed**。新增测试覆盖 0.x–14.x 全部行为要求（含 19 个新测试文件与既有测试更新）。

### 2.2 前端

- `tsc --noEmit`：exit 0
- `vitest run`：**113 个测试文件 / 1002 tests passed**（含新增 `FmReviewCard`、`PoolVerdictForwardCard` 测试）
- 全量前端测试通过后，未做浏览器人工验证（见 §3）

### 2.3 静态检查

- `ruff check`（全仓含 scripts）：**All checks passed!**（顺带修复 2 处存量：`scripts/replay_negative_ev_veto.py` S310 注释放行位置与格式、`tests/evals/causal_ablation/test_pilot_runner.py` 测试夹具、`tests/outcome/test_track_record_stage_c.py` 格式）
- `ruff format --check`：**1056 files already formatted**
- `mypy`（`files=["src"]`）：**65 errors / 25 files，均为分支前既有债务**（如 `state.py` 重复 TypedDict key、`api.py` 既有类型告警），本分支改动行无新增 mypy 错误。**15.1 的 mypy 全绿未满足**，需另行立项清理存量。
- `openspec validate fix-analysis-pipeline-gaps --strict`：**valid**

### 2.4 E2E 门禁（15.2）

按各 suite 头部注明的隔离 config 实跑（当前宿主机生产栈占用 8000/5173，避开生产端口对）：

| suite / config | 范围 | 结果 |
|---|---|---|
| `playwright.track-record.config.ts`（8004/5177） | `track-record-*.spec.ts` + `strategy-scorecard.spec.ts` + `paper-broker.spec.ts` | **24 passed**（2.2m） |
| `playwright.isolated.config.ts`（8001/5174） | `daily-ops` / `ops-missed-badge` / `screening-page` / `settings-screening-rules` | **27 passed**（2.2m） |
| `playwright.eval-ops.config.ts`（8005/5178） | `eval-ops-console.spec.ts` | **5 passed**（1.2m） |

> 说明：先用 `playwright.config.ts` 默认并行 config 跑 daily-ops/screening 混跑时失败 4 例（共享测试后端 `ops.now` 冻结被另一 spec afterAll 清除的时钟竞态 + 1 例浏览器 worker 崩溃 + 设置页超时），非本 delta 代码回归；按 spec 头部指定的隔离 config 单 worker 复跑全绿。默认并行套件内的跨文件时钟竞态为既有测试基础设施抖动，未在本分支改动。
> 相关 spec 无校准页/新卡片专属 E2E 用例；新 UI（epoch 选择器、回避依据分桶、FM 分布卡、裁决前向卡等）由前端 vitest 单测覆盖，浏览器交互层本节仅验证既有相关 spec 不回归。

### 2.5 取证与口径登记产物

- `tests/validation/price-check-fp-202612.md`：603390（12-08）/605162（12-09）价位校验误报复现与归类修复
- `tests/validation/avoidance-basis-bucketing-202612.md`：回避依据机器初筛（n=322）与 8 值枚举依据
- `tests/validation/policy-cutover-check-202612.md`：政策切换点核对（11-23 观测切点，回答 G7/G9）
- `docs/evals/metrics.md` §1.26（市值分桶/行业数据源）、§1.27（裁决前向收益口径 + G1 判据）、§1.28（置信度宽度诊断与信号强度门口径）

### 2.6 日批接入补充

实现收口时发现 13.3 的裁决前向补算函数（`run_pool_verdict_forward`）未接入日批：已接入 `run_l2_forward_scorecard`（与 L2 前向记账同一 17:20 日批任务，无分布日也执行补算，幂等，摘要新增 `verdict_rows_updated`），新增集成测试 `test_l2_forward_job_backfills_verdict_forward`。

## 3. 未执行 / 待部署后事项（如实挂账）

- **4.4 risk_judge 提示词发布**：`src/finance_agent/prompts/risk_judge.md` 已新增「回避依据申报」条款（权威源），但**未执行** `uv run python scripts/deploy_prompts.py`——提示词先于代码部署会让生产引用未上线字段，须与后端部署批次一起发布。
- **15.4 部署**：未部署。部署前须按红线查 `GET /api/sessions` 无 running 会话、`GET /api/v1/ops/jobs` 无 running 作业，并避开交易日 15:30–17:10 / 17:55–20:45。
- **回填脚本**：`scripts/backfill_policy_epochs.py`、`scripts/backfill_analysis_track.py` 已实现（dry-run/备份/幂等/审计日志），**未在生产执行**。
- **上线后读数 / 人工终裁（均待部署后积累）**：3.5、8.4、8.5、9.4、10.3、11.5、12.4、14.4、15.5。
- **数据迁移**：新增列为 additive（`ALTER TABLE` 幂等迁移，`PREDICTIONS_DDL` 同步含新列），不需要离线迁移窗口；首次部署后按需运行两个回填脚本（先 dry-run）。

## 4. 任务勾选说明

- 已勾选：0.1–0.4、1.1–1.8、2.1–2.5、3.1–3.4、4.1–4.3/4.5/4.6、5.1–5.4、6.1–6.5、7.1–7.4、8.1–8.3、9.1–9.3、10.1–10.2、11.1–11.4、12.1–12.3、13.1–13.5、14.1–14.3、15.2、15.3。
- 未勾选（原因见 §3）：3.5、4.4、8.4、8.5、9.4、10.3、11.5、12.4、14.4、15.1（mypy 存量）、15.4（部署）、15.5（读数复盘）。
