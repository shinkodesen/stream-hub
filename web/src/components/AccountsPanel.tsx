import { useEffect, useState } from 'react'
import { api } from '../api'
import type { ConnectorStatus, TwitchAuthStatus } from '../types'
import { SecretField } from './SecretField'

const LOCAL_HOSTS = ['localhost', '127.0.0.1', '[::1]']

export function CopyRow({ text }: { text: string }) {
  const [copied, setCopied] = useState(false)
  return (
    <div className="copy-row">
      <code>{text}</code>
      <button
        type="button"
        className="btn btn-small"
        onClick={async () => {
          await navigator.clipboard.writeText(text)
          setCopied(true)
          setTimeout(() => setCopied(false), 1500)
        }}
      >
        {copied ? 'Copied' : 'Copy'}
      </button>
    </div>
  )
}

/** Twitch app setup and sign-in. `then` is where Twitch returns to afterwards. */
export function AccountsPanel({ status, then = 'settings' }: { status?: ConnectorStatus; then?: 'settings' | 'wizard' }) {
  const [auth, setAuth] = useState<TwitchAuthStatus | null>(null)
  const [clientId, setClientId] = useState('')
  const [savedId, setSavedId] = useState('')
  const [notice, setNotice] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const local = LOCAL_HOSTS.includes(location.hostname)

  const load = async () => {
    const [a, s] = await Promise.all([
      api<TwitchAuthStatus>('/api/twitch/auth'),
      api<{ values: { twitch_client_id: string } }>('/api/settings/accounts'),
    ])
    setAuth(a)
    setClientId(s.values.twitch_client_id)
    setSavedId(s.values.twitch_client_id)
  }

  useEffect(() => {
    load().catch((e: Error) => setError(e.message))
  }, [])

  if (!auth) return error ? <p className="error">{error}</p> : <p className="muted">Loading…</p>

  const saveClientId = async () => {
    setError(null)
    setNotice(null)
    try {
      await api('/api/settings/accounts', { method: 'PUT', body: { twitch_client_id: clientId.trim() } })
      await load()
      setNotice('Client ID saved')
    } catch (e) {
      setError((e as Error).message)
    }
  }

  const disconnect = async () => {
    if (!confirm('Disconnect Twitch? Chat and events stop until you connect again.')) return
    setAuth(await api<TwitchAuthStatus>('/api/twitch/disconnect', { method: 'POST' }))
  }

  return (
    <div className="subpanel">
      <h3>Twitch</h3>
      {auth.connected ? (
        <>
          <div className="status-line">
            <span className={`dot dot-${status?.state ?? 'connected'}`} aria-hidden />
            <span>
              Connected as <strong>{auth.display_name}</strong>
            </span>
            <span className="spacer" />
            {local && (
              <button type="button" className="btn btn-small btn-ghost" onClick={() => void disconnect()}>
                Disconnect
              </button>
            )}
          </div>
          {status?.detail && <p className="muted small">{status.detail}</p>}
          {auth.missing_scopes.length > 0 && (
            <p className="warn small">
              Missing permissions: {auth.missing_scopes.map((s) => s.label).join(', ')}. Connect again to grant them.
            </p>
          )}
        </>
      ) : (
        <p className="muted small">
          Stream Hub uses your own Twitch app, so nothing goes through anyone else's server. It takes about two minutes.
        </p>
      )}
      {auth.error && <p className="warn small">{auth.error}</p>}

      <ol className="steps">
        <li>
          Open the{' '}
          <a href="https://dev.twitch.tv/console/apps/create" target="_blank" rel="noreferrer">
            Twitch developer console
          </a>{' '}
          and register an application. Any name works. Set the category to Application Integration and the client
          type to Confidential. Add this OAuth redirect URL:
          <CopyRow text={auth.redirect_uri} />
        </li>
        <li>
          <label htmlFor="twitch-client-id">Copy the client ID here:</label>
          <form
            className="secret-field"
            onSubmit={(e) => {
              e.preventDefault()
              void saveClientId()
            }}
          >
            <input
              id="twitch-client-id"
              type="text"
              autoComplete="off"
              value={clientId}
              onChange={(e) => setClientId(e.target.value)}
              placeholder="Client ID"
            />
            <button type="submit" className="btn btn-small" disabled={clientId.trim() === savedId}>
              Save
            </button>
          </form>
        </li>
        <li>
          Click New Secret in the console and save the client secret here. It's stored in Windows Credential Manager.
          <SecretField name="twitch_client_secret" label="Client secret" onChange={() => void load()} />
        </li>
        <li>
          {local ? (
            <>
              <a
                className={`btn connect-twitch${auth.configured ? '' : ' disabled'}`}
                href={auth.configured ? `/auth/twitch/start?then=${then}` : undefined}
                aria-disabled={!auth.configured}
              >
                {auth.connected ? 'Connect again' : 'Connect Twitch'}
              </a>
              <p className="muted small">
                Sign in as your broadcaster account (not the bot). Stream Hub asks to read{' '}
                {auth.scopes.map((s) => s.label.toLowerCase()).join(', ')}.
              </p>
            </>
          ) : (
            location.hostname.endsWith('.localhost') ? (
              <p className="muted small">
                Twitch only returns to <a href={`http://localhost:${location.port}/${location.hash}`}>localhost</a>, so connect from there.
              </p>
            ) : (
              <p className="muted small">Connect from the streaming PC. Twitch only returns to this PC's address.</p>
            )
          )}
        </li>
      </ol>
      {notice && <p className="notice small">{notice}</p>}
      {error && <p className="error small">{error}</p>}
    </div>
  )
}
