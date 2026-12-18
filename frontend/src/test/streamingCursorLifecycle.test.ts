import { describe, it, expect, vi, afterEach } from 'vitest'
import { StreamStore } from '../stores/streamStore'
import type { UIMessage } from '../types'

// 流式游标生命周期测试（fix-terminal-event-dedup-scope）
//
// 背景：后端终态事件 CAS 曾按"会话 journal 全历史"去重，导致第二轮起
// done/interrupted/error 被吞，前端游标永久卡死。修复分两层：
//   D2 深度模式 SSE 循环补 chat_done 路由（与 quickChat 对齐）
//   D3 流结束/连接异常时兜底清 streaming（游标不依赖单一终态事件）
//
// 直接驱动真实 StreamStore（fetch 返回受控 SSE 流），验证真实 reducer + pump
// 的收口语义——不在测试里复刻 App 的循环实现。

function sseResponse(events: Array<Record<string, unknown>>): Response {
  const encoder = new TextEncoder()
  const stream = new ReadableStream<Uint8Array>({
    start(controller) {
      for (const ev of events) {
        controller.enqueue(encoder.encode(`data: ${JSON.stringify(ev)}\n\n`))
      }
      controller.close()
    },
  })
  return new Response(stream, {
    status: 200,
    headers: { 'Content-Type': 'text/event-stream' },
  })
}

async function submitSse(events: Array<Record<string, unknown>>): Promise<StreamStore> {
  const store = new StreamStore()
  vi.stubGlobal('fetch', vi.fn(async () => sseResponse(events)))
  await store.submit({ message: 'hi', api_key: 'k', user_id: 'u', session_id: 's1' })
  return store
}

function chatMessage(store: StreamStore): UIMessage | undefined {
  return store.getSnapshot('s1').messages.find((m) => m.type === 'chat')
}

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('流式游标生命周期 - chat_done 路由（D2）', () => {
  it('收到 chat_done 时游标消失且 thinking item 收口', async () => {
    const store = await submitSse([
      { type: 'thinking_token', token: '正在分析', seq: 1 },
      { type: 'chat_token', token: '茅台', seq: 2 },
      { type: 'chat_done', seq: 3 },
    ])
    const msg = chatMessage(store)!
    expect(msg.streaming).toBe(false)
    expect(msg.chatResponse).toBe('茅台')
    const thinking = msg.agentTimeline?.find((i) => i.type === 'thinking')
    expect(thinking).toBeDefined()
    if (thinking?.type === 'thinking') {
      expect(thinking.done).toBe(true)
    }
  })

  it('chat_done 与随后的 done 终态事件重复置 streaming 幂等', async () => {
    const store = await submitSse([
      { type: 'chat_token', token: '回答', seq: 1 },
      { type: 'chat_done', seq: 2 },
      { type: 'done', seq: 3 },
    ])
    const msg = chatMessage(store)!
    expect(msg.streaming).toBe(false)
    expect(msg.chatResponse).toBe('回答')
  })
})

describe('流式游标生命周期 - 流结束兜底清理（D3）', () => {
  it('缺少 done 终态事件时流结束仍清除游标（后端终态被吞的场景）', async () => {
    // 复现 bug：第二轮 done 被后端 CAS 吞掉，前端只读到内容事件后流关闭
    const store = await submitSse([
      { type: 'thinking_token', token: '第二轮思考', seq: 1 },
      { type: 'chat_token', token: '第二轮回答', seq: 2 },
    ])
    const msg = chatMessage(store)!
    expect(msg.streaming).toBe(false)
    expect(msg.chatResponse).toBe('第二轮回答')
    expect(store.getSnapshot('s1').phase).toBe('idle')
  })

  it('完全无事件的空流结束后不残留游标', async () => {
    const store = await submitSse([])
    const snap = store.getSnapshot('s1')
    expect(snap.messages.some((m) => m.streaming)).toBe(false)
    expect(snap.phase).toBe('idle')
  })

  it('AbortError（切换会话）路径：旧订阅被中断后清除 streaming 标记', async () => {
    const store = new StreamStore()
    const encoder = new TextEncoder()
    let streamController: ReadableStreamDefaultController<Uint8Array> | null = null
    vi.stubGlobal(
      'fetch',
      vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
        const signal = init?.signal
        const stream = new ReadableStream<Uint8Array>({
          start(c) {
            streamController = c
            const abort = () => {
              try {
                c.error(Object.assign(new Error('Aborted'), { name: 'AbortError' }))
              } catch {
                // 流已关闭时无需再 error
              }
            }
            if (signal?.aborted) abort()
            else signal?.addEventListener('abort', abort, { once: true })
          },
        })
        return new Response(stream, {
          status: 200,
          headers: { 'Content-Type': 'text/event-stream' },
        })
      }),
    )

    const submitPromise = store.submit({
      message: 'hi',
      api_key: 'k',
      user_id: 'u',
      session_id: 's1',
    })
    await vi.waitFor(() => expect(streamController).not.toBeNull())
    streamController!.enqueue(
      encoder.encode('data: {"type":"chat_token","token":"进行中","seq":1}\n\n'),
    )
    await vi.waitFor(() => expect(chatMessage(store)?.chatResponse).toBe('进行中'))
    expect(chatMessage(store)?.streaming).toBe(true)

    // 切换会话：中断旧订阅（真实 fetch 会以 AbortError 终止 reader）
    store.switchSession(null)
    await submitPromise
    expect(chatMessage(store)?.streaming).toBe(false)
  })
})

describe('流式游标生命周期 - 终态事件正常抵达', () => {
  it.each(['done', 'interrupted'] as const)('%s 终态事件清除游标', async (terminalType) => {
    const store = await submitSse([
      { type: 'chat_token', token: '内容', seq: 1 },
      { type: terminalType, seq: 2 },
    ])
    expect(chatMessage(store)?.streaming).toBe(false)
  })

  it('error 终态事件进入错误态并写入错误文案', async () => {
    const store = await submitSse([
      { type: 'thinking_token', token: '思考', seq: 1 },
      { type: 'error', message: '后端异常', seq: 2 },
    ])
    const snap = store.getSnapshot('s1')
    expect(snap.phase).toBe('error')
    expect(
      snap.messages.some(
        (m) =>
          (typeof m.content === 'string' && m.content.includes('后端异常')) ||
          (m.type === 'chat' && (m.chatResponse ?? '').includes('后端异常')),
      ),
    ).toBe(true)
  })
})
