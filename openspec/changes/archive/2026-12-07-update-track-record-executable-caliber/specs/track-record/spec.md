# Delta for track-record

## MODIFIED Requirements

### Requirement: 虚拟 vs 仿真双曲线
战绩仪表盘 SHALL 展示三种口径的净值曲线：**只做多可执行净值**（仅 long 方向观点；回避/看空不产生仓位）、**多空判断力记分卡**（原「虚拟结算」：long+short 按标的去重等权、short 取负号、neutral 与 duplicate_of_day 排除）与 **paper 仿真成交净值**（只做多模拟盘）。三口径数据 SHALL 来自接口对齐结果（同一决策池、同一基准期、共同基期归一），前端 SHALL NOT 重算或插值；只做多序列基期为其首盯市日（与另两条不同基时 SHALL 在共同窗口上重新归一后对比）。多空记分卡与仿真成交的差值 SHALL 标注为「总差（含看空不可执行的口径差）」，SHALL NOT 再称「执行损耗」。三口径共同窗口（只做多首盯市日以来）内 SHALL 给出拆分读数：**口径差 = 多空记分卡区间收益 − 只做多区间收益**（看空不可执行部分）、**真实执行差 = 仿真成交区间收益 − 只做多区间收益**（成交/仓位/时点差；正值 = 模拟盘相对只做多虚拟更优）。只做多头条 SHALL 标注样本窗口与交易日数；样本 < 30 交易日 SHALL 标注「样本不足，不做年化推论」且 SHALL NOT 展示年化/夏普。无 paper 数据时只做多与记分卡两条曲线 SHALL 仍可渲染、真实执行差显示占位。基期只向过去回退的防前视纪律对三口径同样适用。

(Previously: 只展示虚拟结算与 paper 仿真成交两条曲线，两者差值统称「执行损耗」，无只做多口径、无口径差/执行差拆分。)

#### Scenario: 双曲线展示

- **GIVEN** 某月多空判断力记分卡净值 1.043、仿真成交净值 1.031
- **WHEN** 打开战绩仪表盘
- **THEN** 两条曲线同时渲染，图例区分「多空判断力记分卡」「仿真成交」
- **AND** 总差标注为 -1.2%（两值之差，含看空不可执行的口径差）

#### Scenario: 三口径展示与拆分

- **GIVEN** 同一窗口内只做多净值 −10.3%、多空记分卡 +6.1%、仿真成交 −3.9%
- **WHEN** 打开战绩仪表盘
- **THEN** 三条曲线 SHALL 渲染，图例区分「只做多可执行」「多空判断力记分卡」「仿真成交」
- **AND** 口径差 SHALL 为 +16.4pp，真实执行差 SHALL 为 +6.3pp
- **AND** 总差标注 SHALL 使用「含看空不可执行的口径差」措辞，SHALL NOT 出现「执行损耗」字样

#### Scenario: 无 paper 数据

- **GIVEN** 库内无 paper_equity 行
- **WHEN** 打开战绩仪表盘
- **THEN** 只做多与多空记分卡两条曲线 SHALL 渲染
- **AND** 真实执行差 SHALL 显示为「—」占位（无仿真成交可对照）

#### Scenario: 只做多样本不足

- **GIVEN** 只做多序列仅 17 个交易日
- **WHEN** 渲染只做多头条
- **THEN** SHALL 标注「样本 17 个交易日（<30），不做年化推论」
- **AND** SHALL NOT 展示年化/夏普数字

## ADDED Requirements

### Requirement: 方向分拆胜率
总览 SHALL 在既有 long+short 合并胜率（`win_rate`，SHALL 保持现口径不变）之外，独立返回按方向分拆的胜率 `win_rate_by_direction`：`long` 与 `short` 各自的 `resolved_win/(resolved_win + resolved_loss)`、样本量（settled）与平均超额；方向样本门槛与合并胜率一致（分方向 settled < 10 → 该方向胜率 null，仅披露样本量）。页面 SHALL 将合并胜率标注为「多空判断力」口径，SHALL NOT 将其表述为「赚钱能力」；赚钱口径的文字读数 SHALL 取只做多序列（见 track-record-metrics「只做多可执行净值序列」）。

#### Scenario: 方向分拆与门槛

- **GIVEN** short 方向 settled=55（win 42 / loss 13）、long 方向 settled=1（loss 1）
- **WHEN** 请求总览
- **THEN** `win_rate_by_direction.short.win_rate` SHALL 为 42/55（四舍五入 6 位内）
- **AND** `win_rate_by_direction.long.win_rate` SHALL 为 null（样本 < 10）且 `settled` SHALL 为 1

#### Scenario: 合并胜率不变

- **GIVEN** 同上样本
- **WHEN** 请求总览
- **THEN** 顶层 `win_rate` SHALL 仍为 long+short 合并值（42/56），SHALL NOT 被方向分拆替换
