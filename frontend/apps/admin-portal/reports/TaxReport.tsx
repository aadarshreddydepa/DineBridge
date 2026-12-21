import { percent, rupees } from '@dinebridge/ui/money'
import { DOCUMENT_TITLE } from '@dinebridge/types/billing'

type Money = Record<string, number>
export type TaxDocument = {
  document_type: string
  first_number: string
  last_number: string
  issued: number
  cancelled: number
  outlet_name?: string
}

const TAX_COLUMNS = [
  ['taxable_paise', 'Taxable value'], ['cgst_paise', 'CGST'], ['sgst_paise', 'SGST'],
  ['utgst_paise', 'UTGST'], ['tax_paise', 'Total tax'],
]
const TOTAL_COLUMNS = [...TAX_COLUMNS, ['round_off_paise', 'Round-off'], ['billed_paise', 'Bill value']]
const REGISTRATION: Record<string, string> = { COMPOSITION: 'Composition', UNREGISTERED: 'Unregistered' }

export default function TaxReport({ rows, documents, totals, net }: {
  rows: Record<string, string | number | null>[]
  documents: TaxDocument[]
  totals: Record<string, Money>
  net: Money
}) {
  const group = documents.some(document => document.outlet_name != null)
  return <div className="reports-tax">
    <p className="staff-muted">For your accountant. This report is not a tax return.</p>
    {rows.length > 0 ? <>
      <h3>Totals</h3>
      <div className="reports-table" tabIndex={0} role="region" aria-label="Tax totals">
        <table>
          <thead><tr><th scope="col">Entry</th>{TOTAL_COLUMNS.map(([key, label]) => <th scope="col" key={key}>{label}</th>)}</tr></thead>
          <tbody>
            {([['Bills', totals.BILL], ['Credit notes', totals.CREDIT_NOTE], ['Net', net]] as const).map(([label, values]) =>
              <tr key={label}><th scope="row">{label}</th>{TOTAL_COLUMNS.map(([key]) => <td key={key}>{rupees(values[key])}</td>)}</tr>)}
          </tbody>
        </table>
      </div>
      <h3>Breakdown by rate and SAC</h3>
      <div className="reports-table" tabIndex={0} role="region" aria-label="Tax breakdown">
        <table>
          <thead><tr><th scope="col">Entry</th><th scope="col">Rate</th><th scope="col">SAC</th>
            {TAX_COLUMNS.map(([key, label]) => <th scope="col" key={key}>{label}</th>)}</tr></thead>
          <tbody>{rows.map(row => {
            const registered = row.registration_type === 'REGULAR'
            return <tr key={`${row.kind}:${row.registration_type}:${row.rate_bp}:${row.hsn_sac}`}>
              <th scope="row">{row.kind === 'BILL' ? 'Bills' : 'Credit notes'}</th>
              <td>{registered ? percent(Number(row.rate_bp)) : REGISTRATION[String(row.registration_type)]}</td>
              <td>{row.hsn_sac || '—'}</td>
              {TAX_COLUMNS.map(([key]) => <td key={key}>{registered || key === 'taxable_paise' ? rupees(Number(row[key])) : '—'}</td>)}
            </tr>
          })}</tbody>
        </table>
      </div>
    </> : <p className="staff-muted">No taxable documents in this period.</p>}
    {documents.length > 0 && <>
      <h3>Document numbers</h3>
      <div className="reports-table" tabIndex={0} role="region" aria-label="Document numbers">
        <table>
          <thead><tr>{['Document', ...(group ? ['Outlet'] : []), 'First number', 'Last number', 'Issued', 'Cancelled'].map(label =>
            <th key={label} scope="col">{label}</th>)}</tr></thead>
          <tbody>{documents.map((row, index) => <tr key={`${row.document_type}:${row.first_number}:${index}`}>
            <th scope="row">{row.document_type === 'CREDIT_NOTE' ? 'Credit note' : DOCUMENT_TITLE[row.document_type as keyof typeof DOCUMENT_TITLE]}</th>
            {group && <td>{row.outlet_name}</td>}
            <td>{row.first_number}</td><td>{row.last_number}</td><td>{row.issued}</td><td>{row.cancelled}</td>
          </tr>)}</tbody>
        </table>
      </div>
    </>}
  </div>
}
