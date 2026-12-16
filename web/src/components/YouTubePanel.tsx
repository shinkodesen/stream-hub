import { useEffect, useRef, useState } from 'react'
import { api } from '../api'
import { formatDateTime } from '../format'
import type { ConnectorStatus, YouTubeAuthStatus, YouTubeInfo, YouTubeQuota } from '../types'
import { CopyRow } from './AccountsPanel'
import { SecretField } from './SecretField'

const LOCAL_HOSTS = ['localhost', '127.0.0.1', '[::1]']

/** Today's YouTube quota use as a bar. */
export function QuotaBar({ quota }: { quota: YouTubeQuota }) {
  const pct = Math.min(100, Math.round((quota.used / Math.max(1, quota.budget)) * 100))
  return (
    <div className="quota">
      <div className="quota-head">
        <span>
          YouTube quota today: <strong>{quota.used.toLocaleString()}</strong> of {quota.budget.toLocaleString()} units
        </span>
        <span className="muted small">resets {formatDateTime(quota.resets_at)}</span>
      </div>
      <div
        className={`quota-bar quota-${quota.state}`}
        role="progressbar"
        aria-valuemin={0}
        aria-valuemax={quota.budget}
        aria-valuenow={quota.used}
        aria-label="YouTube quota used today"
      >
        <span style={{ width: `${pct}%` }} />
      </div>
      {quota.state === 'warn' && (
        <p className="warn small">Past the warning level, so Stream Hub checks chat half as often.</p>
      )}
      {quota.state === 'exhausted' && (
        <p className="error small">
          Today's budget is used up. Stream Hub won't call YouTube again until the quota resets at midnight Pacific time.
        </p>
      )}
    </div>
  )
}

/** Quota and cost summary for the Platforms settings page. */
export function YouTubeQuotaPanel() {
  const [info, setInfo] = useState<YouTubeInfo | null>(null)
  useEffect(() => {
    api<YouTubeInfo>('/api/youtube/status').then(setInfo, () => setInfo(null))
  }, [])
  if (!info) return null
  const perChat = Math.round((3600 / info.chat_interval_seconds) * 5)
  return (
    <div className="subpanel">
      <h3>YouTube quota</h3>
      <QuotaBar quota={info.quota} />
      <p className="muted small">
        While live, each chat costs about {perChat.toLocaleString()} units an hour at the current chat setting, plus about 24
        units an hour for broadcast and subscriber checks. A vertical broadcast's chat costs the same again. While you're not
        live, only the broadcast check runs.
      </p>
    </div>
  )
}

