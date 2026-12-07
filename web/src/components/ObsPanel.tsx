import { useEffect, useState } from 'react'
import { api } from '../api'
import type { ConnectorStatus, ObsState } from '../types'
import { SecretField } from './SecretField'

/** Connection status, password and setup steps for the OBS settings section and wizard step. */
export function ObsPanel({ status, obs }: { status?: ConnectorStatus; obs: ObsState }) {
  const [error, setError] = useState<string | null>(null)
  const [url, setUrl] = useState<string | null>(null)

  useEffect(() => {
    api<{ url: string }>('/api/obs').then((r) => setUrl(r.url), () => undefined)
  }, [status?.state])

  const retry = async () => {
    setError(null)
    try {
      await api('/api/obs/reconnect', { method: 'POST' })
    } catch (e) {
      setError((e as Error).message)
    }
  }

  return (
    <>
      <div className="subpanel">
        <h3>Connection</h3>
        <div className="status-line">
          <span className={`dot dot-${status?.state ?? 'disabled'}`} aria-hidden />
          <span>{status?.detail ?? 'Not connected'}</span>
          <span className="spacer" />
          <button type="button" className="btn btn-small" onClick={() => void retry()}>
            {obs.connected ? 'Reconnect' : 'Try now'}
          </button>
        </div>
        {url && <p className="muted small">Address: <code>{url}</code></p>}
        {error && <p className="error small">{error}</p>}
        <p className="field-title">WebSocket server password</p>
        <p className="field-desc">From OBS: Tools, WebSocket Server Settings, Show Connect Info.</p>
        <SecretField name="obs_password" label="Password" />
      </div>

      {obs.connected && obs.inputs.length > 0 && (
        <div className="subpanel">
          <h3>Audio sources in OBS</h3>
          <p className="muted small">
            Use one of these names for the microphone source above.
            {obs.mic?.found && <> The dashboard is using <strong>{obs.mic.name}</strong>.</>}
          </p>
          <ul className="action-list">
            {obs.inputs.map((i) => (
              <li key={i.name}>
                {i.name}
                {i.muted && <span className="muted"> · muted</span>}
              </li>
            ))}
          </ul>
        </div>
      )}

      <div className="subpanel">
        <h3>Set up OBS</h3>
        <ol className="steps">
          <li>OBS Studio 28 or newer includes obs-websocket 5. Open OBS, then Tools, WebSocket Server Settings.</li>
          <li>Turn on Enable WebSocket server. Keep the port at 4455 unless you changed the port above.</li>
          <li>
            Turn on Enable Authentication and set a password. Click Show Connect Info to copy it, then save it in
            the password field above.
          </li>
          <li>
            Stream Hub connects on its own whenever OBS is open. To use Save replay, turn on the replay buffer in
            OBS (Settings, Output, Replay Buffer) and start it.
          </li>
        </ol>
      </div>
    </>
  )
}
