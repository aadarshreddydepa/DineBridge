import React from 'react'
import ReactDOM from 'react-dom/client'
const App = React.lazy(() => import('./App'))
const StaffApp = React.lazy(() => import('./StaffApp'))
const StaffSetup = React.lazy(() => import('./StaffSetup'))
import './fonts.css'
import './styles.css'
import './staff-design.css'

const path = window.location.pathname
const screen = path.startsWith('/staff/setup') ? <StaffSetup /> : path.startsWith('/staff') ? <StaffApp /> : <App />

ReactDOM.createRoot(document.getElementById('root')!).render(<React.StrictMode><React.Suspense fallback={<div className="loading-screen" role="status">Loading DineBridge…</div>}>{screen}</React.Suspense></React.StrictMode>)
