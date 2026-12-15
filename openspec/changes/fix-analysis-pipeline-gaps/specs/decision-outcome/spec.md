# Delta for decision-outcome

## ADDED Requirements

### Requirement: 信号强度置信度可用性门

决策生成 Signal 时，`strength` 取 confidence 的既有赋值 SHALL 以置信度可用性判定为前提（track-record-calibration「置信度分布宽度诊断」）：判定为 `false` 时，`strength` SHALL 取中性常量 0.5 并在 Signal 上标注 `strength_source=fixed_neutral`，MUST NOT 把区分度不足的 confidence 当作信号强度差异；判定为 `true` 或样本不足（null）时维持 `strength = confidence`（`strength_source=confidence`）。判定读取失败 SHALL fail-open（维持 `strength = confidence`）并记日志，MUST NOT 阻断信号生成。本条 MUST NOT 改变 `strength` 的取值校验（0-1 有限数值）与 Signal 的其他字段。

#### Scenario: 不可用时取中性强度

- **GIVEN** 可用性判定为 `false`
- **WHEN** 一条 approve 的 buy 决策（confidence 0.56）生成 Signal
- **THEN** `strength` SHALL 为 0.5 且 `strength_source=fixed_neutral`

#### Scenario: 可用时维持置信度

- **GIVEN** 可用性判定为 `true`
- **WHEN** 同上决策生成 Signal
- **THEN** `strength` SHALL 为 0.56 且 `strength_source=confidence`

#### Scenario: 样本不足维持置信度

- **GIVEN** 可用性判定为 null（`insufficient_sample`）
- **WHEN** 同上决策生成 Signal
- **THEN** `strength` SHALL 为 0.56 且 `strength_source=confidence`

#### Scenario: 判定读取失败 fail-open

- **GIVEN** 可用性判定读取抛异常
- **WHEN** 生成 Signal
- **THEN** `strength` SHALL 取 confidence 并记 WARN 日志，信号生成 MUST NOT 被阻断
