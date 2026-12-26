import type { GuestBill } from '@dinebridge/types/billing'
import type { Config, Menu, Order, TableView } from '@dinebridge/types'

const base = (import.meta.env.VITE_API_BASE_URL || '').replace(/\/$/, '')

// The address of an API path, for links the browser opens itself (a bill's PDF in a new tab).
let access = location.pathname === '/menu' ? new URLSearchParams(location.search).get('access') : null
export function bindAccess(id: string) { access = id }
export function apiUrl(path: string) {
  const scoped = access && path.startsWith('/api/v1/') && !/^\/api\/v1\/(staff|outlets|csrf)(\/|$)/.test(path)
  return base + path + (scoped ? (path.includes('?') ? '&' : '?') + 'expected_access=' + encodeURIComponent(access!) : '')
}

export class ApiError extends Error {
  constructor(public code: string, message: string, public status: number) { super(message) }
}

async function request<T>(path: string, init: RequestInit = {}, read = (response: Response): Promise<unknown> => response.json()): Promise<T> {
  const controller = new AbortController()
  const timer = window.setTimeout(() => controller.abort(), 30000)
  let response: Response
  let data: any
  try {
    response = await fetch(apiUrl(path), { credentials: 'include', ...init, signal: controller.signal })
    data = response.status === 204 ? {} : await (response.ok ? read(response) : response.json()).catch(error => { if (response.ok || controller.signal.aborted) throw error; return {} })
  } catch {
    throw new ApiError('NETWORK_ERROR', 'Could not reach the restaurant. Check your connection and try again.', 0)
  } finally { window.clearTimeout(timer) }
  if (!response.ok) {
    const detail = Object.entries(data).find(([key, value]) => key !== 'code' && key !== 'message' && (typeof value === 'string' || Array.isArray(value)))?.[1]
    const validation = Array.isArray(detail) ? detail.join(' ') : detail
    throw new ApiError(data.code || 'REQUEST_FAILED', data.message || validation || (response.status >= 500 ? 'The server could not complete this request. Check the API logs and try again.' : 'Please check the details and try again.'), response.status)
  }
  return data as T
}

export const api = {
  get: <T>(path: string) => request<T>(path),
  config: (outlet: string) => request<Config>(`/api/v1/outlets/${outlet}/config`),
  menu: (outlet: string) => request<Menu>(`/api/v1/outlets/${outlet}/menu`),
  access: () => request<{ access_id: string; outlet_id: string; table_label: string; visit_id?: string | null }>(`/api/v1/access`),
  orders: () => request<{ orders: Order[] }>(`/api/v1/orders`),
  order: (id: string) => request<Order>(`/api/v1/orders/${id}`),
  table: () => request<TableView>(`/api/v1/table`),
  bill: () => request<GuestBill>(`/api/v1/bill`),
  async mutate<T>(method: 'POST' | 'PATCH' | 'PUT', path: string, body: unknown, idempotencyKey?: string, read?: (response: Response) => Promise<unknown>): Promise<T> {
    // Same-origin guests can reuse Django's current cookie during quantity edits.
    const cookie = !base && path === '/api/v1/basket/quote'
      ? document.cookie.match(/(?:^|; *)csrftoken=([A-Za-z0-9]+)(?:;|$)/)?.[1] : undefined
    const csrf_token = cookie ?? (await request<{ csrf_token: string }>('/api/v1/csrf')).csrf_token
    return request<T>(path, {
      method,
      headers: {
        'Content-Type': 'application/json',
        'X-CSRFToken': csrf_token,
        ...(idempotencyKey ? { 'Idempotency-Key': idempotencyKey } : {}),
      },
      body: JSON.stringify(body),
    }, read)
  },
  post: <T>(path: string, body: unknown, idempotencyKey?: string) => api.mutate<T>('POST', path, body, idempotencyKey),
  // For an answer that is a document, not JSON.
  postForFile: (path: string, body: unknown) => api.mutate<Blob>('POST', path, body, undefined, response => response.blob()),
  patch: <T>(path: string, body: unknown) => api.mutate<T>('PATCH', path, body),
  put: <T>(path: string, body: unknown) => api.mutate<T>('PUT', path, body),
  async upload<T>(path: string, body: FormData): Promise<T> {
    const { csrf_token } = await request<{ csrf_token: string }>('/api/v1/csrf')
    return request<T>(path, { method: 'POST', headers: { 'X-CSRFToken': csrf_token }, body })
  },
  async delete<T>(path: string): Promise<T> {
    const { csrf_token } = await request<{ csrf_token: string }>('/api/v1/csrf')
    return request<T>(path, { method: 'DELETE', headers: { 'X-CSRFToken': csrf_token } })
  },
}
