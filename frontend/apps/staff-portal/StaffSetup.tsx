import NewPassword from '@dinebridge/workspace/NewPassword'
import { passwordChecks } from '@dinebridge/workspace/passwordRules'
import { useEffect, useState, type FormEvent } from 'react'
import { api } from '@dinebridge/api-client'
import '@dinebridge/workspace/account.css'

export default function StaffSetup() {
  // Read once into state, then drop it from the address bar and this history entry so it does not linger there.
  const [token] = useState(() => new URLSearchParams(window.location.search).get('token') || '')
  useEffect(() => { if (token) window.history.replaceState(null, '', '/staff/setup') }, [token])
  const [password, setPassword] = useState('')
  const [confirm, setConfirm] = useState('')
  const [error, setError] = useState(token ? '' : 'This link is incomplete. Ask your manager for a new one.')
  const [busy, setBusy] = useState(false)
  const [done, setDone] = useState(false)

  const checks = passwordChecks(password)
  const matches = !!confirm && password === confirm
  const canSave = !!token && !busy && matches && checks.every(check => check.met)

  async function submit(event: FormEvent) {
    event.preventDefault()
    if (!canSave) return
    setBusy(true); setError('')
    try { await api.post('/api/v1/staff/password/setup', { token, password }); setDone(true) }
    catch (failure) { setError((failure as Error).message) }
    finally { setBusy(false) }
  }

  return <div className="setup-page"><div className="setup-card">
    <span className="staff-kicker">DINEBRIDGE</span>
    <h1>{done ? 'Password saved' : 'Choose your password'}</h1>
    {done ? <><p>You can now sign in to the staff portal.</p><a className="account-button" style={{ display: 'inline-grid', placeItems: 'center', textDecoration: 'none' }} href="/staff">Go to sign in</a></> :
      <form className="account-stack" noValidate onSubmit={submit}>
        <NewPassword value={password} onChange={setPassword} checks={checks} />
        <label>Repeat password<input type="password" autoComplete="new-password" required
          aria-describedby="password-match" aria-invalid={!!confirm && !matches}
          value={confirm} onChange={event => setConfirm(event.target.value)} /></label>
        <span id="password-match" role="status" className={matches ? 'password-match met' : 'password-match'}>
          {confirm && (matches ? 'Passwords match' : 'Passwords don’t match yet')}
        </span>
        {error && <span className="setup-error" role="alert">{error}</span>}
        <button type="submit" className="account-button" disabled={!canSave}>Save password</button>
      </form>}
  </div></div>
}
