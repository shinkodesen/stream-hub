import { useEffect, useState } from 'react'
import { api } from '../api'
import type { ConnectorStatus, TouchPortalInfo } from '../types'

const REST_EXAMPLES: { method: string; path: string; body: string; does: string }[] = [
  { method: 'POST', path: '/api/obs/scene', body: '{"scene": "Game"}', does: 'Switch scene' },
  { method: 'POST', path: '/api/obs/mute', body: '', does: 'Toggle the mic (no body)' },
  { method: 'POST', path: '/api/chat/send', body: '{"message": "brb", "target": "live"}', does: 'Send chat as the bot' },
  { method: 'POST', path: '/api/streamerbot/action', body: '{"action": "Shoutout"}', does: 'Run a Streamer.bot action' },
  { method: 'POST', path: '/api/markers', body: '{"label": "Big play"}', does: 'Mark a timestamp' },
]

/** Status, plugin download and install steps for the Touch Portal settings section and wizard step. */
export function TouchPortalPanel({ status }: { status?: ConnectorStatus }) {
  const [info, setInfo] = useState<TouchPortalInfo | null>(null)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    api<TouchPortalInfo>('/api/touchportal').then(setInfo, (e: Error) => setError(e.message))
  }, [status?.state, status?.detail])

  const reconnect = async () => {
    setError(null)
    try {
      await api('/api/touchportal/reconnect', { method: 'POST' })
    } catch (e) {
      setError((e as Error).message)
    }
  }

  const outdated =
    info?.installed_plugin_version != null && info.installed_plugin_version < info.plugin_version

  return (
    <>
      <div className="subpanel">
        <h3>Connection</h3>
        <div className="status-line">
          <span className={`dot dot-${status?.state ?? 'disabled'}`} aria-hidden />
          <span>{status?.detail ?? 'Not connected'}</span>
          <span className="spacer" />
          {status?.state !== 'disabled' || info?.paused ? (
            <button type="button" className="btn btn-small" onClick={() => void reconnect()}>
              {info?.connected ? 'Reconnect' : 'Try now'}
            </button>
          ) : null}
        </div>
        {info && (
          <p className="muted small">
            Touch Portal's plugin port: <code>{info.address}</code>
            {info.touchportal_version && <> · Touch Portal {info.touchportal_version} (plugin API {info.touchportal_api})</>}
          </p>
        )}
        {outdated && <p className="warn small">The installed plugin is older than this version of Stream Hub. Import the new .tpp below.</p>}
        {error && <p className="error small">{error}</p>}
      </div>

      <div className="subpanel">
        <h3>Install the plugin</h3>
        <div className="button-row">
          <a className="btn btn-primary btn-small" href="/api/touchportal/plugin.tpp" download="StreamHub.tpp">
            Download StreamHub.tpp
          </a>
        </div>
        <ol className="steps">
          <li>Download the plugin above. It's small and the same for everyone; it holds no passwords.</li>
          <li>
            In Touch Portal on this PC, click the wrench (settings) icon, then Import plug-in, and pick{' '}
            <code>StreamHub.tpp</code>. Touch Portal may ask whether to trust it: choose Trust Always. Restart Touch
            Portal if it asks you to.
          </li>
          <li>
            Turn on <strong>Connect to Touch Portal</strong> above and save. Stream Hub connects to Touch Portal by
            itself and keeps trying while Touch Portal is closed, so there's nothing for Touch Portal to start.
          </li>
          <li>
            Edit a button in Touch Portal and look for the <strong>Stream Hub</strong> category: actions to switch
            scenes, mute the mic, start or stop the stream and recording, save the replay, send chat, run a
            Streamer.bot action and mark a timestamp. Its states (last follower, live, scene, mic and more) and
            events (raid, gift bomb, Super Chat, going live or offline) are there too.
          </li>
          <li>
            The scene, source, audio and Streamer.bot action dropdowns fill in once Stream Hub is connected to OBS,
            Streamer.bot and Touch Portal.
          </li>
        </ol>
        <p className="muted small">
          Needs Touch Portal 4 or newer (plugin API {info?.api_version ?? 10}). After updating Stream Hub, import
          the plugin again if this page says it's out of date.
        </p>
      </div>

      <div className="subpanel">
        <h3>Without the plugin: HTTP actions</h3>
        <p className="muted small">
          Touch Portal's HTTP Get/Post action can call Stream Hub directly on{' '}
          <code>http://127.0.0.1:{window.location.port || '3000'}</code>, with the content type{' '}
          <code>application/json</code>. These only work one way: no states or events.
        </p>
        <ul className="action-list">
          {REST_EXAMPLES.map((r) => (
            <li key={r.path}>
              <code>
                {r.method} {r.path}
              </code>
              {r.body && <> <code>{r.body}</code></>} <span className="muted">· {r.does}</span>
            </li>
          ))}
        </ul>
        <p className="muted small">The full list is at <a href="/api/docs">/api/docs</a>.</p>
      </div>
    </>
  )
}
