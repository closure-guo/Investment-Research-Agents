# decision-outcome Specification

## Purpose
TBD - created by archiving change expose-decision-outcomes. Update Purpose after archive.
## Requirements
### Requirement: 决策查询 API

系统 SHALL 提供只读查询端点，将 `decision_log` 中的决策记录与结算结果暴露给前端。列表端点 `GET /api/decisions` SHALL 支持按 `ticker` 与 `status` 过滤，默认按决策时间倒序返回；统计端点 `GET /api/decisions/stats` SHALL 返回聚合战绩。两个端点 SHALL NOT 触发任何写操作，查询失败 SHALL 返回结构化错误而非 500 堆栈。

#### Scenario: 返回决策列表

- **WHEN** 前端请求 `GET /api/decisions`
- **THEN** 系统 SHALL 返回 `decision_log` 全部记录，按 `timestamp` 倒序
- **AND** 每条记录含 decision_id / session_id / timestamp / ticker / name / action / entry_price / stop_loss / target_price / confidence / status / settled_at / settle_price / hold_days / decision_return / benchmark_return / decision_excess

#### Scenario: 按状态过滤

- **WHEN** 请求 `GET /api/decisions?status=hit_target`
- **THEN** 系统 SHALL 只返回 `status=hit_target` 的记录
- **AND** status 取值限定为 open / hit_stop / hit_target / expired，非法取值 SHALL 返回 422

#### Scenario: 按股票过滤

- **WHEN** 请求 `GET /api/decisions?ticker=600519`
- **THEN** 系统 SHALL 只返回该 ticker 的决策记录
- **AND** ticker 与 status 过滤条件 SHALL 可组合（AND 语义）

#### Scenario: 聚合战绩统计

- **WHEN** 前端请求 `GET /api/decisions/stats`
- **THEN** 系统 SHALL 返回：总决策数、open 数、各结算状态计数、已结算决策的胜率（`decision_return > 0` 占比）、平均 `decision_return`、平均 `decision_excess`
- **AND** 胜率与均值 SHALL 只基于已结算记录（open 不计入）
- **AND** `decision_excess` 为 null 的记录 SHALL 从超额均值中剔除（不当作 0）

#### Scenario: 空表与无已结算记录

- **GIVEN** `decision_log` 为空或无任何已结算记录
- **WHEN** 请求 stats 端点
- **THEN** 计数类字段 SHALL 返回 0
- **AND** 胜率与均值字段 SHALL 返回 null（而非 0 或报错），由前端展示为「暂无数据」

### Requirement: 决策落库

每个产出的观点 SHALL 写入 `predictions` 表（取代原 `decision_log`）：不再只记 approve，**reject、hold/watch、neutral 方向的观点同样落库**（全量记录）。记录 SHALL 含观点快照（rationale_snapshot，写入后冻结）、direction（action 映射：buy→long、**sell 按 `sell_type` 分型——`exit`→neutral（回避判定语义）、`short`→short、未申报→short（历史形态/回测腿语义不变）**、hold/watch→neutral）、confidence、entry_price（**参考价**：决策时点实时价或最近收盘，注明口径，供展示与盯市）、horizon_days（显式写入，默认取配置项 `OUTCOME_DEFAULT_HORIZON_DAYS`，默认值 20 交易日）、source_type（backtest/live）、权威 created_at（服务端生成）。参考价不可得时 SHALL 存档并记 WARN，状态保持 open（判定不依赖参考价）。neutral 观点判定后 `status` SHALL 落终态 `avoidance`（细粒度结果在 `avoidance_status`），离开 open 池。

**结算入场价与参考价分离**：结算任务 SHALL 按标准化口径从行情派生 `settle_entry_price`——**决策归属日（created_at 所在日）收盘价**；决策产出时间在当日收盘后的取**次一交易日收盘价**；决策归属日非交易日的取其后首个交易日收盘价。派生值随判定结果落库（判定产出，写入后冻结可审计）；`raw_return` / `excess_return` SHALL 基于 `settle_entry_price` 计算，SHALL NOT 基于参考价。TradeDecision 申报的 entry_price / stop_loss / target_price SHALL 随观点快照冻结写入 rationale_snapshot（供审计），SHALL NOT 参与任何结算计算。

