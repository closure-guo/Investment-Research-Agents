# stock-screening Specification

## Purpose
TBD - created by archiving change add-screening-filters. Update Purpose after archive.
## Requirements
### Requirement: L1 确定性硬过滤

系统 SHALL 提供纯函数过滤层，对指定交易日的快照全量记录逐标的判定通过或剔除；剔除时 SHALL 返回结构化原因码，规则至少包含：`ST_FLAG`（ST/*ST）、`SUSPENDED`（停牌）、`IPO_RECENT`（上市 < 60 交易日）、`LIMIT_LOCKED`（一字涨停或一字跌停）、`ILLIQUID`（近 20 日日均成交额低于配置阈值，默认 5000 万元）。

#### Scenario: ST 标的剔除

- **GIVEN** 快照中标的 X 当日状态含 ST 标记
- **WHEN** 执行 L1 过滤
- **THEN** X 被剔除且原因码为 `ST_FLAG`

#### Scenario: 上市天数边界

- **GIVEN** 标的 A 上市满 59 个交易日、标的 B 上市满 60 个交易日
- **WHEN** 执行 L1 过滤
- **THEN** A 被剔除（原因码 `IPO_RECENT`），B 不被该规则剔除

### Requirement: 约束单一来源

过滤层约束的**默认值**（上市天数阈值、成交额阈值等）SHALL 定义于 `screening/constraints.py`，
作为无配置覆盖时的行为基准；主档日批的**生效值** SHALL 经「选股规则运行时配置」解析
（配置文件 > 环境变量 > 默认值，见该需求），未覆盖时与默认值逐位一致；小票通道档位
（`MICROCAP_THRESHOLDS`）SHALL 继续直接使用 `constraints.py` 定义、MUST NOT 读运行时配置；
后续交易执行层的风控门禁 SHALL import 该模块复用约束定义，禁止复制常量到执行层代码。

(Previously: 过滤层使用的约束常量（上市天数阈值、成交额阈值等）SHALL 定义于
`screening/constraints.py`；后续交易执行层的风控门禁 SHALL import 该模块复用约束定义，
禁止复制常量到执行层代码。)

#### Scenario: 常量单点修改

- **GIVEN** 实现完成后的代码库，且无选股规则配置文件覆盖
- **WHEN** 将 `constraints.py` 中流动性阈值默认值从 5000 万改为 8000 万
- **THEN** 主档日批过滤层行为随之改变，且无需修改任何其他文件
- **AND** 存在配置文件覆盖时，生效值以配置文件为准，默认值变化不影响已覆盖项

### Requirement: L2 因子打分排序

系统 SHALL 对 L1 过滤通过的标的，基于因子库全部 active 因子做横截面打分并输出 Top-N（默认 100，可配置）候选列表；每个候选 SHALL 携带 `factor_contribs` 贡献分解，且全部贡献之和 SHALL 等于综合分（浮点容差 1e-9）。

可打分因子的权重 SHALL 按「方向 × 幅度」构成：方向 = 该因子 IC 均值的符号；幅度在近 60 个交易日 IC 样本数 ≥ 30（常量 `MIN_SAMPLES_FOR_PROPORTIONAL_WEIGHTS`）时正比于 |IC 均值|，样本数 < 30 时取等幅（所有低样本因子幅度相等）。权重 SHALL 按幅度之和归一；IC 均值为 0（含 |IC 均值| < 1e-12 的数值零——其符号无信息量）的因子权重为 0（不参与幅度归一分母）；样本数缺失（未提供 `ic_counts`）SHALL 视为 0（等幅）。非有限 IC 均值与幅度总和 < 1e-12 的拒绝语义维持不变。

#### Scenario: 贡献分解勾稽

- **GIVEN** 某日 L2 打分产出候选 C，综合分 1.823
- **WHEN** 汇总 C 的 factor_contribs
- **THEN** 各 contribution 之和与 1.823 的差 ≤ 1e-9
- **AND** 每条 contribution 含 factor_id、zscore、weight 三字段

#### Scenario: 低样本因子等幅

- **GIVEN** 两个可打分因子 A、B，IC 均值分别为 +0.10 与 -0.20，两者的近 60 交易日 IC 样本数均为 12（< 30）
- **WHEN** 计算权重
- **THEN** |w_A| == |w_B|（等幅），w_A > 0 且 w_B < 0（方向取 IC 均值符号）

#### Scenario: 高样本因子维持比例

- **GIVEN** 两个可打分因子 A、B，IC 均值分别为 +0.10 与 +0.20，两者的 IC 样本数均 ≥ 30
- **WHEN** 计算权重
- **THEN** w_A == 0.10 / 0.30 且 w_B == 0.20 / 0.30（|IC 均值| 比例与原式一致）

#### Scenario: 混合样本各自适用

- **GIVEN** 因子 A 样本数 40（IC 均值 +0.30）、因子 B 样本数 15（IC 均值 -0.05）
- **WHEN** 计算权重
- **THEN** 幅度为 A=0.30、B=1.0（B 等幅），按 1.30 归一后 w_A = 0.30/1.30、w_B = -1.0/1.30
- **AND** A 与 B 的样本数互换时（A=15、B=40），结果按同一规则随之互换

### Requirement: 打分确定性

同一交易日、同一因子库状态下的打分结果 SHALL 完全确定（无随机性、无 LLM 参与）；两次独立执行产出逐标的一致。

#### Scenario: 重复执行一致

- **GIVEN** 同一快照数据与因子库快照
- **WHEN** 连续执行两次 L2 打分
- **THEN** 两份 Top-N 列表的标的、排序、综合分逐项相等

### Requirement: 选股日批编排

系统 SHALL 在每个交易日快照更新成功后依次执行 L1 过滤 → L2 打分 → L3 粗筛 → 精选池落库（无可打分因子时 L2 SHALL 按「无可打分因子降级通道」显式跳过并披露，MUST NOT 静默等权）；任一步骤失败时该批次 SHALL 标记失败、不产出精选池，并触发前端横幅告警；L2 全量名单（含未入选标的）SHALL 每日完整落库（降级批次为降级排序名单，同一落库契约）。

#### Scenario: 中途失败不产残缺池

- **GIVEN** 某日 L3 粗筛因 LLM 网关整体不可用而失败
- **WHEN** 日批结束
- **THEN** 当日精选池为空且批次状态为 failed
- **AND** 前端选股页展示最近一个成功批次的精选池并标注其日期

### Requirement: 信号时效性校验

精选池标的在进入五层深度分析前，系统 SHALL 以其最新可得状态重新校验（停牌/一字涨跌停/新发重大事件）；校验不通过者 SHALL 从本次分析名单移除并记录移除原因。

#### Scenario: 盘前停牌移除

- **GIVEN** 精选池标的 Z 在深度分析触发前发布停牌公告
- **WHEN** 时效性校验执行
- **THEN** Z 被移除，原因码 `SUSPENDED`，其余标的不受影响

### Requirement: L3 LLM 排雷粗筛

系统 SHALL 对 L2 Top-N 候选逐只执行 LLM 粗筛（quick profile），输入含综合分、因子贡献摘要与最近事件；输出 SHALL 满足合同：`verdict ∈ {keep, drop}` 且 `reason ≤ 50 字`；单只调用失败 SHALL 按 keep 降级处理并记 trace warning，不阻断本批其他标的。

#### Scenario: 事件雷剔除

- **GIVEN** 候选 X 综合分排名第 5，但最近事件含「收到证监会立案告知书」
- **WHEN** 执行 L3 粗筛
- **THEN** X 的 verdict 为 drop，reason 提及立案
- **AND** 该 keep/drop 决策落库

#### Scenario: 单只失败降级

- **GIVEN** 一批 50 只候选，其中 1 只的 LLM 调用抛出 typed error
- **WHEN** 批次执行
- **THEN** 其余 49 只正常产出 verdict；失败标的按 keep 处理且 trace 含 warning

### Requirement: 在榜稳定性门槛

标的 SHALL 在**同选股口径**（`screening_batches.selection_mode`，与 L2 榜同 `(trade_date, pool)`）
最近 5 个交易日内处于 L2 Top-N 的天数 ≥ 3（`min_days` 可配置）方可进入精选池。其他口径的日子
不进轴、不打断计数——排序口径换挡（factor↔fallback）SHALL NOT 把在榜连击清零重攒。`as_of`
当日不在榜（含当日无榜单行）SHALL 无资格。批次行缺 `selection_mode` 的日子按同模式计入；
连续在榜计数（`consecutive_days_in_top`）保留原语义，仅供精选池 `consecutive_days` 信息列使用。

轴模式来源：精选池资格判定发生在当日批次行落库**之前**（批次行与池行同事务最后落库），当日
批次行在判定时必然不存在——资格判定 SHALL 以批次自身已知的 `selection_mode` 定轴（该值在 L2
打分前即已确定），MUST NOT 依赖「读取当日批次行」获取模式，MUST NOT 因当日批次行不存在而
退化为跨口径混合 5 日轴。全轴滚动降级（不猜模式）仅保留给无法确定模式的带外调用（如对存量
数据的查询）；日批路径 MUST NOT 走到该降级。

#### Scenario: 断档重新计数

- **GIVEN** 标的 Y 在同口径第 1、2 日在榜，第 3 日跌出 Top-N，第 4、5 日重新在榜
- **WHEN** 第 5 日评估精选池资格
- **THEN** Y 的同模式窗口命中数为 4，进入精选池（旧契约「断档重新计数 → 不进池」已废止：
  断档不再清零门槛计数，仅影响信息列）
- **AND** 连续在榜信息列（`consecutive_days_in_top`）如实记 2

#### Scenario: 口径换挡不清零重攒

- **GIVEN** 标的 Y 在因子口径第 1、2 日在榜，第 3、4 日为流动性口径（Y 不在榜），第 5 日回到
  因子口径且 Y 在榜
- **WHEN** 第 5 日评估精选池资格
- **THEN** 同模式轴命中第 1、2、5 日 = 3，进入精选池
- **AND** 连续在榜信息列如实记 1（两口径并存，信息不冒充）

#### Scenario: 命中不足仍无资格

- **GIVEN** 标的 Y 在同口径近 5 个交易日仅 2 日在榜
- **WHEN** 评估精选池资格
- **THEN** Y 不进入精选池（`min_days=2` 时进入，可配置语义保留）

#### Scenario: 当日不在榜无资格

- **GIVEN** 标的 Y 近 5 个同模式交易日命中 4 次但当日不在榜
- **WHEN** 当日评估精选池资格
- **THEN** 命中数记 0，不进入精选池

#### Scenario: 日批路径同模式轴生效

- **GIVEN** 当日 `selection_mode=factor` 且当日批次行尚未落库（资格判定先于批次行落库）；
  标的 Z 在因子口径近 5 个交易日命中 3 次，且 fallback 日的榜不含 Z
- **WHEN** 日批计算精选池资格
- **THEN** 轴仅含同模式交易日，Z 的命中数为 3，进入精选池
- **AND** 混合轴口径下 Z 仅命中 2 次的旧行为不复发（fallback 日不稀释因子口径命中）

#### Scenario: 无模式带外调用降级保留

- **GIVEN** 调用未显式提供模式，且 `as_of` 批次行缺 `selection_mode`（如对存量数据的查询）
- **WHEN** 计算滚动命中
- **THEN** 退回全轴滚动（不猜模式），行为与既有契约一致

### Requirement: 日批排程与手动补跑

选股日批 SHALL 注册为统一日批任务（与判定 / 盯市 / 快照 / 结算链同一注册表），排程为工作日 15:40（Asia/Shanghai，晚于行情快照任务 15:31），并 SHALL 经统一通道提供运行历史（含 `source=scheduled/manual`）与手动补跑；快照未就绪时该批次 SHALL fail loud（批次标记 failed、不产出精选池），MUST NOT 以跳过或空池冒充成功。

#### Scenario: 排程注册可见

- **GIVEN** 调度器已启动
- **WHEN** 请求日批运行状态接口
- **THEN** 返回任务清单含选股任务的排程（工作日 15:40 Asia/Shanghai）与下次触发时间
- **AND** 其运行历史含每次触发的开始/结束时间与结果摘要（`l1_passed/l2_top/l3_keep/pool_size` 或错误信息）

#### Scenario: 快照未就绪 fail loud

- **GIVEN** 当日快照缺失（快照库为空或数据日期早于当日）
- **WHEN** 选股日批触发
- **THEN** 该批次状态为 failed、当日精选池零行
- **AND** 运行历史摘要含可判读的失败原因

#### Scenario: 手动补跑

- **GIVEN** 当日选股日批失败
- **WHEN** 运维经统一通道手动补跑
- **THEN** 以 `source=manual` 落新运行行并执行同一编排
- **AND** 成功批次恢复产出精选池

### Requirement: 批次历史查询

系统 SHALL 提供选股批次历史只读接口：按交易日期倒序返回近 N 批次，字段含 日期、状态（ok / failed）、各层计数（`l1_passed` / `l2_top` / `l3_keep`）、精选池数量（`pool_size`）、选择模式（`factor` / `fallback`）、错误信息与起止时间；库为空时 SHALL 返回空列表而非错误；接口 SHALL NOT 暴露写操作。

#### Scenario: 历史字段齐备

- **GIVEN** 库中含 1 条成功批次与 1 条失败批次
- **WHEN** 请求批次历史
- **THEN** 返回两条（日期倒序），成功批次含各层计数与池数、失败批次含错误信息

#### Scenario: 空库不报错

- **GIVEN** 尚无任何批次
- **WHEN** 请求批次历史
- **THEN** 返回 200 与空列表

### Requirement: 无可打分因子降级通道

系统 SHALL 在 L2 打分器拒绝打分的条件成立时（无 active 因子，或全部 active 因子无有效 IC 记录，
或全部 active 因子的 IC 样本不足以估计权重）进入显式降级通道：单因子在近 60 个交易日的 RankIC
记录数少于 **10** 条时 SHALL 不参与打分（权重按 0 处理），并在批次日志披露被排除的因子 id 与样本数；
全部因子均被排除时 L2 SHALL 被显式跳过（MUST NOT 静默等权、MUST NOT 伪造因子权重或 IC、MUST NOT
用 1–3 个样本估计权重）；系统 SHALL 以确定性流动性过渡排序产出 Top-N 候选——近 20 日日均成交额降序、
同额按标的代码升序——并照常落 L2 全量名单（在榜稳定性门槛照常累计）、照常执行 L3 粗筛与精选池落库；
批次 SHALL 标注选择模式 `selection_mode ∈ {factor, fallback}` 并经批次历史接口、池接口与选股页横幅
三处披露，披露文案 SHALL 明示该排序为流动性过渡规则、非因子信号。因子库恢复有可打分因子（含样本数
达标）后，后续批次 SHALL 自动回到 `factor` 路径（降级为死分支，无配置开关）。降级通道 MUST NOT
吞掉其他失败：L1/L3/池等其余任一步骤失败时批次仍 SHALL 记 failed、不产出精选池。

池接口 SHALL 同时返回 `factor_signal` 块：逐 active 因子给出 `{id, ic_samples, min_samples, eligible, expected_eligible_date}`，并给出批次级 `{selection_mode, reason, expected_factor_mode_date}`；`reason` SHALL 逐字说明被排除原因（如「IC 样本不足（门槛 10）」），`expected_factor_mode_date` SHALL 取各因子预计达标日的**最早值**（按工作日推算、不含节假日；已达标或无 IC 记录时为 `null`）。样本数与日期 MUST NOT 以估算值冒充精确读数——无 IC 记录时 `ic_samples=0`、日期为 `null`。

(Previously: 触发条件仅为「无 active 因子，或全部 active 因子无有效 IC 记录」；只要存在任意 IC 记录即视为可打分，3 个样本也会被用于估计权重；池接口只披露 selection_mode 与文案，不披露逐因子样本与预计恢复日期。)

#### Scenario: 库空降级产出

- **GIVEN** 因子库无 active 因子、当日快照就绪
- **WHEN** 选股日批运行
- **THEN** 批次状态为 ok 且 `selection_mode=fallback`
- **AND** L2 名单与精选池照常产出（候选按近 20 日日均成交额降序，`factor_contribs` 为空）

#### Scenario: IC 样本不足降级

- **GIVEN** 因子库有 1 个 active 因子，但近 60 个交易日只有 3 条 RankIC 记录
- **WHEN** 选股日批运行
- **THEN** 批次状态为 ok 且 `selection_mode=fallback`
- **AND** 日志披露该因子因样本不足被排除（含因子 id 与样本数）
- **AND** L2 名单与精选池照常产出，`factor_contribs` 为空

#### Scenario: 单因子样本不足被排除

- **GIVEN** 因子库有 2 个 active 因子，A 有 60 条 RankIC 记录、B 只有 3 条
- **WHEN** 选股日批运行
- **THEN** 批次 `selection_mode=factor`
- **AND** 综合分只含 A 的贡献分解，B 不出现在 `factor_contribs`

#### Scenario: 三处披露

- **GIVEN** 最近成功批次为降级批次
- **WHEN** 读取池接口与批次历史接口
- **THEN** 两处均含 `selection_mode=fallback`，池接口另含明示「非因子信号」的披露文案
- **AND** 选股页展示降级披露横幅

#### Scenario: 池接口披露逐因子就绪度

- **GIVEN** 3 个 active 因子分别有 4/3/0 条 IC 记录，门槛 10
- **WHEN** 读取池接口
- **THEN** `factor_signal.factors` 逐因子给出 `ic_samples` 与 `eligible=false`
- **AND** `expected_factor_mode_date` 为最早可达标日；`reason` 含「IC 样本不足」字样

#### Scenario: 恢复自动切回

- **GIVEN** 因子库已含可打分因子（active 且 IC 样本数 ≥ 10、Σ|IC 均值| > 0）
- **WHEN** 选股日批运行
- **THEN** 批次 `selection_mode=factor` 且 L2 走因子打分路径（Top-N 携带贡献分解）

#### Scenario: 降级不吞失败

- **GIVEN** 因子库无 active 因子，且 L3 粗筛因 LLM 网关整体不可用而失败
- **WHEN** 选股日批运行
- **THEN** 批次状态为 failed、当日精选池零行（fail-closed 语义不因降级通道放宽）

### Requirement: 因子榜与流动性榜秩相关披露

`selection_mode=factor` 的选股批次 SHALL 在批次 summary 中携带 `factor_liquidity_rank_corr`（对同一 L1 通过标的集，因子综合分排序与近 20 日日均成交额降序排序的 Spearman 秩相关，取值 [-1, 1]）与 `rank_corr_samples`（参与计算的标的数，等于该批 L1 通过数）；秩相关 SHALL 以秩变换 + Pearson 实现，MUST NOT 引入 scipy 依赖。`selection_mode=fallback` 的批次 MUST NOT 携带该字段。披露 MUST NOT 影响排序本身（只读读数，零回溯）。

#### Scenario: factor 批次披露读数

- **GIVEN** 某选股日批以 `selection_mode=factor` 完成且 L1 通过 3,986 只
- **WHEN** 读取该批次 summary
- **THEN** `factor_liquidity_rank_corr` 为 [-1, 1] 内有限浮点数，`rank_corr_samples` = 3986
- **AND** 批次历史接口返回同一对字段

#### Scenario: fallback 批次不携带

- **GIVEN** 某选股日批因无可打分因子降级为 `selection_mode=fallback`
- **WHEN** 读取该批次 summary
- **THEN** 不含 `factor_liquidity_rank_corr` 与 `rank_corr_samples` 字段

#### Scenario: 两榜完全一致时读数为 1

- **GIVEN** L1 通过集上因子综合分降序与近 20 日日均成交额降序给出完全相同的标的次序
- **WHEN** 计算披露读数
- **THEN** `factor_liquidity_rank_corr` = 1.0（浮点容差 1e-9）

### Requirement: 精选池行携带股票名

选股日批落精选池行时，每行 SHALL 携带 `stock_name`（取自**同一交易日**快照记录的 `name`，
主档与小票通道同一落库契约）；池读取接口（最近成功池与按日池查询）的池行 SHALL 透传该字段。
快照行 name 缺失或为空时，池行 `stock_name` SHALL 落空串且流水线 SHALL 记 warning，批次
MUST NOT 因此失败——`stock_name` 为纯展示字段，不参与精选池资格判定与排序，不适用池行
决策字段的 fail loud 语义。存量迁移前的历史池行该字段为 NULL（读取透传为 `null`），同一
`(trade_date, pool)` 幂等补跑即自动补名；系统 MUST NOT 要求专门回填脚本。

#### Scenario: 池行透传快照名称

- **GIVEN** 某交易日快照中标的 `600519` 的 `name` 为「贵州茅台」，该标的经 L1/L3/在榜门槛入选精选池
- **WHEN** 该批次落库并读取池接口
- **THEN** 该池行 `stock_name` 为「贵州茅台」
- **AND** 池行其余字段（symbol、composite_score、rank、consecutive_days、l3_verdict、l3_reason、factor_contribs）与既有契约逐位一致

#### Scenario: 缺名降级不阻断批次

- **GIVEN** 某交易日快照中标的 `600001` 的 `name` 为空，该标的入选精选池
- **WHEN** 该批次落库
- **THEN** 该池行 `stock_name` 为空串，批次状态仍为 ok
- **AND** 流水线日志含该标的缺名 warning
- **AND** 其余池行不受影响

#### Scenario: 存量库无感迁移

- **GIVEN** 存量 `selection_pool` 表无 `stock_name` 列且含历史池行
- **WHEN** 新代码首次初始化选股库
- **THEN** 列经幂等 ALTER 补齐，历史池行保留且该字段为 NULL
- **AND** 池读取接口对历史行返回 `stock_name: null`

#### Scenario: 幂等补跑自动补名

- **GIVEN** 当日精选池已落库（迁移前落的历史行或缺名行）
- **WHEN** 同一 `(trade_date, pool)` 手动补跑且快照名称可得
- **THEN** 该日池行按 upsert 语义整体替换，`stock_name` 补为快照名称
- **AND** 无需任何专门回填操作

### Requirement: 选股规则运行时配置

系统 SHALL 提供选股规则运行时配置，可配置项恰为三项：

- `min_trading_days`：L1 上市交易日下限，整数，区间 [1, 250]，默认值 =
  `constraints.MIN_TRADING_DAYS`（60）；
- `min_avg_amount_20d`：L1 近 20 日日均成交额下限（元），数值，区间 [1e6, 1e9]，
  默认值 = `constraints.MIN_AVG_AMOUNT_20D`（5e7）；
- `l2_top_n`：L2 Top-N 候选数，整数，区间 [1, 500]，默认值 = `pipeline.L2_TOP_N`（100）。

每项 SHALL 按「配置文件 > 环境变量 > 默认值」独立解析来源；配置文件为
`data/settings/screening_rules.json`（路径 SHALL 可经 `SCREENING_RULES_CONFIG_PATH` 覆盖），
环境变量为 `SCREENING_MIN_TRADING_DAYS` / `SCREENING_MIN_AVG_AMOUNT_20D` / `SCREENING_L2_TOP_N`。

读取端点 `GET /api/settings/screening-rules` SHALL 返回逐项生效值、来源
（`file` / `env` / `default`）、合法区间、默认值与环境变量披露值；文件缺失、损坏或字段
非法时 SHALL 按项回退到环境变量或默认值，并如实披露文件状态（`missing` / `ok` /
`corrupt` / `invalid`），MUST NOT 返回 500，MUST NOT 以默认值冒充已保存设置。

保存端点 `PUT /api/settings/screening-rules` SHALL 对三项**整体**校验（类型、区间、布尔值
排除）：任一项非法 SHALL 返回 400 且文件与运行状态不变；全部合法 SHALL 原子写设置文件
（含 `updated_at`）并返回与读取同形的生效态。

生效时机：主档选股日批（排程触发与手动补跑同口径）SHALL 在批次开始时解析一次配置并全程
使用该值；运行中批次 MUST NOT 受保存影响，变更于下一批次自动应用。本配置 MUST NOT 影响：
小票通道档位、L3 粗筛行为、稳定性门槛口径、执行层风控门禁。无配置文件且无环境变量时，
主档日批行为 MUST 与引入本配置前逐位一致。

#### Scenario: 默认值与现状逐位一致

- **GIVEN** 无配置文件且未设置任何相关环境变量
- **WHEN** 读取选股规则配置
- **THEN** 三项生效值分别为 60、5e7 元、100，来源均为 `default`
- **AND** 主档日批的 L1 过滤与 L2 截断行为与既有常量口径一致

#### Scenario: 保存后下一批次生效

- **GIVEN** 当前生效值为默认（60 / 5e7 / 100）
- **WHEN** `PUT /api/settings/screening-rules` 提交 80 / 8e7 / 50
- **THEN** 端点返回生效值 80 / 8e7 / 50、来源 `file`
- **AND** 重新读取返回同一生效态
- **AND** 其后运行的第一个主档批次按新值过滤与截断

#### Scenario: 非法值整体拒绝

- **GIVEN** 配置文件已存在合法保存值
- **WHEN** `PUT` 提交中 `min_trading_days=0`（其余项合法）
- **THEN** 端点返回 400
- **AND** 配置文件内容保持不变，读取端点生效值不变

#### Scenario: 环境变量披露

- **GIVEN** 无配置文件且 `SCREENING_L2_TOP_N=50`
- **WHEN** 读取选股规则配置
- **THEN** `l2_top_n` 生效值为 50、来源 `env`
- **AND** 响应披露该环境变量值 50

#### Scenario: 损坏文件如实降级

- **GIVEN** 配置文件内容不可解析
- **WHEN** 读取选股规则配置
- **THEN** 系统回退到环境变量或默认值，文件状态披露为 `corrupt`
- **AND** MUST NOT 返回 500

#### Scenario: 运行中批次不受保存影响

- **GIVEN** 一个主档批次正在运行且使用生效值 Top-N=100
- **WHEN** 批次运行期间保存 Top-N=50
- **THEN** 该批次仍以 100 完成并落库
- **AND** 下一批次起以 50 运行

#### Scenario: 小票通道不受影响

- **GIVEN** 选股规则配置已保存 `min_avg_amount_20d=8e7`
- **WHEN** 小票通道批次运行
- **THEN** 其 L1 档位仍为 `MICROCAP_THRESHOLDS`（流动性下限 1000 万），不读配置值

### Requirement: 精选池自动深度分析

系统 SHALL 在每个工作日选股日批结束后，自动对最新成功精选池执行深度分析，无需人工触发。

- 分析名单 MUST 取自最新成功批次，且其 `trade_date` SHALL 为「当日」或「前一交易日」（按快照
  交易日历判定；日历缺失时不猜、退回仅当日）。批次日更旧时 SHALL 跳过（`skipped_stale_pool`），
  MUST NOT 用过期池冒充当日结果。接受前一交易日的池（选股批深夜补跑的常态产物）时 SHALL 在
  摘要 `stale_batch` 披露批次日，且信号时效性校验照常执行。
- 单次自动分析标的数 SHALL 受 `AUTO_POOL_ANALYSIS_MAX_SYMBOLS` 约束（默认 10，正整数）；按池内
  `rank` 升序取前 N。
- 每条 `(trade_date, symbol)` SHALL 至多创建一次自动分析会话（幂等）；人工补跑同一日 MUST NOT
  重复建会话或重复入队；已 `completed` 的组合 MUST NOT 重复消费分析；失败重派是唯一例外——
  行状态为 `failed` / `dispatch_failed` / `session_failed` 时 SHALL 走**全新会话**重新入队
  （终态会话 MUST NOT 被复用重新入队：快路径不重置会话终态，复用入队即被队列终态轮询判死，
  issue #546），旧会话保留作审计，运行行 `session_id` 由幂等 upsert 更新为新会话。
- 自动分析前 SHALL 执行既有「信号时效性校验」；不通过者移除并落 `screening_removals` 审计，
  其余标的继续。
- 自动分析 SHALL 复用 `AnalyzeQueue` 与 `SCREENING_ANALYZE_CONCURRENCY` 并发上限，并复用既有
  SSE/journal 通道；MUST NOT 绕过队列另起一套非流式执行路径。
- 当日精选池为空、批次日超出上述窗口时，任务 SHALL 以显式 `skipped_*` 原因收尾，MUST NOT 调用
  LLM、MUST NOT 建会话、MUST NOT 以成功空跑掩盖上游失败。
- 运行行状态 SHALL 与会话终态对账：编排开始前，系统 SHALL 把 `queued` / `dispatch_failed` 且
  会话已终结（`completed`/`failed`/`interrupted`）的行回写为 `completed` / `failed`（error 取
  会话 `failure_reason`），在跑会话保持原状；对账失败 SHALL 只记日志、不阻断编排。运维侧
  MUST NOT 只能看到永不离开 `queued` 的运行行（issue #456 缺陷 A）。

(Previously: 每条 `(trade_date, symbol)` SHALL 至多创建一次自动分析会话（幂等）；人工补跑同一日
MUST NOT 重复建会话或重复入队；已 `completed` 的组合 MUST NOT 重复消费分析——失败行重派时实现层
复用旧 `session_id` 重新入队，但终态会话从不被快路径重置为 `running`，入队即被队列终态轮询判死
（10-28 恢复实操 9 只复用会话秒灭，issue #546）；旧会话事件流与新会话混写还会破坏 SSE `after_seq`
重放契约。)

#### Scenario: 当日池自动出票并分析

- **GIVEN** 当日选股批次 `status=ok`、`pool_size>0`，且 `AUTO_POOL_ANALYSIS_ENABLED=1`
- **WHEN** `auto_pool_analysis_daily` 在 16:22 触发
- **THEN** 系统按 rank 取前 N 个标的，为每个标的创建独立 `analysis` 会话并入队
- **AND** `pool_analysis_runs` 为每条 `(trade_date, symbol)` 写入一行（含 `session_id`）
- **AND** 运行摘要包含 `pool_size/selected/started/skipped_existing/removed` 计数

#### Scenario: 空池不消费 LLM

- **GIVEN** 当日选股批次成功但 `pool_size=0`
- **WHEN** 自动分析任务触发
- **THEN** 不创建会话、不发起任何 LLM 调用
- **AND** 摘要 `status=skipped_empty_pool`，任务不标记失败

#### Scenario: 前一交易日的补跑池仍被分析

- **GIVEN** 当日选股批次尚未成功，最近成功批次为前一交易日（如深夜补跑产物）
- **WHEN** 自动分析任务触发
- **THEN** 摘要 `status=ok` 且 `stale_batch` 披露该批次日
- **AND** 标的照常创建会话并入队，信号时效性校验照常执行

#### Scenario: 超过前一交易日的旧池不分析

- **GIVEN** 最近成功批次早于前一交易日（选股连续失败多日）
- **WHEN** 自动分析任务触发
- **THEN** 摘要 `status=skipped_stale_pool` 且 `batch_date` 为该旧批次日
- **AND** 不创建会话、不消费 LLM

#### Scenario: 交易日历缺失时退回仅当日

- **GIVEN** 快照库无 `trade_calendar`（日历不可得）
- **WHEN** 自动分析任务触发且最近成功批次为前一交易日
- **THEN** 摘要 `status=skipped_stale_pool`（无历不猜，维持旧严格门槛）

#### Scenario: 同日补跑幂等

- **GIVEN** 同一 `(trade_date, symbol)` 已有 `pool_analysis_runs` 行且状态为 `queued` 或
  `completed`
- **WHEN** 任务被手动补跑
- **THEN** 该标的计入 `skipped_existing`，不重复建会话、不重复入队、不重复消费分析

#### Scenario: 失败行重派走全新会话

- **GIVEN** 某标的的运行行状态为 `failed`（或 `dispatch_failed`）且带旧 `session_id`
- **WHEN** 任务被手动补跑
- **THEN** 系统创建全新会话并入队，运行行 `session_id` 更新为新会话且状态为 `queued`
- **AND** 旧会话保留原状（终态与历史事件不变），MUST NOT 被复用入队

#### Scenario: 会话终态回写运行行

- **GIVEN** 某标的的运行行停在 `queued`，但其会话已 `completed`
- **WHEN** 下一次自动分析编排开始（或对账被调用）
- **THEN** 该行状态 SHALL 回写为 `completed`（`failed` 会话同理回写 `failed` 与失败原因）
- **AND** 对账后的已完成组合不重复入队

#### Scenario: 时效性校验移除停牌标的

- **GIVEN** 池内标的 Z 在分析前停牌
- **WHEN** 自动分析任务执行时效性校验
- **THEN** Z 被移除并记录 `SUSPENDED` 审计行
- **AND** 其余标的照常创建会话与入队

#### Scenario: 单日上限截断

- **GIVEN** 当日精选池有 50 个标的，`AUTO_POOL_ANALYSIS_MAX_SYMBOLS=10`
- **WHEN** 自动分析任务触发
- **THEN** 只处理 rank 1–10 的标的
- **AND** 摘要 `selected=10`，其余不入队

### Requirement: Pool Analysis Dispatch Terminal Status Writeback

The auto pool analysis dispatch record in `pool_analysis_runs` SHALL be updated to the terminal session
status when the associated analysis finishes, instead of remaining `queued` indefinitely.

#### Scenario: Analysis session completes

- GIVEN a `pool_analysis_runs` row exists for `(trade_date, symbol)` with a `session_id`
- WHEN that session transitions to `completed`
- THEN the row status becomes `completed`
- AND `updated_at` is refreshed

#### Scenario: Analysis session fails or is interrupted

- GIVEN a `pool_analysis_runs` row exists for `(trade_date, symbol)` with a `session_id`
- WHEN that session transitions to `failed` or `interrupted`
- THEN the row status becomes the matching terminal status
- AND the row `error` carries the session failure reason prefix (truncated)

#### Scenario: Manual re-run satisfies the same row

- GIVEN the dispatch row still points at a failed session
- AND a later manual pool analysis succeeds for the same symbol and trade date
- WHEN the terminal writeback runs
- THEN the row may point at the newer successful session
- AND the daily brief reads the row's dispatch status and session status separately

### Requirement: 精选池与批次历史按档位查询

选股池读取接口与批次历史接口 SHALL 接受可选 `pool` 查询参数（`main` / `microcap`，即池档位），
缺省 `main`；缺省调用行为与既有契约逐字一致（既有前端、既有测试与运营页口径零变化）。
`pool` 参数取值超出 `main` / `microcap` 时接口 SHALL 返回 422，MUST NOT 静默回退到任一档位。
池接口响应 SHALL 新增批次级 `frontier_gate` 与 `exec_constraints` 字段，取自最近成功批次行：
main 档批次该两字段为 `null`（前端不渲染门禁披露）；microcap 档批次携带其落库值；无成功批次时
均为 `null`。microcap 档尚无成功批次时，池接口 SHALL 返回 `batch_date=null` + 空池列表 + 空态
提示语（不报错），批次历史接口返回空列表（不报错）。

#### Scenario: 缺省参数主档行为不变

- **GIVEN** 库中含 main 与 microcap 两档同日批次
- **WHEN** 不带 `pool` 参数请求池接口与批次历史接口
- **THEN** 池行与批次行均为 main 档数据，既有字段语义与变更前一致
- **AND** 新增的 `frontier_gate` / `exec_constraints` 在 main 档响应中为 `null`
- **AND** 批次历史不出现 microcap 行

#### Scenario: 按档位查询小市值池

- **GIVEN** 库中含 microcap 档成功批次（带 `frontier_gate` 与 `exec_constraints` 落库值）
- **WHEN** 以 `pool=microcap` 请求池接口与批次历史接口
- **THEN** 池行与批次行均为 microcap 档数据，池行字段（symbol、stock_name、composite_score、
  rank、consecutive_days、l3_verdict、l3_reason、factor_contribs）与主档契约一致
- **AND** 池响应 `frontier_gate` 与 `exec_constraints` 为该批次落库值

#### Scenario: 非法档位拒绝

- **GIVEN** 请求带 `pool=foo`
- **WHEN** 请求池接口或批次历史接口
- **THEN** 返回 422，不返回任何档位数据

#### Scenario: 小市值档空态不报错

- **GIVEN** 库中尚无 microcap 档成功批次
- **WHEN** 以 `pool=microcap` 请求池接口与批次历史接口
- **THEN** 池接口返回 200：`batch_date=null`、空池列表、空态提示语
- **AND** 批次历史接口返回 200 与空列表

### Requirement: 选股页池档位切换

选股页精选池区块 SHALL 提供主档池 / 小市值池两档切换，缺省展示主档池；切换 SHALL 加载对应档位
数据，切回主档时主档视图内容与切换前一致。小市值视图 SHALL 展示与主档同构的池表（标的、股票
名称、综合分、连续在榜天数、L3 判定、批次日期），并额外披露通道特有信息：

- **前置门禁横幅**：`frontier_gate=ready` 时明示「前置齐备，可执行候选（仍不自动产生订单）」；
  `observation_only` 时明示观察模式并列出缺失前置项（`delist_pool` / `regime_data` 映射为可读文案）；
  两态 MUST NOT 混淆；
- **执行约束披露**：展示 `exec_constraints` 的单票上限（`suggested_single_cap`）与滑点档位提升
  （`slippage_tier_bump`）；
- **观察通道声明**：明示该通道 v1 仅观察、不向执行链产生订单。

小市值视图 v1 SHALL NOT 提供深度分析触发（不渲染「对精选池跑深度分析」按钮）；主档视图的既有
按钮与队列徽标行为不变。小市值档无成功批次时 SHALL 展示空态（说明尚无小市值批次落库），不以
主档数据或报错冒充。

#### Scenario: 切换到小市值视图展示通道披露

- **GIVEN** 库中含 microcap 档成功批次且门禁为 `observation_only:missing=regime_data`
- **WHEN** 用户在选股页切换到小市值池
- **THEN** 池表展示 microcap 档池行（列同主档）
- **AND** 页面展示观察模式横幅，列出「拥挤度数据」缺失前置
- **AND** 页面展示执行约束（单票上限、滑点档位提升）与「仅观察、不产生订单」声明
- **AND** 页面不渲染深度分析触发按钮

#### Scenario: 门禁就绪两态可区分

- **GIVEN** 库中含 microcap 档成功批次且门禁为 `ready`
- **WHEN** 用户切换到小市值池
- **THEN** 横幅明示「前置齐备，可执行候选」而非观察模式
- **AND** 「不自动产生订单」语义仍然可见

#### Scenario: 切回主档数据不受影响

- **GIVEN** 用户已切换到小市值视图
- **WHEN** 用户切回主档池
- **THEN** 主档池表、批次日期与横幅内容与切换前一致

#### Scenario: 小市值档空态

- **GIVEN** 尚无 microcap 档成功批次
- **WHEN** 用户切换到小市值池
- **THEN** 展示空态提示（尚无小市值批次），不展示主档数据、不报错

### Requirement: 因子当日值缺口披露

L2 打分 SHALL 对每个参与打分的 active 因子统计 as_of 截面上的有效因子值个数（非 NaN，在 L1 通过标的集合上）；有效个数 < `MIN_IC_SAMPLES`（30）的因子 SHALL 记入选股日批运行摘要的 `factor_value_gaps`（逐项含 `factor_id` / `valid_n` / 表达式引用的可选参考字段清单），其当日贡献按既有 NaN → 0 语义为 0。该披露 SHALL NOT 改变打分权重、综合分与排序；无缺口时 `factor_value_gaps` 为空列表。

#### Scenario: 参考字段当日缺口被披露且不影响排序

- **GIVEN** active 因子 F 的表达式为 `log(float_cap)`，as_of 当日侧表无行（F 在 as_of 截面全 NaN）；同批另有 2 条价量因子
- **WHEN** 选股日批 L2 打分执行
- **THEN** 运行摘要 `factor_value_gaps` 含 F（`valid_n == 0`，引用字段 `["float_cap"]`）
- **AND** F 对每只候选的贡献为 0，Top-N 排序与「F 不参与打分」时逐项一致

#### Scenario: 无缺口时披露为空

- **WHEN** 所有参与打分的 active 因子在 as_of 截面的有效值个数均 ≥ 30
- **THEN** `factor_value_gaps == []`，打分结果与披露上线前逐字一致

### Requirement: 池分析派发交付超时与宽限窗口

精选池自动分析的调度入口 SHALL 以 `timeout`（默认 120s）等待派发 prepare 交付；交付超时 SHALL NOT 判定为派发失败，也 MUST NOT 立即丢弃真实摘要。

- 超时后 SHALL 先等待宽限窗口：显式 `grace` 参数优先，否则读环境变量 `AUTO_POOL_DISPATCH_GRACE_SECONDS`（默认 120s）；环境变量非数值或负数 SHALL 告警并回退默认值。
- 宽限窗口内 prepare 返回摘要时 SHALL 原样返回该摘要并标记 `delivered_after_timeout=true`。
- 宽限窗口耗尽仍未返回时 SHALL 取消仍在等待的协程，并返回 `status=timeout_partial`、`dispatch_in_progress=true`，以及仅统计本池当日 `pool_analysis_runs` 行的 `dispatched_so_far` / `queued` 快照；`note` SHALL 说明实际数量以 `pool_analysis_runs` 为准、勿按失败重跑。
- 单候选幂等跳过（`queued` / `completed` 跳过；失败行以全新会话重派）与 `session_failed` / `dispatch_failed` 留痕语义 SHALL 保持不变。

#### Scenario: 交付超时但在宽限窗口内完成

- **GIVEN** prepare 交付耗时超过 `timeout` 但在 `grace` 内完成
- **WHEN** 调度入口等待派发结果
- **THEN** 返回 prepare 真实摘要且 `delivered_after_timeout=true`
- **AND** MUST NOT 返回 `timeout_partial` 或空结果

#### Scenario: 超过宽限窗口回退本池快照

- **GIVEN** prepare 交付超过 `timeout + grace`，且主池与小票池当日均有运行行
- **WHEN** 小票池调度入口超时回退
- **THEN** 返回 `status=timeout_partial`、`dispatch_in_progress=true`
- **AND** `dispatched_so_far` / `queued` 只统计小票池当日行，主池行不混入
- **AND** `note` 引用 `pool_analysis_runs` 并提示勿按失败重跑

#### Scenario: 宽限窗口环境变量非法回退

- **GIVEN** `AUTO_POOL_DISPATCH_GRACE_SECONDS` 为非数值或负数
- **WHEN** 解析宽限窗口
- **THEN** SHALL 告警并回退默认 120s
