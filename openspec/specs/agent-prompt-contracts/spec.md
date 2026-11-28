# Agent Prompt Contracts

## Purpose

定义各角色 LLM 提示词模板（`src/finance_agent/prompts/*.md` 及散落硬编码 system prompt）的行为契约：反幻觉硬规则、对抗性辩论指令、决策语义契约、摘要数据接地，以及提示词可测试性与股票解析单一实现。提示词是行为契约的一部分——本轮从 TradingAgents / ai-hedge-fund 对标总结出缺口后沉淀为硬性要求，防止 LLM 输出编造数据、辩论各说各话、置信度无语义。
## Requirements
### Requirement: 分析师反幻觉硬规则

每个分析师提示词（fundamental、macro、technical、sentiment）MUST 包含反幻觉硬规则段，要求 LLM 仅基于输入数据推理，以数据最新日期为"现在"，不得编造数据；各分析师方法论 MUST 体现周期感知与数据时效意识。

#### Scenario: 分析师输出基于输入数据

- **WHEN** 加载任一分析师提示词模板（fundamental_analyst / macro_analyst / technical_analyst / sentiment_analyst）
- **THEN** 模板中包含"仅使用提供的数据"约束
- **AND** 模板中包含"不得编造数字/数据"约束
- **AND** 模板中包含"以数据最新日期为现在，不使用该日期之后的知识"约束

#### Scenario: 数据不足时分析师明示降级

- **WHEN** 分析师收到的输入数据缺失或不足以支持某项分析
- **THEN** 分析师 MUST 在报告中显式标注数据不足
- **AND** MUST NOT 编造缺失数据填补分析

#### Scenario: 分析师方法论周期感知

- **WHEN** 加载 fundamental_analyst 提示词
- **THEN** 模板中 ROE/负债率等阈值表述为"同业相对 + 周期调整"语义（如"与同业中位数对比并按当前利率/通胀环境调整"），而非孤立绝对值
- **AND** 加载 technical_analyst 提示词时模板包含"强趋势中 RSI/KDJ 可能钝化、以 MA 趋势为主"类提示
- **AND** 加载 macro_analyst 提示词时模板包含"M1/M2 剪刀差判读"与"数据滞后时标注时效并降级结论"类提示

### Requirement: 辩论者对抗性指令

bull_debater、bear_debater、risk_debater 提示词 MUST 包含对抗性辩论指令，要求逐条引用对手论点并反驳，而非仅复述自身报告。

三份提示词 SHALL 同时包含**论点锚点申报纪律**：`key_arguments` 输出契约 SHALL 声明为结构化项 `{text, kind, anchors}`，`kind` 三选一（`data` / `event` / `inference`）；**`data` 型论点的每个事实断言（数字/事件/资金流/利差类可查证表述）SHALL 各自具备可解析的锚点**——一条论点含多个事实断言时，要么逐断言附锚点、要么拆分为多条论点；无法逐断言锚定的 SHALL 标 `inference`。`data` 型论点 SHALL 只能引用输入数据段标题内联标注的 state 英文键路径（与分析师 claim 同一词表，含负索引约定）；`event` 型论点 SHALL 附来源事件标题要点；`inference` 型论点 SHALL 明示为推断、可不附锚点。

提示词 SHALL 明文禁止为推断型论点伪造 field_ref，SHALL 明文要求「拿不准是否有数据支撑时标 inference，不得编造锚点」，并 SHALL 包含**推断冒充数据的反例判例**（依据 2026-09-18 grounding 扫描 owner 终裁的 8 条无源断言提炼，如「均线空头排列说明机构资金持续撤离」——价格指标推不出资金流向数据，此类表述必须标 `inference`）。提示词变更 SHALL 经 `deploy_prompts.py` 发布。
(Previously: `data` 型仅要求附至少 1 个锚点（论点级）；无逐断言锚定与拆条要求，无推断冒充数据反例判例)

#### Scenario: 辩论者反驳对手论点

- **WHEN** 加载 bull_debater / bear_debater 提示词
- **THEN** 模板中包含"针对对方上一轮论点逐条反驳"类指令
- **AND** 模板中包含"先引用对手论点（原文或要点）再给出反论"类指令

#### Scenario: 风险辩论者回应其他方位

