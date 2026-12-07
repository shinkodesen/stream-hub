import { useEffect, useState } from 'react'
import { api } from './api'
import { NotificationBell } from './components/NotificationBell'
import { Dashboard } from './pages/Dashboard'
import { Settings } from './pages/Settings'
import { Timeline } from './pages/Timeline'
import { Wizard } from './pages/Wizard'
import { useHub } from './useHub'

const ROUTES = ['dashboard', 'timeline', 'settings', 'wizard'] as const
type Route = (typeof ROUTES)[number]
const NAV: { route: Route; label: string }[] = [
  { route: 'dashboard', label: 'Dashboard' },
  { route: 'timeline', label: 'Timeline' },
  { route: 'settings', label: 'Settings' },
]

function parseHash(): Route {
  const r = location.hash.replace(/^#\/?/, '') as Route
  return ROUTES.includes(r) ? r : 'dashboard'
}

function useRoute(): [Route, (r: Route) => void] {
  const [route, setRoute] = useState<Route>(parseHash)
  useEffect(() => {
    const onHash = () => setRoute(parseHash())
    window.addEventListener('hashchange', onHash)
    return () => window.removeEventListener('hashchange', onHash)
  }, [])
  return [route, (r: Route) => (location.hash = `#/${r}`)]
}

function RestartBanner({ fields, connected }: { fields: string[]; connected: boolean }) {
  const [restarting, setRestarting] = useState(false)
  useEffect(() => {
    if (connected) setRestarting(false)
  }, [connected])
  if (fields.length === 0 && !restarting) return null
  return (
    <div className="banner banner-warn" role="status">
      {restarting ? (
        <span>Restarting… If you changed the port, open the new address.</span>
      ) : (
        <>
          <span>Restart Stream Hub to apply: {fields.map((f) => f.split('.')[1]).join(', ')}</span>
          <button
            className="btn btn-small"
            onClick={async () => {
              setRestarting(true)
              await api('/api/restart', { method: 'POST' }).catch(() => setRestarting(false))
            }}
          >
            Restart now
          </button>
        </>
      )}
    </div>
  )
}

export default function App() {
  const hub = useHub()
  const [route, go] = useRoute()

  // Send first-time users to the wizard once, on load.
  useEffect(() => {
    if (hub.ready && !hub.wizardCompleted && route !== 'wizard') go('wizard')
  }, [hub.ready, hub.wizardCompleted])

  return (
    <div className="app">
      <header className="topbar">
        <span className="brand">Stream Hub</span>
        <nav className="topnav">
          {NAV.map((n) => (
            <a key={n.route} href={`#/${n.route}`} className={route === n.route ? 'active' : undefined}>
              {n.label}
            </a>
          ))}
        </nav>
        <span className="spacer" />
        <NotificationBell hub={hub} />
        <span className={`conn ${hub.connected ? 'conn-on' : 'conn-off'}`}>
          <span className={`dot ${hub.connected ? 'dot-connected' : 'dot-error'}`} aria-hidden />
          {hub.connected ? 'Connected' : hub.ready ? 'Reconnecting…' : 'Connecting…'}
        </span>
      </header>
      <RestartBanner fields={hub.restartRequired} connected={hub.connected} />
      <main className="main">
        {route === 'dashboard' && <Dashboard hub={hub} />}
        {route === 'timeline' && <Timeline />}
        {route === 'settings' && <Settings restartRequired={hub.restartRequired} statuses={hub.status} onRunWizard={() => go('wizard')} obs={hub.obs} />}
        {route === 'wizard' && <Wizard hub={hub} onDone={() => go('dashboard')} />}
      </main>
      {hub.version && <footer className="footer">Stream Hub {hub.version}</footer>}
    </div>
  )
}
