import { useEffect, useState } from 'react'
import { api } from '../api'
import type { ConnectorStatus, StreamerbotInfo } from '../types'
import { SecretField } from './SecretField'

export function StreamerbotPanel({ status }: { status?: ConnectorStatus }) {
  const [info, setInfo] = useState<StreamerbotInfo | null>(null)
  const [error, setError] = useState<string | null>(null)

  const load = () => api<StreamerbotInfo>('/api/streamerbot').then(setInfo, (e: Error) => setError(e.message))
  useEffect(() => {
    void load()
  }, [status?.state, status?.detail])

  const refresh = async () => {
    setError(null)
    try {
      setInfo(await api<StreamerbotInfo>('/api/streamerbot/refresh', { method: 'POST' }))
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
          <button type="button" className="btn btn-small" onClick={() => void refresh()}>
            {info?.connected ? 'Reload actions' : 'Try again'}
          </button>
        </div>
        {info && <p className="muted small">Address: <code>{info.url}</code></p>}
        {error && <p className="error small">{error}</p>}
        <p className="field-title">WebSocket server password</p>
        <p className="field-desc">Only if you turned on authentication for Streamer.bot's WebSocket server.</p>
        <SecretField name="streamerbot_password" label="Password" />
      </div>

      <div className="subpanel">
        <h3>Set up Streamer.bot</h3>
        <ol className="steps">
          <li>
            In Streamer.bot, open Servers/Clients, then WebSocket Server. Turn on Auto Start, click Start Server, and
            check the address and port match the settings above.
          </li>
          <li>
            Create an action named <code>{info?.send_action ?? 'Hub: Send Chat'}</code>
            {info?.send_action_found ? <span className="badge-ok"> ✓ found</span> : info?.connected ? <span className="warn"> (not found yet)</span> : null}.
            Stream Hub runs it for each reply with two arguments: <code>%message%</code> and <code>%platform%</code>{' '}
            (<code>twitch</code> or <code>youtube</code>).
          </li>
          <li>
            Add a sub-action that sends a Twitch chat message with the text <code>%message%</code>, set to send as
            the bot account. To reply on YouTube too, add a YouTube send-message sub-action, and an If/Else on{' '}
            <code>%platform%</code> so each reply goes to the right place.
          </li>
          <li>Click Reload actions above, then send a test reply from the dashboard.</li>
        </ol>
        {info?.connected && info.actions.length > 0 && (
          <details>
            <summary className="small">Actions in Streamer.bot ({info.actions.length})</summary>
            <ul className="action-list">
              {info.actions.map((a) => (
                <li key={a.id}>
                  {a.name}
                  {a.group && <span className="muted"> · {a.group}</span>}
                  {!a.enabled && <span className="warn"> · off</span>}
                </li>
              ))}
            </ul>
          </details>
        )}
      </div>
    </>
  )
}
