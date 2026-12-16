# Delta for track-record-segments

## ADDED Requirements

### Requirement: 切片维度数据源

四维切片中的行业与市值维度 SHALL 由数据面确定性供给，MUST NOT 依赖代码内硬编码映射：

- **行业** SHALL 取 `security_master.industry_l1`（申万一级，PR #652 主源）；映射缺失的观点归「未知」桶。
- **市值** SHALL 在观点入库时冻结入快照（单位：亿元）；口径与取数来源 SHALL 先登记于 `docs/evals/metrics.md` §1 后方可进代码。入库时取数失败 SHALL 置 NULL 并归「未知」桶，MUST NOT 用事后市值回填。
- 两维的「未知」占比 SHALL 随切片结果返回（`unknown_ratio`）；占比高于阈值（默认 30%）时该维读数 SHALL 标注 `coverage_insufficient`，MUST NOT 当作有效切片结论。

`INDUSTRY_MAP` 硬编码表 SHALL 停止作为默认映射（保留为显式传入的测试替身或删除）。

#### Scenario: 行业取申万一级

- **GIVEN** `security_master` 中标的 X 的 `industry_l1` 为「L」
- **WHEN** 对含 X 观点的样本做行业切片
- **THEN** 该观点 SHALL 落「L」桶，MUST NOT 落硬编码表的桶

#### Scenario: 行业缺失归未知并披露

- **GIVEN** 某观点标的在 `security_master` 无 `industry_l1`
- **WHEN** 行业切片
- **THEN** 该观点归「未知」桶且计入 `unknown_ratio`

#### Scenario: 覆盖不足不作结论

- **GIVEN** 行业维度「未知」占比 45%
- **WHEN** 请求切片
- **THEN** 该维 SHALL 带 `coverage_insufficient` 标注

#### Scenario: 市值入库冻结

- **GIVEN** 观点入库时取得总市值 320 亿元
- **WHEN** 该观点结算后做市值切片
- **THEN** SHALL 按入库冻结的 320 亿分桶，不受结算日市值变化影响

#### Scenario: 市值取数失败归未知

- **GIVEN** 观点入库时市值取数失败
- **WHEN** 观点写入
- **THEN** 市值字段 SHALL 为 NULL，该观点在市值切片归「未知」桶
- **AND** 后续 MUST NOT 用新取到的市值回填该观点
