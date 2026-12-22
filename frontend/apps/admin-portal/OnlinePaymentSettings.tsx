import { confirmAction } from '@dinebridge/ui/confirmAction'
import { useEffect, useState } from 'react'
import { api, apiUrl } from '@dinebridge/api-client'
import { paiseFrom } from '@dinebridge/ui/money'
import MerchantTestPayment from './MerchantTestPayment'

type Account = { id: string; label: string; mode: 'TEST' | 'LIVE'; webhook_path: string; last_webhook_at: string | null }
type Config = { enabled: boolean; account: Account | null; online_payments: 'OFF' | 'ON'; billing_mode: string
  allow_part_payment: boolean; tip_presets_bp: number[]; tip_max_paise: number; version: number; webhook_secret?: string }

export default function OnlinePaymentSettings({ outletId, canEdit, reloadKey }: { outletId: string; canEdit: boolean; reloadKey: number }) {
  const root = `/api/v1/staff/outlets/${outletId}`
  const [settings, setSettings] = useState<Config | null>(null)
  const [label, setLabel] = useState('')
  const [keyId, setKeyId] = useState('')
  const [secret, setSecret] = useState('')
  const [revealed, setRevealed] = useState('')
  const [maxTip, setMaxTip] = useState('')
  const [presets, setPresets] = useState('')
  const [busy, setBusy] = useState(false)
  const [status, setStatus] = useState('')
  const [error, setError] = useState('')

  function show(result: Config) {
    setSettings(result)
    setMaxTip((result.tip_max_paise / 100).toFixed(2))
    setPresets(result.tip_presets_bp.map(value => value / 100).join(', '))
  }

  useEffect(() => {
    let watching = true
    api.get<Config>(`${root}/payment-settings`).then(result => { if (watching) show(result) })
      .catch(failure => { if (watching) setError((failure as Error).message) })
    return () => { watching = false }
  }, [root, reloadKey])

  async function save(work: () => Promise<Config>, message: string) {
    setBusy(true); setError(''); setStatus('')
    try {
      const { webhook_secret, ...result } = await work()
      show(result)
      if (webhook_secret) setRevealed(webhook_secret)
      setSecret('')
      setStatus(message)
    } catch (failure) { setError((failure as Error).message) }
    finally { setBusy(false) }
  }

  if (!settings?.enabled) return error ? <p className="staff-alert error" role="alert">{error}</p> : null
  const account = settings.account
  const hook = account && new URL(apiUrl(account.webhook_path), window.location.origin).href
  return <section className="staff-panel payment-settings" id="settings-online-payments" aria-label="Online payment settings">
    <div className="staff-panel-head"><h2>Online payments</h2></div>
    <p>{account ? `${account.label} · ${account.mode === 'LIVE' ? 'Live' : 'Test'}` : 'Razorpay is disconnected.'}</p>
    <p className="staff-muted">Payments and tips settle to the restaurant through its Razorpay account.</p>
    {canEdit && <details open={account ? undefined : true}>
      <summary>{account ? 'Replace Razorpay credentials' : 'Connect Razorpay'}</summary>
      <form className="staff-form" onSubmit={event => {
        event.preventDefault()
        void save(() => api.post<Config>(`${root}/gateway-accounts`, {
          label, public_key_id: keyId, api_secret: secret, expected_version: settings.version,
        }), 'Razorpay connected. Configure the webhook before enabling checkout.')
      }}>
        <label>Account label<input value={label} onChange={event => setLabel(event.target.value)} required maxLength={60} autoComplete="off" /></label>
        <label>Razorpay Key ID<input value={keyId} onChange={event => setKeyId(event.target.value)} required maxLength={64} autoComplete="off" /></label>
        <label>Razorpay Key Secret<input type="password" value={secret} onChange={event => setSecret(event.target.value)} required maxLength={160} autoComplete="new-password" /></label>
        <button className="staff-primary" disabled={busy}>{account ? 'Replace credentials' : 'Connect Razorpay'}</button>
      </form>
    </details>}
    {canEdit && account && <MerchantTestPayment key={account.id} mode={account.mode} path={`${root}/gateway-accounts/test-payment`} />}
    {hook && <>
      <div className="staff-form">
        <label>Webhook URL<input readOnly value={hook} /></label>
        <p className="staff-muted">Last signed webhook {account?.last_webhook_at ? new Date(account.last_webhook_at).toLocaleString() : 'has not arrived yet'}.</p>
        {revealed && <><label>Webhook secret shown once<input readOnly value={revealed} /></label>
          <button type="button" className="staff-secondary" onClick={() => setRevealed('')}>Hide webhook secret</button></>}
        {canEdit && <button type="button" className="staff-secondary" disabled={busy} onClick={async () => {
          if ((await confirmAction('Replace webhook secret', 'Update Razorpay with the new secret immediately to keep receiving payment updates.', { danger: true })))
            void save(() => api.post<Config>(`${root}/gateway-accounts/webhook-secret`, { expected_version: settings.version }), 'Webhook secret rotated.')
        }}>Rotate webhook secret</button>}
      </div>
      {canEdit && <form className="staff-form" onSubmit={event => {
        event.preventDefault()
        const maximum = paiseFrom(maxTip)
        const rates = presets.split(',').map(value => Number(value.trim()) * 100)
        if (maximum == null || rates.some(rate => !Number.isInteger(rate) || rate < 100 || rate > 3000)) {
          setError('Enter a valid maximum tip and percentages between 1 and 30.')
          return
        }
        void save(() => api.patch<Config>(`${root}/payment-settings`, {
          expected_version: settings.version, online_payments: settings.online_payments,
          allow_part_payment: settings.allow_part_payment, tip_max_paise: maximum, tip_presets_bp: rates,
        }), 'Payment settings saved.')
      }}>
        <label className="staff-check"><input type="checkbox" checked={settings.online_payments === 'ON'} disabled={settings.billing_mode !== 'DINEBRIDGE'}
          onChange={event => setSettings({ ...settings, online_payments: event.target.checked ? 'ON' : 'OFF' })} /> Let guests pay online</label>
        <label className="staff-check"><input type="checkbox" checked={settings.allow_part_payment}
          onChange={event => setSettings({ ...settings, allow_part_payment: event.target.checked })} /> Allow part payments</label>
        <label>Tip presets (percent, separated by commas)<input value={presets} onChange={event => setPresets(event.target.value)} required /></label>
        <label>Maximum tip in rupees<input value={maxTip} onChange={event => setMaxTip(event.target.value)} inputMode="decimal" required /></label>
        <button className="staff-primary" disabled={busy}>Save payment settings</button>
      </form>}
    </>}
    {status && <p role="status">{status}</p>}
    {error && <p role="alert" className="staff-alert error">{error}</p>}
  </section>
}
