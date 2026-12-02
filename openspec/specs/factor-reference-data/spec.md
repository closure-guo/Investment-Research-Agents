# factor-reference-data Specification

## Purpose
TBD - created by archiving change extend-factor-library-coverage. Update Purpose after archive.
## Requirements
### Requirement: 参考数据侧表与增量落库

系统 SHALL 在行情快照库内维护参考数据侧表 `market_ref_daily`（主键 `(trade_date, code)`；列：`float_cap` 流通市值（元）、`total_cap` 总市值（元，可空）、`turnover` 换手率（小数）、`source`、`updated_at`）。侧表 MUST NOT 改动 `market_snapshot` 既有行（快照行不可变语义不变）；侧表 DDL SHALL 只在写路径初始化（`init_snapshot_db`）执行，读路径 MUST NOT 建 / 改表。

增量写入 SHALL 复用拥挤度日批（`regime_daily`）的市值取数链：在该链取得逐票流通市值的同一次取数中一并取得换手率（东财 spot 列或腾讯批量行情字段），对当日行幂等 upsert；写入失败 SHALL 仅告警，MUST NOT 影响拥挤度日批自身的行产出与失败语义；MUST NOT 以成交额等替代口径冒充。快照不可用导致拥挤度日批跳过取数时 SHALL 不写侧表行（无行，而非 0 值行）。

证券主表 SHALL 携带行业门类列 `industry_l1`：一次性回填后，每周一的主表刷新分支 SHALL 对该列缺失的在册代码增量补抓（失败仅告警、不失败整批）；主表 upsert MUST NOT 把已有 `industry_l1` 覆盖为空。

#### Scenario: 侧表随拥挤度取数落库

- **GIVEN** 快照 as_of 新鲜、spot 无流通市值列、腾讯批量行情返回 2 只票的流通市值与换手率
- **WHEN** 拥挤度日批运行
- **THEN** `market_ref_daily` 有 as_of 的两行（`float_cap` / `turnover` 为源返回真值，`source="tencent"`）
- **AND** 同日重跑不产生重复行，且 `market_snapshot` 的 as_of 行逐字不变

#### Scenario: 落库失败不拖垮拥挤度

- **GIVEN** 侧表写入抛错
- **WHEN** 拥挤度日批运行
- **THEN** 拥挤度行照常产出、任务不失败，仅记告警日志

#### Scenario: 快照不可用不写侧表

- **GIVEN** as_of 晚于快照最新数据日期
- **WHEN** 拥挤度日批运行
- **THEN** 不发起取数、`market_ref_daily` 无 as_of 行（MUST NOT 写 0 值或占位行）

#### Scenario: 行业门类增量补抓且不被覆盖

- **GIVEN** 主表刷新分支运行；在册代码中某新上市代码 `industry_l1` 为空、其余代码已有值
- **WHEN** 主表刷新执行
- **THEN** 新代码被补抓，抓取成功则写入其行业门类
- **AND** 其余代码的 `industry_l1` 保持不变；补抓失败只告警、整批不失败

### Requirement: 参考数据历史回填

系统 SHALL 提供参考数据历史回填脚本：逐票取新浪历史日线（不复权口径）的 `outstanding_share`（流通股本）与 `turnover`（换手率），按 `float_cap = outstanding_share × 当日不复权收盘价` 派生流通市值，换手率归一为小数；只写 `market_ref_daily`，MUST NOT 修改 `market_snapshot` 行。回填 SHALL 幂等（重跑覆盖同键行）、显式指定库路径与日期区间、沿用快照回填的既有护栏（禁止在宿主机直跑活跃库）。源缺列的票 SHALL 计入 `symbols_failed` 留痕且不落半口径行，MUST NOT 以 NULL 或 0 值行冒充覆盖；摘要 SHALL 报告写入行数、覆盖票数、失败票数与日期覆盖区间。

#### Scenario: 回填行含流通市值与换手率

