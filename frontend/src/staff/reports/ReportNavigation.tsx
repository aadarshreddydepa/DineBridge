import { REPORT_MODULES, reportPath, type ReportName } from './modules'

export default function ReportNavigation({ name, onNavigate, compact = false, query = '' }: {
  name: ReportName
  onNavigate: (name: ReportName) => void
  compact?: boolean
  query?: string
}) {
  return <nav id="report-submodules" className={compact ? 'report-subnav compact' : 'report-subnav'} aria-label="Report submodules">
    {REPORT_MODULES.map(module =>
      <a key={module.id} href={reportPath(module.id) + query} aria-current={name === module.id ? 'page' : undefined}
        onClick={event => {
          if (event.button || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return
          event.preventDefault()
          onNavigate(module.id)
        }}>{module.label}</a>)}
  </nav>
}
