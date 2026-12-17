# Delta for deploy

## MODIFIED Requirements

### Requirement: 安全前置检查

部署脚本 SHALL 在执行任何变更动作前完成只读前置检查：① 后端可达且存在 `running` 会话 → SHALL 中止（MUST NOT 在有运行中分析时推进/重启，仓库红线）；①b 后端可达且存在 `running` 作业（`GET /api/v1/ops/jobs` 的 `jobs[].last_run` 或 `history` 出现 `status == "running"`）→ SHALL 中止；①c 当前处于交易日的重启禁区（Asia/Shanghai：日批 15:30–17:10、cohort/日报 17:55–20:45，半开区间；交易日按快照 meta `trade_calendar` 判，日历缺覆盖回退工作日）→ SHALL 中止；② 工作树存在与 incoming diff 有交集的未提交改动 → SHALL 默认中止并列出文件，仅显式 `--stash` 且冲突预判（`merge-tree`）无冲突时才自动 stash → pull → pop；③ incoming 触碰的运行时文件（`data/` 前缀）SHALL 按类处置——untracked → 挪开留证、已跟踪且已修改 → 丢弃并报告；非 `data/` 前缀的同类冲突 SHALL 中止人工裁决。

(Previously: 安全前置检查只有 ① running 会话门禁；running 作业与交易日重启禁区只写在仓库红线里、由执行者手工核对，脚本未内置。)

#### Scenario: running 会话中止

- **GIVEN** 后端可达且存在一条 `running` 会话
- **WHEN** 执行部署
- **THEN** 中止（退出码非 0）且输出该会话标识
- **AND** MUST NOT 执行 pull 或重启容器

#### Scenario: WIP 重叠默认中止

- **GIVEN** 本地未提交改动与 incoming diff 存在文件交集
- **WHEN** 执行部署（无 `--stash`）
- **THEN** 中止并逐文件列出交集
- **AND** 工作树零变更

#### Scenario: 运行时文件按类处置

- **GIVEN** incoming 新增 `data/execution.db` 而本地已存在同名 untracked 文件
- **WHEN** 执行部署
- **THEN** 该文件被挪至 `.deploy-bak-<ts>` 后 pull 成功
- **AND** 报告含挪开清单

#### Scenario: running 作业中止

- **GIVEN** 后端可达且 `GET /api/v1/ops/jobs` 的某个任务 `last_run`（或 `history`）状态为 `running`
- **WHEN** 执行部署
- **THEN** 中止（退出码非 0）且输出该作业标识
- **AND** MUST NOT 执行 pull 或重启容器

#### Scenario: 交易日禁区中止

- **GIVEN** 当前为交易日（按交易日历判定）且北京时间处于 15:30–17:10 或 17:55–20:45
- **WHEN** 执行部署
- **THEN** 中止（退出码非 0）且输出命中的窗口
- **AND** MUST NOT 执行 pull 或重启容器
