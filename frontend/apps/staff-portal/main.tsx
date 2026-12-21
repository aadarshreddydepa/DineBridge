import { initializeTheme } from '@dinebridge/ui/ThemeToggle'
import { lazy } from 'react'
import { mount } from '@dinebridge/ui/mount'
import '@dinebridge/workspace/staff-design.css'

const StaffApp = lazy(() => import('./StaffApp'))
const StaffSetup = lazy(() => import('./StaffSetup'))
initializeTheme('staff')
mount(window.location.pathname.startsWith('/staff/setup') ? <StaffSetup /> : <StaffApp />)
