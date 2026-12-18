import { lazy } from 'react'
import { mount } from '@dinebridge/ui/mount'

const GuestApp = lazy(() => import('./App'))
mount(<GuestApp />)