写入 SHALL NOT 阻断业务管线（旁路失败仅日志，不影响报告产出）。
(Previously: entry_price 为「参考价，注明口径」——实现取实时 quote 优先、K 线最新收盘兜底；horizon_days 不写入，全落表默认 252；申报价不参与落库；判定收益基于参考价计算（与回测腿入场口径不可比）。另本次收敛 rationale_snapshot 需求——「完整分析原文」不再要求入快照，收敛为「观点摘要字段 + 申报价位」，完整原文改由 `session_id` 关联会话报告。update-exit-avoidance-semantics：direction 此前为「buy→long、sell→short、hold/watch→neutral」——exit 叙事的反弹减仓收益方向与做空结算相反（#606 影响 3），exit→neutral 走回避判定，离场后跑输 = 离场正确。)

#### Scenario: 决策产出即落库

- **WHEN** Fund Manager 产出任一观点（`TradeDecision` 并写入 state）
- **THEN** 系统 SHALL 同步向 `predictions` 插入一条记录
- **AND** 记录含 langfuse_trace_id / created_at（服务端权威）/ ticker / direction / entry_price（参考价口径）/ horizon_days（显式写入，默认 20）/ confidence / source_type 等
- **AND** 观点保持 open 直至判定结算

#### Scenario: 全量观点落库（含 reject）

- **WHEN** Fund Manager 产出任一决策（approve/reject/return）
- **THEN** 系统 SHALL 同步向 `predictions` 插入一条记录
- **AND** direction SHALL 由 action 映射（buy→long、sell 按 sell_type 分型——exit→neutral、short/未申报→short、hold/watch→neutral）
- **AND** rationale_snapshot SHALL 冻结含观点摘要字段（`action`、`fund_manager_decision` 及其 reasoning）与申报价位（如有）
- **AND** 完整分析原文 SHALL 存于会话报告并可由该观点的 `session_id` 关联（不重复存于快照）

#### Scenario: exit 决策落库为 neutral

- **GIVEN** Fund Manager 产出 `sell_type=exit` 决策（approve/reject 均可能）
- **WHEN** 观点落库
- **THEN** direction SHALL 为 `neutral`
- **AND** 判定后 `status` SHALL 落终态 `avoidance`（细粒度结果在 `avoidance_status`）

#### Scenario: 申报价冻结入快照且不参与结算

- **GIVEN** 某 buy 观点申报了 entry_price / stop_loss / target_price
- **WHEN** 观点落库
- **THEN** 三个申报价 SHALL 冻结写入 rationale_snapshot，可审计读取
- **AND** 结算入场价 SHALL 由行情派生（`settle_entry_price`，见下），SHALL NOT 使用申报 entry_price 或参考价

#### Scenario: 结算入场价由行情派生

- **GIVEN** 某观点判定任务执行时行情可得
- **WHEN** 结算
- **THEN** `settle_entry_price` SHALL 取决策归属日收盘价（created_at 在归属日收盘后 → 次一交易日收盘；归属日非交易日 → 其后首个交易日收盘）
- **AND** `raw_return` / `excess_return` SHALL 基于 `settle_entry_price` 与 horizon 终点价计算
- **AND** 判定前该列 SHALL 为 NULL（参考价仍正常展示与盯市）

#### Scenario: 落库失败不阻断业务

- **GIVEN** SQLite 写入异常
- **WHEN** 观点落库失败
- **THEN** 业务管线 SHALL 正常完成报告产出
- **AND** 失败仅记 ERROR 日志

#### Scenario: trace 关联可追溯

- **WHEN** 落库完成
- **THEN** `langfuse_trace_id` SHALL 指向产生该观点的 Langfuse trace
- **AND** 后续可反向联查

#### Scenario: 参考价不可得存档不阻断

- **GIVEN** 某观点参考价不可得（quote 与 K 线均无）
- **WHEN** 落库
- **THEN** SHALL 存档并记 WARN，状态保持 open（判定不依赖参考价，结算时由行情派生 `settle_entry_price`）
- **AND** 判定时行情仍不可得（长期无数据）SHALL 按 unresolvable 处理

#### Scenario: 无可靠入场价存档不计分

- **GIVEN** 某观点参考价不可得（quote 与 K 线均无）且判定时行情长期不可得
- **WHEN** 判定任务处理该观点
- **THEN** SHALL 落 `unresolvable`（存档、计入样本但不进入胜率与平均超额统计——`prediction_stats` 的 settled = win+loss，unresolvable 不进分母）
- **AND** SHALL 记 WARN 日志

> 归档门禁注记（2026-09-24）：本 Scenario 沿用归档前主规范的同名条目（archive 工具要求 MODIFIED 块覆盖现有全部 Scenario，不得静默丢弃）。**语义按 Δ2 两段式改写**：落库时不再直接判 `unresolvable`（见上一条「参考价不可得存档不阻断」——保持 open + WARN），只有判定时行情长期不可得才落 `unresolvable` 并不计分；「存档但不进入战绩统计」的结论仍成立（unresolvable 不进 settled 与 avg_excess 人口）。

### Requirement: 事后行情追踪

系统 SHALL 运行日批判定任务（每个交易日收盘后），对所有 `open` 观点按 track-record 判定规则结算：**默认 horizon T+20 交易日**（配置项 `OUTCOME_DEFAULT_HORIZON_DAYS`；观点自带 horizon_days 则以其为准，上限 1 年）；方向相反或目标价不同的新观点触发旧观点立即结算（superseded）；long 区间超额 > +2% → resolved_win，< −2% → resolved_loss，±2% 内 → resolved_neutral；short 对称。任务 SHALL 幂等（重复执行不重复结算）且失败可重试。
(Previously: 默认 horizon T+252 交易日。)

#### Scenario: 到期判定（horizon 终点）

- **GIVEN** 某 open long 观点到达 horizon 终点（默认第 20 个交易日）
- **WHEN** 判定任务处理
- **THEN** 按区间超额收益判定 resolved_win / resolved_loss / resolved_neutral
- **AND** exit_price / raw_return / excess_return 记录实际值

#### Scenario: 提前结算（superseded）

- **WHEN** 对同一标的发出方向相反或目标价不同的新观点
- **THEN** 旧观点 SHALL 立即以当前价格结算
- **AND** resolution_rule SHALL 记录为 superseded

#### Scenario: 止损触发结算

- **GIVEN** 旧规则下价格触及止损价的 open 观点
- **WHEN** 判定任务处理
- **THEN** SHALL NOT 以止损触发提前结算（horizon 判定取代止损/目标/超期路径）
- **AND** 结算统一以 horizon 到点的区间超额收益为准

#### Scenario: 目标达成结算

- **GIVEN** 旧规则下价格触及目标价的 open 观点
- **WHEN** 判定任务处理
- **THEN** SHALL NOT 以目标达成触发提前结算
- **AND** 判定统一以 horizon 终点区间超额收益为准

#### Scenario: 止损与目标同日触及

- **GIVEN** 同一交易日价格既触及止损价又触及目标价
- **WHEN** 判定任务处理
- **THEN** SHALL NOT 适用「同日按止损优先」规则（该规则随旧结算路径一并取代）

#### Scenario: 超期强制结算

- **GIVEN** 某 open 观点持有天数超过旧 `MAX_HOLD_DAYS`（20 交易日）
- **WHEN** 判定任务处理
- **THEN** SHALL NOT 按超期强制以结算日收盘结算
- **AND** 该观点保持 open 至 horizon 到点（或被 superseded）

#### Scenario: 幂等结算

- **GIVEN** 某观点已 resolved 或 unresolvable
- **WHEN** 判定任务再次处理
- **THEN** SHALL 跳过该观点，不重复结算 / 不重复上报 Score

#### Scenario: 行情缺失重试

- **WHEN** 某标的当日行情拉取失败
- **THEN** 该观点本次跳过，下次任务重试
- **AND** 连续 N 日（可配）无数据 SHALL 标记 unresolvable 告警

### Requirement: 决策效果 Score 反向上报

决策结算后系统 SHALL 向 Langfuse 反向上报三个 Score，关联原 `langfuse_trace_id`：`decision_hit`（方向是否正确，BOOLEAN）、`decision_return`（方向符号化实际收益率，NUMERIC）、`decision_excess`（相对基准超额，NUMERIC）。**仅 long/short 方向观点 SHALL 上报上述 Score；neutral 方向观点（回避判定）SHALL NOT 上报 decision_* Score**——回避语义（标的跑输 = 回避正确）与方向符号化语义不兼容，回避统计走独立字段与统计函数通道。上报失败（trace 不存在 / 已过期）SHALL 仅记 WARN，不阻断结算。
(Previously: action 为 sell/hold/watch 时 decision_return 一律取负上报——hold/watch 混入方向符号化语义。)

#### Scenario: 结算即上报 Score

- **WHEN** long/short 观点结算完成（状态转 resolved_*）
- **THEN** 系统 SHALL 调 `langfuse.score(trace_id=..., name=..., value=...)` 上报三个 Score
- **AND** comment 含 settle_price / hold_days / 基准收益摘要

#### Scenario: 方向符号化

- **WHEN** 观点方向为 long（buy）
- **THEN** `decision_return = (settle_price - entry_price) / entry_price`
- **WHEN** 观点方向为 short（sell）
- **THEN** `decision_return` SHALL 取负（即卖出后下跌为正收益）
- **AND** `decision_hit = decision_return > 0`

#### Scenario: 中性观点不上报 Score

- **GIVEN** 某 neutral 观点（watch/hold）完成回避判定
- **WHEN** 判定任务处理
- **THEN** SHALL NOT 上报 decision_hit / decision_return / decision_excess Score
- **AND** neutral 观点回避判定 SHALL 写 `avoidance_status` 与终态 `status="avoidance"`，并随判定落 `settle_entry_price` / `exit_price` / `raw_return` / `excess_return` / `resolved_at`；SHALL NOT 上报 decision_* Score

#### Scenario: 基准超额

- **WHEN** 上报 decision_excess
- **THEN** `decision_excess = decision_return - benchmark_return`
- **AND** benchmark_return 对 short 方向同样符号化取负后再比

#### Scenario: trace 不可查容错

- **GIVEN** langfuse_trace_id 对应 trace 已过期或不存在
- **WHEN** 上报 Score
- **THEN** SHALL 记 WARN 不阻断
- **AND** 判定结果字段仍正常记录

### Requirement: A 股异常结算规则

系统 SHALL 对 A 股特有情形在新判定规则下明确处理：停牌/退市/长期无行情 SHALL 标记 `unresolvable`（计入样本量，不计入胜率，UI 单独标识）；一字涨跌停未成交时，结算价 SHALL 用跌停/涨停打开后首个可成交价。
(Previously: 涨跌停一字板触及止损/目标但一字板未成交时递延至涨跌停打开；停牌日不计入持有期、持仓周期顺延、结算价用复牌首日收盘。)

#### Scenario: 停牌不可判定

- **GIVEN** 持有期内标的停牌或长期无行情
- **WHEN** 判定任务处理
- **THEN** 该观点 SHALL 标记 unresolvable
- **AND** 计入样本量，不计入胜率

#### Scenario: 一字板未成交结算

- **GIVEN** 某观点触及结算但当日为一字涨跌停（全天未成交）
- **WHEN** 结算
- **THEN** 结算价 SHALL 用涨跌停打开后首个可成交价
- **AND** 收益按实际可成交价计算

#### Scenario: 一字跌停止损未成交

- **GIVEN** 旧规则下一字跌停未成交的止损递延场景
- **WHEN** 新判定任务处理
- **THEN** SHALL NOT 适用止损递延语义（止损路径已被 horizon 判定取代）
- **AND** 若 horizon 到点当日为涨跌停一字板，判定 SHALL 顺延至打开后首个可成交交易日

#### Scenario: 停牌持仓期顺延

- **GIVEN** 持有期内标的停牌 N 日
- **WHEN** 判定任务处理
- **THEN** 停牌日 SHALL 不计入 horizon 交易日数（horizon 顺延 N 个交易日）
- **AND** 长期停牌/退市/长期无行情 SHALL 标记 unresolvable（见上）

#### Scenario: 复权处理

- **WHEN** 拉取日 K 计算区间收益
- **THEN** SHALL 使用后复权（adj）口径
- **AND** 分红除权处理遵循后复权口径，不做首版近似

### Requirement: 基准对比

系统 SHALL 以沪深 300（000300）同期收益率为默认基准，使决策效果可对照大盘。基准代码与持仓周期 `MAX_HOLD_DAYS` SHALL 可经配置覆盖。

#### Scenario: 基准收益计算

- **WHEN** 决策结算
- **THEN** SHALL 同期拉取沪深 300 日 K
- **AND** `benchmark_return = (基准结算价 - 基准决策时价) / 基准决策时价`

#### Scenario: 配置可覆盖

- **GIVEN** 配置项 `BENCHMARK_CODE` 与 `MAX_HOLD_DAYS`
- **WHEN** 运维设置非默认值
- **THEN** 结算 SHALL 使用配置值（如换行业指数、调周期）

#### Scenario: 基准行情缺失

- **WHEN** 基准日 K 拉取失败
- **THEN** `benchmark_return` / `decision_excess` SHALL 记 null
- **AND** `decision_return` / `decision_hit` 仍正常记录

### Requirement: 参考价采信交叉校验

落库参考价 `entry_price` 取实时 quote 价时，SHALL 与最近 K 线收盘价交叉校验：两者偏离超过阈值（配置项 `TRACK_ENTRY_PRICE_MAX_DEVIATION`，默认 0.30，覆盖主板 10%/创业板科创板 20%/北交所 30% 涨跌幅限制）时 SHALL 拒绝采信 quote 价，降级采用最近 K 线收盘价作为参考价，并记 WARN（含 quote 价、K 线收盘价与偏离度）。K 线不可得、无法交叉校验时 SHALL 保留 quote 价并记 WARN。校验失败不阻断落库（旁路语义与现行一致）。

#### Scenario: quote 偏离过大降级 K 线收盘

- **GIVEN** 某次分析 quote 返回价格 1800，而最近 K 线收盘为 1330（偏离 35%）
- **WHEN** 观点落库
- **THEN** `entry_price` SHALL 取 1330（K 线收盘）
- **AND** SHALL 记 WARN 日志说明采信降级原因

#### Scenario: quote 正常采信

- **GIVEN** 某次分析 quote 返回价格 100.5，最近 K 线收盘 100.0（偏离 0.5%）
- **WHEN** 观点落库
- **THEN** `entry_price` SHALL 取 100.5（现行 quote 优先语义保留）

#### Scenario: K 线不可得保留 quote

- **GIVEN** quote 可得但 K 线缺失（无法交叉校验）
- **WHEN** 观点落库
- **THEN** `entry_price` SHALL 取 quote 价并记 WARN（维持现行兜底链）

### Requirement: 决策到信号的出口

审批通过（fund_manager approve）的 TradeDecision SHALL 生成对应 Signal 并建立 `decision_id` 外键关联；被拒绝或退回的决策 SHALL NOT 生成 Signal。

#### Scenario: 仅审批通过生成信号

- **GIVEN** 同日一条 approve 决策与一条 reject 决策
- **WHEN** 信号生成执行
- **THEN** 仅 approve 决策产生 Signal，且 Signal.decision_id 指向该决策

### Requirement: 三价字段极性契约（sell 分型）

系统 SHALL 为每个 sell 决策的申报三价（entry_price / stop_loss / target_price）声明极性，且校验、落库、展示与执行消费 SHALL 按声明极性解释，SHALL NOT 假定单一惯例：

- `sell_type=exit`（清仓离场）：exit 惯例——stop 为 entry 下方清仓位、target 为 entry 上方反弹减仓带，即 stop < entry < target；
- `sell_type=short`（做空观点）：short 惯例——stop 为 entry 上方失效位、target 为 entry 下方兑现位，即 stop > entry > target。

buy 决策一律 long 惯例（stop < entry < target）。价位 sanity 校验 SHALL 按上述分型极性校验价格关系，SHALL NOT 对 exit 决策套用 short 极性规则或镜像改写其申报价位。极性声明 SHALL 随观点快照冻结写入 `rationale_snapshot.declared_prices`（含 polarity 字段）。前端展示与执行引擎消费三价 SHALL 读取声明极性解释，SHALL NOT 自行猜测惯例。Fund Manager 以「三价字段方向错置作废、按文字口径执行」类理由放行时，系统 SHALL 提供记账口径更正回写机制：按文字口径重设 declared_prices 并标注修正来源，SHALL NOT 把错置值原样入库。存量无极性声明的记录 SHALL NOT 追溯改写（append-only 不变先例），展示层 SHALL 可辨识其为口径未声明。

#### Scenario: exit 决策按 exit 惯例校验

- **GIVEN** `sell_type=exit` 的决策申报 stop=4.90 < entry=5.12 < target=5.3971（南方航空 600029，B 型 exit 叙事）
- **WHEN** 价位 sanity 校验执行
- **THEN** 价格关系 SHALL 判定通过（exit 惯例 stop<entry<target）
- **AND** SHALL NOT 被 short 惯例规则判为违规，SHALL NOT 镜像改写价位

#### Scenario: short 决策按 short 惯例校验

- **GIVEN** `sell_type=short` 的决策申报 stop=12.223 > entry=11.80 > target=10.954（广誉远 600771，A 型）
- **WHEN** 价位 sanity 校验执行
- **THEN** 价格关系 SHALL 判定通过（short 惯例 stop>entry>target）

#### Scenario: 分型与极性错置被拦截

- **GIVEN** `sell_type=exit` 的决策申报 stop 在 entry 上方且 target 在 entry 下方（short 惯例值）
- **WHEN** 价位 sanity 校验执行
- **THEN** 系统 SHALL 判定极性错置并走既有打回/修正回路（重出或按参考带修正）
- **AND** 修正 SHALL 可观测（沿用 price_level_corrected / correction_reason 语义）

#### Scenario: FM 记账口径更正回写

- **GIVEN** Fund Manager 理由申报「三价字段方向错置整体作废、按文字口径执行」并给出文字口径价位
- **WHEN** 观点落库
- **THEN** declared_prices SHALL 按文字口径回写并标注修正来源
- **AND** 原错置值 SHALL NOT 作为展示或消费口径（可留审计痕迹）

#### Scenario: 极性声明随快照冻结

- **GIVEN** 某观点落库
- **WHEN** rationale_snapshot 冻结
- **THEN** declared_prices SHALL 含 polarity 声明（exit / short / long）
- **AND** 快照冻结后 SHALL NOT 被修改（既有冻结语义不变）

#### Scenario: 消费方按声明极性解释

- **GIVEN** 已落库观点带 polarity 声明
- **WHEN** 前端展示或执行引擎读取 stop / target
- **THEN** 解释 SHALL 依据声明极性（exit → 反弹卖出带 / 清仓位；short → 失效位 / 兑现位）

#### Scenario: 存量混用不追溯但可辨识

- **GIVEN** #606 存量混用记录（polarity 声明为 NULL）
- **WHEN** 展示或统计消费
- **THEN** 已落库数据 SHALL NOT 追溯改写
- **AND** 展示 SHALL 标注「口径未声明」（如 stop/target 列标注占位）

