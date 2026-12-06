export class ApiError extends Error {
  status: number
  errors: Record<string, string> | null

  constructor(status: number, errors: Record<string, string> | null, message: string) {
    super(message)
    this.status = status
    this.errors = errors
  }
}

export async function api<T>(path: string, opts: { method?: string; body?: unknown } = {}): Promise<T> {
  const hasBody = opts.body !== undefined
  const res = await fetch(path, {
    method: opts.method ?? (hasBody ? 'POST' : 'GET'),
    headers: hasBody ? { 'Content-Type': 'application/json' } : undefined,
    body: hasBody ? JSON.stringify(opts.body) : undefined,
  })
  const text = await res.text()
  let data: unknown = null
  try {
    data = text ? JSON.parse(text) : null
  } catch {
    data = null
  }
  if (!res.ok) {
    const body = (data ?? {}) as { errors?: Record<string, string>; detail?: string }
    throw new ApiError(res.status, body.errors ?? null, body.detail ?? `Request failed (${res.status})`)
  }
  return data as T
}
