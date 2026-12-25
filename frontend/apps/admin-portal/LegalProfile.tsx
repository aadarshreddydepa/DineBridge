import Picker from '@dinebridge/ui/Picker'
import { useEffect, useRef, useState, type FormEvent } from 'react'
import { FileText } from 'lucide-react'
import { api, type ApiError } from '@dinebridge/api-client'
import { BILL_WORDS, type BillWord, type Certificate, type LegalProfile, type LegalProfileInput, type LegalProfileResponse, type RegistrationType } from '@dinebridge/types/billing'
import { rupees } from '@dinebridge/ui/money'
import BillPaper from './BillPaper'
import { gstinProblem } from './gstin'
import type { Outlet } from '@dinebridge/workspace/types'

type Form = Omit<LegalProfileInput, 'expected_version' | 'gstin' | 'pan'> & { gstin: string; pan: string }
const EMPTY: Form = {
  registration_type: 'REGULAR', legal_name: '', trade_name: '', gstin: '', pan: '', fssai_number: '',
  address_line1: '', address_line2: '', city: '', state_code: '', pincode: '', phone: '', email: '',
  certificates: [], bill_header: '', bill_footer: '', bill_words: {}, bill_logo_asset_id: null, serves_alcohol: false,
}
const REGISTRATION: { value: RegistrationType; label: string; detail: string }[] = [
  { value: 'REGULAR', label: 'Registered under GST (regular)', detail: 'Bills are Tax Invoices with CGST and SGST or UTGST.' },
  { value: 'COMPOSITION', label: 'Composition scheme', detail: 'Bills are Bills of Supply. No tax is shown or collected.' },
  { value: 'UNREGISTERED', label: 'Not registered under GST', detail: 'Bills carry no GSTIN and no tax.' },
]
const formOf = (profile: LegalProfile): Form => ({
  registration_type: profile.registration_type, legal_name: profile.legal_name, trade_name: profile.trade_name,
  gstin: profile.gstin || '', pan: profile.registration_type === 'UNREGISTERED' ? profile.pan || '' : '', fssai_number: profile.fssai_number,
  address_line1: profile.address_line1, address_line2: profile.address_line2 || '', city: profile.city,
  state_code: profile.state_code, pincode: profile.pincode, phone: profile.phone || '', email: profile.email || '',
  certificates: profile.certificates || [], bill_header: profile.bill_header || '', bill_footer: profile.bill_footer || '',
  bill_words: profile.bill_words || {},
  bill_logo_asset_id: profile.bill_logo_asset_id, serves_alcohol: profile.serves_alcohol,
})

// Two dishes, so an owner sees where their own words land. No figure here is ever billed.
function SampleBill({ words, taxed }: { words: LegalProfile['bill_words']; taxed: boolean }) {
  const word = (key: BillWord) => words[key]?.trim() || BILL_WORDS[key]
  const total = taxed ? 73500 : 70000
  return <dl>
    <div><dt>{word('table')}</dt><dd>T4</dd></div>
    <div className="cut"><dt>2 × Paneer tikka</dt><dd>{rupees(57800)}</dd></div>
    <div><dt>1 × Sweet lassi</dt><dd>{rupees(12200)}</dd></div>
    <div className="cut"><dt>{word('subtotal')}</dt><dd>{rupees(70000)}</dd></div>
    {taxed && <div><dt>GST @ 5%</dt><dd>{rupees(3500)}</dd></div>}
    <div className="sum"><dt>{word('total')}</dt><dd>{rupees(total)}</dd></div>
    <div><dt>{word('paid')}</dt><dd>{rupees(total)}</dd></div>
  </dl>
}

