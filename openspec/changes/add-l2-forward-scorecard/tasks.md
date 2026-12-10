# Tasks: add-l2-forward-scorecard

- [x] 两张表 DDL + 幂等迁移 + store 读写函数（upsert 幂等、坏值 fail loud、按日期/档位查询）
- [x] 批次内全量分布与 `l2_candidates` 同事务写入（含降级批次不写、写入失败回滚的集成测试）
- [x] 记账纯函数（分组等权收益 / RankIC / 十分位 / 确定性随机基线；缺失收益不补零）
- [x] 日频作业 `l2_forward_scorecard_daily` + 注册 + 排程 17:20 + 25 日欠账回补（单测：T+20 未到期跳过、重跑逐位一致、异常不写部分行）
- [x] 查询端点 `GET /api/screening/forward-scorecard`（档位/horizon/days 过滤、空态、汇总）
- [x] `/screening` 面板（逐日累计超额曲线 + 汇总表 + 五条口径脚注 + 样本不足空态）
- [x] E2E：空态 / 有数据 / 样本不足三态（交互类变更为门禁项）
- [x] 运维：作业写入 `JOB_IDS` 与 eval-ops、daily-ops 两处索引；手动 run 一次实跑通过
- [ ] 人工验证报告落 `tests/validation/`（≥5 交易日实跑 + 口径核对 + 存量 36 日回补读数）

> 实施级验证已于 2026-12-10 完成（单测/集成/E2E/部署/手动 run 全绿，报告
> `tests/validation/2026-12-10-l2-forward-scorecard.md`）；本项待**上线后 ≥5 个交易日**
> 的真实记账读数再勾选。另：存量 36 日无法回补（历史只存 Top-200，无全量分布），
> 详见报告「回补结论」。

- [x] `openspec validate add-l2-forward-scorecard --strict` 通过
