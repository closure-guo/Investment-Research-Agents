# Delta for decision-hysteresis

## ADDED Requirements

### Requirement: 增量事实申报的否定语境排除

方向滞回判定「是否申报增量事实」时，增量标记词出现在**否定语境**中 SHALL NOT 视为申报：标记词所在分句（以句号 / 分号 / 逗号 / 换行切分）内、标记词之前出现否定词（未、无、没有、不见、暂无、尚未、并未、缺乏、未见）的，该次出现 SHALL 不计入。仅由否定语境命中标记词的翻转 SHALL 按「未申报增量」处置，既有的一次重申语义不变。

#### Scenario: 否定句不算增量

- **GIVEN** 近窗前向为观望，本次 risk_judge 输出 buy，reasoning 含「未见减持公告，近期无放量突破」
- **WHEN** 滞回判定执行
- **THEN** `incremental_claimed` SHALL 为 `false`，`needs_reaffirm` SHALL 为 `true`

#### Scenario: 肯定句维持现状

- **GIVEN** reasoning 含「公司公告中标 12 亿元订单」
- **WHEN** 滞回判定执行
- **THEN** `incremental_claimed` SHALL 为 `true`，行为与不变

#### Scenario: 同段肯定与否定并存

- **GIVEN** reasoning 含「无减持公告；但已披露三季报营收同比转正」
- **WHEN** 滞回判定执行
- **THEN** SHALL 判为已申报（肯定分句命中）

### Requirement: 增量事实申报可核验性记账

滞回判定 SHALL 把每一次被采纳的增量事实申报记入 `decision_hysteresis` 的 `incremental_evidence` 列表：{标记词, 所在分句原文, 类别（`event` 事件类 / `technical` 技术类）, 核验结果 `verified` / `contradicted` / `unverifiable`}。技术类标记（放量、金叉、死叉、破位、收复）在 state 存在可对应的已验证指标时 SHALL 做确定性交叉核对，与已验证指标相矛盾者 SHALL 记 `contradicted` 且 MUST NOT 计为申报；无对应已验证指标时记 `unverifiable` 并按申报计（fail-open）。事件类标记首版一律记 `unverifiable`（与事件库交叉核对为门控项）。交叉核对自身抛异常 SHALL fail-open（按申报计）并记日志。

该列表 SHALL 随决策落库的 `rationale_snapshot` 冻结，使每次翻转可逐条复盘。

#### Scenario: 技术标记与已验证指标矛盾

- **GIVEN** reasoning 申报「放量突破」，state 已验证指标显示当日成交额低于 5 日均额
- **WHEN** 滞回判定执行
- **THEN** 该条 SHALL 记 `contradicted`，且 SHALL NOT 计为增量申报

#### Scenario: 无可对应指标按申报计

- **GIVEN** reasoning 申报「金叉」，state 无对应均线交叉的已验证指标
- **WHEN** 滞回判定执行
- **THEN** 该条 SHALL 记 `unverifiable` 并计为申报

#### Scenario: 交叉核对异常 fail-open

- **GIVEN** 交叉核对读取已验证指标时抛异常
- **WHEN** 滞回判定执行
- **THEN** 该条 SHALL 记 `unverifiable` 并计为申报，管线 MUST NOT 中断

#### Scenario: 翻转可逐条复盘

- **WHEN** 一次方向翻转的决策落库
- **THEN** `rationale_snapshot` 中的 `decision_hysteresis.incremental_evidence` SHALL 含被采纳的每条申报及其核验结果
