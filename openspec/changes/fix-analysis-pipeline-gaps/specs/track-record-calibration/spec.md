# Delta for track-record-calibration

## ADDED Requirements

### Requirement: 置信度分布宽度诊断

校准端点 SHALL 随分桶结果返回置信度分布宽度诊断：滚动窗口内（默认最近 400 条观点，可配置）confidence 的 `p10` / `p50` / `p90`、决策层分档判据两端的样本占比（`share_high`：confidence ≥ 0.70；`share_low`：confidence < 0.40），以及可用性判定 `confidence_usable`。`p90 − p10` 小于阈值（默认 0.20）或两端合计占比低于阈值（默认 10%）时，`confidence_usable` SHALL 为 `false` 并带命中的 `reason`（`narrow_range` / `missing_tails`，可并存）；窗口样本量低于门槛（默认 50）时 SHALL 为 null 并带 `insufficient_sample`。判定结果 SHALL 可被信号出口读取（见 decision-outcome「信号强度置信度可用性门」）。

`confidence_usable` 为 `false` 时，Brier Score 与分桶命中率 SHALL 加注「置信度区分度不足，读数仅表征整体命中率」。

#### Scenario: 窄分布判不可用

- **GIVEN** 窗口内 404 条观点 confidence 的 p10=0.50、p90=0.62，≥0.70 占 1 条、<0.40 占 0 条
- **WHEN** 请求校准端点
- **THEN** `confidence_usable` SHALL 为 `false`，`reason` SHALL 同时含 `narrow_range` 与 `missing_tails`
- **AND** Brier Score SHALL 带区分度不足加注

#### Scenario: 两端有样本判可用

- **GIVEN** p90−p10=0.31，两端合计占比 22%
- **WHEN** 请求校准端点
- **THEN** `confidence_usable` SHALL 为 `true`，`reason` SHALL 为空

#### Scenario: 样本不足置空

- **GIVEN** 窗口内仅 30 条观点
- **WHEN** 请求校准端点
- **THEN** `confidence_usable` SHALL 为 null 并带 `insufficient_sample`
