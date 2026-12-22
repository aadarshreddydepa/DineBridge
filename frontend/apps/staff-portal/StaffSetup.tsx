import { newPasswordRules, passwordHint } from '@dinebridge/workspace/passwordRules'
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

  async function submit(event: FormEvent) {
    event.preventDefault()
    if (password !== confirm) { setError('The two passwords do not match.'); return }
    setBusy(true); setError('')
    try { await api.post('/api/v1/staff/password/setup', { token, password }); setDone(true) }
    catch (failure) { setError((failure as Error).message) }
    finally { setBusy(false) }
  }

  return <div className="setup-page"><div className="setup-card">
    <span className="staff-kicker">DINEBRIDGE</span>
    <h1>{done ? 'Password saved' : 'Choose your password'}</h1>
    {done ? <><p>You can now sign in to the staff portal.</p><a className="account-button" style={{ display: 'inline-grid', placeItems: 'center', textDecoration: 'none' }} href="/staff">Go to sign in</a></> :
      <form className="account-stack" onSubmit={submit}>
        <p className="staff-muted" id="password-rules">{passwordHint}</p>
        <label>New password<input type="password" autoComplete="new-password" value={password} onChange={event => setPassword(event.target.value)} {...newPasswordRules} /></label>
        <label>Repeat password<input type="password" autoComplete="new-password" value={confirm} onChange={event => setConfirm(event.target.value)} {...newPasswordRules} /></label>
        {error && <span className="setup-error" role="alert">{error}</span>}
        <button type="submit" className="account-button" disabled={busy || !token}>Save password</button>
      </form>}
  </div></div>
}
