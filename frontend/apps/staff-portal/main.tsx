import { lazy } from 'react'
import { mount } from '@dinebridge/ui/mount'
import './staff-design.css'

const StaffApp = lazy(() => import('./StaffApp'))
const StaffSetup = lazy(() => import('./StaffSetup'))
mount(window.location.pathname.startsWith('/staff/setup') ? <StaffSetup /> : <StaffApp />)
