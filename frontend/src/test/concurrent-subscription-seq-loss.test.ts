/**
 * 回归：并发 SSE 订阅共享 state.lastSeq 会互相误判「旧事件」丢弃整个 token。
 *
 * 根因（后端日志实证 token 完整、前端随机丢整 token）：
 * startAnalysis 的实时流（App.tsx seq 去重）与 resumeStream 共享同一 sessionId 的
 * StreamState.lastSeq。两条订阅同时活跃时各自字节流进度不同步：实时流处理 seq=8
 * 置 lastSeq=8 后，resume 流的 seq=2..7 被判为旧事件丢弃 —— 而这些 token 实时流
 * 尚未处理，于是永久丢失。
 *
 * 症状：thinking/chat 两条流都概率性错乱（随机缺整个 token，如「中环海陆（301040）」
 * 变成「中陆301040」），刷新后走 chat_history 落库文本恢复正常。
 *
 * 修复：resumeStream 启动前中断已有活跃订阅（state.abort.abort()），保证同一会话
 * 同一时刻只有一条订阅消费 lastSeq。
 *
 * 本测试驱动真实 StreamStore（fetch 返回受控 SSE 流），不再在测试内实现订阅模型。
 */
import { describe, it, expect, vi, afterEach } from 'vitest'
import { StreamStore } from '../stores/streamStore'

interface ControlledSse {
  response: Response
  send: (ev: object) => void
  close: () => void
}

/** 受控 SSE 响应：测试按需推送事件；signal abort 时以 AbortError 终止 reader（与真实 fetch 一致）。 */
function controlledSse(signal?: AbortSignal): ControlledSse {
  const encoder = new TextEncoder()
  let controller!: ReadableStreamDefaultController<Uint8Array>
  const stream = new ReadableStream<Uint8Array>({
    start(c) {
      controller = c
      const abort = () => {
        try {
          c.error(Object.assign(new Error('Aborted'), { name: 'AbortError' }))
        } catch {
          // 流已关闭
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
      controller.enqueue(encoder.encode(`data: ${JSON.stringify(ev)}\n\n`))
    },
    close() {
      controller.close()
    },
  }
}

const ALL_EVENTS = [
  { seq: 1, token: '中' },
  { seq: 2, token: '环' },
  { seq: 3, token: '海' },
  { seq: 4, token: '陆' },
  { seq: 5, token: '（' },
  { seq: 6, token: '301' },
  { seq: 7, token: '040' },
  { seq: 8, token: '）' },
]
const EXPECTED = '中环海陆（301040）'

afterEach(() => {
  vi.unstubAllGlobals()
})

function chatText(store: StreamStore): string {
  return store
    .getSnapshot('s1')
    .messages.filter((m) => m.type === 'chat')
    .map((m) => m.chatResponse ?? '')
    .join('')
}

describe('SSE 订阅并发与 lastSeq', () => {
  it('resume 启动前中断旧订阅：从已消费的 after_seq 续传，全部 token 不丢失', async () => {
    const store = new StreamStore()
    let analyzeStream: ControlledSse | null = null
    let resumeStream: ControlledSse | null = null
    let analyzeSignal: AbortSignal | undefined
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input.toString()
      if (url === '/api/analyze') {
        analyzeSignal = init?.signal ?? undefined
        analyzeStream = controlledSse(analyzeSignal)
        return analyzeStream.response
      }
      if (url.startsWith('/api/sessions/s1/stream')) {
        resumeStream = controlledSse(init?.signal ?? undefined)
        return resumeStream.response
      }
      throw new Error(`unexpected fetch: ${url}`)
    })
    vi.stubGlobal('fetch', fetchMock)

    const submitPromise = store.submit({
      query: '分析',
      api_key: 'k',
      user_id: 'u',
      analysis_type: 'comprehensive',
      session_id: 's1',
    })
    await vi.waitFor(() => expect(analyzeStream).not.toBeNull())
    for (const ev of ALL_EVENTS.slice(0, 4)) {
      analyzeStream!.send({ type: 'chat_token', token: ev.token, seq: ev.seq })
    }
    await vi.waitFor(() => expect(store.getSnapshot('s1').lastSeq).toBe(4))
    expect(chatText(store)).toBe('中环海陆')

    // resume 启动：中断旧订阅，从 after_seq=4 续传剩余事件
    const resumePromise = store.resume('s1')
    await vi.waitFor(() => expect(resumeStream).not.toBeNull())
    expect(analyzeSignal?.aborted).toBe(true)
    const resumeCall = fetchMock.mock.calls.find(([u]) =>
      String(u).includes('/api/sessions/s1/stream'),
    )
    expect(String(resumeCall?.[0])).toContain('after_seq=4')

    for (const ev of ALL_EVENTS.slice(4)) {
      resumeStream!.send({ type: 'chat_token', token: ev.token, seq: ev.seq })
    }
    resumeStream!.send({ type: 'done', seq: 9 })
    resumeStream!.close()
    await resumePromise
    await submitPromise

    const snap = store.getSnapshot('s1')
    expect(chatText(store)).toBe(EXPECTED)
    expect(snap.lastSeq).toBe(9)
    expect(snap.messages.filter((m) => m.type === 'chat').every((m) => !m.streaming)).toBe(true)
  })

  it('旧订阅被中断后不再消费事件，不会与新订阅争抢 lastSeq', async () => {
    const store = new StreamStore()
    let analyzeStream: ControlledSse | null = null
    let resumeStream: ControlledSse | null = null
    let analyzeSignal: AbortSignal | undefined
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input.toString()
        if (url === '/api/analyze') {
          analyzeSignal = init?.signal ?? undefined
          analyzeStream = controlledSse(analyzeSignal)
          return analyzeStream.response
        }
        if (url.startsWith('/api/sessions/s1/stream')) {
          resumeStream = controlledSse(init?.signal ?? undefined)
          return resumeStream.response
        }
        throw new Error(`unexpected fetch: ${url}`)
      }),
    )

    const submitPromise = store.submit({
      query: '分析',
      api_key: 'k',
      user_id: 'u',
      analysis_type: 'comprehensive',
      session_id: 's1',
    })
    await vi.waitFor(() => expect(analyzeStream).not.toBeNull())

    // 尚未消费任何事件时 resume 启动：旧订阅立即被中断
    const resumePromise = store.resume('s1')
    await vi.waitFor(() => expect(resumeStream).not.toBeNull())
    expect(analyzeSignal?.aborted).toBe(true)

    // 旧订阅的流已被 AbortError 终止：迟到的 token 不可能再推进 lastSeq
    expect(() => analyzeStream!.send({ type: 'chat_token', token: '旧', seq: 1 })).toThrow()
    expect(store.getSnapshot('s1').lastSeq).toBe(0)

    // 新订阅完整消费全部 token
    for (const ev of ALL_EVENTS) {
      resumeStream!.send({ type: 'chat_token', token: ev.token, seq: ev.seq })
    }
    resumeStream!.send({ type: 'done', seq: ALL_EVENTS.length + 1 })
    resumeStream!.close()
    await resumePromise
    await submitPromise

    expect(chatText(store)).toBe(EXPECTED)
    expect(store.getSnapshot('s1').lastSeq).toBe(ALL_EVENTS.length + 1)
  })
})
