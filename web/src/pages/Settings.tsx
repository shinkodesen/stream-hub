import { useCallback, useEffect, useRef, useState } from 'react'
import { ApiError, api } from '../api'
import { AccountsPanel } from '../components/AccountsPanel'
import { AutomationsPanel } from '../components/AutomationsPanel'
import { DeckPanel } from '../components/DeckPanel'
import { FieldInput } from '../components/FieldInput'
import { ObsPanel } from '../components/ObsPanel'
import { StreamerbotPanel } from '../components/StreamerbotPanel'
import { TranscriptionSetup } from '../components/TranscriptionSetup'
import { YouTubePanel, YouTubeQuotaPanel } from '../components/YouTubePanel'
import { TouchPortalPanel } from '../components/TouchPortalPanel'
import { formatBytes, formatDateTime } from '../format'
import type { ApplyMode, ConnectorStatus, ObsState, SectionDesc, SectionDetail, SettingValue } from '../types'
import { EMPTY_OBS } from '../types'

const APPLY_LABELS: Record<ApplyMode, string> = {
  live: 'Live',
  reconnect: 'Reconnects',
  restart: 'Restart required',
}

export function SectionForm({ sectionId, restartRequired }: { sectionId: string; restartRequired: string[] }) {
  const [detail, setDetail] = useState<SectionDetail | null>(null)
  const [draft, setDraft] = useState<Record<string, SettingValue>>({})
  const [errors, setErrors] = useState<Record<string, string>>({})
  const [notice, setNotice] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)

  const load = useCallback(async () => {
    const d = await api<SectionDetail>(`/api/settings/${sectionId}`)
    setDetail(d)
    setDraft(d.values)
    setErrors({})
  }, [sectionId])

  useEffect(() => {
    setNotice(null)
    load().catch((e: Error) => setNotice(e.message))
  }, [load])

  if (!detail) return <p className="muted">Loading…</p>
  // A section edited only by its own panel (Deck buttons) has no form to show.
  if (detail.fields.length === 0) return null

  const dirty = detail.fields.filter((f) => JSON.stringify(draft[f.name]) !== JSON.stringify(detail.values[f.name]))

  const save = async () => {
    setSaving(true)
    setNotice(null)
    try {
      const changes = Object.fromEntries(dirty.map((f) => [f.name, draft[f.name]]))
      const d = await api<SectionDetail>(`/api/settings/${sectionId}`, { method: 'PUT', body: changes })
      setDetail(d)
      setDraft(d.values)
      setErrors({})
      setNotice('Saved')
    } catch (e) {
      if (e instanceof ApiError && e.errors) setErrors(e.errors)
      else setNotice((e as Error).message)
    } finally {
      setSaving(false)
    }
  }

  const reset = async () => {
    if (!confirm(`Reset ${detail.title} to defaults?`)) return
    const d = await api<SectionDetail>(`/api/settings/${sectionId}/reset`, { method: 'POST' })
    setDetail(d)
    setDraft(d.values)
    setErrors({})
    setNotice('Reset to defaults')
  }

  return (
    <form
      className="settings-form"
      onSubmit={(e) => {
        e.preventDefault()
        void save()
      }}
    >
      {detail.fields.map((f) => {
        const pending = restartRequired.includes(`${sectionId}.${f.name}`)
        return (
          <div className="field" key={f.name}>
            <div className="field-head">
              <label htmlFor={`field-${f.name}`} className="field-title">
                {f.title}
              </label>
              <span className={`apply apply-${f.apply}`}>{APPLY_LABELS[f.apply]}</span>
              {pending && <span className="apply apply-pending">Pending restart</span>}
            </div>
            {f.description && <p className="field-desc">{f.description}</p>}
            <FieldInput
              field={f}
              value={draft[f.name]}
              invalid={Boolean(errors[f.name])}
              onChange={(v) => {
                setDraft((cur) => ({ ...cur, [f.name]: v }))
                setErrors(({ [f.name]: _, ...rest }) => rest)
                setNotice(null)
              }}
            />
            {errors[f.name] && <p className="error small">{errors[f.name]}</p>}
          </div>
        )
      })}
      {errors._ && <p className="error">{errors._}</p>}
      <div className="form-actions">
        <button type="submit" className="btn btn-primary" disabled={saving || dirty.length === 0}>
          {saving ? 'Saving…' : 'Save changes'}
        </button>
        <button type="button" className="btn btn-ghost" onClick={() => setDraft(detail.values)} disabled={dirty.length === 0}>
          Discard
        </button>
        <span className="spacer" />
        <button type="button" className="btn btn-ghost" onClick={() => void reset()}>
          Reset to defaults
        </button>
      </div>
      {notice && <p className="notice small">{notice}</p>}
    </form>
  )
}

