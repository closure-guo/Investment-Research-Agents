import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import type { SessionDetail } from '../../types'
import { StreamStore, resetStreamStore } from '../../stores/streamStore'
import { IDLE_STATE } from '../../stores/streamStore/types'

// StreamStore 时序测试：不渲染 React，直接经公开 API（submit/resume/switchSession/
// cancel/rebuildSession）+ 受控 SSE fetch 驱动 store，不读写私有字段。
// 覆盖：双会话隔离、切换续传、seq 去重、seq 空洞 resync、单读取器、journal replay、
// 终态重建与防御性清理。

function sseResponse(events: object[]): Response {
  const encoder = new TextEncoder()
  return new Response(
    new ReadableStream<Uint8Array>({
      start(c) {
        for (const ev of events) c.enqueue(encoder.encode(`data: ${JSON.stringify(ev)}\n\n`))
        c.close()
      },
    }),
    { status: 200, headers: { 'Content-Type': 'text/event-stream' } },
  )
}

function controlledSse(signal?: AbortSignal) {
  let controller!: ReadableStreamDefaultController<Uint8Array>
  const stream = new ReadableStream<Uint8Array>({
    start(c) {
      controller = c
      const abort = () => {
        try {
          c.error(Object.assign(new Error('Aborted'), { name: 'AbortError' }))
        } catch {
          /* 已关闭 */
        }
      }
      if (signal?.aborted) abort()
      else signal?.addEventListener('abort', abort, { once: true })
    },
  })
  return {
    response: new Response(stream, {
      status: 200,
      headers: { 'Content-Type': 'text/event-stream' },
    }),
    send(ev: object) {
      controller.enqueue(new TextEncoder().encode(`data: ${JSON.stringify(ev)}\n\n`))
    },
    close() {
      controller.close()
    },
  }
}

function detail(over: Partial<SessionDetail> & { status: string }): SessionDetail {
  return {
    session_id: 's1',
    stock_code: '',
    stock_name: '',
    display_name: '',
    created_at: '2026-08-10T00:00:00',
    duration_ms: 0,
    session_type: 'chat',
    report_markdown: '',
    chart_data: null,
    analyst_reports: {},
    agent_process: {},
    analyst_summaries: {},
    chat_history: [],
    pipeline_snapshot: null,
    ...over,
  } as unknown as SessionDetail
}

beforeEach(() => {
  resetStreamStore()
})

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('StreamStore - 基础订阅', () => {
  it('getSnapshot 无会话时返回 IDLE_STATE', () => {
    const store = new StreamStore()
    expect(store.getSnapshot('nonexistent')).toBe(IDLE_STATE)
  })

  it('subscribe / 状态变更通知监听器', async () => {
    const store = new StreamStore()
    const listener = vi.fn()
    store.subscribe(listener)

    store.switchSession('s1')

    await new Promise((r) => setTimeout(r, 0))
    expect(listener).toHaveBeenCalled()
  })
})

describe('StreamStore - seq 守门', () => {
  it('过期事件被丢弃（seq <= lastSeq）', async () => {
    const store = new StreamStore()
    store.rebuildSession('s1', detail({ status: 'completed', last_seq: 5 }))
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => sseResponse([{ type: 'chat_token', token: '旧', seq: 3 }])),
    )

    await store.resume('s1')

    expect(store.getSnapshot('s1').messages).toHaveLength(0)
    expect(store.getSnapshot('s1').lastSeq).toBe(5)
  })

  it('正常事件更新 lastSeq', async () => {
    const store = new StreamStore()
    store.rebuildSession('s1', detail({ status: 'completed', last_seq: 5 }))
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => sseResponse([{ type: 'chat_token', token: '新', seq: 6 }])),
    )

    await store.resume('s1')

    expect(store.getSnapshot('s1').lastSeq).toBe(6)
    expect(
      store.getSnapshot('s1').messages.find((m) => m.type === 'chat')?.chatResponse,
    ).toBe('新')
  })

  it('seq 空洞触发 resync（以当前 lastSeq 为 after_seq 重新拉流）', async () => {
    const store = new StreamStore()
    store.rebuildSession('s1', detail({ status: 'completed', last_seq: 5 }))
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input)
      if (url === '/api/analyze') {
        return sseResponse([{ type: 'chat_token', token: '跳号', seq: 8 }])
      }
      if (url.includes('/api/sessions/s1/stream')) {
        return new Response(null, { status: 204 })
      }
      return new Response('{}', { status: 404 })
    })
    vi.stubGlobal('fetch', fetchMock)

    await store.submit({
      query: 'x',
      api_key: 'k',
      user_id: 'u',
      analysis_type: 'comprehensive',
      session_id: 's1',
    })

    await vi.waitFor(() =>
      expect(
        fetchMock.mock.calls.some((c) =>
          String(c[0]).includes('/api/sessions/s1/stream?after_seq=5'),
        ),
      ).toBe(true),
    )
  })
})

