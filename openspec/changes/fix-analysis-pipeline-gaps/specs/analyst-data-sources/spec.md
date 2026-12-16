# Delta for analyst-data-sources

## ADDED Requirements

### Requirement: 数据缺口申诉账本

系统 SHALL 把终稿决策中的「关键数据缺失」申诉落为结构化账本：对每条落库决策的 `inaction_reason` / `reasoning`，以确定性规则抽取命中申诉标记（数据缺失 / 数据不足 / 缺席 / 未披露 / 无法核验 / 无法获取 / 无派生指标）的分句，记入数据缺口账本 {session_id, 标的, 决策日期, 申诉子句原文}。抽取阶段 SHALL 只做归集，MUST NOT 猜测缺失字段名；抽取自身抛异常 SHALL fail-open（不落账、记日志），MUST NOT 阻断决策落库。

账本行 SHALL 支持追加人工分桶标签（append-only 审计，可更正但 MUST NOT 覆盖历史）。系统 SHALL 提供只读聚合端点：窗口内（默认 14 天）命中申诉的决策占比，以及按人工分桶标签汇总的频次排行；尚无标签的行 SHALL 汇总为「未分桶」。数据面新增字段 SHALL 以该账本的人工分桶结果为立项依据，MUST NOT 未经分桶直接进数据面。

#### Scenario: 申诉子句落账

- **GIVEN** 终稿理由含「事件/大宗/解禁数据缺失使尾部不可评估」
- **WHEN** 决策落库
- **THEN** 账本 SHALL 新增一行并保留该分句原文

#### Scenario: 无申诉不落账

- **GIVEN** 终稿理由不含任何申诉标记
- **WHEN** 决策落库
- **THEN** 账本 MUST NOT 新增行

#### Scenario: 抽取异常不阻断落库

- **GIVEN** 抽取过程抛异常
- **WHEN** 决策落库
- **THEN** 决策 SHALL 照常落库并记 WARN 日志，账本不新增行

#### Scenario: 人工标签汇总

- **GIVEN** 窗口内账本 80 行，其中 31 行已标 `bank_asset_quality`、22 行已标 `peer_valuation`、27 行未标
- **WHEN** 请求聚合端点
- **THEN** SHALL 按标签返回频次排行，并含「未分桶 27」

#### Scenario: 标签更正保留历史

- **GIVEN** 某行已标 `other`
- **WHEN** 将其更正为 `leverage_split`
- **THEN** 最新标签 SHALL 为 `leverage_split`，且原 `other` 标签记录 SHALL 仍可查
