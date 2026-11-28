# Delta for agent-node-contracts

## ADDED Requirements

### Requirement: FM approve 执行动作三件套硬闸

Layer V Fund Manager 节点在输出 `decision=approve` 时，若终稿为执行动作（`action=buy`，或 `action=sell` 且 `sell_type=short`），SHALL 校验可执行价位方案完整性：`final_price_missing`（与 risk_judge `final_price_check` 同一单一来源）非空且不满足条件入场豁免时，该 approve SHALL 视为契约违约——SHALL NOT 落库、SHALL NOT 触发执行；节点 SHALL 带缺口清单重试一次 FM 调用，重试仍违规 SHALL 抛验证异常中断管线，MUST NOT 降级为 approve、MUST NOT 降级落库（同 Fund Manager Decision Enum Validation 先例：重试 ≠ 降级）。

条件入场豁免边界：终稿申报 `trigger_high` 或 `trigger_low`（条件入场）时仅豁免 `entry_price`（入场价由触发位承载）；`stop_loss` 与 `target_price` 在任何形态下 MUST 齐备。豁免 MUST NOT 因申报触发位而扩及全三件套。

`sell_type=exit` 终稿不适用本闸（无新建仓参数，减仓节奏由 `exit_schedule` 承载，其必填由既有 `final_price_check` 分型分支承担）。

#### Scenario: buy 三件套缺失重试后硬失败

- **GIVEN** 终稿 `action=buy` 且 `entry_price/stop_loss/target_price` 均缺失（无触发位申报）
- **WHEN** FM 输出 approve
- **THEN** 节点 SHALL 带缺口清单重试一次 FM 调用
- **AND** 重试仍 approve 且三件套仍缺失 → SHALL 抛验证异常中断管线
- **AND** SHALL NOT 落库、SHALL NOT 触发执行

#### Scenario: FM 重试申报 price_correction 补齐后放行

- **GIVEN** 首次 approve 时终稿三件套缺失
- **WHEN** 重试调用 FM 申报了 `price_correction` 补齐三件套并 approve
- **THEN** 节点 SHALL 按既有 `price_correction` 回写语义重写终稿三件套后正常放行

#### Scenario: 条件入场仅豁免 entry_price

- **GIVEN** 终稿 `action=buy`、`trigger_low` 已申报（条件入场）、`entry_price` 缺失、`stop_loss/target_price` 齐备
- **WHEN** FM 输出 approve
- **THEN** 节点 SHALL 直接放行（豁免生效，不重试不硬拦）

#### Scenario: 申报触发位但缺 stop/target 仍硬拦

- **GIVEN** 终稿 `action=buy`、`trigger_high` 已申报、`stop_loss` 或 `target_price` 缺失
- **WHEN** FM 输出 approve
- **THEN** 豁免 MUST NOT 生效（豁免仅覆盖 `entry_price`）
- **AND** 节点 SHALL 走重试 → 仍违规硬失败的同款语义

#### Scenario: exit 终稿不受本闸约束

- **GIVEN** 终稿 `action=sell` 且 `sell_type=exit`、`exit_schedule` 已申报、三件套缺失
- **WHEN** FM 输出 approve
- **THEN** 节点 SHALL 直接放行（本闸不适用；exit_schedule 必填由既有终稿价位完整性检查承担）

#### Scenario: reject/return 不受本闸约束

- **GIVEN** 终稿三件套缺失
- **WHEN** FM 输出 `reject` 或 `return`
- **THEN** 节点 SHALL 正常处理（不落库不执行是 reject/return 的既有语义，无需硬闸）
