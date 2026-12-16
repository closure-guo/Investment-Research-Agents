# Delta for track-record

## ADDED Requirements

### Requirement: 政策段登记与当前段头条

系统 SHALL 把每一次**决策政策切换**（提示词或节点逻辑改变了「输出什么方向的观点」）登记为 `agents` 表的一个版本（track-record-versioning），切换点前后 SHALL 各有一段（含起点段），并 SHALL 以切换生效时间为界把存量观点按 `created_at` 回填归属到对应 `version_seq`。回填 SHALL 幂等且 MUST NOT 触碰冻结字段。未登记任何切换点时，系统 SHALL 识别为「分段未启用」并在读数中如实披露（`epochs_registered: false`），MUST NOT 把跨政策段合计当作当前政策的表现。

战绩总览、组合净值曲线与观点线成绩单 SHALL 接受政策段过滤（查询参数 `version`：整数段号或 `all`；响应字段 `version_seq`）；缺省 SHALL 取**当前政策段**（`retired_at` 为空的最新版本）作为头条口径，并带 `version_seq` 与 `epoch_label`；显式请求全段（`version=all`）时 SHALL 返回跨段合计并标注 `cross_epoch: true`。样本门槛按过滤后的样本判定，MUST NOT 用其他政策段的样本补足。

首个 SHALL 登记的切换点为 **2026-11-23 受众可执行性约束（不做空）**。其余候选切换点（11-06 决策契约修复、11-28 波动率自适应结算带宽）由登记任务核对部署记录后定夺，定夺依据 SHALL 写入登记的 note 字段。

#### Scenario: 未登记库如实披露

- **GIVEN** `agents` 表为空、全部存量观点 `version_seq` 为 NULL
- **WHEN** 请求战绩总览
- **THEN** 响应 SHALL 含 `epochs_registered: false` 与 `cross_epoch: true`
- **AND** 合计读数 SHALL NOT 被标注为当前政策的表现

#### Scenario: 登记后按段回填

- **GIVEN** 登记 2026-11-23 不做空切换（含起点段）
- **WHEN** 执行回填
- **THEN** `created_at` 早于切换生效时间的存量观点 SHALL 归属起点段、不早于的 SHALL 归属当前段
- **AND** 再次执行回填 SHALL 得到相同归属，且冻结字段逐字节不变

#### Scenario: 头条默认当前段

- **GIVEN** 已登记两个政策段，前一段有 71 条方向结算、当前段方向结算为 0
- **WHEN** 不带 `version` 请求总览
- **THEN** 胜率 SHALL 为 null、`settled` SHALL 为 0
- **AND** 响应 SHALL 带 `version_seq` 与 `epoch_label`

#### Scenario: 显式全段标注跨段

- **GIVEN** 同上
- **WHEN** 携带 `version=all` 请求总览
- **THEN** SHALL 返回两段合计读数并标注 `cross_epoch: true`

#### Scenario: 净值按段起算

- **GIVEN** 已登记两个政策段
- **WHEN** 不带 `version` 请求组合净值曲线
- **THEN** 曲线 SHALL 只含当前段观点，起点 SHALL 为当前段首个入场日
- **AND** 携带 `version=all` 时 SHALL 标注 `cross_epoch: true`

### Requirement: 未及持仓样本单列

superseded 结算中退出日与入场日为同一交易日（持仓 0 天、退出价即入场价）的观点 SHALL 归入独立终态 `not_held`（同族先例 `duplicate_of_day`：无结算读数、不计统计分母），MUST NOT 记为 `resolved_neutral`，MUST NOT 进入胜率分母、中性带计数、回避判定或校准分桶；`raw_return` / `excess_return` SHALL 为 NULL。总览 SHALL 以 `not_held` 计数单列披露，该计数 MUST NOT 并入统计分母（胜率 / `settled`）。

该终态 SHALL 仅由「持仓 0 天」这一确定性事实触发；持仓 ≥ 1 个交易日的 superseded 观点维持既有结算数学（update-superseded-excess）不变。存量已记为 `resolved_neutral` 且 `resolution_rule='superseded'`、退出价等于结算入场价的观点，统计读取时 SHALL 按同一判据排除，历史行 MUST NOT 回改。

#### Scenario: 零持仓 superseded 不记中性

- **GIVEN** 旧观点入场日为 D+1（次日收盘），同标的在 D+1 出现反向新观点，结算批次末 bar 日期为 D+1
- **WHEN** 执行 superseded 结算
- **THEN** 该观点 SHALL 落 `not_held`，`raw_return` / `excess_return` SHALL 为 NULL
- **AND** 胜率、带内中性计数与校准分桶均 SHALL NOT 计入该观点

#### Scenario: 有持仓日维持既有结算

- **GIVEN** superseded 观点的退出日晚于入场日至少 1 个交易日
- **WHEN** 执行 superseded 结算
- **THEN** SHALL 沿用既有收益 / 超额 / 中性带判定，行为不变

#### Scenario: 存量零持仓行读取时排除

- **GIVEN** 库内 11 条 `resolved_neutral` 且 `resolution_rule='superseded'`、退出价等于结算入场价的历史观点
- **WHEN** 请求总览
- **THEN** 这 11 条 SHALL 不计入带内中性计数与样本量
- **AND** 这 11 条的库内状态 SHALL 保持不变

#### Scenario: 总览单列披露

- **WHEN** 请求总览
- **THEN** 响应 SHALL 含 `not_held` 计数

### Requirement: supersede 结算行情新鲜度门

