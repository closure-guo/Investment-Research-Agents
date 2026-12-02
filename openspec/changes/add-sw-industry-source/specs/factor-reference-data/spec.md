# Delta for factor-reference-data

## ADDED Requirements

### Requirement: 行业门类主源为申万一级成分

系统 SHALL 提供申万一级行业成分的全市场批量映射（`{6 位代码: 行业名称}`），作为 `security_master.industry_l1` 的主源。映射 SHALL 由申万一级行业清单（31 个行业）逐行业取成分股构造；证券代码 SHALL 归一为 6 位数字，空代码、空行业名称 MUST 跳过；单行业取数失败 SHALL 只记告警并继续其余行业，MUST NOT 让整次映射失败。

#### Scenario: 一次取全市场映射

- **GIVEN** 申万一级行业清单返回 31 个行业，其中 30 个行业的成分接口正常、1 个行业接口抛错
- **WHEN** 调用批量映射
- **THEN** 返回 30 个行业的成分并集，代码为 6 位数字、值为行业名称
- **AND** 失败行业计入告警留痕，映射本身仍返回非空结果

#### Scenario: 空成分与空行业跳过

- **GIVEN** 某行业成分表为空，另一行业返回空行业名称
- **WHEN** 构造批量映射
- **THEN** 该行业不产生任何键值对，MUST NOT 写入空字符串占位

### Requirement: 行业回填以在册 A 股为池并统一口径

行业回填脚本的默认源 SHALL 为申万一级批量映射，缺省标的池 SHALL 为在册 A 股（`security_master.delist_date IS NULL`，且代码不以 `900` / `200` 开头）。回填 SHALL 对池内全部代码写入申万一级名称，包括已有非空 `industry_l1` 的代码——既有 cninfo 细分类名称 SHALL 被申万一级名称覆盖，以统一分组口径；空值 MUST NOT 覆盖既有非空值。探针门禁 SHALL 保留：先按前 N 只目标代码计算映射覆盖率，低于阈值（默认 90%）时整批中止且 `written=0`；达到阈值才写库。回填 SHALL 幂等，同代码重复执行结果一致。

#### Scenario: 全池回填覆盖既有分类

- **GIVEN** 主表在册 A 股中某代码已有 `industry_l1="综合性银行"`，申万映射给出 `"银行"`
- **WHEN** 默认源回填执行且探针通过
- **THEN** 该代码 `industry_l1` 被写为 `"银行"`
- **AND** 未被申万映射覆盖的代码保持原值或空值，不写占位

#### Scenario: 探针低于阈值整批中止

- **GIVEN** 目标池前 50 只中仅 36 只能在申万映射中命中
- **WHEN** 以默认 90% 门禁执行探针
- **THEN** 回填摘要 `aborted=true`、`probe_success_rate=0.72`、`written=0`
- **AND** 主表行业列逐字不变

#### Scenario: 映射未覆盖的代码保持空值

- **GIVEN** 某 920xxx 北交所代码在册但不在申万一级成分中
- **WHEN** 全池回填执行
- **THEN** 该代码 `industry_l1` 保持空值（MUST NOT 以其他分类体系补齐）
- **AND** 不影响其余代码写回与摘要计数

#### Scenario: 回填幂等

- **WHEN** 对同一库与同一目标池重复执行回填
- **THEN** 同代码行业值一致，摘要写入行数稳定，不产生重复行

### Requirement: 周一增量补抓与回填同源

周一主表刷新分支的行业增量补抓 SHALL 优先使用申万一级批量映射补齐 `industry_l1` 为空的在册 A 股；映射可用但某代码不在映射中时 SHALL 保持空值，MUST NOT 回落到另一套分类体系补齐。仅当批量映射整体取数失败（返回空）时，SHALL 回落既有 cninfo 逐票路径（受既有单次上限约束）；任一失败只 WARN，MUST NOT 让快照日批失败。写回仍 SHALL 只写非空值，MUST NOT 把已有 `industry_l1` 覆盖为空。

#### Scenario: 增量优先用申万映射

- **GIVEN** 周一刷新发现 3 只新上市 A 股 `industry_l1` 为空，申万映射包含其中 2 只
- **WHEN** 增量补抓运行
- **THEN** 2 只被写入申万一级名称，第 3 只保持空值
- **AND** 不发起逐票 cninfo 取数

#### Scenario: 批量映射失败回落逐票

- **GIVEN** 申万批量映射整体取数失败（返回空）
- **WHEN** 增量补抓运行
- **THEN** 回落 cninfo 逐票路径，成功者写回
- **AND** 逐票失败只 WARN，快照日批状态不受影响

#### Scenario: 行业缺失不拖垮日批

- **GIVEN** 行业映射与逐票路径均失败
- **WHEN** 快照日批运行
- **THEN** 快照行照常产出，摘要 `industry` 记 `failed`
- **AND** 任务本身不因行业缺失失败

### Requirement: 行业缺失不退化全市场去均值

引用 `ind_neutralize` 的因子在面板携带 `industry` 分组时 SHALL 按行业分组求均值；无行业标签的代码 SHALL 在分组结果中为 NaN，MUST NOT 以全市场均值替代。面板完全缺少 `industry` 分组时，闸① SHALL 以 `LOW_COVERAGE` / `missing_groups=["industry"]` 拒收，MUST NOT 静默退化为全市场去均值。

#### Scenario: 部分代码无行业标签

- **GIVEN** 面板 `industry` 分组存在，其中 6% 的代码标签为 NaN
- **WHEN** 求值 `ind_neutralize`
- **THEN** 有标签代码按行业去均值，无标签代码结果为 NaN
- **AND** 不以全市场均值填补这些代码

#### Scenario: 面板完全没有行业分组

- **GIVEN** 面板未携带 `industry` 分组
- **WHEN** 候选因子引用 `ind_neutralize` 进入闸①
- **THEN** 候选被拒收，`reason=LOW_COVERAGE`、`detail.missing_groups=["industry"]`
