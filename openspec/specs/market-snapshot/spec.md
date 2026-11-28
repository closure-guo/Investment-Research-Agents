# market-snapshot Specification

## Purpose
TBD - created by archiving change add-market-snapshot. Update Purpose after archive.
## Requirements
### Requirement: 全市场日频快照落库

系统 SHALL 在每个 A 股交易日收盘后，将全市场标的的日线行情（开/高/低/收/成交量/成交额）以不可变记录写入 SQLite 快照表；每条记录 SHALL 同时包含前复权收盘价与不复权收盘价两个口径，且字段命名显式区分（`close_qfq` / `close_raw`）。日批排程 SHALL 错开 15:30 整点（新浪全市场拉取峰值，issue #602 五连败根因），注册为工作日 15:31（Asia/Shanghai），且 MUST NOT 迟于下游 `regime_daily`（15:35）读库时点起跑——首轮失败 + 同 run 重试的最坏完成时点 SHALL 早于 15:35。

#### Scenario: 收盘后日批写入

- **GIVEN** 一个 A 股交易日且当前时间晚于 15:31
- **WHEN** 日批任务执行
- **THEN** 快照表中该交易日的记录数等于当日全市场标的数（含停牌标的，停牌标的成交量为 0 仍须有记录）
- **AND** 对同一交易日重复执行任务，记录数不变（幂等）

### Requirement: 历史成分与状态快照

系统 SHALL 按交易日记录当日可交易标的全集及其当日状态（ST 标记 / 停牌 / 一字涨停 / 一字跌停 / 上市天数）；已退市标的在其存续期间的历史记录 SHALL NOT 被删除或回填修改。

#### Scenario: 退市标的历史可查

- **GIVEN** 标的 X 于 2025-06-30 退市
- **WHEN** 查询 as_of=2025-03-01 的当日成分
- **THEN** 结果包含标的 X 及其当日状态字段
- **AND** 查询 as_of=2025-09-01 的结果不包含标的 X

### Requirement: 时点截断防前视

快照读取接口 SHALL 要求调用方传入 `as_of` 日期，且仅返回 `date <= as_of` 的记录；当 `as_of` 晚于快照表最新数据日期时，接口 SHALL 返回显式错误而非静默返回现有最新数据。

#### Scenario: as_of 超出数据范围

- **GIVEN** 快照表最新数据日期为 2026-10-10
- **WHEN** 以 as_of=2026-10-20 调用读取接口
- **THEN** 接口抛出 `SnapshotNotFreshError`，消息含最新数据日期 2026-10-10
- **AND** 不返回任何记录

### Requirement: 日批失败告警

当日批任务失败或未在当日 18:00 前完成时，系统 SHALL 写 ERROR 级日志，并在前端所有页面顶部展示横幅「行情快照未更新（数据日期: YYYY-MM-DD）」，直至下一成功日批。

#### Scenario: 日批失败后的前端表现

- **GIVEN** 最近一次成功日批的数据日期为 2026-10-09，且当日任务失败
- **WHEN** 用户打开任意前端页面
- **THEN** 页面顶部展示横幅，文案为「行情快照未更新（数据日期: 2026-10-09）」
- **AND** 深度分析与选股相关入口正常可用（告警不阻断功能，仅告知）

### Requirement: 全市场 spot 数据源回退

系统在拉取全市场 spot 表（`fetch_market_spot`，日批唯一取数入口）时 SHALL 以东财 `stock_zh_a_spot_em` 为主源；当主源拉取失败（重试耗尽/空表/缺「代码」列）时 SHALL 回退新浪 `stock_zh_a_spot`。备用源产出 SHALL 经列映射归一到日批期望的东财列形（列名逐列对应；新浪缺失的列 SHALL 补 NaN 保持列存在，MUST NOT 改变列集合）。主源与备用源均不可用时 SHALL 返回 `None`，由调用方按既有失败语义处置（抛错 + 失败标记告警），MUST NOT 静默返回空表或残缺表（不写空快照）。实际生效源 SHALL 记入客户端 `sources_seen["market_spot"]` 与日批摘要 `spot_source`。两源皆失败时客户端 SHALL 留痕各源末次失败明细（源名/失败形态/尝试次数）于 `last_spot_failure`，供调用方生成可判读的错误消息。

#### Scenario: 主源可用直接返回

- **GIVEN** 东财 `stock_zh_a_spot_em` 返回含「代码」列的非空表
- **WHEN** 调用 `fetch_market_spot`
- **THEN** SHALL 原样返回东财 DataFrame（不重塑列、不丢列）
- **AND** SHALL NOT 调用新浪 `stock_zh_a_spot`
- **AND** `sources_seen["market_spot"]` SHALL 含 `eastmoney`

#### Scenario: 主源失败回退新浪并保形

