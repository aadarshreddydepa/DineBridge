import { confirmAction } from '@dinebridge/ui/confirmAction'
import { useCallback, useEffect, useState } from 'react'
import { api } from '@dinebridge/api-client'
import './games-panel.css'

const LABELS: Record<string, string> = { PAIRS: 'Pairs', FOUR_IN_A_ROW: 'Four in a Row', QUICK_QUIZ: 'Quick Quiz', QUIZ_DUEL: 'Quiz Duel' }

type Match = {
  match_id: string; game: string; status: string; tables: string[]; players: string[]
  table_id: string; table_ids?: string[]; started_at: string | null
}
type State = { live?: Match[]; live_count?: number | null; live_available?: boolean; counts_30d?: Record<string, number> }

export default function GamesPanel({ outletId, canManage, eventVersion }: {
  outletId: string; canManage: boolean; eventVersion: number
}) {
  const path = `/api/v1/staff/outlets/${outletId}/games`
  const [state, setState] = useState<State | null>(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [revision, setRevision] = useState(0)
  const refresh = useCallback(() => setRevision(value => value + 1), [])

  useEffect(() => {
    const timer = window.setInterval(() => { if (!document.hidden) refresh() }, 30_000)
    document.addEventListener('visibilitychange', refresh)
    return () => { window.clearInterval(timer); document.removeEventListener('visibilitychange', refresh) }
  }, [refresh])

  useEffect(() => {
    let live = true
    api.get<State>(path).then(result => { if (live) { setState(result); setError('') } })
      .catch(failure => { if (live) setError((failure as Error).message) })
    return () => { live = false }
  }, [path, revision, eventVersion])

  async function moderate(route: string, label: string, confirmation: string) {
    if (busy || !(await confirmAction(label, confirmation, { danger: true }))) return
    setBusy(true)
    try { await api.post(route, {}); setError(''); refresh() }
    catch (failure) { setError((failure as Error).message) }
    finally { setBusy(false) }
  }

  if (!canManage && state?.live_count == null) return null
  if (!canManage) return <p className="staff-muted">Live table games: {state?.live_count}</p>

  return <section className="staff-panel games-panel" aria-labelledby="live-games-heading">
    <div className="staff-panel-head"><h2 id="live-games-heading">Table games</h2></div>
    {error && <p className="staff-alert error" role="alert">{error}</p>}
    {!state && !error && <p role="status">Loading games…</p>}
    {state?.live_available === false && <p role="status">Live games are temporarily unavailable.</p>}
    {state?.live_available && (state.live?.length ? <ul>
      {state.live.map(match => <li key={match.match_id}>
        <div><strong>{match.tables.join(' · ')} · {LABELS[match.game] || match.game}</strong>
          <div>{match.players.join(', ')}</div>
          <small>{match.status === 'PAUSED' ? 'Paused' : match.started_at
            ? `Started at ${new Date(match.started_at).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })}`
            : 'Waiting for players'}</small></div>
        <div className="games-panel-actions">
          <button type="button" className="staff-secondary" disabled={busy} onClick={() => void moderate(
            `${path}/matches/${match.match_id}/end`, 'End game', 'This ends the current game for all participants.',
          )}>End game</button>
          {(match.table_ids || [match.table_id]).map((table, index) => <button type="button" key={table}
            className="staff-secondary" disabled={busy} onClick={() => void moderate(
              `/api/v1/staff/tables/${table}/games/block`, 'Remove from games', `${match.tables[index]} will be unable to play for the rest of this visit.`,
            )}>{match.tables.length === 1 ? 'Remove table from games' : `Remove ${match.tables[index]} from games`}</button>)}
        </div>
      </li>)}
    </ul> : <p className="staff-muted">No live games.</p>)}
    {!!Object.keys(state?.counts_30d || {}).length && <p className="staff-muted">
      Last 30 days: {Object.entries(state?.counts_30d || {}).map(([game, count]) => `${LABELS[game] || game} ${count}`).join(' · ')}
    </p>}
  </section>
}
