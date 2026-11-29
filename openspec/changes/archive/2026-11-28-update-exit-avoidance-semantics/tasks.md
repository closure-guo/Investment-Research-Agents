# Tasks: update-exit-avoidance-semantics

- [x] judgment.direction_for_action 加 sell_type 参数（sell+exit→neutral、sell+short→short、sell 未申报→short、其余不变），单测先红后绿——实现随 PR #586 批次进 main（2026-11-28 收口核验：test_direction_for_action_sell_exit_is_neutral 三分型覆盖）
- [x] ingest 落库传 sell_type；evals.backtest.replay 调用点核对（不传，行为不变）——ingest.py:51 已传；replay.py:282 不传 + test_replay 单一来源同源断言（direction_for_action is 同一函数）+ sell→short 用例在
- [x] 回避判定链路回归：exit 观点落 neutral 后 avoidance_status/终态 avoidance/统计纳桶全链通——2026-11-28 补齐两测：test_ingest_sell_exit_persists_neutral_direction（落库级 direction=neutral）+ test_sell_exit_ingest_to_avoidance_full_chain（ingest→settle 全链：avoidance_win/终态 avoidance/MUST NOT 按 short 结算）；neutral→avoidance 链既有 test_neutral_prediction_writes_avoidance_status 覆盖，统计纳桶复用 neutral 分支（significance/metrics 既有 neutral 用例）
- [x] spec MODIFIED（track-record 观点全量记录 + decision-outcome 决策落库）validate --strict 通过
- [x] metrics.md §1.9 口径变更版本登记（历史读数按产出时版本解释）——v2.1（2026-11-22）已登记于 docs/evals/metrics.md:211
- [x] 全量回归 + ruff/mypy/format 三连（全量见 PR CI；本地相关面 120 passed；ruff/format 过、mypy 基线不新增——tests-only 改动）
