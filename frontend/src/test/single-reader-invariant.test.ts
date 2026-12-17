import { describe, it, expect, vi, afterEach } from 'vitest'
import { StreamStore } from '../stores/streamStore'
import type { SessionDetail } from '../types'

// 回归：两个会话同时流式输出时文字错乱/丢失。
//
// 根因（用户实测确认后端跨会话隔离正常，问题在前端）：
// 旧结构的 abortRef/assistantMsgIdRef 是页面级单例，三个 SSE 入口都直接
// `abortRef.current = newController` 覆盖旧值而不先 abort 它——旧 reader 失控，
// 继续运行并写全局 assistantMsgIdRef → 两条流的 token 交叉写入 → 必然串字。
//
// 迁移说明：ensureSingleReader 已随重构内化为 StreamStore 的单读取器结构——
// activeReader 单例字段，submit/resume/switchSession/cancel 任一写路径
// 都先 abort 现存 reader 再建立新绑定，结构性保证同一时刻仅一条 reader。
// 本测试经公开 API（submit/resume/switchSession/cancel/abortAll）+ 捕获 fetch
// 的 AbortSignal 验证该语义，不直接读写私有字段。

function detail(id: string): SessionDetail {
  return {
    session_id: id, status: 'completed', session_type: 'chat', last_seq: 0,
    report_markdown: '', chart_data: null, analyst_reports: {}, agent_process: {},
    analyst_summaries: {}, chat_history: [], pipeline_snapshot: null,
  } as unknown as SessionDetail
}

/** 受控 SSE 响应：signal abort 时以 AbortError 终止 reader（与真实 fetch 一致） */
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
  }
}

function closedSse(): Response {
  return new Response(
    new ReadableStream<Uint8Array>({
      start(c) {
        c.close()
      },
    }),
    { status: 200, headers: { 'Content-Type': 'text/event-stream' } },
  )
}

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('单读取器不变量（StreamStore 结构性保证）', () => {
  it('submit 前存在活跃 reader 时应 abort 它', async () => {
    const store = new StreamStore()
    const signals: AbortSignal[] = []
    const streams: Array<ReturnType<typeof controlledSse>> = []
    vi.stubGlobal(
      'fetch',
      vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
        signals.push(init!.signal!)
        if (signals.length === 1) {
          const s = controlledSse(init!.signal!)
          streams.push(s)
          return s.response
        }
        return closedSse()
      }),
    )

    const p1 = store.submit({ message: 'a', api_key: 'k', user_id: 'u', session_id: 's1' })
    await vi.waitFor(() => expect(signals).toHaveLength(1))
    expect(signals[0].aborted).toBe(false)

    const p2 = store.submit({ message: 'b', api_key: 'k', user_id: 'u', session_id: 's2' })
    await vi.waitFor(() => expect(signals).toHaveLength(2))
    expect(signals[0].aborted).toBe(true)

    await Promise.all([p1, p2])
    expect(store.hasActiveReader()).toBe(false)
  })

  it('resume 前存在活跃 reader 时应 abort 它', async () => {
    const store = new StreamStore()
    store.rebuildSession('s2', detail('s2'))
    const signals: AbortSignal[] = []
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input)
        if (url.includes('/api/sessions/s2/stream')) {
          return new Response(null, { status: 204 })
        }
        signals.push(init!.signal!)
        return controlledSse(init!.signal!).response
      }),
    )

    const p1 = store.submit({ message: 'a', api_key: 'k', user_id: 'u', session_id: 's1' })
    await vi.waitFor(() => expect(signals).toHaveLength(1))
    expect(signals[0].aborted).toBe(false)

    await store.resume('s2')
    expect(signals[0].aborted).toBe(true)
    expect(store.hasActiveReader()).toBe(false)
    await p1
  })

  it('switchSession abort 当前 reader', async () => {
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

    store.switchSession('s2')
    expect(signals[0].aborted).toBe(true)
    expect(store.hasActiveReader()).toBe(false)
    expect(store.getSnapshot('s2').origin).toBe('pending')
    await p
  })

  it('cancel abort 目标会话的 reader', async () => {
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
    expect(store.hasActiveReader()).toBe(false)
    expect(store.getSnapshot('s1').phase).toBe('interrupted')
    await p
  })

  it('关键回归：连续触发多条 reader 路径时旧 reader 全部被中断', async () => {
    const store = new StreamStore()
    const signals: AbortSignal[] = []
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input)
        if (url.includes('/api/sessions/B/stream')) {
          return new Response(null, { status: 204 })
        }
        signals.push(init!.signal!)
        return controlledSse(init!.signal!).response
      }),
    )

    // A 流式中切到 B：A 被中断
    const pA = store.submit({ message: 'a', api_key: 'k', user_id: 'u', session_id: 'A' })
    await vi.waitFor(() => expect(signals).toHaveLength(1))
    store.rebuildSession('B', detail('B'))
    store.switchSession('B')
    expect(signals[0].aborted).toBe(true)
    expect(store.hasActiveReader()).toBe(false)

    // 从 B resume（204 无增量）→ reader 释放
    await store.resume('B')
    expect(store.hasActiveReader()).toBe(false)

    // 从 B 发起新提交：建立新 reader（未被中断）
    const pB = store.submit({ message: '追问', api_key: 'k', user_id: 'u', session_id: 'B' })
    await vi.waitFor(() => expect(signals).toHaveLength(2))
    expect(signals[1].aborted).toBe(false)

    store.abortAll()
    expect(signals[1].aborted).toBe(true)
    expect(store.hasActiveReader()).toBe(false)
    await Promise.all([pA, pB])
  })

  it('abortAll（页面卸载）中断当前 reader', async () => {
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

    store.abortAll()
    expect(signals[0].aborted).toBe(true)
    expect(store.hasActiveReader()).toBe(false)
    await p
  })
})
