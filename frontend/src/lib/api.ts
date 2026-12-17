/** 前端统一请求与错误语义（lib/api）：成功返回 JSON，非 2xx 统一 ApiError。 */

export class ApiError extends Error {
  readonly status: number
  readonly detail: string

  constructor(status: number, detail: string) {
    super(`HTTP ${status}${detail ? `: ${detail}` : ''}`)
    this.name = 'ApiError'
    this.status = status
    this.detail = detail
  }
}

/** 读取响应体 `detail`；非 JSON / 缺 detail 时退回 `HTTP <status>`（既有 detailText 口径）。 */
export async function readResponseDetail(res: Response): Promise<string> {
  try {
    const body = (await res.json()) as { detail?: unknown }
    return body?.detail === undefined ? `HTTP ${res.status}` : String(body.detail)
  } catch {
    return `HTTP ${res.status}`
  }
}

async function parseApiResponse<T>(
  res: Response,
  parse?: (raw: unknown) => T
): Promise<T> {
  if (!res.ok) {
    throw new ApiError(res.status, await readResponseDetail(res))
  }
  const raw: unknown = await res.json()
  return parse ? parse(raw) : (raw as T)
}

/** GET 简写：单参 `fetch(url)`（兼容既有单参调用形状断言），其余语义同 apiRequest。 */
export async function apiGet<T>(
  url: string,
  parse?: (raw: unknown) => T
): Promise<T> {
  const res = await fetch(url)
  return parseApiResponse(res, parse)
}

/**
 * 单次 JSON 请求：`fetch(url, init)` → 非 2xx 抛 ApiError；成功 JSON 可经 `parse` 转换。
 * GET 可用 `apiGet`（单参 fetch）；此函数始终双参透传 `init`。
 */
export async function apiRequest<T>(
  url: string,
  init?: RequestInit,
  parse?: (raw: unknown) => T
): Promise<T> {
  const res = await fetch(url, init)
  return parseApiResponse(res, parse)
}
