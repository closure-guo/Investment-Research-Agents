# Design: add-fm-price-trio-hard-gate

## Approach

**拦截点选在 FM approve 出口**（`fund_manager.py` 枚举强校验之后、落库触发之前）。判据复用单一来源 `validate.final_price_missing`（risk_judge `final_price_check` 与本闸同源，禁止第二份拷贝）：

```
decision == "approve"
  → action = final.action
  → 执行动作判定：action == "buy" 或 (action == "sell" 且 sell_type == "short")
  → missing = final_price_missing(final)
  → 豁免：missing ⊆ {"entry_price"} 且 final.trigger_high/trigger_low 任一非 None（条件入场）
  → 违规（missing 非空且不满足豁免）→ 重试一次（错误摘要注入，告知 price_correction / reject / return 三条出路）
  → 重试后仍违规 → 抛异常中断管线
```

重试语义完全复用枚举校验先例（`call_llm_for_json` 带 `validate=FundManagerDecision.model_validate`、错误摘要、重试一次、仍缺向上抛）。重试之所以有效：FM 手里有 `price_correction`（add-price-polarity-contract）这条**结构性补价通道**——终稿残缺时 FM 可凭审批上下文中的价位依据补齐三件套，或否决/退回；两条出路都让管线继续且产出合法。

## Alternatives Considered

- **TradeDecision pydantic 层硬校验**（#626 原始提法「模型级校验」）：被否——parse 层宽松清洗是既定架构纪律（LLM 形态噪声降级为可读、不炸管线；models.py 多处注释明示「必填约束由规则节点承担」），buy 会话的中间稿（trader 稿、辩论稿）本就允许价位未定，parse 层硬拦会把合法的中间形态一起炸掉。
- **risk_judge 层硬失败**（`final_price_check` 打回后直接抛）：被否——risk 层已承担「打回一次」语义，终稿裁决权在 FM；在 FM 层硬拦与「仲裁权保留」并存：FM 仍可 approve（前提是方案完整）、reject、return、price_correction 补齐，硬拦只作用于「approve + 残缺」这一非法组合，不压缩合法裁量空间。

## Risks

- **夜批 buy 会话失败而非入库**：预期行为（#626 语义：宁可中断不落残缺库），且有双重前置缓冲——risk 层 `final_price_check` 已先打回一次补价；FM 重试再给一次 `price_correction` 机会。连续三道防线后才硬失败。
- **条件入场被误杀**：豁免边界精确到「`missing ⊆ {entry_price}` 且触发位已申报」，stop/target 缺失不在豁免内——评审意见「别让豁免变成只要写了 trigger 就放过三件套」以场景断言钉死。
- **prompt 漂移**：提示词义务段改后必须 `deploy_prompts.py` 发布，否则 eval 门禁拒绝运行（既有 spec prompt-deploy-consistency 承担）。
