import { initializeTheme } from '@dinebridge/ui/ThemeToggle'
import { lazy } from 'react'
import { mount } from '@dinebridge/ui/mount'

const GuestApp = lazy(() => import('./App'))
initializeTheme('guest')
mount(<GuestApp />)
