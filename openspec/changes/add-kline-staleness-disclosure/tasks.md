# Tasks

## 1. 披露行

- [x] 1.1 `_llm_utils.kline_staleness_line(state)`：`kline_as_of` 缺席/空白 → 空串；在 → 含日期、软陈旧成因、口径纪律（MUST 按数据截止披露 / MUST NOT 当最新现价）
- [x] 1.2 trader `_build_trader_context` 注入（holdings 行之后）
- [x] 1.3 risk `_build_risk_context` 注入（激进/保守/中性 + risk_judge 共用 builder）
- [x] 1.4 技术面 `_build_technical_context` 注入 + 序列语义头软陈旧改标「行情末根(日期，软陈旧)」

## 2. 测试

- [x] 2.1 披露行三态（缺席/空白/在）
- [x] 2.2 trader / risk context：软陈旧注入、正常零注入
- [x] 2.3 技术面语义头：软陈旧改标 + 正常路径「最新交易日(日期)」原样（既有断言不回归）
- [x] 2.4 既有 fetch 软陈旧用例（`kline_as_of` 注记）保持绿

## 3. 规范与验证

- [x] 3.1 `openspec validate --strict` 通过
- [x] 3.2 ruff / mypy（对比 main 基线无新增）
- [ ] 3.3 人工验证：软陈旧属数据源偶发，无法按需触发——生产挂账：下一交易日如有软陈旧会话（日志「软陈旧」关键字），抽 1 条核对 context 含披露行、报告「行情数据截止」行未重复堆叠
