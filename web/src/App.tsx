import { useEffect, useState } from 'react'
import { api } from './api'
import { MicButton } from './components/MicButton'
import { MicIndicator } from './components/MicIndicator'
import { TpActions, TpMark, TpMixer, TpObs, TpScenes } from './components/TpViews'
import { NotificationBell } from './components/NotificationBell'
import { ChatPanel, Dashboard } from './pages/Dashboard'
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

/** Touch Portal web view pages, served by the hub at /tp/chat and /tp/mic. */
type TpView = 'chat' | 'mic' | 'scenes' | 'mixer' | 'obs' | 'mark' | 'actions'
function tpView(): TpView | null {
  const m = location.pathname.match(/^\/tp\/(chat|mic|scenes|mixer|obs|mark|actions)\/?$/)
  return m ? (m[1] as TpView) : null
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

type Layout = 'auto' | 'tablet' | 'desktop'
const LOCAL_HOSTS = new Set(['localhost', '127.0.0.1', '[::1]'])
const isLocalHost = (h: string) => LOCAL_HOSTS.has(h) || h.endsWith('.localhost')

/** Tablet layout: on by default when the dashboard is opened from another device over the LAN. */
function useTabletLayout(): [boolean, () => void] {
  const [layout, setLayout] = useState<Layout>(() => (localStorage.getItem('layout') as Layout | null) ?? 'auto')
  const tablet = layout === 'tablet' || (layout === 'auto' && !isLocalHost(location.hostname))
  const toggle = () => {
    const next: Layout = tablet ? 'desktop' : 'tablet'
    localStorage.setItem('layout', next)
    setLayout(next)
  }
  return [tablet, toggle]
}

export default function App() {
  const hub = useHub()
  const [route, go] = useRoute()
  const [tablet, toggleTablet] = useTabletLayout()
  const view = tpView()

  // Send first-time users to the wizard once, on load.
  useEffect(() => {
    if (hub.ready && !hub.wizardCompleted && route !== 'wizard' && !view) go('wizard')
  }, [hub.ready, hub.wizardCompleted])

  // Touch Portal web views: the view alone, with no top bar, nav or footer.
  // Options are query parameters, e.g. /tp/chat?hide=events&font=19.
  if (view === 'chat') return <ChatPanel hub={hub} params={new URLSearchParams(location.search)} />
  if (view === 'mic') return <MicButton obs={hub.obs} connected={hub.connected} />
  if (view === 'scenes') return <TpScenes obs={hub.obs} connected={hub.connected} params={new URLSearchParams(location.search)} />
  if (view === 'mixer') return <TpMixer obs={hub.obs} connected={hub.connected} params={new URLSearchParams(location.search)} />
  if (view === 'obs') return <TpObs obs={hub.obs} connected={hub.connected} />
  if (view === 'mark') return <TpMark connected={hub.connected} />
  if (view === 'actions') return <TpActions connected={hub.connected} params={new URLSearchParams(location.search)} />

  return (
    <div className={`app${tablet ? ' tablet' : ''}`}>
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
        <MicIndicator obs={hub.obs} />
        <button
          type="button"
          className={`bell${tablet ? ' bell-on' : ''}`}
          aria-pressed={tablet}
          aria-label="Tablet layout"
          title={tablet ? 'Tablet layout: bigger buttons, no test tools. Click for the desktop layout.' : 'Switch to the tablet layout: bigger buttons for touch screens'}
          onClick={toggleTablet}
        >
          <span aria-hidden>📱</span>
        </button>
        <NotificationBell hub={hub} />
        <span className={`conn ${hub.connected ? 'conn-on' : 'conn-off'}`}>
          <span className={`dot ${hub.connected ? 'dot-connected' : 'dot-error'}`} aria-hidden />
          {hub.connected ? 'Connected' : hub.ready ? 'Reconnecting…' : 'Connecting…'}
        </span>
      </header>
      <RestartBanner fields={hub.restartRequired} connected={hub.connected} />
      <main className="main">
        {route === 'dashboard' && <Dashboard hub={hub} tablet={tablet} />}
        {route === 'timeline' && <Timeline />}
        {route === 'settings' && <Settings restartRequired={hub.restartRequired} statuses={hub.status} onRunWizard={() => go('wizard')} obs={hub.obs} />}
        {route === 'wizard' && <Wizard hub={hub} onDone={() => go('dashboard')} />}
      </main>
      {hub.version && !tablet && <footer className="footer">Stream Hub {hub.version}</footer>}
    </div>
  )
}
