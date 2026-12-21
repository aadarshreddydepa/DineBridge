import type { GamesSummary, MatchView } from './types'

const base = (import.meta.env.VITE_API_BASE_URL || '').replace(/\/$/, '')

export class GameError extends Error {
  constructor(public code: string, message: string, public status: number, public view?: MatchView, public why?: string) { super(message) }
}

// One CSRF token for the whole game, not one request for it before every move: /api/v1/csrf is
// limited per client address, and a dining room shares one address.
let csrf: Promise<string> | null = null
const token = () => csrf ??= fetch(`${base}/api/v1/csrf`, { credentials: 'include' })
  .then(response => response.json()).then((data: { csrf_token: string }) => data.csrf_token)
  .catch(error => { csrf = null; throw error })

async function call<T>(method: 'GET' | 'POST' | 'PUT' | 'DELETE', path: string, body?: unknown, retried = false): Promise<T> {
  let response: Response
  try {
    const headers: Record<string, string> = method === 'GET' ? {} : { 'Content-Type': 'application/json', 'X-CSRFToken': await token() }
    response = await fetch(`${base}/api/v1/games${path}`, { method, credentials: 'include', headers, body: method === 'GET' ? undefined : JSON.stringify(body ?? {}) })
  } catch {
    throw new GameError('NETWORK_ERROR', 'Could not reach the restaurant. Check your connection.', 0)
  }
  if (response.status === 204) return undefined as T
  const data = await response.json().catch(() => ({}))
  if (response.ok) return data as T
  // A CSRF refusal has no code of ours: the token was rotated. Fetch it again, once.
  if (response.status === 403 && !data.code && !retried) { csrf = null; return call<T>(method, path, body, true) }
  throw new GameError(data.code || 'REQUEST_FAILED', data.message || 'Games are not available right now.', response.status, data.details?.view, data.details?.why)
}

export const games = {
  summary: () => call<GamesSummary>('GET', ''),
  nickname: (nickname: string) => call<{ player_id: string; nickname: string }>('PUT', '/me', { nickname }),
  suggest: () => call<{ player_id: string; nickname: string }>('PUT', '/me', { suggest: true }),
  create: (game: string, again?: string) => call<MatchView>('POST', '/matches', { game, again }),
  view: (id: string) => call<MatchView>('GET', `/matches/${id}`),
  act: (id: string, action: 'join' | 'leave' | 'start' | 'tick' | 'pause' | 'resume', seq: number) => call<MatchView>('POST', `/matches/${id}/${action}`, { seq }),
  move: (id: string, seq: number, move: { flip: number } | { drop: number } | { answer: number; round: number }) => call<MatchView>('POST', `/matches/${id}/moves`, { seq, move }),
  react: (id: string, emoji: string) => call<void>('POST', `/matches/${id}/reactions`, { emoji }),
  challenge: () => call('POST', '/challenges', { game: 'QUIZ_DUEL' }),
  cancelChallenge: () => call('DELETE', '/challenges/mine'),
  acceptChallenge: (id: string) => call<MatchView>('POST', `/challenges/${id}/accept`),
  hideChallenge: (id: string) => call('POST', `/challenges/${id}/hide`),
}
