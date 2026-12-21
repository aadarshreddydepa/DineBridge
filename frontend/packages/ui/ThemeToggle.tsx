import { Moon, Sun } from 'lucide-react'
import { useState } from 'react'
import './theme.css'

const root = document.documentElement
const key = () => 'dinebridge:theme:' + root.dataset.portal

export function initializeTheme(portal: 'guest' | 'staff') {
  root.dataset.portal = portal
  let theme = 'dark'
  try {
    if (localStorage.getItem(key()) === 'light') theme = 'light'
  } catch { /* Private browsing can restrict storage. */ }
  root.dataset.theme = theme
}

export default function ThemeToggle() {
  const [dark, setDark] = useState(root.dataset.theme === 'dark')
  const label = dark ? 'Use light mode' : 'Use dark mode'
  function toggle() {
    const next = dark ? 'light' : 'dark'
    root.dataset.theme = next
    setDark(!dark)
    try { localStorage.setItem(key(), next) } catch { /* Keep the change for this page. */ }
  }
  return <button className="theme-toggle" type="button" aria-label={label} title={label} onClick={toggle}>
    {dark ? <Sun size={18} /> : <Moon size={18} />}
  </button>
}
