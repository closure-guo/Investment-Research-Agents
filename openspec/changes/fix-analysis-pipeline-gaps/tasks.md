# Tasks: `fix-analysis-pipeline-gaps`

> 分阶段落地顺序：0 取证 → P0 尺子与记账 → P1 止血 → P2 决策质量 → 取证工具 → P3 缺陷修复 → 收口。
> 每个行为改动先写失败测试。门控项与待决问题 G1–G9（见 design.md）不在本清单内；本清单中带「为 Gx 提供依据」的任务是为其准备读数的。

## 0. 取证与人工终裁（动代码前）

- [ ] 0.1 回避理由人工分桶：对 2026-11-23 以来 285 条自动池非买入终稿（203 条以 exit 表达 + 82 条 watch）的回避理由逐条人工标注 `avoidance_basis`（多标签取终稿申报的主因），结果落 `tests/validation/avoidance-basis-bucketing-202612.md`，据此定稿枚举（初值 8 类，增删须写明依据）
- [ ] 0.2 政策切换点核对：对照部署记录核实 11-06 / 11-23 / 11-28 三个候选切换点的生效时间与性质（决策政策 / 结算规则），产出登记清单并回答 G7、G9
- [ ] 0.3 价位校验误报复现：从 Langfuse trace 取 603390（12-08）与 605162（12-09）「文本价位 1」的完整上下文，定位量纲归类缺口，记录于 `tests/validation/price-check-fp-202612.md`
- [ ] 0.4 口径登记：`docs/evals/metrics.md` §1 登记「市值分桶口径」「裁决前向收益与 pass−reject 差值口径」「confidence_usable 判定口径」三项

## 1. P0-A 政策段登记（track-record / strategy-scorecards）

- [x] 1.1 失败测试：`agents` 为空时总览返回 `epochs_registered: false` 与 `cross_epoch: true`
- [x] 1.2 失败测试：登记切换点后按 `created_at` 回填 `version_seq`，重复执行幂等、冻结字段逐字节不变
- [x] 1.3 失败测试：总览政策段过滤（`version`）——缺省当前段（方向结算 0 条 → 胜率 null、settled 0），`version=all` 标注跨段
- [x] 1.4 失败测试：组合净值曲线按段起算并支持同款过滤
- [x] 1.5 失败测试：观点线成绩单按政策段取样本，样本门槛按过滤后判定
- [x] 1.6 实现 1.1–1.5 对应的登记、回填、过滤与披露
- [x] 1.7 回填脚本（`scripts/backfill_policy_epochs.py`）：dry-run 输出各段计数，备份先行，审计日志留痕
- [ ] 1.8 前端：战绩页政策段切换与跨段标注

## 2. P0-B 未及持仓样本单列（track-record）

- [x] 2.1 失败测试：superseded 持仓 0 天 → `not_held`，收益为 NULL，不进胜率 / 中性带 / 回避判定 / 校准
- [x] 2.2 失败测试：持仓 ≥ 1 个交易日的 superseded 观点结算行为不变
- [x] 2.3 失败测试：存量「`resolved_neutral` + `superseded` + 退出价 = 结算入场价」的行在统计读取时排除且库内状态不变
- [x] 2.4 实现新终态 `not_held`、读取时排除、总览 `not_held` 计数
- [ ] 2.5 前端：观点日志「未及持仓」状态标签与筛选

## 3. P0-C supersede 结算行情新鲜度门（track-record）

- [x] 3.1 核对 G8：`daily_marks` 是否以末 bar 盯市；若是，补 scenario 后再实施（核对结论：marking 逐 bar 按自身日期落 mark、不以末 bar 冒充当日，无需补 scenario）
- [x] 3.2 失败测试：末 bar 陈旧 → 跳过且 `skipped_stale_feed` 加 1、观点保持 `open`
- [x] 3.3 失败测试：末 bar 为结算日照常结算；日历不可得以创建日为界；空序列维持 `skipped`
- [x] 3.4 实现新鲜度门，摘要计数进 settle 作业输出
- [ ] 3.5 验证：连续 3 个交易日 settle 作业的 `skipped_stale_feed` 计数与行情源末 bar 对照，结果落 `tests/validation/`

## 4. P0-D 回避依据分桶（track-record / 提示词）

- [x] 4.1 失败测试：终稿申报 `avoidance_basis` → 入库写入并冻结；未申报 → `other` 且不打回
- [x] 4.2 失败测试：回避统计按桶输出，桶内已判定数不足门槛时正确率置空
- [x] 4.3 `TradeDecision` 增加可选字段 `avoidance_basis`（枚举校验，非法值归 `other`）
- [ ] 4.4 risk_judge 提示词增加申报条款（权威源 `src/finance_agent/prompts/`），执行 `uv run python scripts/deploy_prompts.py`
- [x] 4.5 实现分桶统计与 API
- [ ] 4.6 前端：回避依据分桶表

## 5. P0-E 观点分析轨道标签（track-record）

- [x] 5.1 失败测试：`auto_pool` / `auto_pool_microcap` → `pool_factor`，其余 → `user`，随快照冻结
- [x] 5.2 失败测试：列表按 `analysis_track` 过滤；总览 / 净值 / 成绩单按轨道取样本并标注
- [x] 5.3 实现映射、过滤与存量回填（按会话 `source`）
- [ ] 5.4 前端：轨道过滤与标注

## 6. P0-F 切片维度数据源（track-record-segments）

