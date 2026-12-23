import { Circle, CircleCheck } from 'lucide-react'
import { useId } from 'react'
import { passwordChecks } from './passwordRules'

export default function NewPassword({ value, onChange, checks }: {
  value: string
  onChange: (value: string) => void
  checks: ReturnType<typeof passwordChecks>
}) {
  const id = useId()
  return <div className="new-password">
    <label>New password<input type="password" autoComplete="new-password" required
      aria-describedby={id} value={value} onChange={event => onChange(event.target.value)} /></label>
    <ul id={id} className="password-checks" aria-label="Password requirements" aria-live="polite">
      {checks.map(({ label, met }) => {
        const Icon = met ? CircleCheck : Circle
        return <li key={label} className={met ? 'met' : undefined}>
          <Icon size={15} aria-hidden="true" /><span className="password-status">{met ? 'Met' : 'Required'} </span>{label}
        </li>
      })}
    </ul>
  </div>
}
