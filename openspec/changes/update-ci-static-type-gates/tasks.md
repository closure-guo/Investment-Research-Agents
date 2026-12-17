# Tasks: update-ci-static-type-gates

## 1. 门禁接线
- [x] 1.1 删除未被引用的遗留前端配置 `frontend/tsconfig.app.json`、`frontend/tsconfig.node.json`（IDE 与 `tsc -b` 实际使用 `tsconfig.json`，当前 0 错误）
- [x] 1.2 `frontend/package.json` 增加 `typecheck` 脚本（`tsc -p tsconfig.json --noEmit`）
- [x] 1.3 `ci.yml` 的 `lint-and-test` 作业在 `Install frontend dependencies` 之后、`Frontend unit tests (vitest)` 之前增加 `Frontend typecheck (tsc)` 步骤（`npm run typecheck`）

## 2. 验证
- [x] 2.1 本地验证：`npx tsc -p tsconfig.json --noEmit` 退出码 0（改前 0 错误、改后仍 0）
- [ ] 2.2 PR 上 CI 绿（证据：PR 链接与 run 结论）
- [ ] 2.3 验证报告落 `tests/validation/2026-12-17-update-ci-static-type-gates-validation.md`