- **WHEN** 加载 risk_debater 提示词
- **THEN** 模板中包含要求回应其它风险方位论点（激进/保守/中性）的指令

#### Scenario: 锚点申报纪律可判定生效

- **WHEN** 加载 bull_debater / bear_debater / risk_debater 提示词
- **THEN** 模板的 `key_arguments` 输出示例 SHALL 为结构化项（含 `text` / `kind` / `anchors` 三键），SHALL NOT 再是裸字符串列表
- **AND** 模板 SHALL 包含「data 型必须附 field_ref、只能引用输入数据段标注的英文键」类指令
- **AND** 模板 SHALL 包含「禁止为推断伪造 field_ref / 拿不准标 inference」类指令
- **AND** 上述三项 SHALL 由提示词契约测试断言（沿「提示词契约可测试性」要求）

#### Scenario: data 论点逐断言锚定

- **WHEN** bear 输出一条含两个事实断言的论点（如「PMI 跌破荣枯线，机构资金持续撤离」）
- **THEN** 提示词 SHALL 要求为「PMI」断言附 macro 锚点，且「机构资金」断言若无输入数据支撑 SHALL 单独成条并标 `inference`

#### Scenario: 推断冒充数据的反例判例在提示词内

- **WHEN** 加载任一辩手提示词
- **THEN** 模板中包含至少一个「从价格/摘要数字推出资金流、利差、因果类断言并自标 data」的反例，并声明该表述应标 `inference`

#### Scenario: 变更经发布流程

- **WHEN** 三份辩手提示词文件修改后
- **THEN** SHALL 执行 `deploy_prompts.py` 发布，Langfuse 快照与 git 权威源一致（否则 eval 门禁拒绝运行）

### Requirement: Trader 决策语义契约

trader 提示词 MUST 定义 action 各档位的语义与 position_size 档位含义，并为 confidence 提供分档锚点。sell 档位语义 MUST 按 `sell_type` 分型表述（update-sell-action-typing，issue #188）：**exit**（持有者减仓/退出敞口——MUST 申报 `exit_schedule` 减仓节奏，MUST NOT 套用建仓价位模板，重新介入条件写入 `reeval_triggers`）与 **short**（做空建仓——沿用 entry/stop/target 必填模板）。risk_judge 提示词 MUST 含同款 sell_type 语义与申报要求（终稿层与 Trader 同契约，避免两层语义漂移）。

提示词中关于未申报 `sell_type` 的兜底表述 MUST 为「打回后仍缺默认按 **exit** 处理并如实标注」（add-holdings-context：`exit` 对 A 股散户是可执行默认，`short` 需两融信用账户），MUST NOT 表述为默认按短模板处理。

trader 与 risk_judge 提示词 MUST 含 **buy 入场形态申报契约**（update-conditional-entry-gate-waiver）：buy 决策 MUST 在 reasoning 中申报入场形态——**立即市价入场**或**条件入场**；条件入场以 `trigger_high`（上破确认位，MUST 严格高于最新收盘价）或 `trigger_low`（回踩承接位，MUST 严格低于最新收盘价）承载，语义与 watch 触发位同口径。技术面逆势（收盘价低于 MA20 与 MA60，中期均线结构未收复）或核心论点兑现期显著长于 T+20 考核窗口时，SHOULD 默认条件入场；选择立即市价入场 MUST 在 reasoning 中显式申报理由。

(Previously: buy 决策无入场形态申报要求——`trigger_high`/`trigger_low` 仅约束 watch；601066（2026-11-11）实证：技术逆势 + 窗口错配场景输出立即市价入场 buy 且 trigger 字段均为 null，回踩限价/突破确认类条件入场零使用。)

#### Scenario: Trader 输出带语义的决策

- **WHEN** 加载 trader 提示词
- **THEN** 模板中包含 action（buy/sell/hold/watch）各档位的行为语义描述
- **AND** 模板中包含 position_size 档位定义（如 light/moderate/heavy 对应仓位区间）
- **AND** 模板中包含 confidence 分档语义（如 0.7+ 高置信、0.4-0.7 中等、<0.4 低置信）

#### Scenario: sell 分型语义与申报要求