- **GIVEN** 东财 `stock_zh_a_spot_em` 拉取失败（返回 None/空表/缺「代码」列）
- **WHEN** 新浪 `stock_zh_a_spot` 返回非空表
- **THEN** SHALL 返回经 `_map_sina_spot_to_em` 映射的表
- **AND** 输出列 SHALL 含 代码/名称/最新价/涨跌幅/今开/最高/最低/昨收/成交量/成交额
- **AND** 「代码」SHALL 为去 sh/sz/bj 前缀的 6 位数字，「成交量」SHALL 为新浪原值 ÷100，「最新价」为 0.0 的行 SHALL 映射为 NaN
- **AND** `sources_seen["market_spot"]` SHALL 含 `sina`

#### Scenario: 两源皆失败返回 None

- **GIVEN** 东财与新浪均拉取失败/返回空表/缺「代码」列
- **WHEN** 调用 `fetch_market_spot`
- **THEN** SHALL 返回 None 并留 ERROR 级日志
- **AND** SHALL NOT 返回空 DataFrame 或残缺列表
- **AND** `last_spot_failure` SHALL 含东财与新浪两源的末次失败明细（失败形态如 超时/连接不可达/空表，及尝试次数）
- **AND** 日批 `run_market_snapshot_batch` SHALL 抛 `SnapshotError` 并写失败标记（不写空快照），异常消息 SHALL 内嵌上述源级明细

#### Scenario: 日批摘要记录实际生效源

- **GIVEN** 日批 spot 拉取成功
- **WHEN** `run_market_snapshot_batch` 返回成功摘要
- **THEN** 摘要 SHALL 含 `spot_source` 键，值为实际生效源（`eastmoney`/`sina`）；客户端未上报时 SHALL 为 None

### Requirement: 历史回填补齐成交额

历史回填补取数（`fetch_symbol_history_raw_qfq` 与回填脚本）SHALL 输出并落库成交额（`amount`）与最高/最低价（`high`/`low`，raw 口径）列，口径与日批一致（成交额单位元、最高/最低为未复权原值，面板按复权因子派生 qfq 口径）；数据源未提供 amount 的票 SHALL 按取数失败处理（计入失败留痕），MUST NOT 以 NULL 直通落行——amount 类因子（如 `ts_mean(amount,20)`）在回填历史上的可计算性由此保证；最高/最低价同为必需列（源缺列按取数失败处理，同留痕），日内结构类因子（如 `(close-low)/(high-low)`）在回填历史上的可计算性由此保证。断点续跑齐备判据 SHALL 覆盖 amount 与 high/low（任一缺失的既有行 SHALL 重取 upsert 补齐）。

#### Scenario: 回填行含成交额

- **GIVEN** 新浪历史日线返回含 amount 列的双口径数据
- **WHEN** 回填执行
- **THEN** `market_snapshot` 回填行 `amount` 非空且单位归一
- **AND** `ts_mean(amount, 20)` 类因子在回填区间上可计算

#### Scenario: 源缺成交额按失败处理

- **GIVEN** 某票历史数据源未返回 amount 列
- **WHEN** 回填执行
- **THEN** 该票计入 `symbols_failed` 留痕，不落 amount 为 NULL 的半口径行

#### Scenario: 回填行含最高最低价

- **GIVEN** 历史数据源返回含最高/最低价的双口径数据
- **WHEN** 回填执行
- **THEN** `market_snapshot` 回填行 `high`/`low` 非空（raw 口径）
- **AND** `(close-low)/(high-low)` 类日内结构因子在回填区间上可计算

#### Scenario: 源缺最高最低价按失败处理

- **GIVEN** 某票历史数据源未返回最高/最低价列
- **WHEN** 回填执行
- **THEN** 该票计入 `symbols_failed` 留痕，不落 high/low 为 NULL 的半口径行

#### Scenario: 缺 high/low 的既有行重取补齐

- **GIVEN** 区间内既有行 amount 非空但 high/low 为空（旧六列契约回填产物）
- **WHEN** 回填执行
- **THEN** 该票不构成断点续跑覆盖、重取 upsert 补齐 high/low

### Requirement: 停牌行合成判定

日批构造当日快照行时，系统 SHALL 把「当日无成交」的标的合成为停牌行（`is_suspended=1`），无论 spot 源以哪种形态表达无成交：

- spot 缺行，或「最新价」为 NaN/0（既有 D2 形态）；
- spot 行「最新价」有效，但「今开」「最高」「最低」全为 0 且「成交量」为 0（源回填昨收的形态，2026-10 实测东财与新浪对停牌标的均会出现）。

合成行 SHALL 承接昨行 `close_raw`/`close_qfq` 作为 OHLC 与收盘，`volume`/`amount` 为 0，`pct_chg` 为 0；无昨行或昨行无 `close_raw` 时 SHALL 跳过该标的（MUST NOT 编造价格）。OHLC 有效的正常交易行 SHALL NOT 被误判为停牌。

#### Scenario: 零 OHLC 形态判停牌

- **GIVEN** spot 行「最新价=3.57、昨收=3.57、今开=最高=最低=0、成交量=0、成交额=0」，且昨行 `close_raw=3.57`、`close_qfq=3.57`
- **WHEN** 日批构造当日快照行
- **THEN** 该标的当日行为停牌行：`is_suspended=1`
- **AND** `open`/`high`/`low`/`close_raw` 均为 3.57（承接昨行），`close_qfq=3.57`
- **AND** `volume=0`、`amount=0`、`pct_chg=0`

