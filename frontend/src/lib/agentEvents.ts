/** Agent 事件语义纯函数（候选 6）：搜索工具识别、思考标题提取、工具参数/结果摘要。
 *
 * App / timeline / streamStore.reduce / AnalysisThread 与测试唯一来源；
 * 不依赖 React 组件，避免 UI → 根组件循环依赖与常量副本漂移。
 */

/** 搜索类工具集合：这类工具的状态与结果由独立搜索横幅（SearchBanner）承载。 */
export const SEARCH_TOOL_NAMES = new Set<string>(['web_search', 'batch_web_search'])

/** 判断工具是否为搜索类（web_search / batch_web_search）。 */
export function isSearchTool(name: string): boolean {
  return SEARCH_TOOL_NAMES.has(name)
}

/** 从思考内容中提取首个 ## 二级标题作为横幅标题（无标题/空 → undefined）。 */
export function extractThinkingTitle(content: string): string | undefined {
  if (!content) return undefined
  // 允许 ## 前有空白（Markdown 缩进），## 后必须有空格，标题末尾空白被裁剪
  const match = content.match(/^\s*##\s+(.+?)\s*$/m)
  return match ? match[1] : undefined
}

/** 将工具结果浓缩为简短文本（字符串截 150 / 数组取前 3 项标题 / 对象 JSON 截 150）。 */
export function summarizeToolResult(result: unknown): string {
  if (typeof result === 'string') return result.substring(0, 150)
  if (Array.isArray(result)) {
    return result
      .slice(0, 3)
      .map(
        (r) =>
          (r as Record<string, unknown>)?.title ||
          (r as Record<string, unknown>)?.name ||
          (r as Record<string, unknown>)?.code ||
          JSON.stringify(r).substring(0, 50)
      )
      .join('、')
  }
  if (result && typeof result === 'object') {
    return JSON.stringify(result).substring(0, 150)
  }
  return ''
}

/** 将工具调用参数浓缩为展示文本（query / queries 优先，其余 JSON）。 */
export function summarizeToolArgs(args: Record<string, unknown> | undefined): string {
  if (!args) return ''
  if (typeof args.query === 'string') return args.query
  if (Array.isArray(args.queries)) return args.queries.join('、')
  return Object.keys(args).length ? JSON.stringify(args) : ''
}