- [x] 6.1 失败测试：行业取 `security_master.industry_l1`，缺失归「未知」并计入 `unknown_ratio`，超阈值带 `coverage_insufficient`
- [x] 6.2 失败测试：市值入库冻结，取数失败置 NULL 且不回填
- [x] 6.3 实现行业数据源接入；`INDUSTRY_MAP` 退为显式传入的测试替身
- [x] 6.4 实现市值入库冻结（数据源与口径按 0.4 登记）
- [ ] 6.5 前端：切片「未知」占比披露

## 7. P0-G 置信度诊断与信号强度门（track-record-calibration / decision-outcome）

- [x] 7.1 失败测试：`confidence_usable` 的 `false` / `true` / `null` 三态与 `reason`
- [x] 7.2 失败测试：Signal `strength` 与 `strength_source` 四个场景（不可用 / 可用 / 样本不足 / 读取失败）
- [x] 7.3 实现诊断、Brier 加注与信号强度门（带开关）
- [ ] 7.4 前端：校准页加注

## 8. P1 池内重分析节流（stock-screening）

- [x] 8.1 失败测试：节流判定纯函数六个场景（节流补位 / 观点失效 / 有新事件 / 事件不可得 / 在榜不足 / 开关关闭）
- [x] 8.2 失败测试：主档与小票通道接入后摘要含 `throttled`、不计入 `skipped_existing`、幂等与失败重派不变
- [x] 8.3 实现节流判定、两档接入、摘要与开关
- [ ] 8.4 读数：上线后连续 5 个交易日的日均自动分析会话数、重复分析占比、`throttled` 计数，落 `tests/validation/`
- [ ] 8.5 人工验证报告：抽 10 条被节流标的，确认期间确无应重分析的事件

## 9. P2-A 增量事实申报（decision-hysteresis）

- [x] 9.1 失败测试：否定语境排除三个场景
- [x] 9.2 失败测试：`incremental_evidence` 记账、技术类交叉核对（矛盾 / 无指标 / 异常）、快照冻结
- [x] 9.3 实现否定语境排除、记账与交叉核对
- [ ] 9.4 读数：上线后 10 个交易日内方向翻转的 `incremental_evidence` 分布（verified / contradicted / unverifiable），为 G4 提供依据

## 10. P2-B `position_size` 缺口并入重试（agent-node-contracts）

- [x] 10.1 失败测试：仓位缺失并入既有一次重试、与三价同缺只重试一次、重试仍缺失放行并标注 `plan_param_gap`、非执行动作不触发
- [x] 10.2 实现（`nodes/validate.py`，共享 `price_check_attempts`）
- [ ] 10.3 读数：上线后 10 个交易日 buy/sell 终稿的 `position_size` 缺失率与重试触发率

## 11. P2-C FM 审批结论记账（agent-node-contracts）

- [x] 11.1 失败测试：`fund_manager_review` 四个场景，路由不变
- [x] 11.2 实现记账
- [x] 11.3 失败测试 + 实现：日聚合与运维只读端点
- [ ] 11.4 前端：daily-ops 面板展示 FM 决策分布
- [ ] 11.5 人工抽验：抽 30 条 `approve_with_unused_return`，逐条终裁 FM reasoning 是否实质回应缺口，为 G2 提供依据

## 12. P2-D 数据缺口申诉账本（analyst-data-sources）

- [ ] 12.1 失败测试：申诉子句落账 / 无申诉不落账 / 抽取异常不阻断落库
- [ ] 12.2 失败测试：人工标签 append-only、更正保留历史、聚合端点含「未分桶」
- [ ] 12.3 实现账本表、抽取、标签与聚合端点
- [ ] 12.4 人工分桶：对账本内全部未分桶行打标签，产出数据面优先级清单，为 G6 提供依据

## 13. 取证工具：池分析裁决前向记账（stock-screening）

- [ ] 13.1 失败测试：完成会话落账（幂等，以最新完成会话为准）
- [ ] 13.2 失败测试：前向收益补算与未到期置空；只读端点四格读数与样本不足置空
- [ ] 13.3 实现落账、日批补算、只读端点
- [ ] 13.4 前端：`/screening` 面板展示 pass / reject 前向读数
- [ ] 13.5 把 G1 判据登记到 `docs/evals/metrics.md` 时间线，首个 T+20 读数日到期复盘

## 14. P3 价位校验非价格记号新变体（price-level-tooling，既有规范下的缺陷）

- [ ] 14.1 按 0.3 的复现结果先钉回归测试（先红）
- [ ] 14.2 以量纲归类规则表达修复（MUST NOT token 级逐条打补丁，不放宽偏差阈值）
- [ ] 14.3 回归：历史误报集全部仍不误报，且既有真价位检出用例不退化
- [ ] 14.4 对 603390 与 605162 补跑确认不再被拦

## 15. 收口

- [ ] 15.1 `uv run ruff check`、`uv run ruff format --check`、`uv run mypy`、`uv run pytest` 全量通过
- [ ] 15.2 E2E 门禁（交互类变更）：战绩页 / 校准页 / daily-ops / screening 相关 spec 全绿
- [ ] 15.3 人工验证报告落 `tests/validation/fix-analysis-pipeline-gaps-validation.md`
- [ ] 15.4 分批部署（按 design「Migration Plan」，避开日批窗口，部署前查无 running 会话与作业）
- [ ] 15.5 各批读数复盘：汇总 G1–G9 读数，达标者另立 delta
