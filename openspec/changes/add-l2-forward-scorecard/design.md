# Design: add-l2-forward-scorecard

## Approach

三段式，互不改写既有判定语义：

1. **采集（批次内）**：`pipeline` 已持有 `ranked_all`（全量 L1 通过集的 `Candidate` 序列）。在同一事务里把全量 `(symbol, composite_score, rank)` 写入新表 `l2_score_distribution`；`l2_candidates` 仍按配置的 Top-N 截断。分布表只写不读（除记账作业与审计），不进入 L2/L3/入池任何判定。
2. **记账（日频作业）**：新作业 `l2_forward_scorecard_daily` 在日批之后（建议 17:20，避开 cohort 17:55 窗口）运行。对最近 25 个交易日的每个 `(trade_date, pool)`：
   - 从 `l2_score_distribution` 读全量分数；
   - 从快照库（`?mode=ro`）读该日与 t+h 的前复权收盘；
   - 计算 Top-100 / 底部 100 / 随机 100 / 全市场等权收益、综合分 RankIC、十分位均值；
   - upsert 到 `l2_forward_scorecard`（主键 `(trade_date, pool, horizon)`）。
   T+h 收盘不可得的 horizon 跳过（不写行、不插值）；20 个交易日后重跑自动补齐。
3. **读取（API + 面板）**：`GET /api/screening/forward-scorecard` 返回逐日序列 + 汇总（均值 / t / 胜率 / 样本数 / 起止日期）；`/screening` 页面新增「L2 前向记账」面板与固定口径脚注。

### 表结构

```sql
CREATE TABLE IF NOT EXISTS l2_score_distribution (
  trade_date      TEXT NOT NULL,
  pool            TEXT NOT NULL DEFAULT 'main',
  symbol          TEXT NOT NULL,
  composite_score REAL NOT NULL,
  rank            INTEGER NOT NULL,
  PRIMARY KEY (trade_date, pool, symbol)
);
CREATE INDEX IF NOT EXISTS idx_l2_score_dist_date_rank
  ON l2_score_distribution (trade_date, pool, rank);

CREATE TABLE IF NOT EXISTS l2_forward_scorecard (
  trade_date      TEXT NOT NULL,
  pool            TEXT NOT NULL DEFAULT 'main',
  horizon         INTEGER NOT NULL,
  n_codes         INTEGER NOT NULL,
  top100_mean     REAL,
  bottom100_mean  REAL,
  random100_mean  REAL,
  universe_mean   REAL,
  rank_ic         REAL,
  deciles_json    TEXT,
  computed_at     TEXT NOT NULL,
  PRIMARY KEY (trade_date, pool, horizon)
);
```

### 计算口径（写进代码 docstring 与面板脚注）

- 收益：入场 = t 收盘、出场 = t+h 收盘、前复权、等权、不计成本；缺失/停牌/退市无收益的标的从对应分组剔除（不补 0）。
- 全市场 = 该日分布全集；随机 100 = 从该日分布全集均匀无放回抽 `min(100, n)`（日内一次抽样，非每组合重复）。
- RankIC = 综合分与 h 日前向收益的逐日截面 Spearman（rank + Pearson，无 scipy 依赖）。
- 十分位 = 综合分 `qcut(10, duplicates="drop")`；桶数 < 5 记 null。
- 随机基线确定性：`rng = default_rng([SCORECARD_SEED, int(trade_date 去横线), 0 if pool=="main" else 1])`；同键重跑逐位一致。
- 全量分布与 `rank` 语义与 `ranker.rank_candidates` 一致（综合分降序、symbol 升序，rank 1..N 连续）。

### 作业与排程

- 作业 id：`l2_forward_scorecard_daily`，weekdays 17:20 Asia/Shanghai（日批 15:31/15:55/16:22 与因子复检 17:10/17:15 之后，cohort 17:55 之前）。
- 幂等：逐日 upsert；重复运行覆盖同键行；欠账窗口 25 个交易日（覆盖 T+20 的未到期补写）。
- 失败语义：单日异常上抛 → job failed；不写部分行（单日计算先落内存再一次性 upsert）。
- 轻量：25 日 × 2 档位 × 3 horizon，只读两次 DB + 纯计算（秒级）。

## Alternatives Considered

- **只用 `l2_candidates`（Top-200）**：省一张表，但算不了 RankIC 与十分位（需要全截面），否决。
- **记账时按因子库重算综合分**：无需新表，但依赖当时的因子库快照（库会变）、单日成本高、不可复现，否决。
- **在选股批次内直接算完记账**：把批次时延与外部数据依赖耦合进来，且 T+h 未到期必须回补，否决。
- **独立 SQLite 文件/JSON 产物**：与现有 screening 库的事务/查询/备份体系割裂，否决。

## Risks

- **数据量**：约 4,000 行/日 × 250 日 ≈ 100 万行/年（含索引约百 MB 级），SQLite 可承受；首版不做保留期，后续按需归档。
- **排程耦合**：17:20 与 cohort（17:55）/日报（20:30）错峰；若日批迟到，作业以「分布缺失则跳过该日」自愈，次日补。
- **幸存者偏差与窗口重叠**：口径上不可避免，面板脚注固定披露；t 值只作量级参考，不设显著性门禁。
- **microcap 车道**：同一作业按 `pool` 分开记账；两档共用同一张表与主键。
- **写路径风险**：分布写入与 `l2_candidates` 同事务是唯一新增写点；失败即批次 failed（不允许「主表成功、分布失败」的半写状态）。

## Acceptance

- 单元：分布 upsert 幂等 / 降级批次不写 / 记账确定性（同键逐位一致）/ T+20 未到期跳过 / 缺失收益不补零。
- 集成：一次真实批次后，分布行数 = L1 通过数；`l2_candidates` 仍为 Top-N。
- 运维：作业注册进 `JOB_IDS` 与两处 E2E 索引；手动 run 一次成功并产出当日 T+1（若收盘可得）。
- 交互：`/screening` 面板空态、有数据、口径脚注三态 E2E 通过；人工验证报告落 `tests/validation/`。
- 读数：≥5 个交易日后面板出现序列；≥20 个交易日后 T+20 首行出现。

## Implementation Note (2026-12-10)

- **存量回补不可行**：上文「可用存量 36 日分布回补一部分」在实施期核实为否——
  历史 `l2_candidates` 只存 Top-N（实际 Top-200），从未落全量分布，deciles/RankIC
  无法重建。记账起点 = 上线后首个有分布的交易日（2026-12-10）；T+1 首行预计
  2026-12-11 17:20，T+20 首行预计约 2027-01-08。
- **E2E 并发隔离**：`screening-page.spec.ts` 与 `daily-ops.spec.ts` 共用同一
  E2E screening 库（前者 beforeEach reset、后者 seed 批次），两个文件并发跑会
  互踩（2026-12-10 实测：合并跑 serial 文件首例 flaky、后续跳过；各自单独跑全绿）。
  门禁记录须按「逐文件独立运行」口径，或后续另立 change 把 daily-ops 的批次造数
  迁到独立库。

