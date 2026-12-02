# 人工验证报告: add-sw-industry-source

**日期**: 2026-12-02
**验证人**: Closure（agent 执行，人工复核）
**关联 delta**: `openspec/changes/archive/2026-12-02-add-sw-industry-source/`（原 `openspec/changes/add-sw-industry-source/`）
**关联 PR / 合并**: #652 → main `6e51be8d`
**E2E 门禁**: 不适用（纯后端数据管道，无前端 UI / SSE / 会话状态变更；CI 的 lint-and-test 与 stub 套件均通过）

## 1. 验证结果

| 验收项 | 预期 | 实际 | 通过 |
|---|---|---|---|
| 申万一级映射 | 31 个行业接口可用、代码归一 6 位 | 31 个行业零失败，映射 5223 只 A 股 | ✅ |
| 探针门禁 | 前 50 只覆盖率 ≥90% | 50/50 = **100%**，写入 50 | ✅ |
| 全量回填 | 在册 A 股全池、≥90% 覆盖 | `attempted=5581 found=5223 uncovered=358 written=5223`，**93.59%** | ✅ |
| 口径统一 | 既有 cninfo 细分类被申万一级覆盖 | 600000 浦发银行：`综合性银行` → `银行` | ✅ |
| 抽样正确性 | 行业名与申万一级一致 | 600519 贵州茅台→食品饮料；300750 宁德时代→电力设备；000001 平安银行→银行 | ✅ |
| 未覆盖代码 | 北交所/B 股/退市保持空值、不跨体系补齐 | 920000 安徽凤凰 `industry_l1=None`；B 股/退市不进目标池 | ✅ |
| `ind_neutralize` 解锁 | 闸① precheck 不再 `missing_groups=["industry"]` | 2026-11-25..12-01 面板 27935 行、行业标签非空 **93.47%**；`_panel_precheck(parse("ind_neutralize(close)"))` = **None** | ✅ |
| 日批不受影响 | 行业缺失只 WARN、不拖垮日批 | 单测覆盖 SW 映射失败/两源均失败；`industry` 状态 `failed` 时快照仍写出 | ✅ |
| 回归测试 | 定向/数据面全绿 | `pytest tests/data tests/scripts/test_backfill_industry.py` = **532 passed**；改动后定向 **167 passed** | ✅ |
| CI | lint-and-test + stub 绿 | lint-and-test 12m43s pass；stub 18m13s pass | ✅ |

## 2. 部署与回填记录

1. 合并前检查：`GET /api/sessions` running=0、`GET /api/v1/ops/jobs` running=0。
2. PR #652 squash 合并 → main `6e51be8d`；宿主主检出 `pull --ff-only`。
3. `docker compose restart backend`；容器 `healthy`；smoke：`AKShareClient.fetch_industry_map_sw` 存在、`dsl.OPS=40`。
4. 容器内探针：`python scripts/backfill_industry.py --probe 50 --limit 50` → `found=50/50`、`written=50`、`probe_success_rate=100%`。
5. 容器内全量：`python scripts/backfill_industry.py` → `attempted=5581 found=5223 uncovered=358 failed=0 written=5223 probe_success_rate=100%`。
6. 回填后 DB 复核：在册 A 股 5581、有行业 5223 = **93.59%**；未覆盖 358 只主要为 920xxx 北交所（另有 B 股/退市股已在目标池外）。

## 3. 已知边界

- 920xxx 北交所、B 股、退市股不在申万一级成分中，`industry_l1` 保持空值；`ind_neutralize` 对这些代码结果为 NaN，MUST NOT 退化为全市场均值（既有语义）。
- 周一增量补抓优先申万映射；映射可用但缺代码时保持空值，不跨体系回落 cninfo；仅映射整体失败才回落逐票（≤50 只/次）。
- 2026-12-02 为周三，15:31 快照日批不进入主表刷新分支；下一次自然触发为 2026-12-07（周一）15:31，届时观察 `industry` 状态（预计 `skipped`，因剩余缺行业代码均为北交所、SW 不覆盖）。

## 4. 结论

- [x] 全部验收项通过，可 archive
- [ ] 存在失败项，需修复后重新验证
