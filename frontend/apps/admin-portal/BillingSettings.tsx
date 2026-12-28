import Picker from '@dinebridge/ui/Picker'
import { confirmAction } from '@dinebridge/ui/confirmAction'
import { useEffect, useRef, useState, type FormEvent } from 'react'
import { QRCodeSVG } from 'qrcode.react'
import { api, type ApiError } from '@dinebridge/api-client'
import type { BillingSettings, BillingSettingsResponse, BillTemplate, TaxCategory } from '@dinebridge/types/billing'
import { basisPointsFrom, percent } from '@dinebridge/ui/money'

const MISSING: Record<BillingSettingsResponse['missing'][number], string> = {
  LEGAL_PROFILE: 'Complete and save the legal profile',
  DEFAULT_TAX_CATEGORY: 'Choose and save the default tax category',
}
// The two categories every restaurant starts with, in plain words.
const categoryLabel = (category: TaxCategory) =>
  category.code === 'GST5' ? 'Most restaurants: 5%'
    : category.code === 'GST18' ? 'Restaurant inside a hotel classed as specified premises: 18%'
      : `${category.name} (${percent(category.rate_bp)})`
const plain = (basisPoints: number) => String(basisPoints / 100)
const UPI_ID = /^[A-Za-z0-9._-]{2,64}@[A-Za-z][A-Za-z0-9.-]{1,63}$/   // as the API checks it

