import { describe, it, expect, vi } from 'vitest'
import { act, renderHook, waitFor } from '@testing-library/react'
import { useResource } from '../hooks/useResource'

function deferred<T>() {
  let resolve!: (value: T) => void
  let reject!: (reason?: unknown) => void
  const promise = new Promise<T>((res, rej) => {
    resolve = res
    reject = rej
  })
  return { promise, resolve, reject }
}

describe('useResource：异步资源 reducer 状态机', () => {
  it('加载成功：idle → loading → ready，data 可用', async () => {
    const loader = vi.fn(() => Promise.resolve({ n: 5 }))
    const { result } = renderHook(() => useResource(loader, []))
    expect(result.current.status).toBe('loading')
    await waitFor(() => expect(result.current.status).toBe('ready'))
    expect(result.current.data).toEqual({ n: 5 })
    expect(result.current.error).toBeNull()
    expect(loader).toHaveBeenCalledTimes(1)
  })

  it('加载失败进入 error；reload 后恢复 ready', async () => {
    const loader = vi
      .fn<() => Promise<string>>()
      .mockRejectedValueOnce(new Error('boom'))
      .mockResolvedValueOnce('ok')
    const { result } = renderHook(() => useResource(loader, []))
    await waitFor(() => expect(result.current.status).toBe('error'))
    expect(result.current.error).toBe('boom')
    expect(result.current.data).toBeNull()

    act(() => {
      result.current.reload()
    })
    await waitFor(() => expect(result.current.status).toBe('ready'))
    expect(result.current.data).toBe('ok')
    expect(result.current.error).toBeNull()
    expect(loader).toHaveBeenCalledTimes(2)
  })

  it('过期响应丢弃：后发请求胜出，先发慢响应不得覆盖状态', async () => {
    const first = deferred<string>()
    const second = deferred<string>()
    let call = 0
    const loader = () => {
      call += 1
      return call === 1 ? first.promise : second.promise
    }
    const { result, rerender } = renderHook(({ key }: { key: string }) => useResource(loader, [key]), {
      initialProps: { key: 'a' },
    })
    expect(result.current.status).toBe('loading')

    rerender({ key: 'b' })
    expect(result.current.status).toBe('loading')

    await act(async () => {
      second.resolve('second')
    })
    await waitFor(() => expect(result.current.status).toBe('ready'))
    expect(result.current.data).toBe('second')

    await act(async () => {
      first.resolve('first')
    })
    expect(result.current.status).toBe('ready')
    expect(result.current.data).toBe('second')
  })

  it('enabled=false 不触发 loader；开启后加载', async () => {
    const loader = vi.fn(() => Promise.resolve('x'))
    const { result, rerender } = renderHook(
      ({ enabled }: { enabled: boolean }) => useResource(loader, [], { enabled }),
      { initialProps: { enabled: false } }
    )
    expect(result.current.status).toBe('idle')
    expect(loader).not.toHaveBeenCalled()

    rerender({ enabled: true })
    await waitFor(() => expect(result.current.status).toBe('ready'))
    expect(result.current.data).toBe('x')
  })

  it('自定义错误格式化', async () => {
    const loader = () => Promise.reject({ code: 'E' })
    const { result } = renderHook(() =>
      useResource(loader, [], { formatError: (err) => `ERR:${(err as { code: string }).code}` })
    )
    await waitFor(() => expect(result.current.status).toBe('error'))
    expect(result.current.error).toBe('ERR:E')
  })

  it('refresh 静默刷新：成功更新数据；失败保留旧数据与 ready 状态，并回调 onError', async () => {
    const onError = vi.fn()
    let outcome: 'ok1' | 'fail' | 'ok2' = 'ok1'
    const loader = vi.fn(() =>
      outcome === 'fail' ? Promise.reject(new Error('refresh failed')) : Promise.resolve(outcome)
    )
    const { result } = renderHook(() => useResource(loader, [], { onError }))
    await waitFor(() => expect(result.current.status).toBe('ready'))
    expect(result.current.data).toBe('ok1')

    outcome = 'fail'
    act(() => result.current.refresh())
    // 静默刷新不回落 loading
    expect(result.current.status).toBe('ready')
    await waitFor(() => expect(onError).toHaveBeenCalledTimes(1))
    expect(result.current.status).toBe('ready')
    expect(result.current.error).toBeNull()
    expect(result.current.data).toBe('ok1')

    outcome = 'ok2'
    act(() => result.current.refresh())
    await waitFor(() => expect(result.current.data).toBe('ok2'))
    expect(result.current.status).toBe('ready')
  })

  it('setData 直接更新数据并保持 ready（保存响应回填不重取 GET）', async () => {
    const loader = vi.fn(() => Promise.resolve({ n: 1 }))
    const { result } = renderHook(() => useResource(loader, []))
    await waitFor(() => expect(result.current.status).toBe('ready'))
    act(() => {
      result.current.setData({ n: 2 })
    })
    expect(result.current.status).toBe('ready')
    expect(result.current.data).toEqual({ n: 2 })
    expect(loader).toHaveBeenCalledTimes(1)
  })

  it('pollMs 周期静默刷新：成功更新数据，失败保留旧数据并回调 onError，卸载清理', async () => {
    const onError = vi.fn()
    let fail = false
    let value = 'v1'
    const loader = vi.fn(() =>
      fail ? Promise.reject(new Error('poll failed')) : Promise.resolve(value)
    )
    const { result, unmount } = renderHook(() =>
      useResource(loader, [], { pollMs: 15, onError })
    )
    await waitFor(() => expect(result.current.status).toBe('ready'))
    expect(result.current.data).toBe('v1')

    value = 'v2'
    await waitFor(() => expect(result.current.data).toBe('v2'), { timeout: 500 })
    fail = true
    const callsBefore = loader.mock.calls.length
    await waitFor(() => expect(onError).toHaveBeenCalled(), { timeout: 500 })
    expect(loader.mock.calls.length).toBeGreaterThan(callsBefore)
    // 静默刷新失败保留旧数据/ready
    expect(result.current.status).toBe('ready')
    expect(result.current.data).toBe('v2')
    const callsAtUnmount = loader.mock.calls.length
    unmount()
    await new Promise((resolve) => setTimeout(resolve, 40))
    expect(loader.mock.calls.length).toBe(callsAtUnmount)
  })

  it('onSuccess 只在最新请求成功时触发；过期响应不回调', async () => {
    const first = deferred<string>()
    const second = deferred<string>()
    let call = 0
    const loader = () => {
      call += 1
      return call === 1 ? first.promise : second.promise
    }
    const onSuccess = vi.fn()
    const { result, rerender } = renderHook(
      ({ key }: { key: string }) => useResource(loader, [key], { onSuccess }),
      { initialProps: { key: 'a' } }
    )
    rerender({ key: 'b' })

    await act(async () => {
      second.resolve('second')
    })
    await waitFor(() => expect(onSuccess).toHaveBeenCalledWith('second'))
    expect(onSuccess).toHaveBeenCalledTimes(1)

    await act(async () => {
      first.resolve('first')
    })
    expect(onSuccess).toHaveBeenCalledTimes(1)
    expect(result.current.data).toBe('second')
  })
})