superseded 结算以结算序列末 bar 作为退出价与退出日，因此执行前 SHALL 校验末 bar 日期不早于本批结算交易日（按快照交易日历判定的最近已收盘交易日；日历不可得时退回「不早于被取代观点的创建日」）。末 bar 陈旧时 SHALL 跳过该观点（计入摘要 `skipped_stale_feed`，观点保持 `open`），由同日后续批次重试，MUST NOT 用陈旧 bar 的价格充当退出价。行情取数失败（空序列）维持既有 `skipped` 语义，MUST NOT 并入 `skipped_stale_feed`。本条 MUST NOT 改变到期（horizon）结算路径与其价格口径（新浪 hfq fail-closed）。

#### Scenario: 末 bar 陈旧跳过

- **GIVEN** 结算交易日为 T，某标的结算序列末 bar 日期为 T−2
- **WHEN** 该标的旧观点满足 supersede 条件
- **THEN** 本批 SHALL 不写结算结果，观点保持 `open`，摘要 `skipped_stale_feed` 计数加 1

#### Scenario: 末 bar 为结算日照常结算

- **GIVEN** 末 bar 日期等于结算交易日 T
- **WHEN** 执行 superseded 结算
- **THEN** SHALL 以该 bar 收盘价为退出价照常结算

#### Scenario: 日历不可得时以创建日为界

- **GIVEN** 交易日历不可得，末 bar 日期早于被取代观点的创建日
- **WHEN** 执行 superseded 结算
- **THEN** SHALL 判为陈旧并跳过

#### Scenario: 空序列维持既有语义

- **GIVEN** 结算序列为空
- **WHEN** 执行 superseded 结算
- **THEN** SHALL 计入 `skipped`，`skipped_stale_feed` MUST NOT 增加

### Requirement: 回避依据分桶

系统 SHALL 为每条方向为中性（回避类）的观点在入库时写入结构化回避依据 `avoidance_basis`，取值为单值枚举：`parameter_gap`（可执行参数缺口）/ `technique_unconfirmed`（技术未确认）/ `evidence_balanced`（多空对峙）/ `valuation_odds`（估值或赔率不足）/ `data_insufficient`（关键数据缺失）/ `risk_event`（风险事件）/ `holdings_unknown`（持仓状态未申报）/ `other`。取值 SHALL 来自终稿决策的结构化字段（`TradeDecision.avoidance_basis`，可选字段），MUST NOT 由事后对自由文本的规则匹配推断；终稿未申报或取值不在枚举内时 SHALL 取 `other` 并保留终稿理由原文引用，且 MUST NOT 因此打回或中断管线。`avoidance_basis` 属冻结快照字段。

回避判定统计 SHALL 支持按 `avoidance_basis` 分桶输出 {依据, 已判定数, 回避正确率}；桶内已判定数低于门槛（默认 10）时正确率 SHALL 为 null 并带 `insufficient_sample` 标注。枚举的初始取值集 SHALL 以近两周自动池分析回避理由的人工分桶结果定稿（多标签取终稿申报的主因）。

#### Scenario: 入库写入依据

- **GIVEN** 终稿 watch 决策申报 `avoidance_basis=parameter_gap`
- **WHEN** 观点入库
- **THEN** 该观点 `avoidance_basis` SHALL 为 `parameter_gap` 并随快照冻结

#### Scenario: 分桶统计

- **GIVEN** `data_insufficient` 桶已判定回避观点 14 条（对 12 / 错 2），`other` 桶 6 条
- **WHEN** 请求回避判定统计
- **THEN** `data_insufficient` 桶 SHALL 返回 {已判定 14, 回避正确率 0.857}
- **AND** `other` 桶正确率 SHALL 为 null 并带 `insufficient_sample`

#### Scenario: 未申报归 other 不打回

- **GIVEN** 终稿 watch 决策未申报 `avoidance_basis`
- **WHEN** 观点入库
- **THEN** `avoidance_basis` SHALL 为 `other`，记录终稿理由原文引用
- **AND** 管线 SHALL NOT 因该字段缺失打回或中断

### Requirement: 观点分析轨道标签

每条观点入库时 SHALL 写入分析轨道 `analysis_track`（`pool_factor`：精选池自动分析，含主档与小票通道 / `user`：用户发起的分析），由会话来源确定性映射（会话 `source` 为 `auto_pool` 或 `auto_pool_microcap` → `pool_factor`，其余 → `user`），MUST NOT 由模型自报。该字段属冻结快照字段。观点列表 SHALL 支持按 `analysis_track` 过滤；战绩总览、组合净值与观点线成绩单 SHALL 支持按轨道取样本，并在缺省读数中标注所含轨道，两轨样本 MUST NOT 在未标注的情况下混入同一读数。

#### Scenario: 自动池分析落 pool_factor

- **GIVEN** 会话 `source=auto_pool_microcap`，分析终稿入库
- **WHEN** 观点写入
- **THEN** `analysis_track` SHALL 为 `pool_factor`

#### Scenario: 用户分析落 user

- **GIVEN** 用户手动发起的深度分析，会话 `source` 不属自动池来源
- **WHEN** 观点写入
- **THEN** `analysis_track` SHALL 为 `user`

#### Scenario: 按轨道取样本

- **GIVEN** `pool_factor` 轨 391 条观点、`user` 轨 13 条
- **WHEN** 携带 `analysis_track=pool_factor` 请求总览
- **THEN** 读数 SHALL 只含 `pool_factor` 轨并标注 `analysis_track`
