# 验证报告: update-ci-mypy-gate

**日期**: 2026-12-17
**验证人**: agent（待 owner 核读）
**关联 delta**: `openspec/changes/update-ci-mypy-gate/`
**PR**: #667（合并提交 f466cd3a）

## 改动范围

- 清零 `uv run mypy src/` 存量 65 个错误（25 文件；共 32 文件 +184/−132）
- `.github/workflows/ci.yml` 的 `MyPy` 步骤去掉 `|| true`，改为阻塞门禁
- OpenSpec delta `update-ci-mypy-gate`（ci-pipeline 新增「后端静态类型检查门禁」）

## 行为相关的修复（非纯 typing）

| 位置 | 修复 |
|---|---|
| `harness/llm_client.py` + `loop.py` | `LLMClient.chat_stream` 补 `tool_choice: str = "auto"` 形参并透传 payload（与 `LiteLLMClient`/`StubLLMClient` 对齐；此前 `loop.py` 传 `tool_choice` 时基类无该形参） |
| `harness/loop.py` | 权限回调返回值 `bool(...)` 收窄（仅布尔化）；流式结果局部变量改名 `stream_result`（行为不变） |
| `agent_factory.py` | `_trace_tool(tool_fn)` → `_trace_tool(tool_name)`（span 名此前是函数对象）；同步包装 `wrapped` → `wrapped_sync`；`session_id or ""` 仅用于 `bool(session_id)` 为真的写入路径 |
| `evals/extract.py` | 删除被后定义覆盖的重复 `_summarize_debate` 死定义（35 行，运行时本就不可达） |
| `state.py` | 删除重复 TypedDict 键 `price_levels` / `derived_series`（各保留一次声明） |
| `metrics/technical.py` | `calc_derived_series` 形参标注接受 `None`（函数体本就处理缺失分支，docstring「kline 缺失时全 None」） |
| 其余 ~25 文件 | 纯 typing：`cast`、变量注解、`tuple(...)`（matplotlib）、`RunnableConfig`、显式 None/isinstance 守卫 |

## 验证结果

| 检查 | 结果 |
|---|---|
| `uv run mypy src/` | ✅ `Success: no issues found in 238 source files` |
| `uv run ruff check src/ tests/ evals/` | ✅ All checks passed |
| 覆盖面单测 | ✅ 2108 passed, 10 skipped |
| 全量后端套件 | ✅ 6797 passed, 5 skipped（唯一 error 为 `tests/test_deploy_script.py` 沙箱 fixture 的本机 #564 msys 毒化，与本改动无关；CI Ubuntu 通过） |
| `openspec validate update-ci-mypy-gate --strict` | ✅ valid |
| PR #667 CI | ✅ lint-and-test pass 14m16s，stub pass 20m0s |
| 既有测试 / 依赖改动 | 0 改动 |

## 结论

- [x] 验证通过
