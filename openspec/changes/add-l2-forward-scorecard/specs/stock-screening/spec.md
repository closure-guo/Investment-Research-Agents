# Delta for stock-screening

## ADDED Requirements

### Requirement: L2 打分分布持久化

系统 SHALL 在每个选股批次内，把**全部 L1 通过标的**的 L2 综合分与名次持久化到 `l2_score_distribution`（主键 `(trade_date, pool, symbol)`；列至少含 `composite_score`、`rank`），与既有 `l2_candidates` 的写入处于**同一事务**。`rank` SHALL 为全量排序名次（综合分降序、symbol 升序，rank 从 1 连续），MUST NOT 截断为 Top-N。重复运行同一 `(trade_date, pool)` SHALL 幂等（upsert 覆盖，逐行一致）。

分布写入失败 SHALL 使该批次失败（fail loud，事务回滚）——MUST NOT 静默跳过分布而让 `l2_candidates` 单独落库。走「无可打分因子降级通道」的批次（`selection_mode != 'factor'`）SHALL NOT 写入分布（该日无综合分语义）。

本表只用于审计与后验记账，MUST NOT 被 L2/L3/入池任何判定读取（不得反噬打分与选股）。

#### Scenario: 全量分布与 Top-N 同批落库

- **GIVEN** 某交易日 L1 通过 4,000 只、L2 综合分全部可算
- **WHEN** 选股批次成功提交
- **THEN** `l2_score_distribution` 该日该档位有 4,000 行，`rank` 覆盖 1..4000
- **AND** 同一事务内 `l2_candidates` 仍只含配置的 Top-N 行

#### Scenario: 重跑同日幂等

- **GIVEN** 同一交易日、同一档位已写入分布
- **WHEN** 批次重跑成功
- **THEN** 分布行数不变，逐行 `(symbol, composite_score, rank)` 与首次一致

#### Scenario: 分布写入失败则批次失败

- **GIVEN** 分布写入抛出异常（如磁盘/约束错误）
- **WHEN** 批次提交
- **THEN** 整个事务回滚，批次状态为 failed，`l2_candidates` 与分布均无该日新行

#### Scenario: 降级批次不写分布

- **GIVEN** 当日无满足 `MIN_IC_SAMPLES_FOR_SCORING` 的可打分因子，批次走 fallback 通道
- **WHEN** 批次成功提交
- **THEN** `l2_score_distribution` 无该日该档位行

### Requirement: L2 前向业绩记账

系统 SHALL 提供日频作业 `l2_forward_scorecard_daily`（日批之后运行），对**最近 25 个交易日**内「已有打分分布且对应前向收盘可得」的 `(trade_date, pool, horizon)` 计算并 upsert 到 `l2_forward_scorecard`，`horizon ∈ {1, 5, 20}` 交易日：

- 分组等权平均收益：Top-100、底部 100、同日随机 100（从该日分布标的中有放回无关的均匀抽样，`n=min(100, 标的数)`）、全市场（该日分布全集）；
- 综合分与 h 日前向收益的截面 RankIC；
- 十分位（按综合分 10 桶）平均收益，桶数不足 5 时该字段记空。

口径 SHALL 固定为：入场 = 决策日（t）收盘、出场 = t+h 收盘、等权、不计成本；前向收益取快照前复权收盘；缺失/停牌/退市导致无收益的标的 SHALL 从对应分组剔除（不补 0）。随机基线 SHALL 按 `(trade_date, pool)` 确定性抽样（固定主种子派生，重跑逐位一致）。T+h 收盘尚未可得时 SHALL 跳过该 horizon（不写行、不插值）。

作业 SHALL 只读快照库（`?mode=ro`）与 screening 库记账表，MUST NOT 调用 LLM、MUST NOT 修改打分/池/批次语义。单日计算异常 SHALL 上抛（job 记 failed），MUST NOT 静默写部分行。

#### Scenario: T+20 未到期只写 T+1/T+5

- **GIVEN** 最近 25 个交易日中，某日只有 T+1 与 T+5 的前向收盘可得
- **WHEN** 记账作业运行
- **THEN** 该日只写 horizon=1 与 5 两行，horizon=20 无行
- **AND** 20 个交易日后重跑，该日补出 horizon=20 行

#### Scenario: 随机基线确定性

- **GIVEN** 同一 `(trade_date, pool)` 已记账
- **WHEN** 作业重跑
- **THEN** `random100_mean` 与首次逐位一致（固定种子派生）

#### Scenario: 无收益标的不补零

- **GIVEN** Top-100 中 3 只在该 horizon 无前向收盘（退市/长期停牌）
- **WHEN** 计算 `top100_mean`
- **THEN** 以剩余 97 只等权平均，MUST NOT 把缺失按 0 计入

#### Scenario: 作业失败不写部分行

- **GIVEN** 某日计算抛出异常
- **WHEN** 作业运行
- **THEN** job 记 failed，该日该 horizon 不产生新行

### Requirement: 前向记账查询与披露

系统 SHALL 提供只读查询 `GET /api/screening/forward-scorecard`：按 `pool`、`horizon`、`days`（默认 90，上限 500）返回逐日序列与汇总（均值、t 值、胜率、样本数、起止日期），并按档位/口径分组。`/screening` 页面 SHALL 展示「L2 前向记账」面板（逐日 Top-100 相对随机/全市场的累计超额曲线 + 汇总表）。

面板与接口 SHALL 明示口径与局限：等权、不计成本、t 收盘入场（因子 IC 口径，非结算口径）、缺收益标的剔除（幸存者偏差）、T+h 窗口重叠（t 值只作量级参考）、最近 25 日滚动补齐（越近的 horizon 越完整）。样本不足（某 horizon < 5 日）时 SHALL 显示「样本积累中」，MUST NOT 输出显著性结论措辞。

#### Scenario: 空态与样本不足

- **GIVEN** 记账表无数据或某 horizon 有效日 < 5
- **WHEN** 打开 `/screening` 面板
- **THEN** 显示「样本积累中（n=X）」空态，不显示 t 值/胜率结论

#### Scenario: 查询按档位与 horizon 过滤

- **GIVEN** 主档与 microcap 均有记账行
- **WHEN** 请求 `pool=main&horizon=20`
- **THEN** 只返回主档 T+20 序列与汇总，样本数 = 有效行数

#### Scenario: 口径脚注常驻

- **GIVEN** 面板有数据
- **WHEN** 用户查看
- **THEN** 面板固定展示「不计成本/等权/t 收盘入场/幸存者偏差/窗口重叠」五条脚注