interface LanInfo {
  enabled: boolean
  active: boolean
  urls: string[]
  links: string[]
  token_set: boolean
}

function LanPanel() {
  const [info, setInfo] = useState<LanInfo | null>(null)
  const load = () => api<LanInfo>('/api/lan').then(setInfo)
  useEffect(() => {
    void load()
  }, [])

  if (!info?.enabled) return null
  return (
    <div className="subpanel">
      <h3>LAN access</h3>
      {!info.active && <p className="warn small">Restart Stream Hub to start accepting LAN connections.</p>}
      {info.links.length === 0 ? (
        <p className="muted small">No private network address found on this PC.</p>
      ) : (
        <>
          <p className="muted small">Open this link on your tablet. It includes the access token, so keep it private.</p>
          {info.links.map((link) => (
            <div className="copy-row" key={link}>
              <code>{link}</code>
              <button type="button" className="btn btn-small" onClick={() => void navigator.clipboard.writeText(link)}>
                Copy
              </button>
            </div>
          ))}
        </>
      )}
      <button
        type="button"
        className="btn btn-small"
        onClick={async () => {
          if (!confirm('Regenerate the LAN token? Devices using the old link will need the new one.')) return
          await api('/api/lan/regenerate', { method: 'POST' })
          await load()
        }}
      >
        Regenerate token
      </button>
    </div>
  )
}

interface StartupInfo {
  supported: boolean
  enabled: boolean
  up_to_date: boolean | null
  command: string | null
  expected_command: string
  error: string | null
}

function StartupPanel() {
  const [info, setInfo] = useState<StartupInfo | null>(null)
  const [error, setError] = useState<string | null>(null)
  useEffect(() => {
    api<StartupInfo>('/api/startup').then(setInfo, (e: Error) => setError(e.message))
  }, [])

  const set = async (enabled: boolean) => {
    setError(null)
    try {
      setInfo(await api<StartupInfo>('/api/startup', { method: 'PUT', body: { enabled } }))
    } catch (e) {
      setError((e as Error).message)
    }
  }

  return (
    <div className="subpanel">
      <h3>Start with Windows</h3>
      {info && !info.supported ? (
        <p className="muted small">Only available on Windows.</p>
      ) : info ? (
        <>
          <label className="toggle">
            <input type="checkbox" checked={info.enabled} onChange={(e) => void set(e.target.checked)} />
            <span className="toggle-track" aria-hidden />
            <span className="toggle-text">
              {info.enabled ? 'Stream Hub starts when you sign in to Windows' : 'Off: start Stream Hub yourself'}
            </span>
          </label>
          <p className="field-desc" style={{ marginTop: 8 }}>
            Adds Stream Hub to your Windows startup apps (no admin needed). It starts in the background without a
            console window; "Open dashboard on start" above decides whether the browser opens too. You can also turn
            it off in Windows Settings, Apps, Startup.
          </p>
          {info.enabled && info.up_to_date === false && (
            <p className="warn small">
              The startup entry points at a different copy or folder of Stream Hub.{' '}
              <button type="button" className="btn btn-small" onClick={() => void set(true)}>
                Point it at this one
              </button>
            </p>
          )}
          {info.error && <p className="error small">{info.error}</p>}
        </>
      ) : null}
      {error && <p className="error small">{error}</p>}
    </div>
  )
}

function LogsPanel() {
  const [lines, setLines] = useState<string[] | null>(null)
  const preRef = useRef<HTMLPreElement>(null)
  useEffect(() => {
    if (preRef.current) preRef.current.scrollTop = preRef.current.scrollHeight
  }, [lines])

  return (
    <div className="subpanel">
      <h3>Logs</h3>
      <div className="button-row">
        <button type="button" className="btn btn-small" onClick={() => void api('/api/logs/open', { method: 'POST' })}>
          Open logs folder
        </button>
        <button
          type="button"
          className="btn btn-small"
          onClick={async () => setLines((await api<{ lines: string[] }>('/api/logs?lines=200')).lines)}
        >
          {lines ? 'Refresh' : 'Show recent logs'}
        </button>
      </div>
      {lines && <pre className="logs" ref={preRef}>{lines.join('\n') || 'No log lines yet.'}</pre>}
    </div>
  )
}

function TranscriptPanel() {
  const [info, setInfo] = useState<{ enabled: boolean; folder: string } | null>(null)
  useEffect(() => {
    api<{ enabled: boolean; folder: string }>('/api/transcripts').then(setInfo)
  }, [])
  if (!info) return null
  return (
    <div className="subpanel">
      <h3>Transcript files</h3>
      <dl className="kv">
        <dt>Folder</dt>
        <dd><code>{info.folder}</code></dd>
      </dl>
      <div className="button-row">
        <button type="button" className="btn btn-small" onClick={() => void api('/api/transcripts/open', { method: 'POST' })}>
          Open folder
        </button>
      </div>
      <p className="muted small">To rewrite a past session's file, use Save transcript on the Timeline page.</p>
    </div>
  )
}

