import { useEffect, useState } from 'react'
import { api, ApiError } from '@dinebridge/api-client'
import './games-settings.css'

type QuietHours = { days: number[]; from: string; to: string }
type Settings = { enabled: boolean; versus_enabled: boolean; games: string[]; quiet_hours: QuietHours[]; paused_until: string | null; version: number }
type GamesResponse = { settings: Settings; available: { enabled: boolean; reason: string | null } }

const GAMES = [['PAIRS', 'Pairs'], ['FOUR_IN_A_ROW', 'Four in a Row'], ['QUICK_QUIZ', 'Quick Quiz'], ['QUIZ_DUEL', 'Quiz Duel']]
const DAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun']

export default function GamesSettings({ outletId }: { outletId: string }) {
  const path = `/api/v1/staff/outlets/${outletId}/games`
  const [form, setForm] = useState<Settings | null>(null)
  const [busy, setBusy] = useState(false)
  const [feedback, setFeedback] = useState('')
  const [failed, setFailed] = useState(false)

  useEffect(() => {
    let mounted = true
    api.get<GamesResponse>(path).then(result => {
      if (mounted) setForm(result.settings)
    }).catch((error: Error) => {
      if (mounted) { setFailed(true); setFeedback(error.message) }
    })
    return () => { mounted = false }
  }, [path])

  async function save(changes: Record<string, unknown>) {
    if (!form || busy) return
    setBusy(true)
    setFeedback('')
    try {
      const next = await api.patch<GamesResponse>(`${path}/settings`, { ...changes, expected_version: form.version })
      if ("pause_minutes" in changes) {
        setForm(current => current && { ...current, paused_until: next.settings.paused_until, version: next.settings.version })
      } else {
        setForm(next.settings)
      }
      setFailed(false)
      setFeedback('Games settings saved.')
    } catch (error) {
      setFailed(true)
      setFeedback((error as Error).message)
      if (error instanceof ApiError && error.code === 'REVISION_CONFLICT') {
        try {
          setForm((await api.get<GamesResponse>(path)).settings)
          setFeedback('Someone else changed these settings. The saved settings have been reloaded.')
        } catch (reloadError) {
          setFeedback((reloadError as Error).message)
        }
      }
    } finally {
      setBusy(false)
    }
  }

  const updateWindow = (index: number, window: QuietHours) => setForm(current => current && ({
    ...current, quiet_hours: current.quiet_hours.map((value, i) => i === index ? window : value),
  }))
  const pauseUntil = form?.paused_until ? new Date(form.paused_until) : null

  return <section className="staff-panel" aria-labelledby="games-settings-heading">
    <div className="staff-panel-head"><h2 id="games-settings-heading">Games</h2></div>
    <p className="games-help">Guests can tap <strong>Play</strong> in the table QR menu when games are enabled.</p>
    {form ? <form className="staff-form games-settings-form" onSubmit={event => {
      event.preventDefault()
      if (form.quiet_hours.some(window => !window.days.length || window.from === window.to)) {
        setFailed(true)
        setFeedback('Choose at least one day and two different times for each quiet period.')
        return
      }
      void save({ enabled: form.enabled, versus_enabled: form.enabled && form.versus_enabled, games: form.games, quiet_hours: form.quiet_hours })
    }}>
      <fieldset disabled={busy}>
        <label className="games-settings-check">
          <input type="checkbox" checked={form.enabled} onChange={event => setForm({ ...form, enabled: event.target.checked })} />
          Enable table games
        </label>
        <label className="games-settings-check">
          <input type="checkbox" checked={form.enabled && form.versus_enabled} disabled={!form.enabled}
            onChange={event => setForm({ ...form, versus_enabled: event.target.checked })} />
          Allow table against table
        </label>
        <h3>Available games</h3>
        <div className="game-options">{GAMES.map(([key, label]) => <label className="games-settings-check" key={key}>
          <input type="checkbox" checked={form.games.includes(key)} onChange={event => setForm({
            ...form, games: event.target.checked ? [...form.games, key] : form.games.filter(game => game !== key),
          })} />
          Offer {label}
        </label>)}</div>
        <h3>Quiet hours</h3>
        {form.quiet_hours.map((window, index) => <fieldset className="games-quiet-window" key={index}>
          <legend>Quiet period {index + 1}</legend>
          <div className="games-settings-days">{DAYS.map((day, i) => <label className="games-settings-check" key={day}>
            <input type="checkbox" checked={window.days.includes(i + 1)} onChange={event => updateWindow(index, {
              ...window, days: event.target.checked ? [...window.days, i + 1] : window.days.filter(value => value !== i + 1),
            })} />{day}
          </label>)}</div>
          <div className="staff-form-pair">
            <label>From<input type="time" value={window.from} required onChange={event => updateWindow(index, { ...window, from: event.target.value })} /></label>
            <label>To<input type="time" value={window.to} required onChange={event => updateWindow(index, { ...window, to: event.target.value })} /></label>
          </div>
          <button type="button" className="staff-secondary" onClick={() => setForm({
            ...form, quiet_hours: form.quiet_hours.filter((_, i) => i !== index),
          })}>Remove quiet period</button>
        </fieldset>)}
        <div className="games-settings-actions">
          <button type="button" className="staff-secondary" disabled={form.quiet_hours.length >= 6} onClick={() => setForm({
            ...form, quiet_hours: [...form.quiet_hours, { days: [1, 2, 3, 4, 5], from: '12:00', to: '14:00' }],
          })}>Add quiet hours</button>
        </div>
        <h3>Temporary pause</h3>
        {pauseUntil && pauseUntil.getTime() > Date.now() && <p>Games paused until <time dateTime={form.paused_until!}>{pauseUntil.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })}</time>.</p>}
        <div className="games-settings-actions">
          <button type="button" className="staff-secondary" onClick={() => void save({ pause_minutes: 30 })}>Pause 30 minutes</button>
          <button type="button" className="staff-secondary" onClick={() => void save({ pause_minutes: 60 })}>Pause 60 minutes</button>
          {form.paused_until && <button type="button" className="staff-secondary" onClick={() => void save({ pause_minutes: 0 })}>Resume now</button>}
        </div>
        <button type="submit" className="staff-primary">Save games settings</button>
      </fieldset>
    </form> : !failed && <p role="status">Loading games settings…</p>}
    {feedback && <p className={failed ? 'staff-alert error' : ''} role={failed ? 'alert' : 'status'}>{feedback}</p>}
  </section>
}
