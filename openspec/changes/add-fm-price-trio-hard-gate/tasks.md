# Tasks: add-fm-price-trio-hard-gate

- [x] delta 提案通过 `openspec validate --strict`
- [x] fund_manager 节点 approve 硬闸（TDD 红→绿）：buy/short 三件套缺失（非豁免）→ 重试一次 → 仍违规抛异常中断；用例覆盖六场景（硬失败/price_correction 放行/条件入场豁免/触发位缺 stop-target 仍拦/exit 不适用/reject-return 不适用）——TestPriceTrioHardGate 8 例，先红（4 行为 + 1 契约）后绿
- [x] 豁免判据单一来源：复用 `validate.final_price_missing`（本 delta 扩展其 dict 双形态支持——state 通道携带序列化 dict，此前 dict 形态静默返回 []），豁免 = `missing ⊆ {entry_price}` 且 trigger_high/trigger_low 任一非 None；MUST NOT 第二份拷贝
- [x] fund_manager.md 提示词义务段（三件套硬闸告知 + 三条出路）+ 契约测试先行红→绿；`uv run python scripts/deploy_prompts.py` 已发布（Langfuse production 标签，exit 0）
- [x] 回归：tests/nodes FM 面全绿（nodes 全套 822 passed）+ ruff / mypy 基线不新增（两 src 文件 0 错）/ ruff format --check 过
- [ ] 人工验证：生产跑 1 笔三件套齐备的 buy 会话确认零误拦（豁免/齐备两形态各 1 更佳），报告落 tests/validation/（挂账：下一交易日）
