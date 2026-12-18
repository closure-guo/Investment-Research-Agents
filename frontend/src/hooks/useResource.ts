/**
 * useResource：一次性 HTTP 资源的纯 reducer 状态机 + 薄订阅 hook。
 *
 * 状态机（resourceReducer）：idle → loading → ready / error；以 seq 单调序号
 * 丢弃过期响应（新请求发出后，旧请求的 resolve/reject 不再能改写状态）。
 * - reload：重新进入 loading（失败进入 error；初载失败后重试用）
 * - refresh：静默刷新（保持 ready/旧数据；失败不翻 error，仅回调 onError）
 * - setData：保存/变更响应直接回填（不重取 GET）
 * 副作用只在 hook 内（loader 调用 / 回调），页面只消费状态。
 */
import { useCallback, useEffect, useReducer, useRef, type DependencyList } from 'react'

export type ResourceStatus = 'idle' | 'loading' | 'ready' | 'error'

export interface ResourceState<T> {
  status: ResourceStatus
  data: T | null
  error: string | null
  seq: number
}

export type ResourceAction<T> =
  | { type: 'request'; seq: number; silent?: boolean }
  | { type: 'success'; seq: number; data: T }
  | { type: 'failure'; seq: number; error: string; silent?: boolean }
  | { type: 'set'; data: T }

export function initialResourceState<T>(): ResourceState<T> {
  return { status: 'idle', data: null, error: null, seq: 0 }
}

export function resourceReducer<T>(state: ResourceState<T>, action: ResourceAction<T>): ResourceState<T> {
  switch (action.type) {
    case 'request':
      return action.silent
        ? { ...state, seq: action.seq }
        : { ...state, status: 'loading', error: null, seq: action.seq }
    case 'success':
      if (action.seq !== state.seq) return state
      return { ...state, status: 'ready', data: action.data, error: null }
    case 'failure':
      if (action.seq !== state.seq) return state
      if (action.silent) return state
      return { ...state, status: 'error', error: action.error }
    case 'set':
      return { ...state, status: 'ready', data: action.data, error: null }
  }
}

export interface UseResourceOptions<T> {
  enabled?: boolean
  formatError?: (err: unknown) => string
  /** 请求失败回调（静默 refresh 失败同样触发；页面用于 toast） */
  onError?: (err: unknown) => void
  /** 成功回调（仅最新 seq；页面用于从载荷派生本地态，如队列列表） */
  onSuccess?: (data: T) => void
  /** 周期静默刷新间隔（毫秒；>0 时按 interval 触发 refresh，卸载/禁用自动清理） */
  pollMs?: number
}

export interface UseResourceResult<T> extends ResourceState<T> {
  reload: () => void
  refresh: () => void
  setData: (data: T) => void
}

function defaultErrorText(err: unknown): string {
  return err instanceof Error ? err.message : String(err)
}

export function useResource<T>(
  loader: () => Promise<T>,
  deps: DependencyList,
  options: UseResourceOptions<T> = {}
): UseResourceResult<T> {
  const [state, dispatch] = useReducer(resourceReducer<T>, undefined, initialResourceState<T>)
  const loaderRef = useRef(loader)
  loaderRef.current = loader
  const formatErrorRef = useRef(options.formatError)
  formatErrorRef.current = options.formatError
  const onErrorRef = useRef(options.onError)
  onErrorRef.current = options.onError
  const onSuccessRef = useRef(options.onSuccess)
  onSuccessRef.current = options.onSuccess
  const seqRef = useRef(0)
  const mountedRef = useRef(true)
  const enabled = options.enabled ?? true
  const pollMs = options.pollMs ?? 0

  useEffect(() => {
    mountedRef.current = true
    return () => {
      mountedRef.current = false
    }
  }, [])

  const start = useCallback((silent: boolean) => {
    const seq = seqRef.current + 1
    seqRef.current = seq
    dispatch({ type: 'request', seq, silent })
    const handleFailure = (err: unknown) => {
      if (!mountedRef.current || seqRef.current !== seq) return
      onErrorRef.current?.(err)
      const formatError = formatErrorRef.current
      const message = formatError ? formatError(err) : defaultErrorText(err)
      dispatch({ type: 'failure', seq, error: message, silent })
    }
    let promise: Promise<T>
    try {
      promise = loaderRef.current()
    } catch (err) {
      handleFailure(err)
      return
    }
    void promise.then(
      (data) => {
        if (!mountedRef.current || seqRef.current !== seq) return
        dispatch({ type: 'success', seq, data })
        onSuccessRef.current?.(data)
      },
      (err: unknown) => handleFailure(err)
    )
  }, [])

  useEffect(() => {
    if (!enabled) return
    start(false)
    return () => {
      // 依赖变化/卸载时使在途请求的 seq 失效，避免旧响应覆盖新状态
      seqRef.current += 1
    }
    // deps 由调用方显式提供（与 useEffect 同约定）
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [enabled, ...deps])

  const reload = useCallback(() => start(false), [start])
  const refresh = useCallback(() => start(true), [start])
  const setData = useCallback((data: T) => dispatch({ type: 'set', data }), [])

  useEffect(() => {
    if (!enabled || !Number.isFinite(pollMs) || pollMs <= 0) return
    const timer = window.setInterval(() => start(true), pollMs)
    return () => window.clearInterval(timer)
  }, [enabled, pollMs, start])

  return { ...state, reload, refresh, setData }
}