describe('StreamStore - 事件按 sessionId 隔离', () => {
  it('双会话事件各自独立', async () => {
    const store = new StreamStore()
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        if (String(input) === '/api/analyze') {
          const body = JSON.parse(String(init?.body ?? '{}'))
          return sseResponse([
            { type: 'chat_token', token: body.session_id === 's1' ? 'A' : 'B', seq: 1 },
          ])
        }
        return new Response('{}', { status: 404 })
      }),
    )

    await store.submit({
      query: 'a', api_key: 'k', user_id: 'u', analysis_type: 'comprehensive', session_id: 's1',
    })
    await store.submit({
      query: 'b', api_key: 'k', user_id: 'u', analysis_type: 'comprehensive', session_id: 's2',
    })

    expect(
      store.getSnapshot('s1').messages.find((m) => m.type === 'chat')?.chatResponse,
    ).toBe('A')
    expect(
      store.getSnapshot('s2').messages.find((m) => m.type === 'chat')?.chatResponse,
    ).toBe('B')
  })

  it('后续事件只写入目标会话，不污染既有会话', async () => {
    const store = new StreamStore()
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        if (String(input) === '/api/analyze') {
          const body = JSON.parse(String(init?.body ?? '{}'))
          return sseResponse([
            { type: 'chat_token', token: body.session_id === 's1' ? '迟到' : '当前', seq: 1 },
          ])
        }
        return new Response('{}', { status: 404 })
      }),
    )

    await store.submit({
      query: 'a', api_key: 'k', user_id: 'u', analysis_type: 'comprehensive', session_id: 's1',
    })
    await store.submit({
      query: 'b', api_key: 'k', user_id: 'u', analysis_type: 'comprehensive', session_id: 's2',
    })

    expect(
      store.getSnapshot('s1').messages.find((m) => m.type === 'chat')?.chatResponse,
    ).toBe('迟到')
    expect(
      store.getSnapshot('s2').messages.find((m) => m.type === 'chat')?.chatResponse,
    ).toBe('当前')
  })
})

describe('StreamStore - 单读取器保证', () => {
  it('新 submit abort 旧 reader', async () => {
    const store = new StreamStore()
    const signals: AbortSignal[] = []
    vi.stubGlobal(
      'fetch',
      vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
        signals.push(init!.signal!)
        if (signals.length === 1) return controlledSse(init!.signal!).response
        return sseResponse([])
      }),
    )

    const p1 = store.submit({
      query: 'test', api_key: 'key', user_id: 'u1', analysis_type: 'comprehensive', session_id: 's1',
    })
    await vi.waitFor(() => expect(signals).toHaveLength(1))
    const p2 = store.submit({
      query: 'test', api_key: 'key', user_id: 'u1', analysis_type: 'comprehensive', session_id: 's2',
    })
    await vi.waitFor(() => expect(signals).toHaveLength(2))
    expect(signals[0].aborted).toBe(true)
    await Promise.all([p1, p2])
  })
})

