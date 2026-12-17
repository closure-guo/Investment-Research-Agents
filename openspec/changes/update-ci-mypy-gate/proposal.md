# Proposal: update-ci-mypy-gate

## Why

- `ci.yml` 的 `lint-and-test` 作业里 MyPy 步骤以 `uv run mypy src/ || true` 运行——`|| true` 把任何类型错误都吞掉，步骤永不失败，后端类型检查只是装饰性告警。
- 存量 `uv run mypy src/` 共报 **65 个错误 / 25 个文件**（含被 `src/` 导入链带入的 `evals/*.py`）。这些错误长期无人拦截、持续累积，真正的类型缺陷（重复定义、函数调用参数不匹配、未声明的 TypedDict 键等）混在噪声里无法被门禁发现。
- 清空存量错误后，MyPy 具备作为阻塞门禁的前提：引入新类型错误即在 CI 红灯，而不是无声进 main。

## What Changes

- 修复 `uv run mypy src/` 报告的 65 个存量类型错误（25 个文件），以最小、行为保持的类型修正为主：显式注解、`typing.cast`、`isinstance`/`None` 守卫、`tuple(...)` 适配 matplotlib 签名、删除重复定义/重复 TypedDict 键、补上依赖默认值的注解。
- 修正排查中确认的真实缺陷：
  - `evals/extract.py`：`_summarize_debate` 重复定义（前一个定义覆盖后一个），删除被覆盖的死定义，保留带锚点覆盖的完整实现。
  - `src/finance_agent/state.py`：`AnalysisState` 中 `price_levels` / `derived_series` 重复声明，移除重复块。
  - `src/finance_agent/harness/llm_client.py`：`LLMClient.chat_stream` 补齐 `tool_choice: str = "auto"` 形参并透传到 payload（与 `LiteLLMClient` / `StubLLMClient` 契约一致，修复 harness loop 传 `tool_choice` 必抛 `TypeError` 的问题）。
  - `src/finance_agent/agent_factory.py`：`_trace_tool` 的工具名参数误传 callable（改为传 `tool_name`）；同步/异步包装函数重名（同步分支改名 `wrapped_sync`）。
- `ci.yml` 的 `lint-and-test` 作业 MyPy 步骤改为阻塞执行 `uv run mypy src/`，去掉 `|| true`。

非目标（Out of scope）：

- 不收紧 `pyproject.toml` 的 mypy 配置（不新增 `disallow_untyped_defs` 等严格开关）。
- 不清理 `evals/` 作为独立目标的其余存量类型问题（本次仅清 `src/` 导入链覆盖到的部分）。
- 不改测试、不加依赖、不做无关格式化/重构。

## Capabilities

### Modified Capabilities
- `ci-pipeline`：新增「后端静态类型检查门禁」要求——MyPy 步骤以阻塞方式执行，失败即作业失败。

## Impact

- **仓库**：`.github/workflows/ci.yml`；`src/finance_agent/**`（25 个文件，仅类型注解/cast/重复定义清理/上述缺陷修正）；`evals/extract.py`、`evals/judges.py`、`evals/run.py`、`evals/task.py`
- **测试**：零修改；相关单测（2108 passed / 10 skipped）通过；全量后端套件 6797 passed / 5 skipped，唯一错误为本机环境相关的 `tests/test_deploy_script.py` 沙箱 `git push`（MSYS `sh.exe` 故障，与本改动无关）
- **依赖**：无新增
