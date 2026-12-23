import Picker from '@dinebridge/ui/Picker'
import { confirmAction } from '@dinebridge/ui/confirmAction'
import { useState } from 'react'
import { Armchair, BellRing, Clock3, Hourglass, LayoutGrid, List, Search, UserRoundSearch, Users } from 'lucide-react'
import { api } from '@dinebridge/api-client'
import type { Config } from '@dinebridge/types'
import StaffModal from '@dinebridge/workspace/StaffModal'
import { escalateAfter, taskPath, taskTitle, type TaskKind } from './TaskCard'
import { tableState } from './TableSheet'
import type { Act, AnyTask, FloorTable, Outlet, StaffUser, Tasks } from '@dinebridge/workspace/types'
import { ageLabel, ageSeconds, firstName } from './time'
import { useTaskAlert } from './useTaskAlert'

type Entry = { kind: TaskKind; task: AnyTask; why: string }
const filters = ['All', 'In use', 'Free', 'Checkout', 'Food ready'] as const
const initials = (name: string) => name.trim().split(/\s+/).map(word => word[0]).join('').slice(0, 2).toUpperCase()
const stateClass = (state: string) => state.toLowerCase().replace(/[^a-z]+/g, '-')

function TablePlan({ seats }: { seats: number }) {
  if (seats < 1 || seats > 12) return <Users className="table-plan" aria-hidden />
  const columns = Math.ceil(seats / 2)
  const width = columns * 18 + 10
  return <svg aria-hidden="true" className="table-plan" viewBox={`0 0 ${width} 50`} fill="currentColor">
    <rect x="1" y="9" width={width - 2} height="32" rx="9" fillOpacity=".14" stroke="currentColor" strokeWidth="1.5" />
    {Array.from({ length: seats }, (_, i) =>
      <rect key={i} x={8 + Math.floor(i / 2) * 18} y={i % 2 ? 43 : 1} width="12" height="6" rx="3" />)}
  </svg>
}