interface DataInfo {
  db_path: string
  db_size: number
  backup_dir: string
  backups: { name: string; size: number; created_at: string }[]
  pending_restore: { name: string; requested_at: string } | null
  restored: { name: string; ok: boolean; detail?: string; before?: string | null } | null
}

function DataPanel() {
  const [info, setInfo] = useState<DataInfo | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [showAll, setShowAll] = useState(false)
  const load = () => api<DataInfo>('/api/data').then(setInfo)
  useEffect(() => {
    void load()
  }, [])
  if (!info) return null

  const run = async (fn: () => Promise<void>) => {
    setNotice(null)
    setError(null)
    try {
      await fn()
    } catch (e) {
      setError((e as Error).message)
    }
    await load()
  }

  const restore = (name: string, created: string) =>
    run(async () => {
      if (
        !confirm(
          `Restore the backup from ${formatDateTime(created)}?

Everything saved since then (chat, events, ` +
            'transcripts, sessions and settings) is replaced when Stream Hub restarts. The current database is ' +
            'kept as before-restore.db in the backups folder.',
        )
      )
        return
      await api('/api/data/restore', { body: { name } })
    })

  const backups = showAll ? info.backups : info.backups.slice(0, 5)

  return (
    <div className="subpanel">
      <h3>Database</h3>
      {info.restored && (
        <p className={`${info.restored.ok ? 'notice' : 'error'} small`}>
          {info.restored.ok
            ? `Restored from ${info.restored.name} when Stream Hub started. The database from before is in the backups folder as ${info.restored.before ?? 'before-restore.db'}.`
            : `The restore didn't happen: ${info.restored.detail ?? 'unknown problem'}. Nothing was changed.`}
        </p>
      )}
      {info.pending_restore && (
        <div className="banner banner-warn banner-inline" role="status">
          <span>
            {info.pending_restore.name} will be restored when Stream Hub restarts.
          </span>
          <button
            type="button"
            className="btn btn-small"
            onClick={() => void api('/api/restart', { method: 'POST' }).catch((e: Error) => setError(e.message))}
          >
            Restart now
          </button>
          <button type="button" className="btn btn-small btn-ghost" onClick={() => void run(() => api('/api/data/restore', { method: 'DELETE' }).then(() => undefined))}>
            Cancel
          </button>
        </div>
      )}
      <dl className="kv">
        <dt>Location</dt>
        <dd><code>{info.db_path}</code></dd>
        <dt>Size</dt>
        <dd>{formatBytes(info.db_size)}</dd>
        <dt>Last backup</dt>
        <dd>{info.backups[0] ? formatDateTime(info.backups[0].created_at) : 'Never'}</dd>
        <dt>Backups folder</dt>
        <dd><code>{info.backup_dir}</code> ({info.backups.length})</dd>
      </dl>
      <div className="button-row">
        <button
          type="button"
          className="btn btn-small"
          onClick={() =>
            void run(async () => {
              const r = await api<{ name: string }>('/api/data/backup', { method: 'POST' })
              setNotice(`Backed up to ${r.name}`)
            })
          }
        >
          Back up now
        </button>
        <button type="button" className="btn btn-small" onClick={() => void run(() => api('/api/data/backups/open', { method: 'POST' }).then(() => undefined))}>
          Open backups folder
        </button>
        <button
          type="button"
          className="btn btn-small"
          onClick={() =>
            void run(async () => {
              const r = await api<{ removed: Record<string, number> }>('/api/data/purge', { method: 'POST' })
              const total = Object.values(r.removed).reduce((a, b) => a + b, 0)
              setNotice(Object.keys(r.removed).length ? `Removed ${total} old rows` : 'Retention is off, so nothing was removed')
            })
          }
        >
          Apply retention now
        </button>
      </div>
      {notice && <p className="notice small">{notice}</p>}
      {error && <p className="error small">{error}</p>}
      {info.backups.length > 0 && (
        <>
          <h3 style={{ marginTop: 16 }}>Backups</h3>
          <table className="table">
            <thead>
              <tr>
                <th>Made</th>
                <th className="num">Size</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {backups.map((b) => (
                <tr key={b.name}>
                  <td title={b.name}>{formatDateTime(b.created_at)}</td>
                  <td className="num">{formatBytes(b.size)}</td>
                  <td className="num">
                    {info.pending_restore?.name === b.name ? (
                      <span className="warn small">Restores on restart</span>
                    ) : (
                      <button type="button" className="btn btn-small" onClick={() => void restore(b.name, b.created_at)}>
                        Restore
                      </button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {info.backups.length > 5 && (
            <button type="button" className="btn btn-small btn-ghost" onClick={() => setShowAll((v) => !v)}>
              {showAll ? 'Show fewer' : `Show all ${info.backups.length}`}
            </button>
          )}
        </>
      )}
    </div>
  )
}

export function Settings({
  restartRequired,
  statuses,
  onRunWizard,
  obs = EMPTY_OBS,
}: {
  restartRequired: string[]
  statuses: Record<string, ConnectorStatus>
  onRunWizard: () => void
  obs?: ObsState
}) {
  const [sections, setSections] = useState<SectionDesc[]>([])
  const [selected, setSelected] = useState<string>(() => sessionStorage.getItem('settingsSection') ?? 'server')
  const [importMsg, setImportMsg] = useState<string | null>(null)
  const [formKey, setFormKey] = useState(0)
  const fileRef = useRef<HTMLInputElement>(null)

  useEffect(() => {
    api<{ sections: SectionDesc[] }>('/api/settings').then((r) => setSections(r.sections))
  }, [])

  const section = sections.find((s) => s.id === selected)

  const importFile = async (file: File) => {
    setImportMsg(null)
    try {
      const data = JSON.parse(await file.text())
      const r = await api<{ imported: string[] }>('/api/settings-import', { body: data })
      setImportMsg(`Imported ${r.imported.length} section(s)`)
      setFormKey((k) => k + 1)
    } catch (e) {
      if (e instanceof ApiError && e.errors) {
        setImportMsg(`Import failed: ${Object.entries(e.errors).map(([k, v]) => `${k}: ${v}`).join('; ')}`)
      } else {
        setImportMsg(`Import failed: ${(e as Error).message}`)
      }
    }
  }

  return (
    <div className="settings">
      <nav className="settings-nav" aria-label="Settings sections">
        {sections.map((s) => (
          <button
            key={s.id}
            className={`nav-item${s.id === selected ? ' nav-item-on' : ''}`}
            onClick={() => {
              setSelected(s.id)
              sessionStorage.setItem('settingsSection', s.id)
            }}
          >
            <span className={`dot ${s.available ? 'dot-connected' : 'dot-unavailable'}`} aria-hidden />
            {s.title}
          </button>
        ))}
        <div className="settings-nav-actions">
          <a className="btn btn-small" href="/api/settings-export" download>
            Export settings
          </a>
          <button className="btn btn-small" onClick={() => fileRef.current?.click()}>
            Import settings
          </button>
          <input
            ref={fileRef}
            type="file"
            accept="application/json"
            hidden
            onChange={(e) => {
              const f = e.target.files?.[0]
              if (f) void importFile(f)
              e.target.value = ''
            }}
          />
          <button className="btn btn-small btn-ghost" onClick={onRunWizard}>
            Run setup wizard
          </button>
          {importMsg && <p className="small notice">{importMsg}</p>}
        </div>
      </nav>

      <section className="card settings-panel">
        {section && (
          <>
            <h2>{section.title}</h2>
            <p className="muted">{section.description}</p>
            {section.id === 'accounts' ? (
              <>
                <AccountsPanel key={`acc-${formKey}`} status={statuses.twitch} />
                <YouTubePanel key={`yt-${formKey}`} status={statuses.youtube} />
              </>
            ) : section.available ? (
              <>
                {section.id === 'transcription' && <TranscriptionSetup key={`ts-${formKey}`} status={statuses.transcription} />}
                <SectionForm key={`${section.id}-${formKey}`} sectionId={section.id} restartRequired={restartRequired} />
                {section.id === 'streamerbot' && <StreamerbotPanel status={statuses.streamerbot} />}
                {section.id === 'obs' && <ObsPanel status={statuses.obs} obs={obs} />}
                {section.id === 'touchportal' && <TouchPortalPanel status={statuses.touchportal} />}
                {section.id === 'server' && (
                  <>
                    <LanPanel key={`lan-${restartRequired.join()}`} />
                    <StartupPanel />
                    <LogsPanel />
                  </>
                )}
                {section.id === 'data' && <DataPanel />}
                {section.id === 'automations' && <AutomationsPanel key={`auto-${formKey}`} obs={obs} />}
                {section.id === 'deck' && <DeckPanel key={`deck-${formKey}`} obs={obs} />}
                {section.id === 'platforms' && <YouTubeQuotaPanel key={`ytq-${formKey}`} />}
                {section.id === 'transcription' && <TranscriptPanel key={`tr-${formKey}`} />}
              </>
            ) : (
              <div className="placeholder">
                <p>These settings arrive in Phase {section.phase}.</p>
                <p className="muted small">See PLAN.md for what this section will include.</p>
              </div>
            )}
          </>
        )}
      </section>
    </div>
  )
}