// Tax and billing rules of one outlet, and the switch that makes DineBridge the outlet's billing
// system. Owners edit; managers read. The switch is its own request, apart from the form.
export default function BillingSettingsPanel({ outletId, canEdit, reloadKey, onChanged, onNotify }: {
  outletId: string; canEdit: boolean; reloadKey: number; onChanged: () => void; onNotify: (message: string, kind?: 'success' | 'error') => void
}) {
  const [loaded, setLoaded] = useState<BillingSettingsResponse | null>(null)
  const [form, setForm] = useState<BillingSettings | null>(null)
  const [serviceCharge, setServiceCharge] = useState('')
  const [cashierLimit, setCashierLimit] = useState('')
  const [acknowledged, setAcknowledged] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  // Someone else changed the settings meanwhile: this form's version is old until it is loaded again.
  const [stale, setStale] = useState(false)
  // A second tap before the form is disabled must not send a second request.
  const sending = useRef(false)
  const loadSeq = useRef(0)

  function show(data: BillingSettingsResponse) {
    setLoaded(data); setForm(data.settings); setAcknowledged(false); setStale(false)
    setServiceCharge(data.settings.service_charge_bp ? plain(data.settings.service_charge_bp) : '')
    setCashierLimit(plain(data.settings.cashier_discount_limit_bp))
  }
  function load() {
    const seq = ++loadSeq.current
    setError('')
    api.get<BillingSettingsResponse>(`/api/v1/staff/outlets/${outletId}/billing-settings`)
      .then(data => { if (seq === loadSeq.current) show(data) }).catch(failure => { if (seq === loadSeq.current) setError((failure as Error).message) })
  }
  useEffect(() => {
    load()
    return () => { loadSeq.current += 1 }
  }, [outletId, reloadKey])

  if (!loaded || !form) return <section className="staff-panel bs-panel" id="settings-billing" data-testid="billing-settings"><div className="staff-panel-head"><h2>Tax and billing</h2></div>{error ? <div className="staff-alert error" role="alert">{error}</div> : <div className="staff-empty compact">Loading…</div>}</section>

  const set = <K extends keyof BillingSettings>(key: K, value: BillingSettings[K]) => setForm(current => current && ({ ...current, [key]: value }))
  const saved = loaded.settings
  const dinebridge = saved.billing_mode === 'DINEBRIDGE'
  // Turning the charge on needs the tick; leaving it on, or off, does not.
  const turningOn = form.service_charge_enabled && !saved.service_charge_enabled
  const serviceChargeBp = basisPointsFrom(serviceCharge)
  const cashierLimitBp = basisPointsFrom(cashierLimit)
  const invalid = (form.service_charge_enabled && (!serviceChargeBp || serviceChargeBp > 2000)) || cashierLimitBp === null || cashierLimitBp > 10000
    || (turningOn && !acknowledged) || form.invoice_prefix === form.credit_note_prefix || (!!form.upi_id && !UPI_ID.test(form.upi_id))
  // Only what differs from the saved settings is sent: a field left alone is not this save's business.
  const { billing_mode: _mode, version: _version, ...fields } = form
  const wanted: Record<string, unknown> = {
    ...fields, day_start: form.day_start.slice(0, 5) === saved.day_start.slice(0, 5) ? saved.day_start : form.day_start,
    service_charge_bp: form.service_charge_enabled ? serviceChargeBp : saved.service_charge_bp, cashier_discount_limit_bp: cashierLimitBp,
  }
  const changes = Object.fromEntries(Object.entries(wanted).filter(([key, value]) => value !== saved[key as keyof BillingSettings]))
  const dirty = Object.keys(changes).length > 0

  async function patch(body: Record<string, unknown>, success: string) {
    if (sending.current) return
    sending.current = true
    setBusy(true); setError('')
    try {
      show(await api.patch<BillingSettingsResponse>(`/api/v1/staff/outlets/${outletId}/billing-settings`, { ...body, expected_version: saved.version }))
      onNotify(success); onChanged()
    } catch (failure) {
      // The API's own sentence: a prefix another outlet uses, tables still in checkout, a newer version.
      setError((failure as Error).message); setStale((failure as ApiError).code === 'REVISION_CONFLICT')
    } finally { sending.current = false; setBusy(false) }
  }
  function save(event: FormEvent) {
    event.preventDefault()
    if (invalid || !dirty || stale) return
    void patch({ ...changes, ...(turningOn ? { acknowledge_service_charge_notice: true } : {}) }, 'Tax and billing settings saved.')
  }
  async function switchMode() {
    if (dinebridge) {
      if ((await confirmAction('Use external billing', 'Staff will enter bill references from your own system. Existing bills will stay unchanged.'))) void patch({ billing_mode: 'EXTERNAL' }, 'This outlet bills on its own system again.')
    } else if ((await confirmAction('Use DineBridge billing', 'DineBridge will issue GST bills for this outlet. The external bill form will disappear from Tables.'))) {
      void patch({ billing_mode: 'DINEBRIDGE' }, 'DineBridge now issues this outlet\'s bills.')
    }
  }

  return <section className="staff-panel bs-panel" id="settings-billing" data-testid="billing-settings">
    <div className="staff-panel-head"><h2>Tax and billing</h2></div>
    <div className="setting-row"><span><strong>Bill from DineBridge</strong><small>{dinebridge ? 'DineBridge issues this outlet\'s bills and numbers them.' : 'Off: staff close a table with the reference of a bill made on your own system.'}</small></span>
      <div className="setting-actions"><button type="button" className="staff-setting-toggle" role="switch" aria-checked={dinebridge} aria-label="Bill from DineBridge" disabled={!canEdit || busy || stale || (!dinebridge && loaded.missing.length > 0)} onClick={switchMode} data-testid="billing-mode-switch"><span /></button></div></div>
    {loaded.missing.length > 0 && <p className="bs-note">Before accepting orders, complete the legal profile and save a default tax category.</p>}
    {!dinebridge && loaded.missing.length > 0 && <ul className="bs-missing" data-testid="billing-missing">{loaded.missing.map(code => <li key={code}>{MISSING[code] || code}</li>)}</ul>}
    <form className="staff-form bs-form" onSubmit={save}><fieldset disabled={!canEdit || busy}>
      {!canEdit && <p className="bs-note">Only an owner can change these settings.</p>}
      <label>Default tax category<Picker value={form.default_tax_category_id || ''} onChange={event => set('default_tax_category_id', event.target.value || null)} data-testid="default-tax-category"><option value="">Choose one</option>{loaded.tax_categories.filter(category => category.active || category.id === form.default_tax_category_id).map(category => <option key={category.id} value={category.id}>{categoryLabel(category)}</option>)}</Picker>
        <small>Applies to every dish that has no category of its own. A restaurant on its own cannot choose 18%.</small></label>
      {saved.prices_include_tax
        ? <label className="bs-check"><input type="checkbox" checked={!form.prices_include_tax} onChange={event => set('prices_include_tax', !event.target.checked)} /><span>Switch to prices before tax<small>Review existing menu prices before switching. This change is permanent.</small></span></label>
        : <p className="bs-note">Enter menu prices before tax. Guests see GST and rounding in their basket before ordering.</p>}
      <label className="bs-check"><input type="checkbox" checked={form.round_to_rupee} onChange={event => set('round_to_rupee', event.target.checked)} /><span>Round the bill total to the rupee<small>The difference is shown as a round-off line. Tax amounts stay in paise.</small></span></label>
      <label className="bs-check"><input type="checkbox" checked={form.service_charge_enabled} onChange={event => set('service_charge_enabled', event.target.checked)} data-testid="service-charge-enabled" /><span>Allow a voluntary service charge</span></label>
      {form.service_charge_enabled && <div className="bs-notice" data-testid="service-charge-notice">
        <p>The Central Consumer Protection Authority's guidelines of 4 July 2022 forbid adding a service charge automatically or by default, collecting it under another name, or making it a condition of service. The Delhi High Court upheld them on 28 March 2025.</p>
        <p>In DineBridge a service charge is never on a bill by default. A team member adds it to a table only after the guest has agreed, it is always labelled “Service charge (voluntary)”, and it is removed if the guest objects.</p>
        <label>Service charge (%)<input value={serviceCharge} onChange={event => setServiceCharge(event.target.value)} inputMode="decimal" placeholder="10" required aria-invalid={!serviceChargeBp || serviceChargeBp > 2000} data-testid="service-charge-percent" /><small>At most 20%.</small></label>
        {turningOn && <label className="bs-check"><input type="checkbox" checked={acknowledged} onChange={event => setAcknowledged(event.target.checked)} data-testid="service-charge-ack" /><span>I have read this and will charge it only when a guest agrees</span></label>}
      </div>}
      <label className="bs-check"><input type="checkbox" checked={form.tip_enabled} onChange={event => set('tip_enabled', event.target.checked)} /><span>Record tips<small>A tip is the guest's gift to the team: never on the bill, never taxed.</small></span></label>
      <label>UPI ID for guest payments<input value={form.upi_id} onChange={event => set('upi_id', event.target.value.trim())} maxLength={128} placeholder="yourrestaurant@okhdfcbank" inputMode="email" autoCapitalize="none" autoComplete="off" spellCheck={false} aria-invalid={!!form.upi_id && !UPI_ID.test(form.upi_id)} data-testid="upi-id" />
        <small>Guests pay their bill straight into this account from any UPI app. Use your business UPI ID, since some apps block payments to a personal one. Leave it empty to turn this off.</small></label>
      {UPI_ID.test(form.upi_id) && <div className="bs-upi" data-testid="upi-check"><QRCodeSVG value={`upi://pay?pa=${form.upi_id}&cu=INR`} size={148} marginSize={4} title="Check this UPI ID" />
        <p>Scan this with a UPI app before you save. It should show the name of your restaurant or business. If it shows anyone else, the ID is wrong. You do not need to pay.</p></div>}
      <label>Largest discount a cashier may give without a manager (%)<input value={cashierLimit} onChange={event => setCashierLimit(event.target.value)} inputMode="decimal" aria-invalid={cashierLimitBp === null || cashierLimitBp > 10000} data-testid="cashier-limit" /><small>0: only owners and managers give discounts.</small></label>
      <div className="staff-form-pair"><label>Bill number prefix<input value={form.invoice_prefix} onChange={event => set('invoice_prefix', event.target.value.toUpperCase().replace(/[^A-Z0-9]/g, '').slice(0, 4))} required data-testid="invoice-prefix" /><small data-testid="next-invoice-number">{form.invoice_prefix !== saved.invoice_prefix ? 'A new prefix starts a new series at 000001.' : loaded.next_invoice_number ? `Next bill: ${loaded.next_invoice_number}` : 'Numbers start when the legal profile is saved.'}</small></label>
        <label>Credit note prefix<input value={form.credit_note_prefix} onChange={event => set('credit_note_prefix', event.target.value.toUpperCase().replace(/[^A-Z0-9]/g, '').slice(0, 4))} required aria-invalid={form.invoice_prefix === form.credit_note_prefix} data-testid="credit-note-prefix" /><small>{form.invoice_prefix === form.credit_note_prefix ? 'Must differ from the bill prefix.' : loaded.next_credit_note_number ? `Next credit note: ${loaded.next_credit_note_number}` : ''}</small></label></div>
      <div className="staff-form-pair"><label>Print bills as<Picker value={form.default_bill_template} onChange={event => set('default_bill_template', event.target.value as BillTemplate)}><option value="THERMAL_80">80 mm receipt</option><option value="A4">A4 page</option></Picker></label>
        <label>Business day starts at<input type="time" value={form.day_start.slice(0, 5)} onChange={event => set('day_start', event.target.value)} required /><small>Open past midnight? Choose a time when you are closed.</small></label></div>
      <label>Shared bill links work for (days)<input type="number" min="1" max="90" value={form.share_link_days} onChange={event => set('share_link_days', Number(event.target.value))} required /></label>
      <label className="bs-check"><input type="checkbox" checked={form.einvoice_applicable} onChange={event => set('einvoice_applicable', event.target.checked)} /><span>This business must issue e-invoices to registered buyers<small>DineBridge then refuses bills that carry a buyer's GSTIN: those must come from your e-invoicing system.</small></span></label>
      {canEdit && <button type="submit" className="staff-primary" disabled={busy || invalid || !dirty || stale} data-testid="save-billing-settings">{busy ? 'Saving…' : 'Save tax and billing'}</button>}
    </fieldset></form>
    {error && <div className="staff-alert error" role="alert" data-testid="billing-settings-error">{error}</div>}
    {stale && <button type="button" className="staff-secondary bs-button" onClick={load} data-testid="reload-billing-settings">Load the saved settings (discards what is changed here)</button>}
  </section>
}
