# Delta for agent-node-contracts

## ADDED Requirements

### Requirement: 执行参数缺口修复重试覆盖仓位

Trader 产出的 plan 属执行动作（buy / sell+short，与 FM 三件套硬闸的适用集合一致）而 `position_size` 缺失（None / 空白）时，SHALL 并入既有 plan 层价位打回（`price_check`）的**同一次**重试：缺口清单同时列明三价缺口与仓位缺口，并要求补全后重出完整 plan；SHALL NOT 新增独立重试轮次。重试后 `position_size` 仍缺失 SHALL 放行并在 plan 上标注 `plan_param_gap`（列出缺口项），MUST NOT 中断管线。三价既有的必填、一次重试与放行标注语义不变；终稿层价位检查与 FM 硬闸不变。watch / hold plan 与既有豁免情形 SHALL NOT 因本条触发重试。

#### Scenario: 仓位缺失并入既有重试

- **GIVEN** Trader plan 为 buy，三价齐备但 `position_size` 为空
- **WHEN** plan 层校验执行
- **THEN** SHALL 带含 `position_size` 的缺口清单打回 Trader 一次，重试输出补全后放行进入辩论

#### Scenario: 仓位与三价同缺只重试一次

- **GIVEN** Trader plan 为 buy，`entry_price` 与 `position_size` 均缺失
- **WHEN** plan 层校验执行
- **THEN** SHALL 只打回一次，缺口清单同时列明 `entry_price` 与 `position_size`

#### Scenario: 重试仍缺失放行并标注

- **GIVEN** 重试后 `position_size` 仍为空
- **WHEN** plan 层校验执行
- **THEN** SHALL 放行并标注 `plan_param_gap=["position_size"]`，MUST NOT 再次重试

#### Scenario: 非执行动作不触发

- **GIVEN** Trader plan 为 watch 且未给 `entry_price` / `position_size`
- **WHEN** plan 层校验执行
- **THEN** SHALL NOT 因本条触发重试

### Requirement: FM 审批结论记账与橡皮图章诊断

FM 节点 SHALL 把审批结论的确定性事实记入 state 键 `fund_manager_review`：`decision`、`return_count_before`（本次审批前已退回次数）、`incomplete_notes`（审批对象的结构不完整标注，取自终稿完整性 note 中命中不完整标记的条目）、`approve_over_incomplete`（approve 且 `incomplete_notes` 非空）、`approve_with_unused_return`（approve 且 `return_count_before == 0` 且 `incomplete_notes` 非空）、是否申报 `price_correction`。该记账 SHALL 纯观测：MUST NOT 改变路由、MUST NOT 自动触发退回（「FM 审批对象完整性可见性」的仲裁权条款不变）。

日批 SHALL 聚合 FM 决策分布并经运维只读端点暴露：approve / reject / return 计数、`approve_over_incomplete` 与 `approve_with_unused_return` 占比；占比读数 SHALL 附样本量，样本量低于门槛（默认 30）时占比 SHALL 为 null 并带 `insufficient_sample`。

#### Scenario: 带缺口且额度未用即记账

- **GIVEN** 审批对象含「已打回仍未申报」标注，`return_count` 为 0，FM 输出 approve
- **WHEN** FM 节点完成
- **THEN** `fund_manager_review` SHALL 记 `approve_over_incomplete=true`、`approve_with_unused_return=true`
- **AND** 路由 SHALL 与未记账时一致

#### Scenario: 额度用尽后放行不计未用额度

- **GIVEN** `return_count` 为 1 且审批对象仍含不完整标注，FM 输出 approve
- **WHEN** FM 节点完成
- **THEN** `approve_over_incomplete` SHALL 为 `true`，`approve_with_unused_return` SHALL 为 `false`

#### Scenario: 审批对象完整两项均为假

- **GIVEN** 审批对象无不完整标注，FM 输出 approve
- **WHEN** FM 节点完成
- **THEN** `approve_over_incomplete` 与 `approve_with_unused_return` SHALL 均为 `false`

#### Scenario: 决策分布可查

- **GIVEN** 近 14 天 FM 决策 approve 198 / reject 0 / return 0，其中 `approve_with_unused_return` 150
- **WHEN** 请求运维只读端点的 FM 决策分布
- **THEN** SHALL 返回三项计数与两项占比（未用额度带缺口放行占比 0.758）
- **AND** 样本量低于门槛时占比 SHALL 为 null 并带 `insufficient_sample`