- **WHEN** 加载 trader 或 risk_judge 提示词
- **THEN** 模板中包含 sell_type 双型语义（exit=持有者减仓/退出敞口；short=做空建仓）与对应参数要求（exit 申报 exit_schedule、short 申报 entry/stop/target）
- **AND** 模板中说明 sell 决策 MUST 申报 sell_type（未申报将被校验打回，打回后仍缺默认按 exit 处理并如实标注）

#### Scenario: buy 入场形态申报契约

- **WHEN** 加载 trader 或 risk_judge 提示词
- **THEN** 模板中包含 buy 入场形态申报要求（立即市价 vs 条件入场，MUST 在 reasoning 申报）
- **AND** 模板中说明条件入场以 trigger_high（上破确认，严格高于收盘）或 trigger_low（回踩承接，严格低于收盘）承载，与 watch 触发位同口径
- **AND** 模板中包含技术逆势（收盘低于 MA20 与 MA60）与窗口错配（论点兑现期显著长于考核窗）场景 SHOULD 默认条件入场的指引
- **AND** 模板中说明选择立即市价入场 MUST 显式申报理由

### Requirement: 风控与审批评级量表

risk_judge、fund_manager 提示词 MUST 提供评级/决策选项的语义说明，指导在证据均衡或不足时如何取舍——证据均衡（多空对峙）只要求 reasoning 如实披露对峙点，MUST NOT 表述为「倾向 hold/watch」的方向裁决规则（方向裁决纪律见「决策层否决纪律与参数协商」）。fund_manager 提示词 MUST 额外定义审批理由的职责边界：approve 理由限定于风控结论一致性、论据矛盾处理与执行前提；MUST NOT 对标的作方向性投资判断（如「适合长期价值投资」——该类判断属研究层，FM 无分析师报告输入而无依据）。

fund_manager 提示词 MUST 含**审批前核查**条款（条件式表述——上下文出现对应段时才生效）：上下文含「终稿完整性标注」「估值完整性标注」「辩论锚点告警」任一段时，`reasoning` MUST 显式回应出现的每一段（为何放行、或作为 reject/return 的依据），MUST NOT 对出现的标注/告警保持沉默；上下文含「数据口径披露」段时，SHALL 将其作为决策数字与管线确定性计算的交叉核对基准，发现口径冲突时 MUST 在 reasoning 中说明。审批前核查条款 MUST NOT 禁止 approve（仲裁权保留）。
(Previously: risk_judge 评级量表含「当多空/风险论据证据均衡时，倾向 hold/watch 而非强行买卖」——该倾向与致命白名单外不得否决方向的新纪律冲突，2026-11-06 消融实证其参与构成恒 watch。)

fund_manager 提示词 MUST 含**方位采纳清单义务**（update-conditional-entry-gate-waiver）：`reasoning` 引用任何方位结论（研究经理评级、交易方案、激进/保守/中性方位、Risk Judge 裁决）时，MUST 逐项列明**采纳的具体主张**与**拒绝的具体主张**（拒绝项附理由），MUST NOT 仅复述总结论（如「采纳中性方框架」）；未逐项处置的采纳声明 MUST NOT 作为放行执行参数争议的依据（601066 案实证：声称采纳中性方框架但丢弃其入场压价与目标分档两项建议，选择性采纳无法从 reasoning 复盘）。

#### Scenario: Risk Judge 输出评级量表决策

- **WHEN** 加载 risk_judge 提示词
- **THEN** 模板中包含 buy/sell/hold/watch 的语义与取舍指导
- **AND** 模板中不包含「证据均衡时倾向 hold/watch」类方向裁决倾向表述

#### Scenario: Risk Judge 论据引用可标注风险层来源

- **WHEN** Risk Judge 采纳或校准了来自激进/保守/中性方风险辩论或风控指标的论据
- **THEN** 提示词 SHALL 允许 evidence_refs 的 source 取 `risk_aggressive`/`risk_conservative`/`risk_neutral`/`risk_metrics`（`RISK_EVIDENCE_SOURCES` ⊇ `TRADE_EVIDENCE_SOURCES`），且 SHALL 要求这类论据列入 evidence_refs 而非只出现在 reasoning 中
- **AND** trader 提示词的来源集保持 `TRADE_EVIDENCE_SOURCES`（Trader 在风险辩论之前，不得引用风险方）

