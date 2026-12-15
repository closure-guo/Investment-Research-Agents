# Proposal: `fix-analysis-pipeline-gaps` — 分析管线缺口收口

## Why

2026-11-23 政策切换（受众可执行性约束：不做空）以来 404 条观点 94%（378 条）为中性、方向观点结算胜败为 0；而战绩头条（82.1% 胜率 / 记分卡 +2.54%）全部来自切换前的做空政策（11 月 216 条 short 贡献 71 条方向结算）。两者被混算，根因是**版本登记从未启用**——生产库 `agents` 表为空、1,014 条存量观点 `version_seq` 全为 NULL，「战绩分段不混算」这条规范从未生效。同时管线在自毁样本与放水：11-23 以来 13 条 superseded 里 11 条持仓 0 天却被记成「带内中性」；方向滞回的「增量事实」校验是纯子串匹配（「未见减持公告」这类否定句也算申报）；置信度 p90−p10 仅 0.12（404 条里 ≥0.70 的只有 1 条、<0.40 的 0 条）。

本 delta 汇总 2026-12-10~12-13 诊断出、并经全分支核对确认**尚未在任何分支实现**的全部优化。之所以现在做：政策切换已满三周，继续累积的数据在现有尺子下无法回答「现在这套行不行」。

## What Changes

### P0 尺子与记账（不改决策行为，先让读数可信）

| # | 变更 | 一句话 |
|---|---|---|
| 1 | 政策段登记与当前段头条 | 登记 11-23 切换点、按 `created_at` 回填 `version_seq`；总览 / 净值 / 成绩单头条默认只读当前段，跨段合计必须标注 |
| 2 | 未及持仓样本单列 | superseded 且持仓 0 天 → 独立终态 `not_held`，不再记「带内中性」；存量零持仓行在读取时按同一判据排除 |
| 3 | supersede 结算行情新鲜度门 | 结算序列末 bar 陈旧则不结算，`skipped_stale_feed` 留痕待同日重试 |
| 4 | 回避依据分桶 | 终稿结构化申报 `avoidance_basis`，回避判定统计按桶出读数 |
| 5 | 观点分析轨道标签 | `analysis_track`（`pool_factor` / `user`）由会话来源确定性映射并冻结 |
| 6 | 切片维度数据源 | 行业取申万一级（`security_master.industry_l1`）、市值入库冻结；废硬编码 `INDUSTRY_MAP` |
| 7 | 置信度分布宽度诊断 + 信号强度可用性门 | `confidence_usable` 判定；不可用时 paper 信号强度取中性 0.5 并标注来源 |

### P1 止血：减少无效重分析

| # | 变更 | 一句话 |
|---|---|---|
| 8 | 池内重分析节流 | 在榜 ≥3 天 + 窗口内已分析且观点仍 `open` + 无新增关键事件 → 不重分析，按 rank 顺延补位 |

### P2 把软约束变硬（决策质量）

| # | 变更 | 一句话 |
|---|---|---|
| 9 | 增量事实申报：否定语境排除 + 可核验性记账 | 否定句不算增量；技术类标记与已验证指标交叉核对；每次翻转可逐条复盘 |
| 10 | 执行参数缺口修复重试覆盖仓位 | `position_size` 缺失并入既有 plan 层那一次打回重试（三价已有，仓位没有） |
| 11 | FM 审批结论记账与橡皮图章诊断 | `approve_with_unused_return` 等确定性事实落账 + 日聚合（纯观测，不自动退回） |
| 12 | 数据缺口申诉账本 | 决策文本的缺失申诉确定性归集 + 人工分桶标签，驱动数据面优先级 |

### 取证工具（为门控项提供读数）

| # | 变更 | 一句话 |
|---|---|---|
| 13 | 池分析裁决前向记账 | LLM 放行 / 否决两组的 T+1 / T+5 / T+20 前向收益 vs 全池基准 |

### P3 随行缺陷修复（规范已写明正确行为，无规范变更）

| # | 变更 | 一句话 |
|---|---|---|
| 14 | 价位校验非价格记号新变体 | 603390（12-08）/ 605162（12-09）「文本价位 1」误拦；先从 Langfuse trace 复现、钉回归，再以归类规则修复，不放宽阈值 |

### 门控项（写入 design 的 Open Questions，本 delta 不承诺实现）

