# Tasks: add-sw-industry-source

- [x] 1. `AKShareClient.fetch_industry_map_sw()` 实现 + 单测（31 行业清单、成分并集、代码归一、单行业失败继续、空值跳过）
- [x] 2. `scripts/backfill_industry.py` 默认源切换为申万：在册 A 股目标池、探针覆盖率门禁、全池覆盖写入、`--source cninfo` 降级路径 + 单测改造
- [x] 3. `snapshot_job._refresh_missing_industry` 优先申万映射、映射整体失败回落 cninfo、失败只 WARN + 单测
- [x] 4. 定向测试全绿：`pytest tests/data/test_akshare_client.py tests/scripts/test_backfill_industry.py tests/data/test_market_snapshot_job.py`
- [x] 5. 全量门禁：`ruff check` / `ruff format --check` / 改动文件 mypy 0 新增错误
- [x] 6. `openspec validate add-sw-industry-source --strict` 通过
- [ ] 7. 部署：确认无 running 会话/作业 → 合并 PR → 重启 backend → 容器内 smoke（映射可取、脚本可用）
- [ ] 8. 探针：容器内 `--probe 50 --limit 50`，成功率 ≥90% 才继续；低于阈值则停止并归因
- [ ] 9. 全量回填：避开日批窗口执行，记录 `attempted/found/written/skipped` 摘要
- [ ] 10. 验收：在册 A 股 `industry_l1` 覆盖率 ≥90%；`ind_neutralize` 候选过闸①（不再 `missing_groups`）；选股日批无行业缺口披露
- [ ] 11. 人工验证报告落 `tests/validation/`，含覆盖率、抽样比对、ind_neutralize 解锁读数
- [ ] 12. 归档：tasks 全勾 + 验证通过后 sync + archive
