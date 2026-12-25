# 分析师预期修正因子探针预登记（analyst-revision-factors-probe）

> 关联提案：`openspec/changes/add-analyst-revision-factors/`（未实施；本实验不改生产代码、不写生产库、不立 delta）。本文件先于探针冻结；脚本启动时校验字段完整性并记录 sha256。性质：**只读探索性实验，零 LLM 调用**；结论仅作早期信号筛查，不构成因子入库/准入结论。

## 0. 门禁字段（机器可读）

- 主指标: `eps_rev_1m`、`coverage_chg_1m`、`rating_chg_1m` 的 T+1 逐日 RankIC（全值票截面 Spearman；单日有效样本 ≥20 才计入）——均值、ICIR（mean/std）、t 统计量；`rating_chg_1m` 同时报单日有值票数与事件总数，不满足广度时明确判「无 IC 样本」
- MDE: 逐日 IC 近似独立、σ≈0.08 的保守假设下，n 个 IC 日的 ICIR 标准误≈1/√n；双侧 α=0.05、80% power 检出 |ICIR|=0.3（闸②门槛）需 n≈(2.8/0.3)^2≈87 个 IC 日；当前约 20 个 IC 日只对 |ICIR|≳0.63 有 80% 功效——故本次只作早期信号，不作准入结论
- 决策阈值: 三分判据（依据：沿用闸② `MIN_ABS_ICIR=0.3` 与闸④ `MAX_IC_CORRELATION=0.7` 的既有阈值，换算见 MDE）——① 任一因子 T+1 ICIR≥0.3 且为正、与 13 条 active 因子 IC 序列最大 |Pearson ρ|≤0.7 → 记录「早期正信号」，继续累积到 ≥60 个 IC 日后复评；② T+1 ICIR<0.1 或符号与预期相反 → 记录「早期负信号」，停止该因子线；③ 其余 → 「样本不足/信号未明」，只继续累积数据
- 样本量依据: `research_reports.db` 数据自 2026-10-20 开始（43 个快照日）；30 个自然日基线意味着 `eps_rev_1m` / `coverage_chg_1m` 首个有效截面约 11-20，至 2026-12-18 约 20 个可算 T+1 IC 日（T+5 约 16 日）；`rating_changes` 两月仅 17 条调高/调低事件，单日有值票数达不到 20 只广度下限；样本随日历积累，不因样本不足做准入
- 停止规则: ① 预登记缺失/字段不全 → 不跑；② 派生完整性或泄漏校验失败（主键重复、快照/研报库不可读、T 日之后信息进入因子值）→ 停并报错；③ 生产库一律只读 URI、零写入；④ 跑批中不改口径/不改基线窗口/不追加因子；⑤ 只出探索性读数，不写因子库、不调 LLM、不触发准入
- 成本分型: 零 LLM；只读生产 `research_reports.db` / `market_snapshot.db` / `factor_library.db`；约 1~2 分钟本地计算；产物落 `reports/evals/2026-12-19-analyst-revision/`（gitignored）；判定零 LLM
- 泄漏控制: 快照/事件日 T 的所有信息只作用于第一个严格晚于 T 的交易日（T+1 生效）；当前快照取早于 D 的最近快照，基线取 ≤当前快照日−30 自然日的最近快照；前向收益只在因子值矩阵冻结后由 `close_qfq` 计算；所有 SQL 走 `mode=ro`；预登记 sha256、数据区间与代码 HEAD 写入 run_meta；`min_samples=20` 与 `min_samples=30` 双口径披露

## 1. 因子口径（逐字对齐提案 spec，本探针独立实现、不改 src）

| 因子 | 定义 | 备注 |
|---|---|---|
| `eps_rev_1m` | `(eps_now − eps_then) / |eps_then|`，同票当前快照 vs 30 自然日前最近快照；无 30 日基线或 `eps_then=0` → NaN | 当前快照：`snapshot_date ≤ D−1` 的最近一日（D 为交易日），T 日数据 T+1 生效 |
| `coverage_chg_1m` | `(report_count_now − report_count_then) / max(report_count_then, 1)` | 基线同上 |
| `rating_chg_1m` | 近 30 自然日净评级变动 Σ(调高 +1 / 调低 −1 / 首评 0)，`event_key` 幂等去重 | 事件 `publish_date` 按 T+1 生效；窗口为 `(T−30d, T]`，T 为 D−1 前最近快照日 |

- 截面与收益口径：全市场 `market_snapshot` 面板 `close_qfq`；`forward_returns(close, h)` 与生产 `factors.eval_engine` 同源；`h=1` 主、`h=5/20` 辅助（20 日样本更少，只披露）。
- 逐日 IC：生产 `rank_ic_series` 同型（逐日横截面 Spearman）；广度下限主口径 20（对冲 spec 的值因子广度下限），同时报 30（生产默认 `MIN_IC_SAMPLES`）敏感性。
- 闸④：用 `factor_library.db` 的 active（13 条）落库 IC 序列（`factor_ic`）与候选 IC 序列在共同日期上算 Pearson 相关，取最大 `|ρ|` 与对应因子 id；尝试按生产 `check_pool_increment` 做池级增量，但当前 20 个 IC 日切 70/30 后验证段不足 `MIN_OOS_IR_SAMPLES=10` → 预计记 `insufficient_oos_dates`，只作说明、不越权判定。
- 退化处理：若某日有值票数低于广度下限，该日 IC 记 NaN 不计样本；缺失值不补 0；`rating_chg_1m` 若无 ≥20 只有值票的交易日则报「无 IC 样本」。

## 2. 产物

- `reports/evals/2026-12-19-analyst-revision/summary.json` + `summary.md`
- `daily_ic.csv`（逐日各因子 IC / 有值票数）、`coverage.csv`（快照/事件覆盖）
- `run_meta.json`（预登记 sha256、数据区间、库行数、代码版本、运行时间）

## 3. 局限声明

- 数据仅自 2026-10-20 起、30 日基线后有效样本约 20 个交易日，单一行情窗口；不具备统计准入级功效。
- 研报数据源单一（东财快照/评级变动）；`rating_chg_1m` 当前结构性无样本。
- 探针独立实现因子公式与 spec 文字口径对齐，不是生产 `factors/revision.py` 实现；若后续立项，仍须按 delta 走实现与五道闸准入。
