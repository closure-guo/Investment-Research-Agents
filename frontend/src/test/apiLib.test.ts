import { describe, it, expect, vi, afterEach } from 'vitest'
import { ApiError, apiGet, apiRequest, readResponseDetail } from '../lib/api'

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

describe('lib/api：统一请求错误语义', () => {
  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('成功返回 JSON 并按 parse 转换', async () => {
    vi.stubGlobal('fetch', vi.fn(() => Promise.resolve(jsonResponse({ ok: true, n: 2 }))))
    const out = await apiRequest<{ ok: boolean; n: number }>(
      '/api/demo',
      undefined,
      (raw) => raw as { ok: boolean; n: number }
    )
    expect(out).toEqual({ ok: true, n: 2 })
  })

  it('非 2xx 抛 ApiError，detail 取 JSON detail', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(() => Promise.resolve(jsonResponse({ detail: 'already_running' }, 409)))
    )
    await expect(apiRequest('/api/demo')).rejects.toMatchObject({
      name: 'ApiError',
      status: 409,
      detail: 'already_running',
    })
  })

  it('非 JSON 错误响应 fallback 为 HTTP <status>', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(() => Promise.resolve(new Response('not json', { status: 500 })))
    )
    await expect(apiRequest('/api/demo')).rejects.toMatchObject({
      status: 500,
      detail: 'HTTP 500',
    })
    const res = new Response('bad', { status: 502 })
    expect(await readResponseDetail(res)).toBe('HTTP 502')
  })

  it('ApiError 是 Error 子类且携带 status/detail', () => {
    const err = new ApiError(404, 'unknown')
    expect(err).toBeInstanceOf(Error)
    expect(err.name).toBe('ApiError')
    expect(err.status).toBe(404)
    expect(err.detail).toBe('unknown')
  })

  it('apiGet 以单参 fetch(url) 发起并解析 JSON', async () => {
    const fetchMock = vi.fn(() => Promise.resolve(jsonResponse({ n: 3 })))
    vi.stubGlobal('fetch', fetchMock)
    const out = await apiGet<number>('/api/demo', (raw) => (raw as { n: number }).n)
    expect(out).toBe(3)
    expect(fetchMock).toHaveBeenCalledWith('/api/demo')
  })

  it('apiRequest 双参透传 init（含显式 undefined）', async () => {
    const fetchMock = vi.fn(() => Promise.resolve(jsonResponse({ ok: true })))
    vi.stubGlobal('fetch', fetchMock)
    await apiRequest('/api/demo', undefined)
    expect(fetchMock).toHaveBeenCalledWith('/api/demo', undefined)
  })
})