- **GIVEN** 新浪历史日线返回含 `outstanding_share` 与 `turnover` 列的不复权日线
- **WHEN** 回填执行
- **THEN** `market_ref_daily` 回填行 `float_cap` 等于流通股本 × 当日不复权收盘价、`turnover` 为源值（小数口径），`source` 标记为历史源
- **AND** 同区间 `market_snapshot` 行逐字不变

#### Scenario: 源缺列按失败处理

- **GIVEN** 某票历史数据源未返回 `outstanding_share` 或 `turnover` 列
- **WHEN** 回填执行
- **THEN** 该票计入 `symbols_failed` 留痕，不落 `float_cap` 或 `turnover` 为 NULL 的半口径行

#### Scenario: 回填幂等

- **WHEN** 对同一库与同一日期区间重复执行回填
- **THEN** 同键行被覆盖、行数不变，摘要的覆盖票数与首次一致

### Requirement: 读路径附加列与面板可选字段

`read_universe` 与 `read_universe_range` 返回的行 SHALL 附加可选参考列：`float_cap` / `turnover`（LEFT JOIN `market_ref_daily`，无对应行为 NULL）、`industry_l1`（LEFT JOIN `security_master`）、`listed_days`（快照行已有值则沿用，为 NULL 时由主表 `list_date` 与 `trade_date` 派生自然日差）；区间读取 SHALL 仍为单次 SQL。侧表或列不存在（尚未初始化的旧库）时读路径 SHALL 退化为不带附加列的查询，既有语义逐字不变。

`build_panel_from_rows` SHALL 在行携带上述列时构造面板可选字段 `float_cap` / `turnover` / `listed_days`（NULL → NaN，不复权口径）与 `industry` 分组帧（行业门类标签，缺失为 NaN）；行不携带时 SHALL NOT 构造（引用它们的表达式求值按因子 DSL 契约报错）。参考字段 SHALL NOT 前向填充，MUST NOT 以 0 冒充缺失。

#### Scenario: 行附参考列

- **GIVEN** 侧表有 as_of 某票一行（`float_cap=2.0e9`、`turnover=0.0125`），主表该票 `industry_l1="电子"`、`list_date="2024-01-10"`；快照 as_of 行该票 `listed_days` 为 NULL
- **WHEN** 调用 `read_universe(as_of)` 与覆盖 as_of 的 `read_universe_range`
- **THEN** 两种读法返回的该票行均含 `float_cap=2.0e9`、`turnover=0.0125`、`industry_l1="电子"`
- **AND** `listed_days` 为 as_of 与 `list_date` 的自然日差；无侧表行的票 `float_cap` / `turnover` 为 NULL

#### Scenario: 旧库无侧表读路径不报错

- **GIVEN** 快照库由旧版本创建、尚无 `market_ref_daily` 表与 `industry_l1` 列
- **WHEN** 调用 `read_universe` / `read_universe_range`
- **THEN** 返回行与升级前逐字一致（不含附加列），不报错、不建表

#### Scenario: 面板构造可选字段与分组

- **GIVEN** `read_universe_range` 返回的行携带 `float_cap` / `turnover` / `listed_days` / `industry_l1` 列
- **WHEN** 构造面板
- **THEN** 面板 `fields` 含 `float_cap` / `turnover` / `listed_days` 三帧（与价量六帧同 index / columns，NULL 格位为 NaN），分组帧 `industry` 为同形标签帧
- **AND** 行不携带这些列时三帧与分组帧均不构造，`log(float_cap)` 求值报「面板缺少字段」

#### Scenario: 缺失不前向填充

- **GIVEN** 某票 as_of 当日与前一交易日的侧表均无行，再前一交易日有行
- **WHEN** 面板构造并求值引用 `float_cap` 的表达式
- **THEN** 该票 as_of 当日与前一交易日的 `float_cap` 格位为 NaN（MUST NOT 用再前一交易日的值顶替）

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