/** Google Cloud setup and YouTube sign-in. `then` is where Google returns to afterwards. */
export function YouTubePanel({ status, then = 'settings' }: { status?: ConnectorStatus; then?: 'settings' | 'wizard' }) {
  const [auth, setAuth] = useState<YouTubeAuthStatus | null>(null)
  const [clientId, setClientId] = useState('')
  const [savedId, setSavedId] = useState('')
  const [secretKey, setSecretKey] = useState(0)
  const [notice, setNotice] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const fileRef = useRef<HTMLInputElement>(null)
  const local = LOCAL_HOSTS.includes(location.hostname)

  const load = async () => {
    const [a, s] = await Promise.all([
      api<YouTubeAuthStatus>('/api/youtube/auth'),
      api<{ values: { youtube_client_id: string } }>('/api/settings/accounts'),
    ])
    setAuth(a)
    setClientId(s.values.youtube_client_id)
    setSavedId(s.values.youtube_client_id)
  }

  useEffect(() => {
    load().catch((e: Error) => setError(e.message))
  }, [])

  if (!auth) return error ? <p className="error">{error}</p> : <p className="muted">Loading…</p>

  const run = async (fn: () => Promise<void>, done: string) => {
    setError(null)
    setNotice(null)
    try {
      await fn()
      setNotice(done)
    } catch (e) {
      setError((e as Error).message)
    }
  }

  const saveClientId = () =>
    run(async () => {
      await api('/api/settings/accounts', { method: 'PUT', body: { youtube_client_id: clientId.trim() } })
      await load()
    }, 'Client ID saved')

  const uploadJson = (file: File) =>
    run(async () => {
      let data: unknown
      try {
        data = JSON.parse(await file.text())
      } catch {
        throw new Error("That file isn't JSON. Download the client file from Google Cloud again.")
      }
      setAuth(await api<YouTubeAuthStatus>('/api/youtube/client-json', { body: data }))
      await load()
      setSecretKey((k) => k + 1)
    }, 'Client ID and secret saved from the file')

  const disconnect = async () => {
    if (!confirm('Disconnect YouTube? Chat and events stop until you connect again.')) return
    setAuth(await api<YouTubeAuthStatus>('/api/youtube/disconnect', { method: 'POST' }))
  }

  return (
    <div className="subpanel">
      <h3>YouTube</h3>
      {auth.connected ? (
        <>
          <div className="status-line">
            <span className={`dot dot-${status?.state ?? 'connected'}`} aria-hidden />
            <span>
              Connected to <strong>{auth.channel_title}</strong>
            </span>
            <span className="spacer" />
            {local && (
              <button type="button" className="btn btn-small btn-ghost" onClick={() => void disconnect()}>
                Disconnect
              </button>
            )}
          </div>
          {status?.detail && <p className="muted small">{status.detail}</p>}
        </>
      ) : (
        <p className="muted small">
          Stream Hub uses your own Google Cloud project, so YouTube's daily quota is yours alone. Setup takes about five
          minutes and is free.
        </p>
      )}
      {auth.error && <p className="warn small">{auth.error}</p>}

      <ol className="steps">
        <li>
          In the{' '}
          <a href="https://console.cloud.google.com/projectcreate" target="_blank" rel="noreferrer">
            Google Cloud console
          </a>
          , create a project (any name).
        </li>
        <li>
          Enable the{' '}
          <a
            href="https://console.cloud.google.com/apis/library/youtube.googleapis.com"
            target="_blank"
            rel="noreferrer"
          >
            YouTube Data API v3
          </a>{' '}
          for that project.
        </li>
        <li>
          Set up the{' '}
          <a href="https://console.cloud.google.com/auth/overview" target="_blank" rel="noreferrer">
            OAuth consent screen
          </a>
          : choose External, fill in the app name and your email, and add yourself as a test user if asked.
          <p className="warn small">
            Then go to Audience and click <strong>Publish app</strong> so the status is <strong>In production</strong>. In
            Testing mode Google signs you out after 7 days. You don't need Google's verification for personal use; you'll
            click past an "unverified app" screen once when connecting.
          </p>
        </li>
        <li>
          Under{' '}
          <a href="https://console.cloud.google.com/auth/clients" target="_blank" rel="noreferrer">
            Clients
          </a>
          , create an OAuth client with the application type <strong>Desktop app</strong>. Desktop clients need no redirect
          URL; Stream Hub signs in through this one:
          <CopyRow text={auth.redirect_uri} />
        </li>
        <li>
          Download the client's JSON file and choose it here, or copy the client ID and secret in by hand.
          <div className="button-row">
            <button type="button" className="btn btn-small" onClick={() => fileRef.current?.click()} disabled={!local}>
              Choose client JSON file
            </button>
            <input
              ref={fileRef}
              type="file"
              accept="application/json,.json"
              hidden
              onChange={(e) => {
                const f = e.target.files?.[0]
                if (f) void uploadJson(f)
                e.target.value = ''
              }}
            />
          </div>
          <label htmlFor="youtube-client-id">Client ID:</label>
          <form
            className="secret-field"
            onSubmit={(e) => {
              e.preventDefault()
              void saveClientId()
            }}
          >
            <input
              id="youtube-client-id"
              type="text"
              autoComplete="off"
              value={clientId}
              onChange={(e) => setClientId(e.target.value)}
              placeholder="…apps.googleusercontent.com"
            />
            <button type="submit" className="btn btn-small" disabled={clientId.trim() === savedId}>
              Save
            </button>
          </form>
          <SecretField key={secretKey} name="youtube_client_secret" label="Client secret" onChange={() => void load()} />
        </li>
        <li>
          {local ? (
            <>
              <a
                className={`btn connect-youtube${auth.configured ? '' : ' disabled'}`}
                href={auth.configured ? `/auth/youtube/start?then=${then}` : undefined}
                aria-disabled={!auth.configured}
              >
                {auth.connected ? 'Connect again' : 'Connect YouTube'}
              </a>
              <p className="muted small">
                Pick the Google account or brand account that owns your channel, and allow Stream Hub to view your YouTube
                account. It only reads; replies still go through Streamer.bot.
              </p>
            </>
          ) : (
            location.hostname.endsWith('.localhost') ? (
              <p className="muted small">
                Google only returns to <a href={`http://localhost:${location.port}/${location.hash}`}>localhost</a>, so connect from there.
              </p>
            ) : (
              <p className="muted small">Connect from the streaming PC. Google only returns to this PC's address.</p>
            )
          )}
        </li>
      </ol>
      {notice && <p className="notice small">{notice}</p>}
      {error && <p className="error small">{error}</p>}
    </div>
  )
}
