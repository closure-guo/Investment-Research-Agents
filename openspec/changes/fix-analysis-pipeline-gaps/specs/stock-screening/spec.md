# Delta for stock-screening

## ADDED Requirements

### Requirement: 池内重分析节流

精选池自动深度分析在选样时 SHALL 对「在榜稳定、近期已分析、观点仍有效且无新增事件」的标的节流。标的同时满足以下三个条件时 SHALL 在本批被节流——不创建自动分析会话，并按 `rank` 升序由下一名补足 N：

1. 当日在榜连续天数 `consecutive_days` ≥ 阈值（默认 3，可配置）；
2. 节流窗口（默认 3 个交易日，可配置）内存在已完成的自动池分析，且其最新观点在战绩库仍为 `open`（未被取代、未结算、非 `duplicate_of_day`）；
3. 该标的自上次分析日之后无新增关键事件（事件列表取派发前信号时效性校验的同一取数路径，MUST NOT 为节流判定额外发起取数）。

被节流的标的 SHALL 记入批次摘要 `throttled`（标的、上次分析日、在榜天数），MUST NOT 计入 `skipped_existing`；补位后不足 N 时 SHALL 如实披露实际数。事件列表不可得（取数链失败或兜底卡）时 SHALL 判为「有新增」不节流（fail-open）。

本条是对「按池内 `rank` 升序取前 N」的细化（被节流标的视同本批不可分析），SHALL 同时适用于主档与小票通道，主档的 `existing` 跳过判定在节流判定之后生效。节流 MUST NOT 改变 `(trade_date, symbol)` 幂等与失败重派规则；节流开关关闭时，选样、摘要与会话创建行为 SHALL 与本变更之前逐字节一致。

#### Scenario: 在榜稳定且无新事件则节流并补位

- **GIVEN** 标的 A `consecutive_days=6`，2 个交易日前已完成自动分析且最新观点为 `open`，此后无新增关键事件；N=10
- **WHEN** 当日准备自动分析批次
- **THEN** A SHALL 不建会话并记入 `throttled`
- **AND** 第 11 名 SHALL 补入本批，`selected` 仍为 10

#### Scenario: 上次观点已失效则不节流

- **GIVEN** 标的 B 满足条件 1、3，但上次分析的观点已非 `open`
- **WHEN** 准备批次
- **THEN** B SHALL 照常入选

#### Scenario: 有新增关键事件则不节流

- **GIVEN** 标的 C 满足条件 1、2，但其事件列表含晚于上次分析日的事件
- **WHEN** 准备批次
- **THEN** C SHALL 照常入选

#### Scenario: 事件不可得 fail-open

- **GIVEN** 标的 D 满足条件 1、2，但当日事件取数对该标的失败（兜底卡）
- **WHEN** 准备批次
- **THEN** D SHALL 照常入选，MUST NOT 被节流

#### Scenario: 在榜天数不足不节流

- **GIVEN** 标的 E `consecutive_days=2`（阈值 3），窗口内已有分析且观点为 `open`
- **WHEN** 准备批次
- **THEN** E SHALL 照常入选

#### Scenario: 开关关闭零回归

- **GIVEN** 节流开关关闭
- **WHEN** 准备批次
- **THEN** 选样、摘要字段与会话创建行为 SHALL 与本变更之前一致，摘要不含 `throttled`

### Requirement: 池分析裁决前向记账

每条完成的自动池分析 SHALL 把 LLM 裁决结果记入前向记账表（键 `(trade_date, symbol)`，幂等，以最新完成会话为准）：`pool`、`rank`、`consecutive_days`、`action`、`llm_verdict`（终稿为 buy → `pass`；其余 → `reject`）、`session_id`。日批 SHALL 为已记账行补算前向收益 `fwd_t1` / `fwd_t5` / `fwd_t20`（池批次日收盘至 T+n 收盘的标的收益，与 L2 前向记账同源同口径；口径 SHALL 先登记于 `docs/evals/metrics.md` §1），未到期者保持 NULL。

系统 SHALL 提供只读端点，按 {池档位, horizon, llm_verdict} 返回 {样本数, 前向收益均值, 相对全池基准的超额}（全池基准取同批次同口径的 L2 前向读数），并返回 `pass − reject` 差值；任一组样本量低于门槛（默认 30）时该格差值 SHALL 为 null 并带 `insufficient_sample`。记账 SHALL 纯观测：MUST NOT 改变选样、裁决或结算行为。

#### Scenario: 完成分析落账

- **GIVEN** 标的 X（主档 rank 3）当日自动分析终稿为 watch
- **WHEN** 会话完成并经对账标记 `completed`
- **THEN** 前向记账 SHALL 存在行 `(当日, X)`，`llm_verdict=reject`、`rank=3`、`pool=main`

#### Scenario: 前向收益补算

- **GIVEN** 已记账 25 个交易日
- **WHEN** 日批执行
- **THEN** 每行 SHALL 补齐已到期的 `fwd_t1` / `fwd_t5` / `fwd_t20`，未到期者保持 NULL
- **AND** 重复执行 SHALL 得到相同结果

#### Scenario: 否决价值读数

- **GIVEN** 主档 T+5：pass 组 40 条均值 +1.2%，reject 组 180 条均值 +1.5%，全池基准 +1.4%
- **WHEN** 请求只读端点
- **THEN** SHALL 返回两组样本数与均值、相对全池基准超额（−0.2% / +0.1%）及 `pass − reject = −0.3%`

#### Scenario: 样本不足如实置空

- **GIVEN** 小票通道 T+20：pass 组 12 条
- **WHEN** 请求只读端点
- **THEN** 该格 `pass − reject` 差值 SHALL 为 null 并带 `insufficient_sample`

#### Scenario: 记账不改行为

- **GIVEN** 前向记账功能启用
- **WHEN** 自动池分析批次执行
- **THEN** 选样、会话创建与裁决结果 SHALL 与未启用时一致
