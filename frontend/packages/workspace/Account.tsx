import Picker from '@dinebridge/ui/Picker'
import StaffModal from './StaffModal'
import NewPassword from './NewPassword'
import { passwordChecks } from './passwordRules'
import { useEffect, useRef, useState, type FormEvent } from 'react'
import { api } from '@dinebridge/api-client'
import { rupees } from '@dinebridge/ui/money'
import './account.css'

type Member = { id: string; user_id: string; email: string; full_name: string; role: string; active: boolean; outlet_id: string | null; last_login: string | null; pending_setup: boolean }
type LinkResponse = { setup_url?: string | null; reset_url?: string; delivery?: 'SENT' | 'FAILED'; email_hint?: string }
type Notify = (message: string, kind: 'success' | 'error') => void

const FLOOR_ROLES = ['WAITER', 'KITCHEN', 'CASHIER']
const OUTLET_ROLES = [...FLOOR_ROLES, 'MANAGER']
const roleLabel = (role: string) => role.charAt(0) + role.slice(1).toLowerCase()

export default function Account({ outletId, userId, canManage, isOwner, onNotify }: {
  outletId: string; userId: string; canManage: boolean; isOwner: boolean; onNotify: Notify
}) {
  const [members, setMembers] = useState<Member[]>([])
  const [email, setEmail] = useState('')
  const [fullName, setFullName] = useState('')
  const [role, setRole] = useState('WAITER')
  const [link, setLink] = useState('')
  const [busy, setBusy] = useState(false)
  const [changingPassword, setChangingPassword] = useState(false)
  const [current, setCurrent] = useState('')
  const [next, setNext] = useState('')
  const [tipDate, setTipDate] = useState('')
  const [myTips, setMyTips] = useState<{ amount_paise: number; date: string } | null>(null)
  const [tipError, setTipError] = useState('')
  useEffect(() => {
    let alive = true
    setMyTips(null); setTipError('')
    const query = tipDate ? `?date=${encodeURIComponent(tipDate)}` : ''
    api.get<{ amount_paise: number; date: string }>(`/api/v1/staff/outlets/${outletId}/my-tips${query}`)
      .then(found => { if (alive) setMyTips(found) })
      .catch(failure => { if (alive) setTipError((failure as Error).message) })
    return () => { alive = false }
  }, [outletId, tipDate])
  // The outlet currently on screen; answers for an outlet the manager has left are dropped.
  const shownOutlet = useRef(outletId)

  const assignable = isOwner ? [...OUTLET_ROLES, 'OWNER'] : FLOOR_ROLES
  const editable = (member: Member) => member.user_id !== userId && (isOwner || FLOOR_ROLES.includes(member.role))

  async function load() {
    if (!canManage) return
    try {
      const result = await api.get<{ members: Member[] }>(`/api/v1/staff/outlets/${outletId}/team`)
      if (shownOutlet.current === outletId) setMembers(result.members)
    }
    catch (failure) { onNotify((failure as Error).message, 'error') }
  }
  useEffect(() => {
    shownOutlet.current = outletId
    // A link or team list belongs to one outlet: never carry it over to another.
    setLink(''); setMembers([])
    void load()
  }, [outletId, canManage])

  async function run(work: () => Promise<void>) {
    setBusy(true)
    try { await work() } catch (failure) { onNotify((failure as Error).message, 'error') } finally { setBusy(false) }
  }
  function notifyDelivery(result: LinkResponse, fallback: string) {
    if (result.delivery === 'FAILED') onNotify('Email could not be sent. Use the team member’s password link button to try again.', 'error')
    else if (result.delivery === 'SENT') onNotify(`Password link emailed to ${result.email_hint}.`, 'success')
    else onNotify(fallback, 'success')
  }
  function add(event: FormEvent) {
    event.preventDefault()
    void run(async () => {
      const result = await api.post<LinkResponse>(`/api/v1/staff/outlets/${outletId}/team`, { email, full_name: fullName, role })
      if (shownOutlet.current !== outletId) return
      setLink(result.setup_url || ''); setEmail(''); setFullName('')
      notifyDelivery(result, result.setup_url ? 'Added. Send them the setup link shown below.' : 'Added. They sign in with their existing DineBridge password.')
      await load()
    })
  }
  const update = (member: Member, change: { role?: string; active?: boolean }, done: string) => run(async () => {
    await api.patch(`/api/v1/staff/memberships/${member.id}`, change); onNotify(done, 'success'); await load()
  })
  const resetLink = (member: Member) => run(async () => {
    const result = await api.post<LinkResponse>(`/api/v1/staff/memberships/${member.id}/reset-link`, {})
    if (shownOutlet.current !== outletId) return
    setLink(result.reset_url || ''); notifyDelivery(result, 'Link created. Send it to them; it works once.')
  })
  async function copyLink() {
    // navigator.clipboard is missing on plain-HTTP origins other than localhost, and writeText can be refused.
    try { await navigator.clipboard.writeText(link); onNotify('Link copied.', 'success') }
    catch { onNotify('Could not copy automatically. Select the link and copy it manually.', 'error') }
  }
  function closePasswordDialog() {
    if (busy) return
    setChangingPassword(false)
    setCurrent('')
    setNext('')
  }
  const checks = passwordChecks(next)
  const canChange = !!current && !busy && checks.every(check => check.met)
  function changePassword(event: FormEvent) {
    event.preventDefault()
    if (!canChange) return
    void run(async () => {
      await api.post('/api/v1/staff/password/change', { current, new: next })
      window.location.assign('/staff')
    })
  }
  // The sidebar that holds the usual sign-out button is hidden on a phone.
  async function signOut() {
    setBusy(true)
    try { await api.post('/api/v1/staff/logout', {}) } finally { window.location.assign('/staff') }
  }
  const signOutEverywhere = () => run(async () => { await api.delete('/api/v1/staff/sessions'); window.location.assign('/staff') })

  return <div className="account-grid">
    <section className="staff-panel account-tips" aria-label="My tips">
      <div className="staff-panel-head"><h2>My tips</h2></div>
      <div className="staff-form"><label>Business date<input type="date" value={tipDate || myTips?.date || ''}
        onChange={event => setTipDate(event.target.value)} /></label></div>
      {myTips && <p role="status">{rupees(myTips.amount_paise)}</p>}
      {tipError && <p role="alert" className="staff-alert error">{tipError}</p>}
    </section>
    {canManage && <section className="staff-panel account-team">
      <div className="staff-panel-head"><div><span className="staff-kicker">YOUR PEOPLE</span><h2>Team</h2></div><span className="staff-muted">{members.filter(member => member.active).length} active</span></div>
      <form className="account-form" onSubmit={add}>
        <label>Name<input value={fullName} onChange={event => setFullName(event.target.value)} required maxLength={120} /></label>
        <label>Email<input type="email" value={email} onChange={event => setEmail(event.target.value)} required /></label>
        <label>Role<Picker value={role} onChange={event => setRole(event.target.value)}>{assignable.map(entry => <option key={entry} value={entry}>{roleLabel(entry)}</option>)}</Picker></label>
        <button type="submit" className="account-button" disabled={busy}>Add to team</button>
      </form>
      {link && <div className="account-link" role="status">Send this one-time link to the team member. It is shown only now.<code>{link}</code><button type="button" className="account-button quiet" onClick={() => void copyLink()}>Copy link</button></div>}
      {members.map(member => <div key={member.id} className={`account-row ${member.active ? '' : 'inactive'}`}>
        <div><strong>{member.full_name || member.email}{member.user_id === userId && ' (you)'}</strong><small>{member.email} · {roleLabel(member.role)}{member.outlet_id ? '' : ' · all outlets'}{member.pending_setup ? ' · has not set a password yet' : ''}{member.active ? '' : ' · deactivated'}</small></div>
        {editable(member) && <div className="account-actions">
          {member.outlet_id && member.active && <Picker aria-label={`Role for ${member.email}`} value={member.role} disabled={busy} onChange={event => void update(member, { role: event.target.value }, 'Role updated.')}>{(isOwner ? OUTLET_ROLES : FLOOR_ROLES).map(entry => <option key={entry} value={entry}>{roleLabel(entry)}</option>)}</Picker>}
          {member.active && <button type="button" className="account-button quiet" disabled={busy} onClick={() => void resetLink(member)}>{member.pending_setup ? 'New setup link' : 'Reset password'}</button>}
          <button type="button" className="account-button quiet" disabled={busy} onClick={() => void update(member, { active: !member.active }, member.active ? 'Deactivated. They are signed out.' : 'Reactivated.')}>{member.active ? 'Deactivate' : 'Reactivate'}</button>
        </div>}
      </div>)}
    </section>}
    <section className="staff-panel account-security">
      <div className="staff-panel-head"><div><span className="staff-kicker">YOUR ACCOUNT</span><h2>Password and devices</h2></div></div>
      <div className="account-stack">
        <button type="button" className="account-button" aria-haspopup="dialog" disabled={busy}
          onClick={() => setChangingPassword(true)}>Change password</button>
        <button type="button" className="account-button quiet" disabled={busy} onClick={() => void signOut()}>Sign out</button>
        <button type="button" className="account-button quiet" disabled={busy} onClick={() => void signOutEverywhere()}>Sign out of all devices</button>
      </div>
      {changingPassword && <StaffModal title="Change password" onClose={closePasswordDialog}>
        <form className="account-stack" noValidate onSubmit={changePassword}>
          <label>Current password<input type="password" autoComplete="current-password" data-dialog-autofocus
            value={current} onChange={event => setCurrent(event.target.value)} required /></label>
          <NewPassword value={next} onChange={setNext} checks={checks} />
          <span className="staff-muted">Changing your password signs you out on every device.</span>
          <button type="submit" className="account-button" disabled={!canChange}>Save password</button>
        </form>
      </StaffModal>}
    </section>
  </div>
}