#### Scenario: Fund Manager 审批决策语义

- **WHEN** 加载 fund_manager 提示词
- **THEN** 模板中包含 approve/reject/return 三种决策的适用语义说明
- **AND** 模板中包含 approve 时输出 action（操作定性，枚举同交易方案）与 confidence（0-1）的格式要求及语义说明（action 是对最终方案的操作定性，非对裁决的赞成/否决票）

#### Scenario: Fund Manager 审批理由职责边界

- **WHEN** 加载 fund_manager 提示词
- **THEN** 模板中包含 approve/return/reject 理由的职责边界条款（限定于风控结论一致性、论据矛盾处理、执行前提）
- **AND** 模板中包含禁止方向性投资判断的反例表述（如不得出现「适合长期价值投资/买入」类背书）

#### Scenario: Fund Manager 审批前核查条款

- **WHEN** 加载 fund_manager 提示词
- **THEN** 模板中包含审批前核查条款：上下文出现完整性标注/估值完整性标注/辩论锚点告警时 reasoning MUST 显式回应，出现数据口径披露段时作为交叉核对基准
- **AND** 条款 MUST NOT 出现「禁止 approve」类表述（仲裁权保留）

#### Scenario: Fund Manager 方位采纳清单义务

- **WHEN** 加载 fund_manager 提示词
- **THEN** 模板中包含方位采纳逐项清单要求（引用方位结论时 MUST 列明采纳与拒绝的具体主张，拒绝项附理由）
- **AND** 模板中说明仅复述总结论（如「采纳中性方框架」）不构成完整采纳声明
- **AND** 模板中说明未逐项处置的采纳声明 MUST NOT 作为放行执行参数争议的依据

### Requirement: Research Manager 评级表态

research_manager 提示词 MUST 要求 LLM 给出明确的看多/看空/中性倾向与依据，而非仅复述多空双方观点；证据均衡时必须显式说明取舍理由。

#### Scenario: Research Manager 输出明确倾向

- **WHEN** 加载 research_manager 提示词
- **THEN** 模板中包含"必须给出明确评级倾向（看多/看空/中性）"类指令
- **AND** 模板中包含"证据均衡时须说明取舍理由，而非回避表态"类指令
- **AND** 模板中包含"基于辩论历史中的具体论据，而非泛泛而谈"类指令

### Requirement: 摘要仅基于输入材料

报告摘要（report.py focus summary）与 deep_mode 对话摘要 MUST 仅基于管线上游材料/工具输出组织内容，不得引入材料外数值或知识。

#### Scenario: 报告摘要基于上游材料

- **WHEN** 加载 report.py 摘要 prompt 或 deep_mode 提示词
- **THEN** 模板中包含"仅使用所提供材料中的数据"约束
- **AND** 模板中包含"不得引入材料外/工具输出外的数值"约束

#### Scenario: 摘要不得引用过期宏观数据作为最新值

- **WHEN** 管线上游宏观数据（PMI/CPI）最新日期与当前日期相差超过 3 个月
- **THEN** 摘要/分析 MUST 标注该指标数据时效滞后，不得将其表述为当前最新状态
- **AND** 相关结论 MUST 降低置信度或明示基于滞后数据

### Requirement: 股票解析收敛单一实现

股票名称/代码的 LLM 解析 MUST 收敛到 react_agent.py 的单一实现；nlp.py 冗余解析与未引用的 REACT_SYSTEM_PROMPT 死代码 MUST 被移除。

#### Scenario: 移除冗余解析后单一入口

- **WHEN** 执行股票解析收敛任务
- **THEN** 股票解析 LLM 提示词仅存在于 react_agent.py 一处（契约测试断言通过）
- **AND** nlp.py 中的冗余 LLM 解析函数已移除，且无生产代码引用（断言通过）
- **AND** react_agent.py 中未被引用的 REACT_SYSTEM_PROMPT 常量已移除（断言通过）

### Requirement: 提示词契约可测试性

提示词模板改动 MUST 附带可执行的契约测试，验证关键指令段存在，防止后续编辑漂移。

#### Scenario: 契约测试断言关键指令存在

