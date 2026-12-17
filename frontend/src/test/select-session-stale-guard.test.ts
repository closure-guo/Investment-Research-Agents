import { describe, it, expect, vi, afterEach } from 'vitest'
import { StreamStore } from '../stores/streamStore'
import type { SessionDetail } from '../types'

// 回归：selectSession 是 async 函数，await fetch 期间用户可能已切换到其他会话。
// fetch 返回后若无 stale guard，会为已切走的会话启动 resumeStream，
// 导致两个 resumeStream reader 并发——它们竞争覆盖全局 streamingSessionIdRef.current，
// 使隔离检查使用错误的值，chat_token 等增量事件被误判为「非当前视图」丢弃 → 内容缺失。
//
// 迁移说明：stale guard（shouldProcessFetchedSession）与会话隔离（isCurrentViewEvent）
// 已随重构被结构性消除——
// 1. 事件按 sessionId 分流写入各自会话状态，无「当前视图」运行时判断；
// 2. switchSession 原子化：abort 旧 reader + 目标会话置 pending，交错调用无共享游标可竞争；
// 3. 单读取器不变量：任何时刻仅一条 reader，旧 reader 在新操作前必然被 abort。
// 本测试经公开 API（submit/switchSession/resume）+ fetch 信号验证这些内化语义。

function detail(id: string): SessionDetail {
  return {
    session_id: id, status: 'running', session_type: 'analysis', last_seq: 0,
    report_markdown: '', chart_data: null, analyst_reports: {}, agent_process: {},
    analyst_summaries: {},
    chat_history: [{ role: 'user', content: `用户问题-${id}`, ts: '2026-08-10T00:00:00' }],
    pipeline_snapshot: null,
  } as unknown as SessionDetail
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

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('selectSession 并发竞态防护（switchSession 原子协议）', () => {
  describe('切换原子性（stale guard 的结构性替代）', () => {
    it('切换时旧 reader 必然被 abort（fetch 挂起期间无并发 reader）', async () => {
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

      const p = store.submit({ message: '分析A', api_key: 'k', user_id: 'u', session_id: 'A' })
      await vi.waitFor(() => expect(stream).not.toBeNull())
      stream!.send({ type: 'chat_token', token: '在途内容', seq: 1 })
      await vi.waitFor(() =>
        expect(
          store.getSnapshot('A').messages.find((m) => m.type === 'chat')?.chatResponse,
        ).toBe('在途内容'),
      )

      // 用户从 A 切到 B：A 的 reader 立即中断，B 置 pending
      store.switchSession('B')
      expect(signals[0].aborted).toBe(true)
      expect(store.hasActiveReader()).toBe(false)
      expect(store.getSnapshot('B').origin).toBe('pending')

      // 切回 live 在途会话 A：状态原样保留（事件流持续写入，无需重建）
      store.switchSession('A')
      expect(store.getSnapshot('A').messages).toHaveLength(2)
      expect(store.getSnapshot('A').lastSeq).toBe(1)
      await p
    })

    it('快速切换 A→B→A：每次切换都 abort 当前 reader，无交错 reader 存活', async () => {
      const store = new StreamStore()
      const signals: AbortSignal[] = []
      vi.stubGlobal(
        'fetch',
        vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
          signals.push(init!.signal!)
          return controlledSse(init!.signal!).response
        }),
      )

      const pA = store.submit({ message: 'a', api_key: 'k', user_id: 'u', session_id: 'A' })
      await vi.waitFor(() => expect(signals).toHaveLength(1))
      store.switchSession('B')
      expect(signals[0].aborted).toBe(true)

      const pB = store.submit({ message: 'b', api_key: 'k', user_id: 'u', session_id: 'B' })
      await vi.waitFor(() => expect(signals).toHaveLength(2))
      store.switchSession('A')
      expect(signals[1].aborted).toBe(true)
      expect(store.hasActiveReader()).toBe(false)
      await Promise.all([pA, pB])
    })

    it('switchSession(null)（新建分析）仅断开订阅，不触碰会话状态', async () => {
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
      const p = store.submit({ message: '分析A', api_key: 'k', user_id: 'u', session_id: 'A' })
      await vi.waitFor(() => expect(stream).not.toBeNull())
      stream!.send({ type: 'chat_token', token: '在途内容', seq: 1 })
      await vi.waitFor(() => expect(store.getSnapshot('A').lastSeq).toBe(1))

      store.switchSession(null)
      expect(signals[0].aborted).toBe(true)
      // A 的 live 状态保留：切回时直接展示
      expect(
        store.getSnapshot('A').messages.find((m) => m.type === 'chat')?.chatResponse,
      ).toBe('在途内容')
      await p
    })
  })

  describe('事件按 sessionId 分流（视图隔离的结构性替代）', () => {
    it('迟到事件写入其归属会话，与当前视图无关', async () => {
      const store = new StreamStore()
      store.rebuildSession('A', detail('A'))
      store.rebuildSession('B', detail('B'))
      vi.stubGlobal(
        'fetch',
        vi.fn(async (input: RequestInfo | URL) => {
          const url = String(input)
          if (url.includes('/api/sessions/A/stream')) {
            return sseResponse([{ type: 'chat_token', token: 'A的内容', seq: 1 }])
          }
          if (url.includes('/api/sessions/B/stream')) {
            return sseResponse([{ type: 'chat_token', token: 'B的内容', seq: 1 }])
          }
          return new Response('{}', { status: 404 })
        }),
      )

      await store.resume('A')
      await store.resume('B')

      expect(
        store.getSnapshot('A').messages.find((m) => m.type === 'chat')?.chatResponse,
      ).toBe('A的内容')
      expect(
        store.getSnapshot('B').messages.find((m) => m.type === 'chat')?.chatResponse,
      ).toBe('B的内容')
    })

    it('关键回归：无共享 streamingSessionIdRef，单会话 token 序列完整写入', async () => {
      const store = new StreamStore()
      store.rebuildSession('A', detail('A'))
      const tokens = ['这是', '一段', '测试用的', '固定回复。', '用于验证', '流式渲染', '的增量累积。']
      vi.stubGlobal(
        'fetch',
        vi.fn(async (input: RequestInfo | URL) => {
          if (String(input).includes('/api/sessions/A/stream')) {
            return sseResponse(
              tokens.map((token, i) => ({ type: 'chat_token', token, seq: i + 1 })),
            )
          }
          return new Response('{}', { status: 404 })
        }),
      )

      await store.resume('A')
      expect(
        store.getSnapshot('A').messages.find((m) => m.type === 'chat')?.chatResponse,
      ).toBe(tokens.join(''))
    })
  })
})