// Who the seller is, per outlet. Owners edit; everyone else who may see it reads. Every bill
// carries a frozen copy, so a change here never alters a bill already issued.
export default function LegalProfilePanel({ outlet, outlets, logoUrl, canEdit, onSaved, onNotify }: {
  outlet: Outlet; outlets: Outlet[]; logoUrl: string | null; canEdit: boolean; onSaved: () => void; onNotify: (message: string, kind?: 'success' | 'error') => void
}) {
  const [loaded, setLoaded] = useState<LegalProfileResponse | null>(null)
  const [form, setForm] = useState<Form>(EMPTY)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  // Someone else saved the profile meanwhile: this form's version is old until it is loaded again.
  const [stale, setStale] = useState(false)
  const [copyFrom, setCopyFrom] = useState('')
  const [paper, setPaper] = useState<LegalProfileInput | null>(null)
  const formRef = useRef<HTMLFormElement>(null)
  // A second Enter before the form is disabled must not send a second save.
  const sending = useRef(false)
  // Only the answer for the outlet on screen, and of the latest load, is shown.
  const loadSeq = useRef(0)

  function show(data: LegalProfileResponse) {
    setLoaded(data); setStale(false)
    setForm(data.profile ? formOf(data.profile) : { ...EMPTY, legal_name: data.suggested_legal_name || '', trade_name: outlet.brand_name })
  }
  function load() {
    const seq = ++loadSeq.current
    setError(''); setCopyFrom('')
    api.get<LegalProfileResponse>(`/api/v1/staff/outlets/${outlet.id}/legal-profile`)
      .then(data => { if (seq === loadSeq.current) show(data) }).catch(failure => { if (seq === loadSeq.current) setError((failure as Error).message) })
  }
  useEffect(() => {
    setLoaded(null)
    load()
    return () => { loadSeq.current += 1 }
  }, [outlet.id])

  const set = <K extends keyof Form>(key: K, value: Form[K]) => setForm(current => ({ ...current, [key]: value }))
  const registered = form.registration_type !== 'UNREGISTERED'
  const gstinError = registered && form.gstin ? gstinProblem(form.gstin, form.state_code) : ''
  function typeGstin(text: string) {
    const gstin = text.toUpperCase().replace(/[^0-9A-Z]/g, '').slice(0, 15)
    setForm(current => {
      const next = { ...current, gstin }
      if (gstin.length === 15 && !gstinProblem(gstin, '')) {
        if (loaded?.states.some(state => state.code === gstin.slice(0, 2))) next.state_code = gstin.slice(0, 2)
      }
      return next
    })
  }
  const setCertificate = (index: number, change: Partial<Certificate>) => set('certificates', form.certificates.map((entry, at) => at === index ? { ...entry, ...change } : entry))
  async function copy(sourceId: string) {
    setCopyFrom(sourceId)
    if (!sourceId) return
    try {
      const source = await api.get<LegalProfileResponse>(`/api/v1/staff/outlets/${sourceId}/legal-profile`)
      if (!source.profile) { onNotify('That outlet has no legal profile yet.', 'error'); return }
      // A pre-fill only: it is saved as this outlet's own profile, and the logo stays this outlet's.
      const copied = formOf(source.profile)
      setForm(current => ({ ...copied, bill_logo_asset_id: current.bill_logo_asset_id }))
      onNotify('Copied. Check every field, then save: it becomes this outlet\'s own profile.')
    } catch (failure) { onNotify((failure as Error).message, 'error') }
  }
  const body = (): LegalProfileInput => ({
    // The API derives PAN from the validated GSTIN for registered sellers.
    ...form, gstin: registered ? form.gstin : null, pan: registered ? null : form.pan || null,
    certificates: form.certificates.filter(entry => entry.label.trim() && entry.number.trim()),
    expected_version: loaded?.profile?.version ?? null,
  })
  async function save(event: FormEvent) {
    event.preventDefault()
    if (gstinError || sending.current) return
    sending.current = true
    setBusy(true); setError('')
    try {
      show(await api.put<LegalProfileResponse>(`/api/v1/staff/outlets/${outlet.id}/legal-profile`, body()))
      onNotify('Legal profile saved. Bills issued from now on carry it.'); onSaved()
    } catch (failure) {
      // The API's own sentence: a malformed GSTIN or FSSAI number, or a profile changed by someone else.
      setError((failure as Error).message); setStale((failure as ApiError).code === 'REVISION_CONFLICT')
    } finally { sending.current = false; setBusy(false) }
  }

  const stateName = loaded?.states.find(state => state.code === form.state_code)?.name || ''
  const others = outlets.filter(entry => entry.id !== outlet.id)
  return <section className="staff-panel bs-panel" id="settings-legal" data-testid="legal-profile">
    <div className="staff-panel-head"><h2>Legal profile</h2>{loaded && !loaded.profile && <span className="staff-muted">Not completed</span>}</div>
    {!loaded && !error && <div className="staff-empty compact">Loading…</div>}
    {loaded && <div className="bs-columns">
      <form ref={formRef} className="staff-form bs-form" onSubmit={save}><fieldset disabled={!canEdit || busy}>
        {!canEdit && <p className="bs-note">Only an owner can change the legal profile.</p>}
        {canEdit && others.length > 0 && <label>Copy from another outlet<Picker value={copyFrom} onChange={event => void copy(event.target.value)} data-testid="copy-profile"><option value="">Do not copy</option>{others.map(entry => <option key={entry.id} value={entry.id}>{entry.brand_name} · {entry.name}</option>)}</Picker></label>}
        <div className="bs-choices" role="radiogroup" aria-label="GST registration">{REGISTRATION.map(option => <label key={option.value} className={form.registration_type === option.value ? 'chosen' : ''}>
          <input type="radio" name="registration-type" value={option.value} checked={form.registration_type === option.value} onChange={() => set('registration_type', option.value)} />
          <span><strong>{option.label}</strong><small>{option.detail}</small></span>
        </label>)}</div>
        {registered && <label>GSTIN<input value={form.gstin} onChange={event => typeGstin(event.target.value)} placeholder="29ABCDE1234F1ZW" required aria-invalid={!!gstinError} autoCapitalize="characters" autoComplete="off" spellCheck={false} data-testid="profile-gstin" />
          {gstinError ? <small className="staff-field-error" data-testid="gstin-error">{gstinError}</small> : <small>Checked for its format and check character only, not whether the registration is active.</small>}</label>}
        <div className="staff-form-pair"><label>Legal name<input value={form.legal_name} onChange={event => set('legal_name', event.target.value)} maxLength={200} required data-testid="profile-legal-name" /></label>
          <label>Trade name (printed largest)<input value={form.trade_name} onChange={event => set('trade_name', event.target.value)} maxLength={200} required data-testid="profile-trade-name" /></label></div>
        <div className={registered ? undefined : 'staff-form-pair'}>
          {!registered && <label>PAN (optional)<input value={form.pan} onChange={event => set('pan', event.target.value.toUpperCase())} maxLength={10} pattern="[A-Z]{5}[0-9]{4}[A-Z]" /></label>}
          <label>FSSAI licence or registration number<input value={form.fssai_number} onChange={event => set('fssai_number', event.target.value.replace(/\D/g, '').slice(0, 14))} inputMode="numeric" pattern="[0-9]{14}" title="14 digits" required data-testid="profile-fssai" /></label></div>
        <label>Address line 1<input value={form.address_line1} onChange={event => set('address_line1', event.target.value)} maxLength={200} required data-testid="profile-address" /></label>
        <label>Address line 2<input value={form.address_line2} onChange={event => set('address_line2', event.target.value)} maxLength={200} /></label>
        <div className="staff-form-pair"><label>City<input value={form.city} onChange={event => set('city', event.target.value)} maxLength={100} required data-testid="profile-city" /></label>
          <label>PIN code<input value={form.pincode} onChange={event => set('pincode', event.target.value.replace(/\D/g, '').slice(0, 6))} inputMode="numeric" pattern="[1-9][0-9]{5}" title="6 digits" required data-testid="profile-pincode" /></label></div>
        <label>State<Picker value={form.state_code} onChange={event => set('state_code', event.target.value)} required data-testid="profile-state"><option value="">Choose a state</option>{loaded.states.map(state => <option key={state.code} value={state.code}>{state.code} · {state.name}</option>)}</Picker></label>
        <div className="staff-form-pair"><label>Phone<input value={form.phone} onChange={event => set('phone', event.target.value)} maxLength={40} /></label>
          <label>Email<input type="email" value={form.email} onChange={event => set('email', event.target.value)} maxLength={254} /></label></div>
        <div className="bs-rows"><strong>Other certificates</strong><small>Printed under the FSSAI number, for example a trade licence. Up to six.</small>
          {form.certificates.map((entry, index) => <div className="bs-row" key={index}><input value={entry.label} onChange={event => setCertificate(index, { label: event.target.value })} placeholder="Label" maxLength={40} aria-label={`Certificate ${index + 1} label`} /><input value={entry.number} onChange={event => setCertificate(index, { number: event.target.value })} placeholder="Number" maxLength={60} aria-label={`Certificate ${index + 1} number`} /><button type="button" className="staff-secondary bs-button" onClick={() => set('certificates', form.certificates.filter((_, at) => at !== index))} aria-label={`Remove certificate ${index + 1}`}>Remove</button></div>)}
          {form.certificates.length < 6 && <button type="button" className="staff-secondary bs-button" onClick={() => set('certificates', [...form.certificates, { label: '', number: '' }])} data-testid="add-certificate">Add a certificate</button>}</div>
        <label>Line under your name (optional)<input value={form.bill_header} onChange={event => set('bill_header', event.target.value)} maxLength={300} /></label>
        <label>Line at the foot of the bill (optional)<input value={form.bill_footer} onChange={event => set('bill_footer', event.target.value)} maxLength={300} placeholder="Thank you. Visit again." /></label>
        <fieldset className="bs-words"><legend>Your own words on the bill</legend>
          <small>Leave a box empty to keep the usual word. “Tax Invoice”, the GST lines and the numbers are set by tax rules and always print.</small>
          <div className="staff-form-pair">{(Object.keys(BILL_WORDS) as BillWord[]).map(word => <label key={word}>Instead of “{BILL_WORDS[word]}”<input
            value={form.bill_words[word] || ''} onChange={event => set('bill_words', { ...form.bill_words, [word]: event.target.value })} maxLength={24} placeholder={BILL_WORDS[word]} /></label>)}</div>
        </fieldset>
        <label className="bs-check"><input type="checkbox" checked={form.serves_alcohol} onChange={event => set('serves_alcohol', event.target.checked)} data-testid="profile-alcohol" /><span>This outlet serves alcohol</span></label>
        {form.serves_alcohol && <p className="bs-warning" data-testid="alcohol-note">DineBridge cannot bill alcohol yet: it is outside GST and taxed by the state. Keep billing drinks on your existing system, and do not list them as dishes guests can order here.</p>}
        {error && <div className="staff-alert error" role="alert" data-testid="profile-error">{error}</div>}
        {canEdit && stale && <button type="button" className="staff-secondary bs-button" onClick={load} data-testid="reload-profile">Load the saved profile (discards what is typed here)</button>}
        {canEdit && <button type="submit" className="staff-primary" disabled={busy || !!gstinError || stale} data-testid="save-profile">{busy ? 'Saving…' : 'Save legal profile'}</button>}
      </fieldset></form>
      <div className="bs-paper"><aside className="bs-preview" aria-label="How a bill will look" data-testid="profile-preview">
        {form.registration_type === 'COMPOSITION' && <small>composition taxable person, not eligible to collect tax on supplies</small>}
        {logoUrl && <img src={logoUrl} alt="" />}
        <strong>{form.trade_name || 'Trade name'}</strong>
        {form.bill_header && <em>{form.bill_header}</em>}
        {form.legal_name && form.legal_name !== form.trade_name && <span>{form.legal_name}</span>}
        <span>{[form.address_line1, form.address_line2, form.city].filter(Boolean).join(', ') || 'Address'}</span>
        <span>{[stateName, form.pincode].filter(Boolean).join(' ')}</span>
        {form.phone && <span>{form.phone}</span>}{form.email && <span>{form.email}</span>}
        {registered ? <span>GSTIN: {form.gstin || '—'}</span> : form.pan && <span>PAN: {form.pan}</span>}
        <span>FSSAI Lic. No. {form.fssai_number || '—'}</span>
        {form.certificates.filter(entry => entry.label && entry.number).map((entry, index) => <span key={index}>{entry.label}: {entry.number}</span>)}
        <b>{form.registration_type === 'REGULAR' ? 'Tax Invoice' : form.registration_type === 'COMPOSITION' ? 'Bill of Supply' : 'Bill'}</b>
        <SampleBill words={form.bill_words} taxed={form.registration_type === 'REGULAR'} />
        {form.bill_footer && <footer>{form.bill_footer}</footer>}
      </aside>
      {canEdit && <button type="button" className="staff-secondary" disabled={busy || !!gstinError} data-testid="see-on-paper"
        onClick={() => { if (formRef.current?.reportValidity()) setPaper(body()) }}><FileText size={17} /> See it on paper</button>}</div>
    </div>}
    {!loaded && error && <div className="staff-alert error" role="alert">{error}</div>}
    {paper && <BillPaper outletId={outlet.id} profile={paper} onClose={() => setPaper(null)} />}
  </section>
}