describe('StreamStore - switchSession', () => {
  it('切换会话 abort 当前 reader；原 live 状态保留、目标置 pending', async () => {
    const store = new StreamStore()
    const signals: AbortSignal[] = []
    let stream: ReturnType<typeof controlledSse> | null = null
    vi.stubGlobal(
      'fetch',
      vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
        signals.push(init!.signal!)
        stream = controlledSse(init!.signal!)
        return stream.response
      }),
    )
    const p = store.submit({ message: 'a', api_key: 'k', user_id: 'u', session_id: 's1' })
    await vi.waitFor(() => expect(stream).not.toBeNull())
    stream!.send({ type: 'chat_token', token: '在途内容', seq: 1 })
    await vi.waitFor(() => expect(store.getSnapshot('s1').lastSeq).toBe(1))

    store.switchSession('s2')
    expect(signals[0].aborted).toBe(true)
    expect(store.hasActiveReader()).toBe(false)
    // 目标会话 s2 置 pending（等待从后端重建）
    expect(store.getSnapshot('s2').origin).toBe('pending')
    // s1 的状态保留（lastSeq 用于续传）
    expect(store.getSnapshot('s1').lastSeq).toBe(1)
    expect(store.getSnapshot('s1').messages).toHaveLength(2)
    await p
  })

  it('switchSession(null) 仅 abort reader', async () => {
    const store = new StreamStore()
    const signals: AbortSignal[] = []
    vi.stubGlobal(
      'fetch',
      vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
        signals.push(init!.signal!)
        return controlledSse(init!.signal!).response
      }),
    )
    const p = store.submit({ message: 'a', api_key: 'k', user_id: 'u', session_id: 's1' })
    await vi.waitFor(() => expect(signals).toHaveLength(1))

    store.switchSession(null)
    expect(signals[0].aborted).toBe(true)
    expect(store.hasActiveReader()).toBe(false)
    await p
  })
})

describe('StreamStore - cancel', () => {
  it('cancel abort 本地 reader 并设置 interrupted', async () => {
    const store = new StreamStore()
    const signals: AbortSignal[] = []
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        if (String(input).includes('/cancel')) {
          return new Response(JSON.stringify({ ok: true }), { status: 200 })
        }
        signals.push(init!.signal!)
        return controlledSse(init!.signal!).response
      }),
    )
    const p = store.submit({ message: 'a', api_key: 'k', user_id: 'u', session_id: 's1' })
    await vi.waitFor(() => expect(signals).toHaveLength(1))

    await store.cancel('s1')
    expect(signals[0].aborted).toBe(true)
    expect(store.getSnapshot('s1').phase).toBe('interrupted')
    await p
  })
})

