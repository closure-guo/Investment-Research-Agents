# 回避依据分桶（avoidance_basis）机器初筛

**日期**: 2026-12-16
**关联 delta**: openspec/changes/fix-analysis-pipeline-gaps/（0.1 / 4.x）
**数据**: 生产容器 sessions.db 只读，2026-11-23 起自动池分析（`display_name LIKE '%自动%分析'`）非买入终稿 n=322。

> 定位：这是**机器初筛（正则多标签）**，用于给 4.3 的枚举初值提供分布证据；正式口径以终稿结构化申报的 `avoidance_basis` 为准，owner 抽验结论可回填本表。

## 主因优先级分桶（每份终稿取优先级最高的命中）

| 桶 | 份数 | 说明 |
|---|---:|---|
| `parameter_gap` | 190 | 可执行参数缺口（position_size/三价为空、止损几何不可行、参数缺口不可闭合） |
| `holdings_unknown` | 117 | 持仓状态未申报（结构项：几乎每份 watch/exit 叙事都提及） |
| `technique_unconfirmed` | 7 | 技术未确认（未修复/未确认/死叉/均线下方等） |
| `other` | 4 | 无可归类规则命中 |
| `valuation_odds` | 2 | 估值/赔率不足 |
| `evidence_balanced` | 1 | 多空对峙/僵持 |
| `data_insufficient` | 1 | 关键数据缺失 |
| `risk_event` | 0 | 风险事件（未命中主因） |

## 多标签共现（前 8）

- `parameter_gap+holdings_unknown+technique_unconfirmed` ×21
- `parameter_gap+holdings_unknown` ×19
- `holdings_unknown+technique_unconfirmed` ×15
- `parameter_gap+holdings_unknown+technique_unconfirmed+evidence_balanced` ×12
- `holdings_unknown` ×12
- `holdings_unknown+technique_unconfirmed+valuation_odds` ×12
- `parameter_gap+holdings_unknown+technique_unconfirmed+evidence_balanced+valuation_odds` ×12
- `parameter_gap+holdings_unknown+technique_unconfirmed+evidence_balanced+data_insufficient` ×10

## 对枚举初值的结论

- 8 值枚举覆盖全部样本，**维持不变**；多标签普遍（主因取「起决定作用的一个」由 risk_judge 终稿申报承担）。
- `holdings_unknown` 是结构项而非真实回避原因之一（与 `fix-track-record-holdings-semantics` 相关），按桶读数时单独解读。
- 建议 owner 抽验 ≥30 份 `parameter_gap` 与全部 `other`（4 份），确认主因映射。
