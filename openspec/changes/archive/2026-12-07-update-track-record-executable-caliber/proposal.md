# Proposal: update-track-record-executable-caliber

## Why

战绩页头条的「赚钱」读数建立在「虚拟结算」曲线上，但该曲线口径是 **look-long + short 等权记分卡**：short（看空）观点按「真的做了空」记盈亏，而执行引擎只支持 long/flat（`SIGNAL_DIRECTIONS = ("long", "flat")`）——看空不可执行。结果：11-12→12-04 窗口内多空线 +6.09%，其中看空腿 +6.24%、只做多腿 **−10.28%**；同期模拟盘 −3.94%。页面的「执行损耗 −6.0」把「看空做不了」的口径差与真实执行差混成一个数，头条胜率 0.75 的 42 个赢也全部来自看空。

对只做多账户，「回避/看空判对」只有在「本来就持有并卖出」时才变成钱。口径必须分开报，否则「赚钱能力」被系统性高估。

## What Changes

- **新增「只做多可执行净值」序列**（仅 long 方向、沿用既有组合聚合口径、按需从 `daily_marks` 计算，不新增持久表），总览返回其区间收益/窗口/交易日数与样本门槛标注。
- **「虚拟结算」改名「多空判断力记分卡」**：数值口径不变（long+short 等权、short 取负号、neutral/duplicate 排除）；组合指标块标注 `caliber=long_short_scorecard`，SHALL NOT 再被表述为赚钱能力。
- **「执行损耗」拆成两段**：总差（记分卡 vs 仿真成交，含看空不可执行的口径差）+ 三口径共同窗口内的拆分（口径差 = 记分卡 − 只做多；真实执行差 = 只做多 − 仿真成交）；页面标注与接口 note 同步改词。
- **方向分拆胜率**：既有 long+short 合并胜率口径不变（判断力口径），新增 `win_rate_by_direction`（long/short 各自命中率与样本，门槛同 §1.9）。
- 前端：净值图第三线（只做多，独立基期图/共同窗口）、只做多头条（含样本不足标注）、方向胜率行、图例与损耗文案更新。
- 文档：`docs/evals/metrics.md` 新增 §1.25 口径登记（先改 §1 再动代码）。

## Capabilities

- **Modified Capabilities**:
  - `track-record`：MODIFIED「虚拟 vs 仿真双曲线」→ 三口径净值与拆分标注；ADDED「方向分拆胜率」。
  - `track-record-metrics`：ADDED「只做多可执行净值序列」。
- **New Capabilities**: 无。

## Impact

- 代码：`src/finance_agent/outcome/track_record/metrics.py`（只做多序列）、`src/finance_agent/api.py`（总览 `executable` / `paper.gap_split` / `portfolio.caliber` / `win_rate_by_direction`）、`frontend/src/pages/trackRecord/TrackRecordPage.tsx`、`frontend/src/types.ts`。
- 测试：后端单测（口径与契约）、前端 vitest、E2E `paper-broker.spec.ts` 断言更新 + 新增口径拆分场景。
- 不改：结算/判定状态机、`equity_curve` 持久化口径、paper broker、`win_rate` 合并口径本身。
