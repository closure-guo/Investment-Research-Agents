# 验证报告: update-ci-static-type-gates

**日期**: 2026-12-17
**验证人**: agent（待 owner 核读）
**关联 delta**: `openspec/changes/update-ci-static-type-gates/`
**PR**: #664

## 改动范围

- `.github/workflows/ci.yml`：`lint-and-test` 作业在 `npm ci` 之后、`Frontend unit tests (vitest)` 之前新增 `Frontend typecheck (tsc)` 步骤（`npm run typecheck`）
- `frontend/package.json`：新增 `"typecheck": "tsc -p tsconfig.json --noEmit"`
- 删除未被任何地方引用的遗留配置 `frontend/tsconfig.app.json`、`frontend/tsconfig.node.json`（IDE 与 `tsc -b` 实际使用 `tsconfig.json`）

## 口径更正（相对 12-17 retro 初稿）

- retro 初稿称「main 上 29 个 TS 错误、生产镜像会构建失败」——那是用遗留的 `tsconfig.app.json` 跑出来的。实际被 IDE 与 `tsc -b`（`npm run build`）使用的是 `tsconfig.json`（strict），改前改后均 **0 错误**；生产镜像构建不失败。
- 真实缺口：CI 从未执行任何前端类型检查（vitest 走 esbuild 不做类型检查）；两份遗留 tsconfig 制造 29 条假警报。本 PR 接线门禁并删死配置。

## 验证结果

| 检查 | 结果 |
|---|---|
| `npx tsc -p tsconfig.json --noEmit`（改前/改后） | ✅ exit 0（0 errors） |
| `openspec validate update-ci-static-type-gates --strict` | ✅ valid |
| PR #664 CI：`Frontend typecheck (tsc)` 步骤 | ✅ 通过 |
| PR #664 CI：`lint-and-test` | ✅ 通过（run 50067725860，14m17s；首轮 vitest 失败为已知 flake screeningPage.test.tsx，重跑一轮后绿；重跑首轮另遇已知计时型 flake tests/test_ops_api.py::TestJobsEndpoint，再重跑绿） |
| 业务代码 / 既有测试改动 | 0 |

## 结论

- [x] 验证通过
