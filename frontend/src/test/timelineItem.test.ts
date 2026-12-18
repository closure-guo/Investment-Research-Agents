import { describe, it, expect } from 'vitest'
import {
  deserializeNodeTimelines,
  deserializeTimeline,
  timelineToolCallToEntry,
} from '../timeline'

// TimelineItem 结构契约：经生产消费方（反序列化 / 转换）验证字段形态，避免只对
// 测试内自建字面量做自证式断言。
describe('TimelineItem 结构契约', () => {
  it('thinking/search/tool_call 合法项原样保留', () => {
    const timeline = [
      { type: 'thinking', content: '## 分析\n内容', title: '标题', done: true },
      {
        type: 'search',
        query: '茅台',
        status: 'done',
        results: [{ title: 't', url: 'https://a.com', content: 'c' }],
      },
      {
        type: 'tool_call',
        name: 'search_stock',
        args: '茅台',
        result: '已识别：贵州茅台 (600519)',
        done: true,
      },
    ]
    expect(deserializeTimeline(timeline)).toEqual(timeline)
  })

  it('非法项被过滤；非数组输入安全回退空数组', () => {
    const dirty = [
      null,
      { type: 'thinking', content: '合法' },
      { type: 'unknown', content: '非法' },
      { type: 'search', query: 'q', status: 'searching' },
    ]
    expect(deserializeTimeline(dirty)).toEqual([
      { type: 'thinking', content: '合法' },
      { type: 'search', query: 'q', status: 'searching' },
    ])
    expect(deserializeTimeline(undefined)).toEqual([])
    expect(deserializeTimeline('not-array')).toEqual([])
  })

  it('nodeTimelines 按节点键还原；非法节点值回退 []，整体非法回退 {}', () => {
    const raw = {
      trader: [{ type: 'thinking', content: '思考', done: true }],
      bad: 'x',
    }
    expect(deserializeNodeTimelines(raw)).toEqual({
      trader: [{ type: 'thinking', content: '思考', done: true }],
      bad: [],
    })
    expect(deserializeNodeTimelines(null)).toEqual({})
    expect(deserializeNodeTimelines([])).toEqual({})
  })

  it('tool_call 项经 timelineToolCallToEntry 完整映射', () => {
    const entry = timelineToolCallToEntry({
      type: 'tool_call',
      name: 'search_stock',
      args: '茅台',
      result: '已识别：贵州茅台 (600519)',
      done: true,
    })
    expect(entry).toEqual({
      name: 'search_stock',
      label: '识别股票',
      icon: '🔍',
      argText: '茅台',
      resultText: '已识别：贵州茅台 (600519)',
      done: true,
    })
  })
})