describe('StreamStore - rebuild 进行中会话走 journal replay', () => {
  // 刷新恢复架构修正：进行中（running/clarifying）会话刷新后，
  // 不再用 chat_history 快照重建 assistant 部分 + last_seq 续传（会丢失中间流式事件）。
  // 改为：rebuild 只保留 user 消息，lastSeq=0 让 resume 全量 replay journal。
  // 终态会话（completed/failed/interrupted）仍走完整快照重建（chat_history 已是最终结果）。
  const runningDetail = {
    session_id: 's1', status: 'running', session_type: 'analysis', last_seq: 50,
    report_markdown: '', chart_data: null, analyst_reports: {}, agent_process: {},
    analyst_summaries: {}, pipeline_snapshot: null,
    chat_history: [
      { role: 'user', content: '分析热门股票', ts: '2026-08-10T00:00:00' },
      {
        role: 'assistant', content: '', ts: '2026-08-10T00:00:05',
        thinking: '历史思考快照',
        tool_calls: [{ name: 'web_search', args: '{}', result_text: 'r', done: true }],
      },
    ],
  } as unknown as SessionDetail

  it('running 会话 rebuild 只保留 user 消息（assistant 交给 journal replay）', () => {
    const store = new StreamStore()
    store.rebuildSession('s1', runningDetail)
    const msgs = store.getSnapshot('s1').messages
    expect(msgs).toHaveLength(1)
    expect(msgs[0].type).toBe('user')
    expect(msgs[0].content).toBe('分析热门股票')
  })

  it('running 会话 rebuild 的 lastSeq=0（让 resume 从头全量 replay）', () => {
    const store = new StreamStore()
    store.rebuildSession('s1', runningDetail)
    expect(store.getSnapshot('s1').lastSeq).toBe(0)
  })

  it('clarifying 会话同样走 replay（只留 user 消息 + lastSeq=0）', () => {
    const store = new StreamStore()
    store.rebuildSession('s1', { ...runningDetail, status: 'clarifying' } as never)
    const snap = store.getSnapshot('s1')
    expect(snap.lastSeq).toBe(0)
    expect(snap.messages.filter((m) => m.type === 'user')).toHaveLength(1)
    expect(snap.messages.some((m) => m.type === 'chat')).toBe(false)
  })

  it('completed 会话仍走完整快照重建（chat_history 是最终结果，无需 replay）', () => {
    const store = new StreamStore()
    store.rebuildSession('s1', {
      ...runningDetail, status: 'completed', last_seq: 99,
      report_markdown: '# 报告', chart_data: {},
    } as unknown as SessionDetail)
    const snap = store.getSnapshot('s1')
    expect(snap.lastSeq).toBe(99)
    expect(snap.messages.some((m) => m.type === 'chat')).toBe(true)
  })

  it('running 多轮会话 rebuild 只保留所有 user 消息（多轮 user 都从 chat_history 补）', () => {
    const store = new StreamStore()
    store.rebuildSession('s1', {
      ...runningDetail,
      chat_history: [
        { role: 'user', content: '第一问', ts: '2026-08-10T00:00:00' },
        { role: 'assistant', content: '第一答', ts: '2026-08-10T00:00:05', thinking: '', tool_calls: [] },
        { role: 'user', content: '第二问', ts: '2026-08-10T00:01:00' },
        { role: 'assistant', content: '', ts: '2026-08-10T00:01:05', thinking: '正在思考', tool_calls: [] },
      ],
    } as unknown as SessionDetail)
    const msgs = store.getSnapshot('s1').messages
    expect(msgs.filter((m) => m.type === 'user').map((m) => m.content)).toEqual(['第一问', '第二问'])
    expect(msgs.some((m) => m.type === 'chat')).toBe(false)
  })

  it('replay 后 journal 事件重建完整 assistant：reduce 从空累积出思考+工具+文本', async () => {
    const store = new StreamStore()
    store.rebuildSession('s1', runningDetail)
    vi.stubGlobal(
      'fetch',
      vi.fn(async () =>
        sseResponse([
          { type: 'user_message', content: '分析热门股票' },
          { type: 'thinking_token', token: '日志里的完整思考', seq: 1 },
          { type: 'tool_call', name: 'web_search', args: {}, iteration: 0, seq: 2 },
          { type: 'chat_token', token: '完整回答', seq: 3 },
          { type: 'done', seq: 4 },
        ]),
      ),
    )

    await store.resume('s1')

    const msgs = store.getSnapshot('s1').messages
    expect(msgs).toHaveLength(2)
    expect(msgs[0].type).toBe('user')
    expect(msgs[1].type).toBe('chat')
    const timeline = msgs[1].agentTimeline ?? []
    expect(
      timeline.filter((t) => t.type === 'thinking').map((t) => t.content).join(''),
    ).toContain('日志里的完整思考')
    expect(msgs[1].chatResponse).toBe('完整回答')
  })

  it('多轮会话全量回放恢复原始交错顺序（种子在首个回放事件清除）', async () => {
    const store = new StreamStore()
    store.rebuildSession('s1', {
      ...runningDetail,
      chat_history: [
        { role: 'user', content: '今日股票', ts: '2026-08-13T10:00:00' },
        { role: 'assistant', content: '热门标的', ts: '2026-08-13T10:00:30', thinking: '', tool_calls: [] },
        { role: 'user', content: '万邦医药', ts: '2026-08-13T10:01:00' },
      ],
    } as unknown as SessionDetail)
    // 种子：两条 user 堆在一起（预览/204 兜底）
    expect(store.getSnapshot('s1').messages.map((m) => m.type)).toEqual(['user', 'user'])

    vi.stubGlobal(
      'fetch',
      vi.fn(async () =>
        sseResponse([
          { type: 'user_message', content: '今日股票' },
          { type: 'chat_token', token: '热门标的', seq: 1 },
          { type: 'done', seq: 2 },
          { type: 'user_message', content: '万邦医药' },
          { type: 'tool_call', name: 'run_deep_analysis', args: {}, iteration: 0, seq: 3 },
        ]),
      ),
    )

    await store.resume('s1')

    const msgs = store.getSnapshot('s1').messages
    expect(msgs.map((m) => m.type)).toEqual(['user', 'chat', 'user', 'pipeline'])
    expect(msgs[0].content).toBe('今日股票')
    expect(msgs[2].content).toBe('万邦医药')
  })
})

