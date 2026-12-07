# Delta for track-record-metrics

## ADDED Requirements

### Requirement: 只做多可执行净值序列
系统 SHALL 提供「只做多可执行净值」序列：仅统计 `direction='long'` 的日主观点（排除 `neutral` 与 `duplicate_of_day`），沿用既有组合聚合口径——**仓位单位为标的**（同标的当日多观点先取算术平均）、按当日有盯市的去重标的数等权、首盯市日贡献 0（现金口径）、入场参考价不参与计算。序列 SHALL 从 `daily_marks` 按需计算（MUST NOT 新增持久表、MUST NOT 改动 `equity_curve` 持久化口径），首盯市日归一 1.0。总览 SHALL 返回该序列的区间收益（末值/首值 − 1）、窗口起止日期与交易日数；交易日数 < 30 时 SHALL 返回 `sufficient_for_metrics=false`，调用方 MUST NOT 据该序列产出年化/夏普读数。只做多口径 SHALL NOT 与多空记分卡口径混算或互相替代（后者维持 long+short 现口径）。

#### Scenario: 只做多口径只含 long

- **GIVEN** 某盯市日有 2 条 long 与 8 条 short 观点的盯市记录
- **WHEN** 构建只做多序列
- **THEN** 该日组合收益 SHALL 仅由那 2 只 long 标的等权构成
- **AND** short 与 neutral 的盯市 SHALL NOT 进入该序列

#### Scenario: 样本天数与窗口如实披露

- **GIVEN** 最早一条 long 盯市记录落在窗口第 17 个交易日
- **WHEN** 请求总览
- **THEN** `executable.first_date` SHALL 为该日、`executable.trading_days` SHALL 为 17
- **AND** `executable.sufficient_for_metrics` SHALL 为 false
