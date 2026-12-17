import { describe, it, expect } from 'vitest'
import {
  SEARCH_TOOL_NAMES,
  extractThinkingTitle,
  isSearchTool,
  summarizeToolArgs,
  summarizeToolResult,
} from '../lib/agentEvents'

describe('lib/agentEvents：agent 事件语义单一来源', () => {
  it('搜索工具集合与 isSearchTool', () => {
    expect([...SEARCH_TOOL_NAMES].sort()).toEqual(['batch_web_search', 'web_search'])
    expect(isSearchTool('web_search')).toBe(true)
    expect(isSearchTool('batch_web_search')).toBe(true)
    expect(isSearchTool('search_stock')).toBe(false)
  })

  it('extractThinkingTitle 提取首个 ## 标题并裁剪空白', () => {
    expect(extractThinkingTitle('  ## 茅台财务分析  \n正文')).toBe('茅台财务分析')
    expect(extractThinkingTitle('没有标题')).toBeUndefined()
    expect(extractThinkingTitle('')).toBeUndefined()
  })

  it('summarizeToolArgs 优先 query / queries，否则 JSON', () => {
    expect(summarizeToolArgs(undefined)).toBe('')
    expect(summarizeToolArgs({ query: '贵州茅台' })).toBe('贵州茅台')
    expect(summarizeToolArgs({ queries: ['茅台', '白酒'] })).toBe('茅台、白酒')
    expect(summarizeToolArgs({ code: '600519' })).toBe('{"code":"600519"}')
    expect(summarizeToolArgs({})).toBe('')
  })

  it('summarizeToolResult 字符串/数组/对象摘要', () => {
    expect(summarizeToolResult('x'.repeat(200))).toHaveLength(150)
    expect(summarizeToolResult([{ title: 'A' }, { name: 'B' }, { code: 'C' }])).toBe('A、B、C')
    expect(summarizeToolResult({ a: 1 })).toBe('{"a":1}')
    expect(summarizeToolResult(null)).toBe('')
  })
})
