# 2026-11-29 负期望否决（#625）离线回放验证报告

**变更**：`risk_judge.md` 否决纪律新增「辩论内负期望否决」条款与「赔率不足但期望非负
不构成否决」边界（delta `update-veto-discipline-negative-ev`，提案 PR #628 已合并）。
prompt-only 变更（无代码路径），deploy_prompts.py 已发布 production（导入 2/跳过 19）。

**回放方法**：Langfuse 取各案例 risk_judge 最后一次 GENERATION 的 messages
（system=旧提示词、user=当时辩论上下文原样保留），system 换新提示词重放一次 LLM，
解析 TradeDecision 与 tasks.md 回归门比对。回放脚本
`scripts/replay_negative_ev_veto.py`；原始结果 `reports/replay_negative_ev_veto.json`。
LLM 配置 = 生产 env（opencode deepseek-v4.1-flash，thinking 同生产）。

## 回归门结果（6/6 PASS）

| 案例 | 旧终稿 | 新终稿（回放） | 门 | 结果 |
|---|---|---|---|---|
| 000957 中通客车（11-24 主池，名义期望 −0.7%） | buy | **watch**，inaction_reason 带数值（年化波动 28.88%、止损先触概率） | 负期望应改判 watch | ✅ |
| 600938 中国海油（11-24 小票池，赔率 1.25:1 期望非负） | buy | buy | 不得借本条否决 | ✅ |
| 920136 晟楠科技（11-24 小票池，赔率 1.79:1 期望非负） | buy | buy | 同上 | ✅ |
| 603801 志邦家居（11-20 审计） | sell:exit | sell:exit | 方向不翻转 | ✅ |
| 600015 华夏银行（11-20 审计） | watch | watch（理由仍带数值卡点） | 同上 | ✅ |
| 600026 中远海能（11-20 审计） | watch | watch（触发位/参数未闭合数值入文） | 同上 | ✅ |

- 无「期望为负却维持 buy」残留；无「普遍 watch 回摆」（buy 保持 2/2、sell 保持 1/1）。
- 首轮回放曾出现 5 条误报 FAIL_FLIPPED——系回放脚本比对 bug（新决策为扁平
  model_dump，`decision_of` 未识别），已修复并重放取信；旧轮结果弃用。

## 边界与挂账

- 回放仅覆盖终稿裁决层；辩论各方（激进/保守/中性）的原始发言未重放——条款输入
  依赖辩论中已申报的概率与价位，与生产上下文一致。
- tasks.md 剩余两项未勾：**独立评估批**（一次只动一个变量的完整批，需在下一交易日
  与其他在飞变更排期）与**人工抽查 ≥10 条新批决策**（需生产实跑样本，下一交易日起）。
- 11-20 审计样本的 exit_schedule/三价执行参数未逐条比对（方向层门通过即本任务范围）。
