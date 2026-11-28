# Proposal: add-kline-staleness-disclosure

## Why

PR #627（#623）给 K 线回退链上了末根新鲜度守卫：硬陈旧抛错降级，软陈旧只落日志 +
state 注记 `kline_as_of`。但 `kline_as_of` **没有任何消费方**——软陈旧会话整段分析
仍然锚在昨收上，且技术面语义头还把昨收标成「最新交易日」，模型无从知道数据是旧的。
实证：2026-11-24 688297，technical 全部指标 period=11-23，决策写昨收 32.71 当现价
（当日收盘 33.25），参考带/反抽档位/破位线整段错位。审计窗口（11-23~27，155 决策）
内软陈旧 6 条（约 4%）。

## What Changes

把软陈旧从「记了但没人看」变成「决策层可见」：

1. 新增确定性披露行 `kline_staleness_line(state)`（与 `holdings_context_line` 同款
   模式）：`kline_as_of` 缺席 → 空串零注入；在 → 一行写明数据截止、口径纪律。
2. 注入三个消费 K 线的 context：trader、风险辩论（`_build_risk_context`，三方辩论
   + risk_judge 共用）、技术面分析师。
3. 技术面序列语义头软陈旧时改标「行情末根(日期，软陈旧)」，不再把昨收称作
   「最新交易日」。
4. 规范收编：PR #627 的三态分类/硬陈旧降级此前无规范载体，随本 delta 一并进
   `data-source-resilience`。

## Impact

- Affected specs: `data-source-resilience`（ADDED ×2）
- Affected code: `nodes/_llm_utils.py`（新 helper）、`nodes/trader.py`、
  `nodes/risk.py`、`nodes/analysts.py`
- 不改决策契约：披露是上下文增强，不新增打回/阻断条件（价位校验、终稿完整性检查
  语义不变）——不会把数据源抖动放大成「全观望锁死」。
- 无 prompt 文件变更（动态 context，非模板），无需 `deploy_prompts.py`。

## Risks / Trade-offs

- 披露行会让模型在软陈旧日更保守（价位按滞后一日披露），这是期望行为；不设硬闸，
  避免数据源慢性滞后把系统逼回全观望。
- 软陈旧本身不改判——上游数据修复（#623 东财恢复）才是根治，本变更只保证系统
  不再「不知道自己拿着旧数据」。
