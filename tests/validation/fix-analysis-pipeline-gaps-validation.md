# fix-analysis-pipeline-gaps 实现验证报告

**日期**: 2026-12-16
**分支 / worktree**: `fix/analysis-pipeline-gaps`（PR #662 合并 `8de166e8`）
**生产部署**: 2026-12-16 23:30–2026-12-17 00:16（见 §5）
**范围**: `openspec/changes/fix-analysis-pipeline-gaps/`（P0 尺子与记账 → P1 止血 → P2 决策质量 → 取证工具 → P3 价位校验 + 前端）

## 1. 提交清单（PR #662 合并为 `8de166e8`）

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

## 3. 上线后挂账（部署已完成）

- **上线后读数 / 人工终裁（待时间积累）**：3.5、8.4、8.5、9.4、10.3、11.5、12.4、15.5。
- **内存型读数现状**：12.4 的数据缺口账本上线后首条已由 14.4 补跑会话写入（1 行，未分桶待人工标签）；其余读数待日批/新分析积累。
- **技术债**：15.1 仅剩 `mypy` 65 个存量错误（非本分支引入），待另行立项清理。
- **回滚**：节流/强度门有开关；新增列 additive，回退代码不影响旧代码（新列保持 NULL）。

## 4. 任务勾选说明

- 已勾选：0.1–0.4、1.1–1.8、2.1–2.5、3.1–3.4、4.1–4.6、5.1–5.4、6.1–6.5、7.1–7.4、8.1–8.3、9.1–9.3、10.1–10.2、11.1–11.4、12.1–12.3、13.1–13.5、14.1–14.4、15.2–15.4。
- 未勾选（原因见 §3）：3.5、8.4、8.5、9.4、10.3、11.5、12.4、15.1（mypy 存量）、15.5（读数复盘）。

## 5. 生产部署与上线验证（2026-12-16 23:30 ~ 2026-12-17 00:16）

1. **合并**：PR #662 CI `lint-and-test`（15m10s）与 E2E `stub`（含 timeline，15m6s）全绿；squash 合并为 `8de166e8`；主检出 `D:\WorkSpace\finance_analysis_agent` `git pull --ff-only` 至该提交。
2. **部署前检查**：`GET /api/sessions` running=[]；`GET /api/v1/ops/jobs` running=[]、scheduler_running=true；时间在日批窗口外（23:30+）。
3. **后端**：`docker compose restart backend`（dev override 挂载主检出 `src/`，单 worker）；启动健康，探针均 200：
   - `GET /api/v1/ops/fm-review?days=14`：sample_size=269（存量 approve 记录），字段齐全
   - `GET /api/screening/pool-verdict-forward?pool=main&horizon=1`：pass/reject n=0 → `insufficient_sample=true, pass_minus_reject=null`
   - `GET /api/v1/track-record/overview`：version_seq=3、epoch_label=`no-short-20261123`、settled=0、win_rate=null；`?version=all` cross_epoch=true（total 1050 / settled 95 / win_rate 0.8105）
   - `GET /api/v1/track-record/segments`：行业 unknown_ratio=0.0073（coverage_insufficient=false），市值 unknown_ratio=1.0（true，历史无市值冻结值）
   - `GET /api/v1/track-record/calibration`：confidence_usable=false（p10/p50/p90=0.50/0.56/0.62，reason narrow_range+missing_tails）
   - 容器内代码指纹：`forward_job.py` 含 `verdict_rows_updated` 3 处；`ops_api.py` 含 `fm-review`。
4. **提示词发布（4.4）**：`uv run python scripts/deploy_prompts.py`：`risk_judge` OK（5331 chars，覆盖 Langfuse 落后版本）；其余 20 个与 production 一致 SKIP；失败 0。
5. **政策段登记与版本回填（1.7）**：容器内 `backfill_policy_epochs.py` 登记 3 段：
   - `legacy`（effective 2000-01-01，v1）
   - `decision-buy-gates`（2026-11-07，v2；note 记 0d525c24/G7）
   - `no-short-20261123`（2026-11-23，v3，当前段）
   - backfill dry-run 与实跑：`assigned={1:386, 2:224, 3:491}`，updated=1101，unassigned=0，mismatched=0；备份 `/app/data/sessions.db.bak-20261216-234156`；回填后 `agents` 前两段 retired_at=11-07/11-23，v3 retired_at=null。
6. **分析轨道回填（5.3）**：`backfill_analysis_track.py` dry-run `pool_factor=572 / user=529`；实跑 updated=1101，备份 `/app/data/sessions.db.bak-20261216-234238`；二次 dry-run 为 0（幂等）。
7. **前端生产部署**：实况为 nginx 生产形态；`docker compose -f docker-compose.yml build frontend` 构建成功（`finance-agent-frontend:latest` = `ed079da519a6`）→ `docker compose -f docker-compose.yml up -d --no-deps frontend` → 资产 hash 由 `index-COPxZXbW.js` 变为 `index-DhRZtZ7r.js`（CSS `BW-wqWjj.css`），`Config.Cmd=["nginx","-g","daemon off;"]`，HTTP 200。
8. **14.4 补跑确认（价位校验不再拦）**：
   - 603390：session `8dcbf05a-6b0` **completed**，failure_reason=None，耗时 1,253,095 ms，报告 25,017 字符；新 prediction `p_7b903b7df3ca`（neutral/open，analysis_track=user，version_seq=3，avoidance_basis=`evidence_balanced`）。
   - 605162：session `f1d0d46b-906` **completed**，failure_reason=None，耗时 1,653,406 ms，报告 26,594 字符；新 prediction（neutral/open，analysis_track=user，version_seq=3，avoidance_basis=`other`）。
   - 两条均为真实 LLM 补跑（并发两路，单条 21–28 分钟）；未被「文本价位 1」类量纲误报阻断，报告正常交付；补跑会话同时写入数据缺口账本首行（1 行，待 12.4 人工分桶）。
9. **未做的人工视觉验收**：生产前端仅验证资产 hash 与接口 200；新 UI 的浏览器人工核读可另做（前端单测 + 隔离 E2E 已过）。
