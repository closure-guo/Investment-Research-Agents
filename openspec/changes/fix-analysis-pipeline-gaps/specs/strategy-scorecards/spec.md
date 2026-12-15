# Delta for strategy-scorecards

## ADDED Requirements

### Requirement: 成绩单按政策段与轨道取样本

观点线成绩单的样本集 SHALL 支持政策段过滤（查询参数 `version`：整数段号或 `all`）与 `analysis_track` 过滤；缺省取当前政策段的全部轨道，并在输出中标注 `version_seq` 与 `epoch_label`；显式请求全段时 SHALL 标注 `cross_epoch: true`。四槽读数的样本门槛按过滤后的样本判定，MUST NOT 用其他政策段或轨道的样本补足；政策段登记未启用时输出 SHALL 带 `epochs_registered: false`。

#### Scenario: 当前段样本不足置空

- **GIVEN** 当前政策段方向结算 0 条、前一段 82 条
- **WHEN** 不带过滤请求观点线成绩单
- **THEN** 期望值槽 SHALL 为 null 并带 `insufficient_sample`
- **AND** MUST NOT 用前一段样本计算

#### Scenario: 按轨道过滤

- **GIVEN** `pool_factor` 轨已结算样本 60 条、`user` 轨 22 条
- **WHEN** 携带 `analysis_track=user` 请求成绩单
- **THEN** 样本量 SHALL 为 22 且期望值槽按这 22 条计算

#### Scenario: 登记未启用披露

- **GIVEN** `agents` 表为空
- **WHEN** 请求成绩单
- **THEN** 输出 SHALL 带 `epochs_registered: false`
