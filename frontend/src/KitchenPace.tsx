import { useEffect, useState, type FormEvent } from 'react'

type Pace = { kitchen_parallelism: number | null; avg_unit_minutes: number | null }

// The two inputs of the ready-time estimate. Empty means "use the default" (3 at once, 8 minutes).
export default function KitchenPace({ parallelism, unitMinutes, busy, onSave }: {
  parallelism: number | null; unitMinutes: number | null; busy: boolean; onSave: (pace: Pace) => void
}) {
  const [stations, setStations] = useState('')
  const [minutes, setMinutes] = useState('')
  useEffect(() => {
    setStations(parallelism ? String(parallelism) : ''); setMinutes(unitMinutes ? String(unitMinutes) : '')
  }, [parallelism, unitMinutes])

  function submit(event: FormEvent) {
    event.preventDefault()
    onSave({ kitchen_parallelism: stations ? Number(stations) : null, avg_unit_minutes: minutes ? Number(minutes) : null })
  }

  return <form className="staff-form" style={{ marginTop: 18 }} onSubmit={submit}>
    <div className="setting-row"><span><strong>Kitchen pace</strong><small>Used to tell guests when their order should be ready.</small></span></div>
    <div className="staff-form-pair">
      <label>Dishes cooked at once<input type="number" min="1" max="20" placeholder="3" value={stations} onChange={event => setStations(event.target.value)} /></label>
      <label>Minutes per dish<input type="number" min="1" max="120" placeholder="8" value={minutes} onChange={event => setMinutes(event.target.value)} /></label>
    </div>
    <button className="staff-primary" disabled={busy}>Save kitchen pace</button>
  </form>
}
