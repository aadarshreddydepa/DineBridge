import React from 'react'
import ReactDOM from 'react-dom/client'
import App from './App'
import StaffApp from './StaffApp'
import StaffSetup from './StaffSetup'
import './styles.css'

const path = window.location.pathname
const screen = path.startsWith('/staff/setup') ? <StaffSetup /> : path.startsWith('/staff') ? <StaffApp /> : <App />

ReactDOM.createRoot(document.getElementById('root')!).render(<React.StrictMode>{screen}</React.StrictMode>)
