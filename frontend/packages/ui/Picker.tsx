import { useId, useLayoutEffect, useRef, useState, type ComponentProps, type ReactNode } from 'react'
import { createPortal } from 'react-dom'
import { Check, ChevronDown, X } from 'lucide-react'
import './picker.css'

type Props = Pick<ComponentProps<'select'>, 'children' | 'value' | 'onChange' | 'disabled' | 'required' | 'name' | 'className' | 'aria-label'> & {
  icon?: ReactNode
  heading?: string
}

// Keep the form's real options, validation and FormData behind a single themed control.
export default function Picker({ className = '', icon, heading, 'aria-label': label, children,
  value, onChange, disabled, required, name, ...attributes }: Props) {
  const source = useRef<HTMLSelectElement>(null)
  const trigger = useRef<HTMLButtonElement>(null)
  const dialog = useRef<HTMLDialogElement>(null)
  const id = useId()
  const [title, setTitle] = useState('')
  const [options, setOptions] = useState<Array<Pick<HTMLOptionElement, 'label' | 'value' | 'disabled' | 'selected'>>>([])
  const [invalid, setInvalid] = useState(false)
  const [choice, setChoice] = useState({ label: '', value: '' })

  useLayoutEffect(() => {
    const field = source.current!
    const text = field.selectedOptions[0]?.label ?? ''
    if (text !== choice.label || field.value !== choice.value) setChoice({ label: text, value: field.value })
    if (field.validity.valid && invalid) setInvalid(false)
    if (disabled && dialog.current?.open) dialog.current.close()
  })

  function open() {
    setOptions(Array.from(source.current!.options, ({ label, value, disabled, selected }) =>
      ({ label, value, disabled, selected })))
    const caption = trigger.current?.labels?.[0]?.cloneNode(true) as HTMLElement | undefined
    caption?.querySelectorAll('button,select,small,[aria-hidden]').forEach(node => node.remove())
    setTitle(heading || label || caption?.textContent?.trim() || 'Choose an option')
  }

  useLayoutEffect(() => {
    if (!title) return
    const sheet = dialog.current!
    sheet.showModal()
    const selected = sheet.querySelector<HTMLButtonElement>('[aria-selected=true]:enabled')
    const target = selected ?? sheet.querySelector<HTMLButtonElement>('[role=option]:enabled')
    target?.focus()
    target?.scrollIntoView({ block: 'nearest' })
  }, [title])

  function choose(next: string) {
    const field = source.current!
    dialog.current?.close()
    if (field.disabled || next === field.value || !Array.from(field.options).some(o => o.value === next && !o.disabled)) return
    field.value = next
    field.dispatchEvent(new Event('change', { bubbles: true }))
  }

  return <>
    <button {...attributes} ref={trigger} type="button" role="combobox" className={`db-picker ${className}`}
      aria-label={label} aria-haspopup="dialog" aria-expanded={!!title} aria-controls={title ? id : undefined}
      data-value={choice.value} aria-required={required} aria-invalid={invalid} disabled={disabled}
      onClick={open} onKeyDown={event => {
        if (event.key === 'ArrowDown' || event.key === 'ArrowUp') { event.preventDefault(); open() }
      }}>
      {icon}<span>{choice.label || 'Choose an option'}</span><ChevronDown size={17} aria-hidden />
    </button>
    <select ref={source} hidden style={{display:'none'}} aria-hidden="true" tabIndex={-1}
      value={value} name={name} disabled={disabled} required={required} onChange={onChange}
      onInvalid={event => { event.preventDefault(); setInvalid(true); trigger.current?.focus() }}>
      {children}
    </select>
    {invalid && <small role="alert" className="staff-field-error">Choose an option.</small>}
    {title && createPortal(<dialog id={id} ref={dialog} className="db-picker-sheet" aria-label={title}
      onCancel={event => event.stopPropagation()} onClose={event => { event.stopPropagation(); setTitle('') }}
      onClick={event => { event.stopPropagation(); if (event.target === event.currentTarget) dialog.current?.close() }}
      onKeyDown={event => event.stopPropagation()}>
      <div>
        <header><strong>{title}</strong>
          <button type="button" aria-label="Close options" onClick={() => dialog.current?.close()}><X size={20} /></button>
        </header>
        <div className="db-choices" role="listbox" aria-label={title} onKeyDown={event => {
          const buttons = Array.from(event.currentTarget.querySelectorAll<HTMLButtonElement>('button:enabled'))
          if (!buttons.length) return
          const index = buttons.indexOf(document.activeElement as HTMLButtonElement)
          const next = { ArrowDown: index + 1, ArrowUp: index - 1, Home: 0, End: buttons.length - 1 }[event.key]
          if (next === undefined) return
          event.preventDefault()
          buttons[(next + buttons.length) % buttons.length].focus()
        }}>
          {options.map((option, index) =>
            <button type="button" role="option" key={index} disabled={option.disabled} data-value={option.value}
              aria-selected={option.selected} onClick={() => choose(option.value)}>
              {option.label}{option.selected && <Check size={18} aria-hidden />}
            </button>)}
        </div>
      </div>
    </dialog>, document.body)}
  </>
}