- **WHEN** 运行提示词契约测试套件
- **THEN** 每个分析师提示词包含反幻觉硬规则段（断言通过）
- **AND** 每个辩论者提示词包含对抗性指令（断言通过）
- **AND** trader / risk_judge / fund_manager 提示词包含决策语义段（断言通过）
- **AND** research_manager 提示词包含评级表态指令（断言通过）

### Requirement: 分析师 claim 方向申报纪律

数值型与计算型 claim 的分析师 prompt（fundamental/technical/sentiment 及辩论者）SHALL 要求：登记 claim 时必填 `direction` 字段（`positive`/`negative`/`flat`），方向语义为「正文表述方向对应真值符号的修饰」——正文写「下滑 10.05%」而真值为 -10.05 时 SHALL 申报 `stated_value=10.05, direction="negative"`。prompt SHALL 提供与 field_ref ↔ metric_name 同级的 direction 申报示例。prompt 变更后 SHALL 经 `scripts/deploy_prompts.py` 发布方可进入 eval 门禁（prompt-deploy-consistency 契约不变）。

#### Scenario: prompt 含方向申报示例

- **WHEN** 审查任一分析师 prompt 的 claim 登记章节
- **THEN** SHALL 存在 direction 必填说明与「下滑 X% → stated_value=X, direction=negative」样例

#### Scenario: prompt 发布一致性

- **WHEN** prompt 修改合入后未执行 deploy_prompts.py
- **THEN** eval 门禁 SHALL 拒绝运行（沿用现有 prompt-deploy-consistency 门禁行为）

### Requirement: 论据期次新鲜度

bear 辩论提示词与研究聚焦摘要生成器 MUST 携带论据期次新鲜度约束：引用财务数据的论据 SHALL 使用最新披露报告期口径；当负面趋势被最新报告期反转时（如年报口径连续下滑而最新中报回升），提示词 MUST 要求并列呈现反转事实（如「年报连续三年下滑，但最新中报已回升至 X%」），MUST NOT 仅引用历史期次单边表述而省略最新期次状态。全部分析师提示词 MUST 携带期次标注纪律：同一数值在年报/中报/单季等多个期次并存时（如 Q1 单季毛利率恰等于上年年报毛利率），正文引用 SHALL 显式标注期次（如「2024 年报毛利率 41.69%」「2026Q1 单季毛利率 41.69%」），MUST NOT 裸引数值或使用与所引期次不符的期次标注。
(Previously: 仅 bear 辩论提示词与研究聚焦摘要生成器携带期次新鲜度约束，无期次标注纪律。)

#### Scenario: bear prompt 携带新鲜度约束

- **WHEN** 加载 bear_debater 提示词
- **THEN** 模板中包含「负面论据使用最新披露期口径」与「趋势被最新期反转时并列呈现」的要求描述

#### Scenario: 摘要生成器携带期次并列约束

- **WHEN** 研究聚焦摘要生成（_build_focus_summary system 文案）
- **THEN** 文案 SHALL 包含「引用财务数据使用最新期次」与「最新期次与历史趋势方向相反时并列呈现、不得单边省略」的要求

#### Scenario: 分析师 prompt 携带期次标注纪律

- **WHEN** 加载任一分析师提示词（fundamental/technical/macro/sentiment_analyst）
- **THEN** 模板中包含「同一数值多期次并存时必须显式标注期次、不得裸引」的要求描述

### Requirement: 板块级数据口径显式化

sentiment 分析师提示词 MUST 携带口径显式化纪律：引用板块级/市场级资金流向、涨跌幅、情绪指标时 SHALL 显式标注「板块口径」或「市场口径」及来源形态（如新闻源），MUST NOT 使用可被读作个股口径的表述；个股级数据引用 SHALL NOT 省略「个股」限定（当同段同时出现两类口径时）。

#### Scenario: sentiment prompt 携带口径纪律

- **WHEN** 加载 sentiment_analyst 提示词
- **THEN** 模板中包含「板块/市场级数据必须显式标注口径、不得与个股混写」的要求描述

### Requirement: 决策层周期语义契约

