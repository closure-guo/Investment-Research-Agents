# Delta for ci-pipeline

## ADDED Requirements

### Requirement: 前端静态类型检查门禁

`ci.yml` 的 `lint-and-test` 作业 SHALL 在安装前端依赖之后、前端单测（vitest）之前执行前端类型检查 `npm run typecheck`（等价 `tsc -p tsconfig.json --noEmit`）；任何 TypeScript 类型错误 SHALL 使该步骤失败（不得以 `|| true` 等方式吞掉）。仓库 SHALL 只保留 `frontend/tsconfig.json` 一份前端 tsconfig，不保留未被引用的遗留变体。

#### Scenario: 引入类型错误时 CI 阻断

- **GIVEN** 某次前端改动引入一处 TypeScript 类型错误
- **WHEN** 向 main 提 PR 触发 `ci.yml`
- **THEN** `lint-and-test` 作业的 `Frontend typecheck (tsc)` 步骤失败
- **AND** 该步骤在 `Frontend unit tests (vitest)` 之前执行

#### Scenario: 类型干净时门禁通过

- **GIVEN** 前端代码在 `frontend/tsconfig.json` 下无类型错误
- **WHEN** CI 运行 `npm run typecheck`
- **THEN** 该步骤退出码为 0，作业继续执行 vitest 与后端测试