describe('StreamStore - rebuild completed 会话追问新建 chat', () => {
  it('completed 会话 rebuild 的 chat 不标 streaming（追问应新建）', async () => {
    const store = new StreamStore()
    store.rebuildSession('s1', detail({
      status: 'completed', last_seq: 5,
      chat_history: [
        { role: 'user', content: 'q', ts: '2026-08-10T00:00:00' },
        { role: 'assistant', content: '第一轮完整回复', ts: '2026-08-10T00:00:05', thinking: '', tool_calls: [] },
      ],
    }))

    const chat = store.getSnapshot('s1').messages.filter((m) => m.type === 'chat')
    expect(chat[0].streaming).toBeFalsy()

    vi.stubGlobal(
      'fetch',
      vi.fn(async () => sseResponse([{ type: 'thinking_token', token: '第二轮思考', seq: 6 }])),
    )
    await store.submit({ message: '追问', api_key: 'k', user_id: 'u', session_id: 's1' })

    const chats = store.getSnapshot('s1').messages.filter((m) => m.type === 'chat')
    expect(chats).toHaveLength(2)
    expect(chats[0].chatResponse).toBe('第一轮完整回复') // 第一轮不被污染
  })
})

describe('StreamStore - completed 会话管线/报告锚点插入', () => {
  // 实时渲染顺序：user → 本轮 ReAct agent 气泡（澄清思考/工具调用先流出）
  // → run_deep_analysis 触发管线 → 报告。终态重建必须与之对齐：
  // anchor（最后 user 索引+1）若紧跟 assistant 条目，插入点顺延到它之后。
  const completedMultiRound = {
    session_id: 's1', status: 'completed', session_type: 'analysis', last_seq: 10,
    pipeline_anchor: 3,
    pipeline_snapshot: JSON.stringify({ layerTree: '[]', currentNodeId: '', progress: 1, updatedAt: 0 }),
    report_markdown: '# 报告', chart_data: {},
    analyst_reports: {}, agent_process: {}, analyst_summaries: {},
    chat_history: [
      { role: 'user', content: '今日股票', ts: '2026-08-13T10:00:00' },
      { role: 'assistant', content: '热门标的', ts: '2026-08-13T10:00:30', thinking: '', tool_calls: [] },
      { role: 'user', content: '万邦医药', ts: '2026-08-13T10:01:00' },
      {
        role: 'assistant', content: '', ts: '2026-08-13T10:01:30',
        thinking: '澄清思考',
        tool_calls: [{ name: 'run_deep_analysis', args: '{}', result_text: 'r', done: true }],
      },
    ],
  } as unknown as SessionDetail

  it('管线+报告插在本轮 agent 气泡之后（与实时顺序一致，不错位）', () => {
    const store = new StreamStore()
    store.rebuildSession('s1', completedMultiRound)
    const types = store.getSnapshot('s1').messages.map((m) => m.type)
    expect(types).toEqual(['user', 'chat', 'user', 'chat', 'pipeline', 'report'])
  })

  it('fast path（无本轮 assistant 条目）：管线+报告仍在 user 之后', () => {
    const store = new StreamStore()
    store.rebuildSession('s1', {
      ...completedMultiRound,
      pipeline_anchor: 1,
      chat_history: [{ role: 'user', content: '分析万邦医药', ts: '2026-08-13T10:00:00' }],
    } as unknown as SessionDetail)
    const types = store.getSnapshot('s1').messages.map((m) => m.type)
    expect(types).toEqual(['user', 'pipeline', 'report'])
  })
})

describe('StreamStore - 防御性清理', () => {
  it('流自然结束但未收到终态事件时清除 streaming 标志', async () => {
    const store = new StreamStore()
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => sseResponse([{ type: 'chat_token', token: 'test', seq: 1 }])),
    )

    await store.submit({ message: 'hi', api_key: 'k', user_id: 'u', session_id: 's1' })

    const state = store.getSnapshot('s1')
    const chat = state.messages.find((m) => m.type === 'chat')
    expect(chat?.streaming).toBe(false)
    expect(state.phase).toBe('idle')
  })
})
