import { initializeTheme } from '@dinebridge/ui/ThemeToggle'
import { mount } from '@dinebridge/ui/mount'
import '@dinebridge/workspace/workspace.css'
import AdminApp from './AdminApp'

initializeTheme('staff')
mount(<AdminApp />)
