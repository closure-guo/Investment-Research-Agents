# 策略探针实验验证记录（2026-12-19）

**性质**：只读探索性实验；不改生产代码、不改提示词、不写生产库、不立 OpenSpec delta、不部署；两实验均在隔离 worktree `strategy-probes`（分支 `experiments/strategy-probes-20261219`，基于 `7924386f`）新建文件并运行。

## 1. 实验 1（慢因子）

- 预登记：`evals/ablation/preregister/2026-12-19-analyst-revision-factors-probe.md`，sha256 `179bf44650bbd19e194d4a634c501808edd0fc653901384c7e4280d9d44fc179`（脚本校验字段并写入 run_meta）。
- 运行：容器内 `python /tmp/analyst_revision_probe.py --prereg /tmp/analyst_revision_prereg.md --out /app/reports/evals/2026-12-19-analyst-revision --as-of 2026-12-18 --lookback 140`；耗时 7.72s；只读连接 `mode=ro` 到 `market_snapshot.db` / `research_reports.db` / `factor_library.db`。
- 数据校验：market_snapshot 无 (trade_date, code) 重复；earnings_forecasts 无 (snapshot_date, code) 重复；rating_changes event_key 唯一；研报快照 43 日（2026-10-20~12-18）；方向性评级事件 17 条；T+1 有效 IC 日 20（`eps_rev_1m` / `coverage_chg_1m`），`rating_chg_1m` 因单日有值票 <20 无 IC 样本。
- 结果：见 `docs/evals/2026-12-19-策略探针实验读数.md` §1（无因子达早期正信号；预登记标签 unclear/no_ic_sample；未走五道闸、未写因子库）。
- 产物：`reports/evals/2026-12-19-analyst-revision/`（summary.json / summary.md / daily_ic.csv / coverage.csv / run_meta.json）。

## 2. 实验 2（池内相对排序 shadow 臂）

- 预登记：`evals/ablation/preregister/2026-12-19-pool-relative-ranking-shadow.md`，初版干跑后修订（同模型同端点显式 `extra_body={"thinking":{"type":"disabled"}}`，见预登记 §3 修订记录），final sha256 `6e87876b33c72bb0909ab95dcc55ae943876c6878e7109d5b9ab3278b93f521c`，已写入 dry/formal 两份 run_meta。
- 干跑：2 池-日（2026-12-17 main + microcap）2/2 有效，3,009 字符，14.38s；此前默认 thinking 干跑 4 次无效（输出预算被推理吃满，正文空），已清空重跑且不计正式样本。
- 正式：`--phase formal` 固定样本 53 池-日（main 31 / microcap 22；`pool_analysis_runs` 恰 10 只且都在同日 `selection_pool`），58 次调用（53 有效 + 5 次解析失败各 1 次修复重试；失败原因：重复代码 3、长度 11 一次、代码集合不匹配一次；最终 53/53 有效），prompt+输出 89,440 字符，调用耗时 198.0s、墙钟 315.1s，无 abort；`meta_subset.finish_reason=stop`、`usage_estimated=False`。
- 评分：`--phase score` 读取冻结的 `calls.jsonl/rankings.jsonl`，以 `close_qfq` 后验计算：主指标 LLM Top-2 − 池等权 T+1 日均 +0.013%（n=53, t=0.08, 95% CI −0.286%~+0.318%）→ 预登记判定 `no_detectable_positive_excess`；次级指标见读数报告。
- 产物：`reports/evals/2026-12-19-pool-ranking-shadow/`（summary.json / summary.md / calls.jsonl / prompts.jsonl / rankings.jsonl / scores.jsonl / run_meta.json / dry/）。
- 写边界：生产库全部只读（SQLite `mode=ro`）；未写 sessions/screening/execution/factor_library 等库；未改生产提示词（不改 `src/finance_agent/prompts`）、未调用业务 API、未重启服务。

## 3. 本地校验

- 单测：`tests/scripts/test_strategy_probes_20261219.py` **12 passed**（预登记门禁、有效日/基线日期、三因子公式与 T+1 生效、IC 统计与三分归类、排序校验、prompt 稳定性、Top-2/RankIC 评分、聚合统计、样本筛选）。
- 静态：`ruff check` 三文件 All checks passed；`ruff format --check` 三文件已格式化。
- 运行方式：host `C:/Python314/python.exe` + `PYTHONPATH` 指向 worktree `src` 与主仓 `.venv/Lib/site-packages`（按 AGENTS 的 #564 规避法）；容器内脚本经 `docker cp` 到 `/tmp` 执行，避免触碰主检出 `src`。

## 4. 偏离与说明

- 实验 2 预登记在正式跑前有 1 次显式修订（thinking disabled 配置），已写进预登记 §3 并在读数报告披露；主指标、样本、判据未变。
- 实验 1 的因子派生为探针独立实现（对齐 `add-analyst-revision-factors` spec 文字口径），`rating_chg_1m` 评级口径取 `rating_change ∈ {调高,调低}` 且 `is_first_rating` 置 0；若后续立项仍以生产实现与五道闸为准。
- 所有结论为探索性/单窗口；不构成上线、准入或收益承诺。
