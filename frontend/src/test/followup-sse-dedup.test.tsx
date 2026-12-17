import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor, act } from '@testing-library/react'
import App from '../App'

// 追问（follow-up）流测试：后端 /api/analyze 追问路径先计算
// after_seq = get_max_event_seq(session_id) 再订阅（api.py:2147-2171），
// 只下发新事件，不再从 seq=1 重放历史；这里按该真实契约构造第二轮 SSE。

function sse(events: object[]): Response {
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

describe('追问 SSE 只含新事件（after_seq 契约）', () => {
  beforeEach(() => {
    localStorage.clear()
    localStorage.setItem('fa_api_key', 'test-key')
    vi.spyOn(window, 'scrollTo').mockImplementation(() => {})
  })

  afterEach(() => {
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
  })

  it('追问请求携带会话 id，第二轮新事件正常渲染且不重复历史消息', { timeout: 15000 }, async () => {
    vi.useRealTimers()
    // 第一轮 SSE：session_created → chat_token "你好" → done
    const round1 = [
      { type: 'session_created', session_id: 's1', seq: 1 },
      { type: 'chat_token', token: '你好', seq: 2 },
      { type: 'done', seq: 3 },
    ]

    // 第二轮：后端已按 after_seq=max_event_seq=3 订阅，只下发 seq>3 的新事件
    const round2 = [
      { type: 'chat_token', token: '世界', seq: 4 }, // 新事件
      { type: 'done', seq: 5 }, // 新终态
    ]

    let analyzeCallCount = 0
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input.toString()
      if (url === '/api/sessions') {
        return new Response(JSON.stringify({ sessions: [] }), { status: 200 })
      }
      if (url === '/api/analyze') {
        analyzeCallCount += 1
        return sse(analyzeCallCount === 1 ? round1 : round2)
      }
      return new Response('{}', { status: 404 })
    })
    vi.stubGlobal('fetch', fetchMock)

    render(<App />)

    // 第一轮：发送消息
    const input = screen.getByPlaceholderText(/输入股票名称或代码|输入问题/)
    await act(async () => {
      fireEvent.change(input, { target: { value: '你好' } })
      fireEvent.click(screen.getByTestId('send-button'))
    })

    // 等待第一轮：用户消息 + assistant 回复出现
    await waitFor(() => expect(screen.getByTestId('stream-output')).toBeInTheDocument(), { timeout: 8000 })
    // "你好" 出现 2 次：用户消息 + assistant 回复
    expect(screen.getAllByText('你好').length).toBe(2)

    // 第二轮：追问（首轮发送后视图从空态切换到聊天，需重新查询当前挂载的输入框）
    const input2 = screen.getByPlaceholderText(/输入股票名称或代码|输入问题/)
    await act(async () => {
      fireEvent.change(input2, { target: { value: '世界' } })
      fireEvent.click(screen.getByTestId('send-button'))
    })

    // 等待第二轮 assistant 回复出现（用户消息 + assistant 回复各一次）
    await waitFor(() => expect(screen.getAllByText('世界').length).toBe(2), { timeout: 8000 })

    // 第二轮请求确实携带了既有会话 id（追问路径，而非新会话）
    const secondAnalyze = fetchMock.mock.calls.filter(c => String(c[0]) === '/api/analyze')[1]
    expect(secondAnalyze).toBeTruthy()
    expect(JSON.parse(String(secondAnalyze![1]?.body))).toMatchObject({ session_id: 's1' })

    // 历史消息不重复：旧的 "你好" 仍为 2 次（用户 + 第一轮回答），第二轮只新增 "世界"
    expect(screen.getAllByText('你好').length).toBe(2)
    expect(screen.getAllByText('世界').length).toBe(2)
  })
})