#### Scenario: 零 OHLC 且无昨行跳过

- **GIVEN** spot 行为「最新价有效、今开=最高=最低=0、成交量=0」形态，且快照库无该标的昨行
- **WHEN** 日批构造当日快照行
- **THEN** 该标的当日不落行（跳过）
- **AND** MUST NOT 以 0 或编造价格落行

#### Scenario: 正常交易行不误判

- **GIVEN** spot 行「今开=3.50、最高=3.60、最低=3.40、最新价=3.55、成交量=123456」
- **WHEN** 日批构造当日快照行
- **THEN** 该标的当日为正常行：`is_suspended=0`，OHLC 取 spot 原值

#### Scenario: 既有 NaN 形态回归不变

- **GIVEN** spot 行「最新价」为 NaN 且昨行存在
- **WHEN** 日批构造当日快照行
- **THEN** 该标的当日为停牌行（既有 D2 语义不变）

### Requirement: 面板区间读取与进程内缓存

快照读路径 SHALL 提供区间读取原语 `read_universe_range(start, end)`（单次
`WHERE trade_date BETWEEN` 查询），因子面板加载（`_load_panel`）SHOULD 经由该
原语一次取齐整个回看窗口的行，取代逐日连接；并 SHALL 按
`(请求日期序列, 快照库 mtime_ns)` 键控做有界进程内缓存（LRU ≤4）。

#### Scenario: 区间读取一次取齐

- **GIVEN** 快照库中存在 `[start, end]` 内若干交易日的行
- **WHEN** `read_universe_range(start, end)` 被调用
- **THEN** 单次 SQL（`WHERE trade_date BETWEEN ? AND ?`）返回全部行，按
  `trade_date, code` 升序，行含 `trade_date` 键
- **AND** 全程只建立一条连接（不逐日重连）

#### Scenario: 面板加载语义与逐日读取逐值等价

- **GIVEN** 请求日期序列 `dates`（升序交易日）
- **WHEN** `_load_panel` 经区间读取构建
- **THEN** 每个请求日期的行集与逐日 `read_universe(date)` 逐值一致
  （`rows_present` 按「当日有行」逐日构帧，跨日列并集不引入 NaN→True）
- **AND** 任一请求日期无行 → 抛 `SnapshotEmptyError`（保留逐日 fail-loud 语义，
  不静默跳过该日）

#### Scenario: 区间读取空语义与防前视

- **GIVEN** 库/表缺失
- **WHEN** `read_universe_range` 被调用
- **THEN** 抛 `SnapshotEmptyError`（同 `read_universe` 空语义，不建库建表）
- **AND** `end` 晚于库内最新快照日期 → 抛 `SnapshotNotFreshError`；
  `end < start` → 抛 `SnapshotError`

#### Scenario: 缓存命中与失效

- **GIVEN** 同一进程内以相同日期序列重复加载面板
- **WHEN** 快照库文件自上次加载后未发生写入（`mtime_ns`/`size` 未变）
- **THEN** 第二次起命中进程内缓存，返回同一 `MarketPanel` 实例（零 DB 连接）
- **AND** 快照库发生写入（mtime_ns 变化）→ 缓存失效，下次加载重读
- **AND** 缓存条目数超过 4 → 淘汰最久未用键（LRU）

### Requirement: spot 双源失败同 run 有界重试

日批 `run_market_snapshot_batch` 在 spot 双源皆失败时 SHALL NOT 立即终止：SHALL 经有界冷却（默认 65s，环境变量 `MARKET_SNAPSHOT_SPOT_RETRY_DELAY_S` 可覆盖）后在**同 run 内**重试一轮 spot 拉取；重试命中则批次继续正常编排并在摘要 `spot_retry=true` 留痕，重试后仍失败才按既有失败语义抛 `SnapshotError`（消息含源级明细）。每 run 至多重试一轮（有界）；spot 首轮成功时 SHALL NOT 产生冷却等待，摘要 `spot_retry` 为 false。

#### Scenario: 重试一轮命中不失败

- **GIVEN** 15:31 排程首跑 spot 双源皆失败（新浪限频峰值）
- **WHEN** 65s 冷却后同 run 重试一轮且 spot 拉取成功
- **THEN** 批次继续正常编排并成功落库（不再依赖 catchup 下一跳）
- **AND** 成功摘要含 `spot_retry: true`

#### Scenario: 重试后仍失败按既有语义失败

- **GIVEN** 同 run 重试一轮后 spot 双源仍皆失败
- **WHEN** 批次结束
- **THEN** 抛 `SnapshotError`（消息含 东财/新浪 各自失败形态与尝试次数）
- **AND** `job_runs.error` 与快照 `meta.last_error` 均可判读到源级明细
- **AND** 每 run 至多重试一轮，不进入无界重试循环

#### Scenario: 首轮成功零额外等待

- **GIVEN** 排程首跑 spot 首轮即成功
- **WHEN** 批次结束
- **THEN** 摘要 `spot_retry` 为 false
- **AND** 全程无冷却 sleep（不增加正常日批耗时）

