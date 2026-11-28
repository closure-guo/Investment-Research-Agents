# Proposal: add-fm-price-trio-hard-gate

## Why

issue #626 缺口 B：`agent-prompt-contracts` 要求 trader 对 buy/short「MUST 产出可执行价位方案（entry/stop/target 三件套 + 仓位档位）」，但 2026-11-24 批 000957 中通客车终稿 `entry_price/stop_loss/target_price` **全部为 null**、FM 照常 approve 入库。Langfuse trace `9da9ac9c` 实证完整链条：risk_judge `final_price_check` 已打回一次、仍缺后如实标注（「终稿价位缺失：entry_price、stop_loss、target_price（未再次打回，如实标注）」），FM 审批上下文完整可见该标注，但「标注不禁止 approve」的仲裁权保留条款让软门禁形同虚设。下游未炸仅因结算价由行情派生（`settle_entry_price`）、执行不消费申报价——而记分卡/复盘/审计读到的「可执行方案」是残缺的，spec 的 MUST 无任何硬性承担者。

现行防线的缺口：软标注把「可执行方案完整性」的最终裁决交给 FM 自由裁量；模型输出层（pydantic）刻意宽松（LLM 噪声不炸管线），缺一个在**非法组合**（approve + 执行动作 + 三件套缺失）上的确定性拦截。

## What Changes

- **fund_manager 节点 approve 硬闸**：`decision=approve` 且终稿为执行动作（`action=buy`，或 `action=sell` 且 `sell_type=short`）时，`final_price_missing` 非空且不满足条件入场豁免 → 该 approve 视为契约违约：**不落库不执行**，带缺口清单重试一次 FM 调用（重试提示告知可申报 `price_correction` 补齐三件套、或改 `reject`/`return`）；重试仍违规 → 抛验证异常中断管线（同 Fund Manager Decision Enum Validation 先例：重试 ≠ 降级，MUST NOT 静默放行或降级落库）
- **条件入场豁免边界**（#626 评审拍板）：终稿申报 `trigger_high`/`trigger_low`（条件入场）时**仅豁免 `entry_price`**——入场价由触发位承载（触发时点按 broker-execution「条件入场未触发不建仓」语义执行）；`stop_loss`/`target_price` 任何形态下 MUST 齐备。豁免 MUST NOT 因申报触发位而扩及全三件套（「只要写了 trigger 就放过三件套」是被明确排除的边界）
- **`sell_type=exit` 不适用本闸**：exit 无新建仓参数、减仓节奏由 `exit_schedule` 承载，既有 `final_price_check` 分型分支语义不变
- **fund_manager 提示词**：审批前核查条款追加三件套硬闸告知——终稿执行动作三件套缺失（非豁免）将被硬拦，`reasoning` MUST 回应（申报 `price_correction` 补齐、或改 `reject`/`return`）

**BREAKING**: 无（新增义务与拦截；schema 零改动）

## Capabilities

- **Modified Capabilities**: `agent-node-contracts`（新增 FM approve 三件套硬闸 requirement）、`agent-prompt-contracts`（FM 审批前核查条款扩充硬闸告知）

## Impact

- `src/finance_agent/nodes/fund_manager.py`（approve 路径硬闸，TDD）
- `src/finance_agent/prompts/fund_manager.md`（义务段；修改后 MUST 执行 `uv run python scripts/deploy_prompts.py` 发布）
- 测试：tests/nodes FM 硬闸用例（红→绿）+ prompt 契约测试
- 生产影响：夜批/日批 buy 会话若终稿三件套缺失（非豁免）将失败而非入库——按 #626 语义为预期行为（宁可中断不落残缺库）；豁免边界保证条件入场形态与 stop/target 齐备的存量形态零变化
