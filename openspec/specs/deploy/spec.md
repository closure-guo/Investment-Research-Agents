# deploy Specification

## Purpose
TBD - created by archiving change add-deploy-script. Update Purpose after archive.
## Requirements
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

### Requirement: 拉取与健康探针

脚本 SHALL 以 `git pull --ff-only` 推进（禁止产生 merge 提交）；随后探针后端 `/api/sessions` 与前端 `/` 均 200 为健康；不健康时 SHALL 重启应用容器一次并复探，仍不健康 SHALL 以非零退出码报告（MUST NOT 以「已 pull」冒充部署完成）。

#### Scenario: 探针通过

- **GIVEN** pull 成功且容器运行中
- **WHEN** 执行探针
- **THEN** 输出 from→to 提交与两项探针结果
- **AND** 退出码 0

#### Scenario: 不健康重试一次后仍失败

- **GIVEN** pull 成功但后端探针非 200
- **WHEN** 重启应用容器并复探后仍非 200
- **THEN** 退出码非 0 且报告两轮探针结果

### Requirement: 幂等与 dry-run

脚本 SHALL 幂等可重入：已为最新版本时 SHALL 跳过拉取、仅执行探针并报告（零副作用）；`--dry-run` SHALL 执行全部前置检查并输出计划，MUST NOT 产生任何变更（含 stash/挪开/pull/重启）。

#### Scenario: 已最新重复执行

- **GIVEN** 工作树已与 origin/main 一致
- **WHEN** 重复执行部署
- **THEN** 跳过拉取，探针通过，退出码 0
- **AND** 工作树与容器状态零变更

#### Scenario: dry-run 零变更

- **GIVEN** 存在 WIP 重叠等需处置的现场
- **WHEN** 以 `--dry-run` 执行
- **THEN** 输出完整检查结论与处置计划
- **AND** 工作树、stash 列表与容器状态零变更

### Requirement: Hot SQLite Databases Run On Named Volumes

The backend SHALL serve hot SQLite databases from a Docker named volume rather than the Windows bind mount,
while cold artifacts (reports, charts, factor research files, research report inbox) MAY remain on the
bind mount.

#### Scenario: Backend starts with hot DBs on the named volume

- GIVEN the compose stack defines a named volume mounted at the hot-DB directory
- WHEN the backend container starts
- THEN `SESSIONS_DB_PATH`, `SCREENING_DB_PATH`, `EXECUTION_DB_PATH`, `EVENTS_DB_PATH`, `REGIME_DB_PATH`,
  `RESEARCH_REPORTS_DB_PATH` and `FACTOR_LIBRARY_DB_PATH` point into that volume
- AND every hot DB passes `PRAGMA integrity_check`

#### Scenario: Host-side artifact paths remain available

- GIVEN the migration has completed
- WHEN an operator reads `data/reports`, `data/charts`, `data/factor_research` or `data/research_report_inbox`
  from the host
- THEN those paths still exist on the bind mount
- AND hot `.db` files are absent from the bind mount to prevent split-brain writers

#### Scenario: Migration is reversible

- GIVEN the migration has been applied
- WHEN the documented rollback is executed
- THEN the named-volume databases are copied back to `data/` before the compose configuration is reverted
- AND the backend starts with the previous bind-mount configuration and passes the health probe

