# 人工验证报告: update-track-record-executable-caliber

**日期**: 2026-12-07
**验证人**: agent（owner 复核待办）
**关联 delta**: `openspec/changes/update-track-record-executable-caliber/`
**E2E 门禁**: `tests/e2e/playwright`（track-record 专属 config）
- 首跑 `paper-broker.spec.ts`：3 passed（含新增三口径场景）
- 全量 config 首跑：14 passed / 9 failed（第 15 例起前端 dev server 中途死亡，全部为 5177 连接类错误，零断言失败——环境性红，判据见 `e2e-local-run-pitfalls`）
- 全量 config 复跑：**24 passed（2.2m）全绿**；日志 `tmp/e2e-track-record-full2.log`
- CI：PR #658 stub 作业（同一套件 + 默认/评估运维/时间轴三套）待绿

## 验证结果（E2E 已覆盖部分）

| Scenario | E2E 已覆盖？ | 预期行为 | 实际结果 | 通过 |
|---|---|---|---|---|
| 三口径展示与拆分 | 是（`paper-broker.spec.ts` 第 3 例） | 只做多头条 +10.00%、样本 2 日（<30）标注、口径差 +5.0pp、执行差 −5.0pp、总差 +10.0pp、三线图可见 | 全部命中 | ✅ |
| 总差措辞（SHALL NOT 称执行损耗） | 是（第 1 例） | 图例「多空判断力记分卡」「仿真成交」、`总差（含口径差）: -1.2%`、note 含「含看空不可执行的口径差」 | 全部命中 | ✅ |
| 无 paper 数据 | 是（第 2 例） | 单曲线渲染、无损耗标注、无 legend | 符合 | ✅ |
| 只做多样本不足标注 | 是（第 3 例） | 「样本 2 个交易日（<30），不做年化推论」 | 符合 | ✅ |
| 方向分拆胜率行 | 组件测试（`executableCaliber.test.tsx`） | 看多 0/1（样本不足）· 看空 42/55（76.4%） | 符合 | ✅ |

## 生产抽查（2026-12-07 20:45 部署后）

部署：主检出快进 `15f9bbaf`（后端 src bind mount → `docker compose restart backend`；前端为**生产 nginx 形态**，需重建镜像 → `docker compose -f docker-compose.yml build frontend` + `up -d --no-deps frontend`，新资产 hash `index-COPxZXbW.js`）。重启前 20:45 查：0 running 会话、0 running 作业；调度器 next_fire 已前移至 12-08（15:31/16:22/16:30/18:00）。

| 项 | 预期 | 实际 | 通过 |
|---|---|---|---|
| `/api/v1/track-record/overview` 新字段 | `executable` / `paper.gap_split` / `portfolio.caliber` / `win_rate_by_direction` 齐全 | 全部返回；`executable` 11-12~12-07、18 个交易日、`sufficient_for_metrics=false` | ✅ |
| 三口径读数（11-12→12-07） | 记分卡 +6.04% / 只做多 −9.19% / 仿真 −3.65% / 口径差 +15.2pp / 执行差 +5.5pp / 总差 +9.7pp | 与页面逐项一致 | ✅ |
| 方向分拆胜率 | long 0/1（样本不足）、short 47/60（78.3%） | 页面「看多 0/1（样本不足）· 看空 47/60（78.3%）」 | ✅ |
| 页面观感 | 只做多面板可见、记分卡改名、总差措辞、风险块口径标注 | 截图 `reports/validation/2026-12-07-track-record-executable-caliber.png`（本地产物，不入库）：胜率卡「多空判断力」+ 方向行、图例「多空判断力记分卡」「仿真成交」、「总差（含口径差）: -5.7%」、可落袋口径面板（−9.19% + 样本不足标注 + 三线图 + 拆分三数）、风险块「多空判断力记分卡口径：含看空，不可直接落袋」 | ✅ |

## 异常记录

- 全量 E2E 首跑的 9 个失败均为 `ECONNRESET / ERR_CONNECTION_REFUSED`（5177），非断言失败；复跑全绿，判定为前端 dev server 偶发退出（环境性），不作为分支缺陷。
- 既有套件其余 spec（stance-view / ux-clarity / settle-price 等）复跑全绿，未见对改名/新增面板的依赖破坏。
- **前端部署形态与 override 不一致**：容器实为生产 nginx（镜像内烘焙 dist，2026-11-22），源码 bind mount 对其无效——本次按生产形态重建镜像部署；后续前端部署须走 `build + up -d`（或显式切回 dev/vite 形态并同步 override 纪律）。
- 部署日（12-07）日批由旧代码执行：16:22 主池派发 `ok / started 10`；18:00 cohort `success 2 / skipped 7 (budget_unknown) / tokens_total 0`（#654 回归仍在）。**次日（12-08）16:22 与 18:00 为修复后首跑，需复核派发摘要与 cohort token 真值**——挂账。

## 结论

- [x] 全部通过，可 archive（附挂账：12-08 修复后首跑复核）
