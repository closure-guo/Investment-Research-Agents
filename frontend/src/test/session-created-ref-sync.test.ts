import { describe, it, expect, vi, afterEach } from 'vitest'
import { StreamStore } from '../stores/streamStore'

// 回归：两会话并发流式输出时，后启动会话的文本后半段整段丢失。
//
// 根因（E2E concurrent-streaming-integrity.spec.ts 复现 + SSE 轨迹定位）：
// startAnalysis/quickChat 处理 session_created 事件时只调 setAndPersistSession()，
// 它触发 React setState，但 currentSessionIdRef.current 要等 useEffect 才异步同步。
// 在这个同步窗口内到达的 chat_token 被会话隔离分支误判为「非当前视图」丢弃 → 整段缺失。
//
// E2E 实测轨迹（修复前）：seq 5-8 渲染成功，seq 9/10/11 全部丢失。
//
// 迁移说明：会话隔离检查已随重构被结构性消除——
// session_created 在 store 内完成 key 迁移（临时 key '' → 实际 sessionId），
// 后续事件经 reader 局部绑定的 sessionId 分流写入。本测试经公开 submit/SSE 流
// 验证迁移后 seq 序列完整无丢失。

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

function controlledSse() {
  let controller!: ReadableStreamDefaultController<Uint8Array>
  const stream = new ReadableStream<Uint8Array>({
    start(c) {
      controller = c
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

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('session_created key 迁移（并发流式文本完整性）', () => {
  it('session_created 把临时 key 的状态迁移到实际 sessionId', async () => {
    const store = new StreamStore()
    vi.stubGlobal(
      'fetch',
      vi.fn(async () =>
        sseResponse([
          { type: 'session_created', session_id: 'session-B', display_name: '平安银行', seq: 1 },
          { type: 'chat_token', token: 'ok', seq: 2 },
        ]),
      ),
    )

    await store.submit({ message: '分析平安银行', api_key: 'k', user_id: 'u' })

    const state = store.getSnapshot('session-B')
    expect(state.messages[0].content).toBe('分析平安银行')
    expect(state.messages[0].type).toBe('user')
    expect(state.lastSeq).toBe(2)
    // 临时 key 已迁移清空
    expect(store.getSnapshot('').messages).toHaveLength(0)
  })

  it('reader 绑定随 key 迁移更新，后续事件写入实际 sessionId', async () => {
    const store = new StreamStore()
    let stream: ReturnType<typeof controlledSse> | null = null
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => {
        stream = controlledSse()
        return stream.response
      }),
    )

    const p = store.submit({ message: 'q', api_key: 'k', user_id: 'u' })
    await vi.waitFor(() => expect(stream).not.toBeNull())
    stream!.send({ type: 'session_created', session_id: 'session-B', display_name: '', seq: 1 })
    stream!.send({ type: 'chat_token', token: '后续事件', seq: 2 })
    stream!.close()
    await p

    expect(
      store.getSnapshot('session-B').messages.find((m) => m.type === 'chat')?.chatResponse,
    ).toBe('后续事件')
    expect(store.getSnapshot('').messages).toHaveLength(0)
  })

  it('迁移后完整 seq 序列全部写入（旧结构下 seq 9+ 会被隔离丢弃）', async () => {
    const store = new StreamStore()
    const tokens = ['这是', '一段', '测试用的', '固定回复。', '用于验证', '流式渲染', '的增量累积。']
    const events = [
      { type: 'session_created', session_id: 'session-B', display_name: '', seq: 1 },
      ...tokens.map((token, i) => ({ type: 'chat_token', token, seq: i + 2 })),
    ]
    vi.stubGlobal('fetch', vi.fn(async () => sseResponse(events)))

    await store.submit({ message: 'q', api_key: 'k', user_id: 'u' })

    expect(
      store.getSnapshot('session-B').messages.find((m) => m.type === 'chat')?.chatResponse,
    ).toBe(tokens.join(''))
  })

  it('并发场景：两会话各自绑定后事件互不干扰', async () => {
    const store = new StreamStore()
    const fetchMock = vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
      const body = JSON.parse(String(init?.body ?? '{}'))
      if (body.session_id === 'session-A') {
        return sseResponse([{ type: 'chat_token', token: 'A', seq: 1 }])
      }
      if (body.session_id === 'session-B') {
        return sseResponse([{ type: 'chat_token', token: 'B', seq: 1 }])
      }
      return new Response('{}', { status: 404 })
    })
    vi.stubGlobal('fetch', fetchMock)

    await store.submit({ message: 'a', api_key: 'k', user_id: 'u', session_id: 'session-A' })
    await store.submit({ message: 'b', api_key: 'k', user_id: 'u', session_id: 'session-B' })

    expect(
      store.getSnapshot('session-A').messages.find((m) => m.type === 'chat')?.chatResponse,
    ).toBe('A')
    expect(
      store.getSnapshot('session-B').messages.find((m) => m.type === 'chat')?.chatResponse,
    ).toBe('B')
  })
})
