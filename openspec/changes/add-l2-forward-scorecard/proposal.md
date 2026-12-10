# Proposal: add-l2-forward-scorecard

## Why

L2 选股（因子 IC 加权综合分 → Top-100 → L3 → 精选池）上线以来，**从未用真实前向数据量过「它到底会不会排序」**。2026-12-08 的 as-if-live 重建（`docs/evals/2026-12-08-L2综合分前向排序读数.md`）给出 in-sample 读数：综合分 RankIC T+1/5/20 = 0.068/0.082/0.093（t=14/18/23）、十分位单调性 1.00/0.95/0.93、Top-100 相对同日随机 T+20 +0.457%（t=3.40）——但 13 条 active 当初就是用与评估窗重叠的 500 日面板选出来的（选择偏差），**不能作为样本外证据**。仓库里也没有非合成的 L2 前向读数（10-13 的 screening forward sample 是合成数据）。

没有这把尺子，因子供给（扩族/去同族）、池子维护、路线取舍都只能靠 in-sample 读数拍板。生产已有 `l2_candidates`（仅 Top-200、36 个交易日）与快照收盘价，具备低成本补上「逐日前向记账」的全部原料；缺的是**全量打分分布持久化 + 日频记账作业 + 读出口径**。

## What Changes

- 新增 `l2_score_distribution` 表：每日每个（trade_date, pool）持久化**全部 L1 通过标的**的综合分与名次（约 4,000 行/日），与 `l2_candidates` 同批同事务写入（幂等 upsert、fail-loud）。这是 deciles / rank IC 的数据基础（Top-200 不够）。
- 新增日频作业 `l2_forward_scorecard_daily`（日批之后、cohort 窗口之前，建议 17:20）：对最近 25 个交易日中「已有打分分布且 T+h 收盘可得」的日期，计算并 upsert 前向记账：Top-100 / 底部 100 / 同日随机 100 / 全市场（L1 通过集）等权平均收益，综合分 RankIC 与十分位均值，h ∈ {1,5,20}；同一 (trade_date, pool) 重算幂等、随机基线按日期定种子。
- 新增只读查询 `GET /api/screening/forward-scorecard`（返回逐日序列 + 按 horizon 汇总：均值、t 值、胜率、样本数）与 `/screening` 页面「L2 前向记账」面板（含口径脚注与空态：样本 < 5 日 / T+20 未到期）。
- 不改 L2 权重、排序、L1 过滤与入池门槛；不改任何交易执行；本功能只读快照收盘价，不写快照库。

## Capabilities

- **New Capabilities**: 无
- **Modified Capabilities**: `stock-screening`（ADDED：L2 打分分布持久化 / L2 前向业绩记账 / 前向记账查询与披露）

## Impact

- `src/finance_agent/screening/store.py`：两张新表 DDL + 幂等迁移 + upsert/查询函数
- `src/finance_agent/screening/pipeline.py`：批次事务内追加全量分布写入（`ranked_all` 已在手，不重算）
- `src/finance_agent/screening/forward.py`（新）：记账纯函数（收益聚合 / RankIC / 十分位 / 随机基线）
- `src/finance_agent/outcome/ops/jobs.py`（或作业注册处）：新作业 `l2_forward_scorecard_daily` + 排程（17:20）+ `JOB_IDS`
- `src/finance_agent/api.py`（或 screening 路由）：查询端点
- `frontend/`：`/screening` 页面新面板（交互类 → E2E 门禁）
- 测试：`tests/screening`（纯函数 + store + pipeline 集成）、`tests/api`、`tests/e2e/playwright`（面板）、ops 作业注册两处清单
- 数据：`screening.db` 预计 +~100 万行/年（4k/日 × 250 日），SQLite 量级可承受