trader、risk_judge、fund_manager 提示词 MUST 携带同源的周期契约段（共享片段注入，三层字面一致，沿用 sell_type「终稿层与 Trader 同契约」先例，避免层间语义漂移）。契约段 MUST 声明决策按 **T+20 个交易日相对沪深300 超额收益（±2% 中性带）** 结算考核、与 decision-outcome 判定口径一致，且该窗口是**结算口径而非决策门槛**：buy 决策 MUST NOT 被要求证明「20 个交易日内存在催化剂/兑现路径」；兑现期超过考核窗口的长线论据（如估值回归、产能释放）SHALL 可作为买入依据，reasoning SHALL 披露论据兑现窗口与考核窗口的错配风险；催化剂缺失本身 MUST NOT 作为不买理由。watch/hold/sell 各档位语义不变。契约段字面的「20」与配置项 `OUTCOME_DEFAULT_HORIZON_DAYS` 联动——配置变更时 MUST 同步更新契约段。
(Previously: 契约段要求 buy 决策说明催化剂为何能在 20 个交易日内兑现、兑现期超过 20 个交易日的长线论据 MUST NOT 作为买入主因（仅可作安全垫或否决项）——两条款在财报真空期构成结构性禁止买入，2026-11-06 消融实证生产臂因此恒 watch。)

#### Scenario: 决策层三 prompt 携带同源周期契约段

- **WHEN** 加载 trader、risk_judge、fund_manager 提示词
- **THEN** 三个模板渲染后均包含同一周期契约段（契约测试断言片段同源）
- **AND** 契约段包含 T+20 结算口径语义（20 个交易日、相对沪深300、±2% 中性带）

#### Scenario: 买入决策的兑现路径约束

- **WHEN** 审查周期契约段文案
- **THEN** 不包含「buy 决策须说明催化剂在 20 个交易日内兑现」的指令
- **AND** 不包含「长线论据（>20 个交易日）不得作买入主因」的指令
- **AND** 包含「长线论据可作买入依据、须披露窗口错配风险」的指令

#### Scenario: 周期字面值与配置联动声明

- **WHEN** 审查周期契约段或其注释说明
- **THEN** 存在「字面 20 与 OUTCOME_DEFAULT_HORIZON_DAYS 联动、配置变更须同步更新」的声明

### Requirement: 分析师论据周期标注

全部 claim（含 entity/event 型，舆情事件正是 short 档主力）的分析师 prompt——实现期核实覆盖范围为基础/技术/舆情/宏观四个分析师（即含 claim 登记章节的全部分析师；辩论者 prompt 无 claim 登记章节，不在范围内）——SHALL 要求登记 claim 时申报 `horizon_hint` 字段，三档取值 `short`（预期 ≤5 个交易日兑现）/ `mid`（6–20 个交易日）/ `long`（>20 个交易日），语义为「该论据的预期兑现窗口」；prompt SHALL 提供与 direction 同级的申报示例。无法判断或不确定时 horizon_hint 置 null——不判 FAIL，严禁编造档位。`citation.py` 的 Claim 模型 SHALL 增加同名可选字段以保留申报值；校验器 SHALL NOT 消费 horizon_hint：不校验、不为其新增 FAIL 桶、不计入 coverage_gap（coverage_gap 是术语/期次/方向未申报的既有 bool 语义，把 horizon_hint 并入会把全部存量 claim 翻成缺口——未申报率由 eval 侧统计）。prompt 变更后 SHALL 经 `scripts/deploy_prompts.py` 发布方可进入 eval 门禁（prompt-deploy-consistency 契约不变）。

分析师 prompt MUST NOT 在 horizon_hint 申报说明中附带决策层判语（如「决策层按 T+20 个交易日考核，long 档论据不能支撑买入主因」）——论据消费语义由决策层契约约束，原料层判语会在论据进入决策前先行压制（2026-11-06 消融实证：仅删除该括注即使 RM 评级由中性转看多）。
(Previously: 四分析师 horizon_hint 说明括注「决策层按 T+20 个交易日考核，long 档论据不能支撑买入主因」，与决策层周期语义契约旧条款联动构成全链锁。)

#### Scenario: prompt 含 horizon_hint 申报说明与示例

- **WHEN** 审查四个分析师 prompt 任一的 claim 登记章节
- **THEN** 存在 horizon_hint 三档定义（short/mid/long 及对应交易日区间）、null 降级说明（不判 FAIL）与申报示例
- **AND** 不包含「不能支撑买入主因」类决策判语

#### Scenario: Claim 模型保留 horizon_hint 申报值