// The manager's and host's screen: exceptions first, then every table at a glance, then the team.
export default function FloorView({ outlet, me, tables, tasks, config, now, busy, act, playAlert, onOpenTable }: {
  outlet: Outlet; me: StaffUser; tables: FloorTable[]; tasks: Tasks | null; config: Config | null; now: number; busy: boolean
  act: Act; playAlert: () => void; onOpenTable: (table: FloorTable) => void
}) {
  const [assigning, setAssigning] = useState<Entry | null>(null)
  const [filter, setFilter] = useState<typeof filters[number]>('All')
  const [search, setSearch] = useState('')
  const [compact, setCompact] = useState(false)
  const inUse = tables.filter(table => table.visit_id).length
  const occupancy = tables.length ? Math.round(inUse * 100 / tables.length) : 0
  const visibleTables = tables.filter(table =>
    table.label.toLowerCase().includes(search.trim().toLowerCase()) &&
    (filter === 'All' || (filter === 'In use' ? !!table.visit_id : tableState(table) === filter)))
  const duty = tasks?.duty || []
  const dutyName = (entry: typeof duty[number]) => entry.full_name.trim() || (entry.user_id === me.id ? me.full_name.trim() : "") || "Team member"
  const all: { kind: TaskKind; task: AnyTask }[] = tasks ? [...tasks.requests.map(task => ({ kind: 'call' as const, task })), ...tasks.deliveries.map(task => ({ kind: 'delivery' as const, task }))] : []
  // What needs a manager: nobody has it, nobody answered in time, or its waiter has left.
  const attention: Entry[] = tasks ? all.flatMap(({ kind, task }): Entry[] => {
    if (!task.assigned_to_id) return [{ kind, task, why: 'Unassigned' }]
    if (!task.assignee_on_duty) return [{ kind, task, why: `${firstName(task.assigned_to_name)} went off duty` }]
    if (task.status === 'OPEN' && ageSeconds(task.created_at, now) >= escalateAfter(kind, tasks.timings)) return [{ kind, task, why: `${firstName(task.assigned_to_name)} has not answered` }]
    return []
  }).sort((a, b) => a.task.created_at.localeCompare(b.task.created_at)) : []
  const pending = tasks?.pending_visits || []
  const oldest = [...all.map(entry => entry.task.created_at), ...pending.map(visit => visit.started_at)].sort()[0]
  // Once per task: the sound that says "this one is now late".
  useTaskAlert(tasks ? all.filter(({ kind, task }) => task.status === 'OPEN' && ageSeconds(task.created_at, now) >= escalateAfter(kind, tasks.timings)).map(entry => entry.task.id) : null, playAlert)

  const openTasksOf = (userId: string) => all.filter(entry => entry.task.assigned_to_id === userId).length
  const assign = (entry: Entry, userId: string | null) => { setAssigning(null); void act(() => api.post(taskPath(entry.kind, entry.task.id, 'assign'), { user_id: userId }), userId ? 'Assigned.' : 'Back in the pool.') }
  async function toggleOrdering() {
    const next = !config?.ordering_enabled
    if ((await confirmAction(next ? 'Resume ordering' : 'Pause ordering', next ? 'Guests will be able to order from their phones again.' : 'Guests can still browse and call a waiter. Staff can still enter orders.'))) {
      void act(() => api.patch(`/api/v1/staff/outlets/${outlet.id}/ordering`, { ordering_enabled: next }), `Ordering ${next ? 'enabled' : 'paused'}.`)
    }
  }

  return <section className="floor" data-testid="floor-view">
    <section className="staff-panel floor-overview">
      <header className="floor-head">
        <h2>Service overview</h2>
        <label className="duty-switch"><span>Accept new orders</span><button type="button" className="staff-setting-toggle" role="switch" aria-checked={!!config?.ordering_enabled} aria-label="Accept new orders" data-testid="ordering-switch" disabled={busy || !config || config.billing_ready === false} onClick={toggleOrdering}><span /></button></label>
      </header>
      {config?.billing_ready === false && <p className="staff-alert" role="status">
        Ordering is paused. Ask the owner to save the legal profile and default tax category in Administration → Settings → Tax and billing.
      </p>}
      <div className="floor-counts">
        <div className="occupancy">
          <strong><b data-testid="count-occupied">{inUse}</b> <small>/ {tables.length}</small></strong>
          <span>Tables in use</span>
          {tables.length > 0 && <svg viewBox="0 0 52 52" aria-label={`${occupancy}% occupied`} role="img">
            <circle cx="26" cy="26" r="22" />
            <circle cx="26" cy="26" r="22" pathLength="100" strokeDasharray={`${occupancy} 100`} transform="rotate(-90 26 26)" />
            <text x="26" y="30" textAnchor="middle">{occupancy}%</text>
          </svg>}
        </div>
        <div><Hourglass aria-hidden /><strong data-testid="count-pending">{pending.length}</strong><span>to confirm</span></div>
        <div><UserRoundSearch aria-hidden /><strong data-testid="count-unassigned">{all.filter(entry => !entry.task.assigned_to_id).length}</strong><span>unassigned</span></div>
        <div><Clock3 aria-hidden /><strong>{oldest ? ageLabel(ageSeconds(oldest, now)) : '–'}</strong><span>longest wait</span></div>
      </div>
      {tasks && !duty.length && <div data-testid="duty-list" className="floor-duty-note">
        <Users size={18} aria-hidden />
        <strong>Nobody is on duty</strong>
        <span>Calls and ready food stay unassigned.</span>
      </div>}
    </section>

    {(pending.length > 0 || attention.length > 0) && <section className="staff-panel">
      <h3 className="waiter-title"><BellRing size={17} aria-hidden /> Needs attention <small>{pending.length + attention.length}</small></h3>
      <div className="task-list" data-testid="attention-list">
        {pending.map(visit => { const table = tables.find(entry => entry.id === visit.table_id); return <div className={`attention-row ${tasks && ageSeconds(visit.started_at, now) >= tasks.timings.PENDING_WARN_SECONDS ? 'warn' : ''}`} key={visit.visit_id}>
          <strong>{visit.table_label}</strong><span>Waiting for confirmation<small>{ageLabel(ageSeconds(visit.started_at, now))}</small></span>
          <button type="button" className="task-minor" disabled={!table} onClick={() => table && onOpenTable(table)}>Review</button></div> })}
        {attention.map(entry => <div className="attention-row late" key={entry.task.id} data-testid="attention-task">
          <strong>{entry.task.table_label}</strong><span>{taskTitle(entry.kind, entry.task)}<small>{entry.why} · {ageLabel(ageSeconds(entry.task.created_at, now))}</small></span>
          <button type="button" className="task-minor" data-testid="assign-task" disabled={busy} onClick={() => setAssigning(entry)}>{entry.task.assigned_to_id ? 'Reassign' : 'Assign'}</button></div>)}
      </div>
    </section>}

    <section className="staff-panel floor-tables">
      <div className="floor-toolbar">
        <h3 className="waiter-title">Tables <small aria-live="polite">{visibleTables.length}</small></h3>
        <label className="table-search"><Search size={17} aria-hidden />
          <input type="search" aria-label="Find a table" placeholder="Find a table" value={search} onChange={event => setSearch(event.target.value)} />
        </label>
        <div className="floor-filters" role="group" aria-label="Filter tables">
          {filters.map(label => <button type="button" key={label} aria-pressed={filter === label}
            onClick={() => setFilter(label)}>{label}</button>)}
        </div>
        <Picker className="floor-filter-select" aria-label="Filter tables" value={filter}
          onChange={event => setFilter(event.target.value as typeof filter)}>
          {filters.map(label => <option key={label}>{label}</option>)}
        </Picker>
        <div className="floor-view-switch" role="group" aria-label="Table view" data-list={compact}>
          <button type="button" aria-label="Grid view" aria-pressed={!compact} onClick={() => setCompact(false)}>
            <LayoutGrid size={17} aria-hidden />
          </button>
          <button type="button" aria-label="List view" aria-pressed={compact} onClick={() => setCompact(true)}>
            <List size={18} aria-hidden />
          </button>
        </div>
      </div>
      {!visibleTables.length && <p className="staff-muted" role="status">{tables.length ? 'No tables match this filter.' : 'No tables have been added yet.'}</p>}
      <div className="floor-grid" data-compact={compact} data-testid="floor-grid">{visibleTables.map(table => {
        const state = tableState(table)
        const waiter = duty.find(entry => entry.user_id === table.waiter_id)
        const since = table.status === 'PENDING' ? table.started_at : table.waiting_since
        return <button type="button" className={`floor-tile ${stateClass(state)}`} key={table.id} data-testid="floor-tile" data-state={state} onClick={() => onOpenTable(table)}
          onPointerMove={event => {
            if (event.pointerType !== 'mouse') return
            const tile = event.currentTarget
            const bounds = tile.getBoundingClientRect()
            tile.style.setProperty('--spot', `${event.clientX - bounds.left}px ${event.clientY - bounds.top}px`)
          }}>
          {!compact && <TablePlan seats={table.seating_capacity} />}
          <strong>{table.label}</strong><em>{state}</em>
          <span><Armchair size={15} aria-hidden /> {table.seating_capacity} {table.seating_capacity === 1 ? 'seat' : 'seats'}{waiter ? ` · ${initials(dutyName(waiter))}` : ''}{since ? ` · ${ageLabel(ageSeconds(since, now))}` : ''}</span>
        </button>
      })}</div>
    </section>

    {duty.length > 0 && <section className="staff-panel">
      <h3 className="waiter-title">Team on duty</h3>
      <div className="task-list" data-testid="duty-list">{duty.map(entry => <div className="attention-row" key={entry.user_id}>
        <strong>{initials(dutyName(entry))}</strong>
        <span>{dutyName(entry)}{entry.user_id === me.id ? ' (you)' : ''}<small>{entry.table_ids.length ? tables.filter(table => entry.table_ids.includes(table.id)).map(table => table.label).join(', ') : 'No tables'} · {openTasksOf(entry.user_id)} open tasks</small></span>
        <button type="button" className="task-minor" disabled={busy} onClick={async () => { if ((await confirmAction('Switch off duty', `${dutyName(entry)}’s tables and unanswered tasks will become unassigned.`))) void act(() => api.put(`/api/v1/staff/outlets/${outlet.id}/duty`, { on_duty: false, user_id: entry.user_id }), `${firstName(dutyName(entry))} is off duty.`) }}>Switch off</button>
      </div>)}</div>
    </section>}

    {assigning && <StaffModal title={`${assigning.task.table_label}: ${taskTitle(assigning.kind, assigning.task)}`} onClose={() => setAssigning(null)}>
      <div className="task-list" data-testid="assign-dialog">
        {duty.map(entry => { const table = tables.find(candidate => candidate.id === assigning.task.table_id); return <button type="button" className="assign-option" key={entry.user_id} disabled={busy} onClick={() => assign(assigning, entry.user_id)}>
          <strong>{dutyName(entry)}</strong><small>{openTasksOf(entry.user_id)} open tasks{table && entry.table_ids.includes(table.id) ? ' · their table' : ''}</small></button> })}
        {!duty.length && <p className="sf-hint">Nobody is on duty to give this to.</p>}
        {assigning.task.assigned_to_id && <button type="button" className="staff-secondary sf-wide" disabled={busy} onClick={() => assign(assigning, null)}>Unassign</button>}
      </div>
    </StaffModal>}
  </section>
}
