# Proposal: add-sw-industry-source

## Why

`industry_l1` 是因子 DSL `ind_neutralize` 与行业相对类因子的唯一分组字段，但 P2 上线后行业回填一直没跑通：逐票源（东财主源被封后降级 cninfo）50 只探针仅 72%，低于 90% 门禁，按 spec 主动中止；当前 `security_master` 5990 只中仅 49 只有行业值（0.8%）。周一增量补抓每次最多 50 只，按此速度补完需两年以上，`ind_neutralize` 类因子会长期被闸①拒收。

申万一级行业成分提供一次性全市场映射：31 个行业接口实测零失败，覆盖在册 A 股 5223/5581 = 93.6%，远高于门禁；缺口集中在 920xxx 北交所、B 股与退市股。现在换源，才能把行业门类这块数据原料补齐。

## What Changes

- 新增 `AKShareClient.fetch_industry_map_sw()`：拉申万一级 31 个行业的成分股，返回 `{code: 行业名称}`；代码归一为 6 位，空值/空行业跳过，单行业失败只留痕不中断。
- `scripts/backfill_industry.py` 默认源改为 `--source sw`：
  - 缺省标的池改为**在册 A 股**（`delist_date IS NULL`，排除 B 股 900/200），对全池写入申万一级名称——同时把既有 49 条 cninfo 细分类名称统一为同一套口径，避免两套分类混用。
  - 探针门禁保留：先看前 N 只的映射覆盖率，≥90% 才写库；低于阈值整批中止、`written=0`。
  - `--source cninfo` 保留为降级/调试路径，语义不变（只补空值、逐票取数）。
- 周一主表刷新分支 `_refresh_missing_industry` 优先用申万批量映射补缺；映射可用但某代码不在映射中 → 保持空值（不混入另一套分类）；映射整体取数失败时才回落 cninfo 逐票（best-effort，失败只 WARN，不拖垮日批）。
- 不新增数据库列、不改 `market_snapshot` 行、不动因子准入口径与闸门阈值；`ind_neutralize` 对无行业标签的代码仍按 NaN 处理（MUST NOT 退化为全市场去均值）。

## Capabilities

### New Capabilities

无。

### Modified Capabilities

- `factor-reference-data`: 行业门类的主源与回填口径——新增申万一级批量映射、在册 A 股全池回填、口径统一与增量同源约束。

## Impact

- `src/finance_agent/data/akshare_client.py`（新增 `fetch_industry_map_sw`）
- `scripts/backfill_industry.py`（默认源切换、目标池、探针与摘要字段）
- `src/finance_agent/data/snapshot_job.py`（`_refresh_missing_industry` 优先申万映射）
- `tests/data/test_akshare_client.py` / `tests/scripts/test_backfill_industry.py` / `tests/data/test_market_snapshot_job.py`
- 生产 `market_snapshot.db.security_master.industry_l1` 一次性全量回填（在册 A 股；容器内执行，避开日批窗口）
- 无前端、无 SSE、无会话状态变更，不触发 E2E 人工验证门禁
