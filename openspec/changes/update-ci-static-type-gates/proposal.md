# Proposal: update-ci-static-type-gates

## Why

- CI 的 `lint-and-test` 作业只跑 vitest（esbuild 转译，不做类型检查），从未执行任何前端类型检查：`tsc` 只出现在 `frontend/Dockerfile` 的 `npm run build`，而本地/测试栈被 `docker-compose.override.yml` 换成 `Dockerfile.dev`（vite dev + 挂载源码）绕过。类型错误进 main 不会被任何门禁拦住。
- 仓库里并存三份 tsconfig（`tsconfig.json` / `tsconfig.app.json` / `tsconfig.node.json`）。后两份是初版遗留、没有任何地方引用：IDE 与 `tsc -b` 实际使用 `tsconfig.json`（严格模式，当前 0 错误）；而 `tsconfig.app.json` 还带着一套不同的严格开关（`noUnusedLocals` / `erasableSyntaxOnly` / 无 `DOM.Iterable`），单独跑报 29 个假警报，误导排查（一次回查会话就因此误判「main 有 29 个 TS 错误」）。

## What Changes

- `ci.yml` 的 `lint-and-test` 作业在 `npm ci` 之后、vitest 之前增加 `Frontend typecheck (tsc)` 步骤（`npm run typecheck`），失败即失败。
- `frontend/package.json` 增加 `"typecheck": "tsc -p tsconfig.json --noEmit"`。
- 删除未被引用的遗留配置 `frontend/tsconfig.app.json`、`frontend/tsconfig.node.json`，只保留 `frontend/tsconfig.json` 一个前端 tsconfig。

非目标（Out of scope）：

- 不改 `tsconfig.json` 的编译选项（当前严格模式已 0 错误，不在本次收紧 `noUnusedLocals` 等开关）。
- 不加 ESLint/Prettier（前端从未有 lint 工具链，另立）。

## Capabilities

### Modified Capabilities
- `ci-pipeline`：新增「前端静态类型检查门禁」要求；既有 fail-fast 排序要求不冲突（tsc 步骤位于 vitest 之前）。

## Impact

- **仓库**：`.github/workflows/ci.yml`、`frontend/package.json`、删除 `frontend/tsconfig.app.json`、`frontend/tsconfig.node.json`
- **测试**：零修改（纯门禁接线，不改业务代码）
- **依赖**：无新增
