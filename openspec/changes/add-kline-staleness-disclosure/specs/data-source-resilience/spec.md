# Delta for data-source-resilience

> 2026-11-28。把 PR #627 已上线的 K 线末根新鲜度守卫收编进规范（此前以 bug 修复形态
> 落地、无规范载体），并补上其缺失的下游半环：软陈旧目前只落日志与 state 注记
> ``kline_as_of``，**无任何消费方**。实证（2026-11-24 688297）：回退帧止于昨收，
> technical 全部指标 period=11-23，决策把昨收 32.71 当「现价」（当日收盘 33.25），
> 参考带/反抽档位/破位线整段错位。

## ADDED Requirements

### Requirement: K 线末根新鲜度分类与降级

系统 SHALL 对个股日 K 线回退链产出的末根 bar 做相对交易日历的三态分类（纯函数，
``now`` 可注入以便测试）：末根 ≥ 期望最新交易日（≤ 今天的最大日历日）→ ``ok``；
缺的正好是期望最新一日且已过收盘缓冲（交易日 15:10 后）或期望日本身已过 →
``stale_soft``；更旧 → ``stale_hard``。交易日历不可得 / 末根不可解析 → 不分类、
零行为变化。``stale_hard`` SHALL 抛 ``KlineStaleError`` 走既有 optional 数据降级
路径（该源缺失、缓存不写），MUST NOT 把旧价当新鲜数据递给下游；``stale_soft``
SHALL 保留 K 线并在 state 注记 ``kline_as_of``（末根日期）。盘中缺当日 bar（期望
日 = 今天且未过收盘缓冲）SHALL 视为 ``ok``。

#### Scenario: 硬陈旧拒绝当新鲜数据

- **GIVEN** 末根 bar 早于上一交易日（多源静默缺失）
- **WHEN** fetch 节点收集 kline
- **THEN** SHALL 抛 ``KlineStaleError`` 进 optional 降级（kline 缺席、缓存不写）
- **AND** MUST NOT 以该帧参与价位参考带/派生指标计算

#### Scenario: 盘中缺当日 bar 属正常

- **GIVEN** 期望最新交易日为今天且当前时间早于 15:10，末根为昨日
- **WHEN** 分类
- **THEN** SHALL 判 ``ok``，零行为变化

#### Scenario: 日历不可得零行为变化

- **GIVEN** 交易日历不可得或末根日期不可解析
- **WHEN** 分类
- **THEN** SHALL 返回「无法判断」，不告警不阻断

### Requirement: 软陈旧下游披露

``stale_soft`` 时系统 SHALL 在消费 K 线的决策上下文注入确定性披露行——trader 与
风险辩论（激进/保守/中性三方与 risk_judge 共用同一 builder）context SHALL 含披露
行，写明本上下文全部「最新收盘/现价/最新交易日」均指末根日期、价位与趋势结论
MUST 按数据截止末根日披露、MUST NOT 把末根收盘当作最新现价；技术面分析师的序列
语义头 SHALL 把「index -1 = 最新交易日(日期)」改标为「index -1 = 行情末根(日期，
软陈旧)」。``kline_as_of`` 缺席（ok / 硬陈旧降级 / 日历不可得）SHALL 零注入、零
行为变化。报告渲染侧既有的「行情数据截止」行保持不变，MUST NOT 因披露行重复堆叠。

#### Scenario: 软陈旧会话的决策层看到披露

- **GIVEN** 一次软陈旧会话（state 含 ``kline_as_of`` = 末根日期）
- **WHEN** 构建 trader / 风险辩论 / 技术分析师 context
- **THEN** 三个 context SHALL 均含披露行并写明数据截止末根日期
- **AND** 技术面语义头 SHALL 标「行情末根(日期，软陈旧)」而非「最新交易日(日期)」

#### Scenario: 正常会话零注入

- **GIVEN** 末根覆盖期望最新交易日（``kline_as_of`` 缺席）
- **WHEN** 构建上述 context
- **THEN** SHALL NOT 出现披露行，语义头保持「最新交易日(日期)」原样

#### Scenario: 披露不改变决策契约

- **GIVEN** 软陈旧会话照常产出终稿
- **WHEN** 价位校验 / 终稿完整性检查执行
- **THEN** 校验规则与打回语义 SHALL 与正常会话一致（披露是上下文增强，不是新的
  打回或阻断条件）
