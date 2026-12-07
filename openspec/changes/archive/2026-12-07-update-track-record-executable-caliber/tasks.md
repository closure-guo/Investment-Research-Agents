# Tasks: update-track-record-executable-caliber

- [x] `openspec validate update-track-record-executable-caliber --strict` 通过
- [x] `docs/evals/metrics.md` 新增 §1.25 只做多可执行口径登记（先改 §1 再动代码）
- [x] 后端 `build_long_only_nav_points` + 总览 `executable` / `paper.gap_split` / `portfolio.caliber` / `win_rate_by_direction` 单测红→绿
- [x] 前端三口径图例与拆分标注、只做多头条（样本门槛）、方向胜率行 vitest 红→绿
- [x] E2E `paper-broker.spec.ts` 断言更新 + 新增口径拆分场景（stub 套件）
- [x] E2E 门禁通过（本机 track-record 全量 24/24；CI stub 作业绿）
- [x] 人工验证报告落 `tests/validation/`
- [x] 合并部署后核对生产读数（大屏三口径一致、拆分数字可复算；见验证报告生产段）