- **WHEN** 解析含 `"horizon_hint": "mid"` 的 claim JSON
- **THEN** Claim 模型保留该字段值且解析成功
- **AND** claim JSON 缺失该字段或为 null 时解析同样成功（向后兼容存量格式）

#### Scenario: horizon_hint 不参与校验裁决

- **WHEN** 校验一条 horizon_hint 为 null 或任意档位的 claim
- **THEN** 校验流程不读取该字段，status / coverage_gap / bucket 与该字段不存在时完全一致（无新 FAIL 桶、coverage_gap 语义不变）
- **AND** 未申报率由 eval 侧从 claims 统计，校验器不承担

### Requirement: 决策层 confidence 分档判据

决策层三个节点（trader / risk_judge / fund_manager）的 prompt SHALL 给出可执行的 confidence 分档判据与三档示例（高/中/低），MUST NOT 只给「≥0.7 高、0.4–0.7 中、<0.4 低」的区间描述而示例值全部落在中段。中等档示例 MUST NOT 使用单一中段数值（0.5–0.6 区间单值，如 0.55/0.6）——SHALL 改用区间化表述（如「0.45–0.65 按证据组合取值」）并附**反锚定纪律**：输出 MUST NOT 向示例值收敛，同一证据组合在不同标的上应产生不同置信度，reasoning MUST 引用支撑所选档位的具体证据组合。
(Previously: 三档示例为 0.85/0.55/0.30——中档单一示例值 0.55 与生产 confidence 扎堆 0.50–0.60 强相关（metrics.md 待决策 #4，2026-11-06 消融三轮复现）。)

#### Scenario: 高置信必须有证据组合

- **GIVEN** 决策证据包含多源一致的数字锚点、且风险辩论中的主要矛盾已处理
- **WHEN** 节点输出 confidence
- **THEN** confidence SHALL ≥ 0.70
- **AND** reasoning SHALL 引用支撑该强度的具体证据（锚点或证据条数）

#### Scenario: 低置信必须有明确触发

- **GIVEN** 关键数据缺失、或风险辩论存在未决矛盾
- **WHEN** 节点输出 confidence
- **THEN** confidence SHALL < 0.40，并在 reasoning 说明缺失/矛盾项

#### Scenario: 中等档示例反锚定

- **WHEN** 审查决策层三 prompt 的 confidence 分档判据段
- **THEN** 中等档不含单一中段数值示例（0.5–0.6 区间单值）
- **AND** 包含「MUST NOT 向示例值收敛 / 按证据组合取值」的反锚定纪律表述

#### Scenario: 校准观测进实验收口

- **GIVEN** 一次 hosted 全量实验完成
- **WHEN** 收口报告生成
- **THEN** SHALL 登记 confidence 分布（按 action 分桶的直方图与 ≥0.70 / <0.40 尾部占比）
- **AND** 该观测 MUST NOT 以新增 Langfuse Score 的形式进入 judge 口径

### Requirement: 决策层受众可执行性约束

trader 与 risk_judge 提示词 MUST 包含受众可执行性约束段，声明受众约束与持仓三态下的方向表达纪律：

- **受众约束**：受众为 A 股普通证券账户投资者。做空建仓（`sell_type=short`）需融资融券信用账户，且标的须为两融标的、券源可得——MUST NOT 把 `short` 当作默认看空表达；`short` 仅在受众明确要求做空研究时使用。
- **持仓三态的方向表达**：受众已持有 → 看空表达为 `exit`（减仓/退出敞口，可执行）；受众未持有 → 看空表达为 `watch`（观望/回避），MUST NOT 输出 `exit`（无敞口可退）；受众持仓未申报 → 看空按 `exit` 表达，并在 `reasoning` 中说明未持有情形的对应处置。
- **结论可执行性**：决策结论 MUST 落到受众可执行的动作上（建仓买入 / 减仓卖出 / 观望），MUST NOT 以受众无法执行的动作作为唯一结论。

#### Scenario: 提示词含受众约束段

- **WHEN** 加载 trader 或 risk_judge 提示词
- **THEN** 模板中 SHALL 包含 A 股普通账户不可做空的受众约束声明
- **AND** 模板中 SHALL 包含持仓三态各自的方向表达纪律（已持有→exit、未持有→watch、未申报→exit 并说明未持有处置）

#### Scenario: 提示词合同测试拦截缺失

- **WHEN** 对 trader / risk_judge 提示词运行契约测试
- **THEN** 受众约束段缺失或三态纪律枚举不全时测试 SHALL 失败

### Requirement: 决策层否决纪律与参数协商

trader 提示词 MUST 含**止损锚定与仓位预算**规则：buy/short 型方案的 stop_loss MUST 取「max(2×日波动, 最近结构位)」——日波动以代码派生指标为准（context 含代码算出的止损距离与赔率时直接引用）；止损参考带上沿若窄于 1.5×日波动，MUST 下移止损至 ≥2×日波动或最近结构位，MUST NOT 在参考带内无视噪声自由选边；position_size MUST 与止损距离预算联动（止损越窄仓位越轻），reasoning SHALL 给出「止损距离 → 仓位档位」的预算依据。方向非看空且基本面/估值/趋势条件成立时，trader MUST 产出可执行价位方案（entry/stop/target 三件套 + 仓位档位）；「无催化剂」「止损窄」「数据部分缺失」MUST NOT 直接导向 watch——分别按周期契约披露窗口错配、按止损锚定规则放宽、按置信度分档降档处理；仅当条件确实不满足时才输出 watch，且 inaction_reason MUST 指名具体未满足条件。

risk_judge 提示词 MUST 含**否决纪律**：方向否决（把 buy/sell 改为 hold/watch）仅限致命白名单——财务造假嫌疑、退市/面值退市风险、流动性枯竭无法成交、受众无法交易、关键数据被判定不可信；MUST NOT 以「止损窄于噪声」「赔率不足」「数据部分缺失」「无催化剂」作为方向否决理由。执行参数缺陷 MUST 二选一：①产出**联合修正方案**——放宽止损至 ≥2×日波动或最近结构位，并等比下调仓位档位（单笔风险预算不变；价位继承规则允许调整数值，修正后价位 MUST 落在价位参考带 sanity 范围内）；②维持方向并显式申报**可执行参数缺口**（缺口内容 = 满足可执行所需的止损宽度与仓位档位）。MUST NOT 既不修正也不申报缺口就输出**任何 action**——该二选一覆盖 buy/sell 在内的全部输出（update-conditional-entry-gate-waiver）；选择不修正参数而放行（如以仓位档位、T+20 复核机制承担缺口）时 MUST 归入②申报，MUST NOT 以「不构成缺口」「由仓位档位/复核机制承担」等表述替代申报。

(Previously: 禁令仅覆盖「输出 hold/watch」形态——输出 buy/sell 且带着未处置执行参数缺口不受该条款约束，601066（2026-11-11）实证由此绕开赔率闸。)

#### Scenario: trader 止损锚定规则入契约

- **WHEN** 加载 trader 提示词
- **THEN** 模板包含「止损 = max(2×日波动, 最近结构位)」锚定规则与「参考带内不得无视噪声自由选边」的禁止表述
- **AND** 模板包含 position_size 与止损距离的预算联动表述

#### Scenario: risk_judge 禁止参数型方向否决

- **WHEN** 加载 risk_judge 提示词
- **THEN** 模板包含致命白名单枚举（造假/退市/流动性枯竭/无法交易/关键数据不可信）
- **AND** 模板包含「放宽止损 × 等比缩仓」联合修正与「可执行参数缺口」显式申报的二选一义务
- **AND** 模板包含禁止以止损宽度/赔率/数据缺失/催化剂缺失否决方向的表述
- **AND** 模板中的「既不修正也不申报」禁令覆盖全部 action（含 buy/sell），而非仅 hold/watch
- **AND** 模板中说明弃权修正（以仓位档位/复核机制承担缺口）MUST 归入缺口申报，不得以「不构成缺口」话术绕开

#### Scenario: 参数缺陷走修正而非观望

- **GIVEN** trader 方案方向为 buy、止损距离窄于 1.5×日波动
- **WHEN** risk_judge 裁决
- **THEN** 输出为 buy（止损放宽 + 仓位等比下调）或 buy + 显式可执行参数缺口
- **AND** 仅当放宽后止损仍超出风险预算或仓位低于 light 档下限时，才可输出 watch 且 inaction_reason 指名缺口

