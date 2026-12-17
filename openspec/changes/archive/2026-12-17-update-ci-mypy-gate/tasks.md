# Tasks: update-ci-mypy-gate

## 1. 存量类型错误清零
- [x] 1.1 修复 `src/finance_agent/harness/context.py`、`loop.py`、`llm_client.py` 的类型错误（`tool_calls` cast、权限回调返回 bool、流式结果变量重命名、`chat_stream` 补 `tool_choice` 形参并透传）
- [x] 1.2 修复 `src/finance_agent/state.py` 重复 TypedDict 键（`price_levels` / `derived_series`）
- [x] 1.3 修复 `src/finance_agent/agent_factory.py`（`_trace_tool` 传 `tool_name`、同步包装改名 `wrapped_sync`、`session_id or ""`、`_format_stock_result` cast）
- [x] 1.4 修复 `src/finance_agent/api.py`（`_decision_summary` 收窄、`RunnableConfig`、`stream` 结果 cast、`_parse_sse_data`/模型名/`series`/distro epoch 类型）
- [x] 1.5 修复 `src/finance_agent/data/`（`akshare_client.py`、`research_reports.py`、`foreign_broker_news.py`）
- [x] 1.6 修复 `src/finance_agent/metrics/`（`solvency.py`、`validate.py`）与 `metrics/technical.py`（`calc_derived_series` 接受 `None`）
- [x] 1.7 修复 `src/finance_agent/outcome/`（`analyst_claims/{extract,job,scorecard,settle}.py`、`foreign_broker_scoring.py`）
- [x] 1.8 修复其余模块（`charts.py`、`nodes/{compute,fetch}.py`、`pipeline_runner.py`、`react_agent.py`、`agui/endpoint.py`、`screening/report_trigger.py`）
- [x] 1.9 修复 `evals/` 导入链错误（`extract.py` 删除重复 `_summarize_debate` 死定义、`judges.py`、`run.py`、`task.py`）

## 2. 门禁接线
- [x] 2.1 `.github/workflows/ci.yml` 的 `MyPy` 步骤去掉 `|| true`，改为阻塞执行 `uv run mypy src/`

## 3. 验证
- [x] 3.1 `uv run mypy src/` 输出 `Success: no issues found`
- [x] 3.2 `uv run ruff check src/ tests/ evals/` 通过
- [x] 3.3 相关模块单测通过
- [x] 3.4 全量后端套件运行：`6797 passed, 5 skipped`；唯一错误为 `tests/test_deploy_script.py` 沙箱 fixture 的 `git push` 在本机 venv Python 3.14 下触发 MSYS `sh.exe` `NtCreateDirectoryObject` 故障（环境问题，与本改动无关）
- [x] 3.5 `openspec validate update-ci-mypy-gate --strict` 通过
- [x] 3.6 PR 上 CI 绿（证据：PR #667 合并 f466cd3a，run 50078380336 lint-and-test pass 14m16s，run 50078380371 stub pass 20m0s）