- **G1 产品线拆分**：因子池线（规则化、T+1/T+5 考核、不经 LLM 否决）与 LLM 深度线（T+20）分开。
- **G2 FM 硬闸**：「退回额度未用尽 + 审批对象结构不完整 → 不得 approve」。
- **G3 结算源切本地快照**（incident 054 的新浪 hfq fail-closed 裁决不变）。
- **G4 增量事实事件类标记与事件库交叉核对**。
- **G5 置信度重映射**。
- **G6 年报与杠杆字段数据面扩充**。

每项都写明了预登记的触发判据；读数不达标就不做。

## Capabilities

### New Capabilities

（无）

### Modified Capabilities

全部以 **ADDED** 追加，不改写既有 requirement（`openspec/changes/` 下尚有 30 个未归档在途提案，其中 6 个动 `agent-prompt-contracts`、6 个动 `track-record`，用 MODIFIED 会在归档时撞「同名 requirement 被两个提案改写」）。

- `track-record` — 政策段登记与当前段头条 / 未及持仓样本单列 / supersede 结算行情新鲜度门 / 回避依据分桶 / 观点分析轨道标签
- `track-record-segments` — 切片维度数据源
- `track-record-calibration` — 置信度分布宽度诊断
- `strategy-scorecards` — 成绩单按政策段与轨道取样本
- `decision-outcome` — 信号强度置信度可用性门
- `stock-screening` — 池内重分析节流 / 池分析裁决前向记账
- `decision-hysteresis` — 增量事实申报的否定语境排除 / 增量事实申报可核验性记账
- `agent-node-contracts` — 执行参数缺口修复重试覆盖仓位 / FM 审批结论记账与橡皮图章诊断
- `analyst-data-sources` — 数据缺口申诉账本

（`price-level-tooling` 仅有 P3 缺陷修复，既有 requirement 已覆盖正确行为，不出 delta spec。）

## 已实现、不重复立项（12-13 分支核对结论）

- #643 FM approve 执行动作三件套硬闸（approve 层已硬）
- #644 exit 观点回避语义收口（`update-exit-avoidance-semantics` 归档）
- #649 risk_judge 辩论内负期望否决项
- #658 / #659 只做多可执行口径与三口径拆分
- #661 L2 前向记账（T+1 rank IC）
- #637 软陈旧 K 线决策层披露
- #589 池分析日批前置顺延护栏
- plan 层三价必填打回（`price_check`，一次额度）——本 delta 只补 `position_size`
- `update-view-min-survival`、`fix-price-gate-meta-discourse`：内容已在 main，目录尚未归档
- `fix-track-record-holdings-semantics`：滞留在途提案。本周 90% 的决策文本提及「持仓状态未申报」，该缺口归它管，本 delta 不重复

## Impact

- **后端**
  - `outcome/track_record/`：`model.py`（新列、新终态、过滤）、`job.py`（新鲜度门）、`segments.py`（数据源）、校准与成绩单取样本
  - `screening/pool_analysis.py`（节流、裁决落账、前向收益）
  - `nodes/risk.py`（增量事实判定与记账）、`nodes/fund_manager.py`（记账）、`nodes/validate.py`（仓位缺口并入重试）
  - `metrics/price_text`（P3 归类规则）
  - 提示词：risk_judge 增 `avoidance_basis` 申报条款 → 须 `scripts/deploy_prompts.py` 发布
- **数据库**
  - `sessions.db`：`predictions` 增 `avoidance_basis` / `analysis_track` / 入库冻结市值；`version_seq` 回填；新增数据缺口账本表
  - `screening.db`：新增裁决前向记账表
- **API**：track-record 总览 / 列表 / 切片 / 校准新增字段与过滤参数；新增三个只读端点（裁决前向记账、FM 决策分布、数据缺口聚合）
- **前端**：战绩页政策段切换、`not_held` 状态标签、切片未知占比披露、回避依据分桶、校准页加注 → **交互类变更，走 E2E 门禁 + 人工验证**
- **用户可见的行为变化**：战绩头条缺省变为当前政策段读数（方向结算 0 条 → 胜率显示为空 + 样本量 0），不再显示跨段合计的 82.1%
- **成本**：节流减少每日自动分析会话数；`position_size` 缺口复用既有重试额度，不新增重试轮次；`avoidance_basis` 缺失不触发打回
- **不变**：结算价格口径（新浪 hfq fail-closed）、生产结算数学、`(trade_date, symbol)` 幂等与失败重派规则、FM 仲裁权
