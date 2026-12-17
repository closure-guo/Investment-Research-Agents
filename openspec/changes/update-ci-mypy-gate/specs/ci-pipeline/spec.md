# Delta for ci-pipeline

## ADDED Requirements

### Requirement: 后端静态类型检查门禁

`ci.yml` 的 `lint-and-test` 作业 SHALL 以阻塞方式执行 `uv run mypy src/`（不得以 `|| true` 等方式吞掉失败）；mypy 报错（退出码非 0）SHALL 使该步骤失败，进而使作业失败。

#### Scenario: 引入类型错误时 CI 阻断

- **GIVEN** 某次后端改动引入一处 mypy 可检测的类型错误
- **WHEN** 向 main 提 PR 触发 `ci.yml`
- **THEN** `lint-and-test` 作业的 `MyPy` 步骤执行 `uv run mypy src/` 并以非 0 退出码失败
- **AND** 该作业整体失败（阻塞合并）

#### Scenario: 类型干净时门禁通过

- **GIVEN** 后端代码在 `uv run mypy src/` 下无类型错误
- **WHEN** CI 运行 `MyPy` 步骤
- **THEN** `uv run mypy src/` 退出码为 0，作业继续执行后续步骤
