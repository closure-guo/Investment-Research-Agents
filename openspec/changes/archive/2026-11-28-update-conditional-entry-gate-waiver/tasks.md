# Tasks: update-conditional-entry-gate-waiver

- [x] delta 提案通过 `openspec validate --strict`
- [x] trader/risk_judge 提示词新增 buy 入场形态申报契约段（契约测试先行，红→绿）
- [x] risk_judge 提示词否决纪律漏洞修补（二选一覆盖全部 action + 弃权修正归②申报；契约测试先行，红→绿）
- [x] fund_manager 提示词新增方位采纳清单义务段（契约测试先行，红→绿）
- [x] risk_judge 节点 buy 逆势立即入场软标注（`final_entry_form_check`，I-1 模式；TDD：逆势+未申报→标注 / 条件入场或非逆势→pass）
- [x] `final_entry_form_check` 接线：state.py 注解 + fund_manager.FINAL_CHECK_LABELS 注册（进 FM 审批上下文）
- [x] 全量回归：tests/metrics、tests/nodes 相关面 + prompt 契约测试全绿
- [x] `uv run python scripts/deploy_prompts.py` 发布三个 prompt
- [x] PR 合并 → 部署重启 → 生产验证（cohort/池分析各抽 1 笔 buy 观察 `final_entry_form_check` 与申报措辞）——**已验证（2026-11-28 回填，Langfuse 节点 I/O）**：①池分析 000957 中通客车（11-24，trace `9da9ac9c`）risk 终稿自带「buy 入场形态申报：立即市价入场…」段落并显式申报改判理由；软标注正路径触发——FM 上下文含「buy 入场形态——逆势立即入场未申报条件触发位（收盘 9.25 低于 MA20 9.38 与 MA60 9.67）」。②cohort 601818 光大银行（11-26，trace `770ccccd`）申报「条件入场，trigger_low=3.22（严格低于最新收盘价 3.28）」——条件入场路径被生产正确使用，触发位已申报故标注不触发（负路径验证）。PR #586 已合并（11-12），代码随多次重建已在生产。
