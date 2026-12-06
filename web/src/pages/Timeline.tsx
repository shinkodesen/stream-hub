import { useEffect, useMemo, useState } from 'react'
import { api } from '../api'
import { FeedRow } from '../components/FeedRow'
import { describeEvent, formatDateTime, formatTime } from '../format'
import type { ExportFormat, HubEvent, SessionRow, TimeDisplay, TimelineResponse } from '../types'

type Category = 'chat' | 'events' | 'voice'
const CATEGORY_LABELS: Record<Category, string> = { voice: 'My voice', chat: 'Chat', events: 'Events' }
const TIME_LABELS: Record<TimeDisplay, string> = {
  wall_clock: 'Wall clock',
  twitch_vod: 'Twitch VOD offset',
  youtube_vod: 'YouTube VOD offset',
}
const FORMAT_LABELS: Record<ExportFormat, string> = { json: 'JSON', markdown: 'Markdown', csv: 'CSV' }
const PAGE = 500
const MERGE_GAP_MS = 10_000
const SESSION_KEY = 'timelineSession'

function category(e: HubEvent): Category {
  if (e.kind === 'chat') return 'chat'
  if (e.kind === 'transcript') return 'voice'
  return 'events'
}

function searchText(e: HubEvent): string {
  const p = e.payload
  const text = e.kind === 'chat' || e.kind === 'transcript' ? String(p.text ?? '') : `${describeEvent(e)} ${p.message ?? ''}`
  return `${text} ${e.user?.display_name ?? ''} ${e.user?.login ?? ''}`.toLowerCase()
}

function formatOffset(ms: number): string {
  const sign = ms < 0 ? '-' : ''
  const s = Math.floor(Math.abs(ms) / 1000)
  return `${sign}${Math.floor(s / 3600)}:${String(Math.floor(s / 60) % 60).padStart(2, '0')}:${String(s % 60).padStart(2, '0')}`
}

/** Consecutive voice segments a few seconds apart become one paragraph. */
function mergeVoice(items: HubEvent[]): HubEvent[] {
  const out: HubEvent[] = []
  for (const e of items) {
    const prev = out[out.length - 1]
    if (
      prev && prev.kind === 'transcript' && e.kind === 'transcript' &&
      Boolean(prev.payload.hidden) === Boolean(e.payload.hidden) &&
      Date.parse(e.ts) - Date.parse(String(prev.payload.end_ts ?? prev.ts)) < MERGE_GAP_MS
    ) {
      out[out.length - 1] = {
        ...prev,
        payload: { ...prev.payload, text: `${prev.payload.text} ${e.payload.text}`, end_ts: e.payload.end_ts ?? e.ts },
      }
    } else {
      out.push(e)
    }
  }
  return out
}

function SessionTimeline({ sessionId, onBack }: { sessionId: number; onBack: () => void }) {
  const [data, setData] = useState<TimelineResponse | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [cats, setCats] = useState<Record<Category, boolean>>({ voice: true, chat: true, events: true })
  const [query, setQuery] = useState('')
  const [showHidden, setShowHidden] = useState(false)
  const [merge, setMerge] = useState(false)
  const [timeMode, setTimeMode] = useState<TimeDisplay>('wall_clock')
  const [format, setFormat] = useState<ExportFormat>('json')
  const [limit, setLimit] = useState(PAGE)
  const [notice, setNotice] = useState<string | null>(null)

  useEffect(() => {
    setData(null)
    api<TimelineResponse>(`/api/sessions/${sessionId}/timeline`).then(
      (d) => {
        setData(d)
        setTimeMode(d.defaults.time_display)
        setFormat(d.defaults.export_format)
      },
      (e: Error) => setError(e.message),
    )
  }, [sessionId])

  const session = data?.session
  const vodStart = useMemo(() => {
    if (!session) return null
    const ts = timeMode === 'twitch_vod' ? session.twitch_started_at : timeMode === 'youtube_vod' ? session.youtube_started_at : null
    return ts ? Date.parse(ts) : null
  }, [session, timeMode])

  const filtered = useMemo(() => {
    if (!data) return []
    const q = query.trim().toLowerCase()
    const items = data.items.filter(
      (e) =>
        cats[category(e)] &&
        (showHidden || !(e.kind === 'transcript' && e.payload.hidden)) &&
        (!q || searchText(e).includes(q)),
    )
    return merge ? mergeVoice(items) : items
  }, [data, cats, query, showHidden, merge])

  useEffect(() => setLimit(PAGE), [cats, query, showHidden, merge])

  if (error) return <section className="card"><p className="error">{error}</p></section>
  if (!data || !session) return <section className="card"><p className="muted">Loading…</p></section>

  const timeFor = (e: HubEvent) => (vodStart === null ? formatTime(e.ts) : formatOffset(Date.parse(e.ts) - vodStart))
  const vodMissing = timeMode !== 'wall_clock' && vodStart === null
  const exportParams = new URLSearchParams({
    format,
    time: timeMode,
    q: query,
    types: (Object.keys(cats) as Category[]).filter((c) => cats[c]).join(','),
    hidden: String(showHidden),
  })
  const counts = { voice: 0, chat: 0, events: 0 }
  for (const e of data.items) counts[category(e)]++

  const saveTranscript = async () => {
    setNotice(null)
    try {
      const r = await api<{ name: string }>(`/api/sessions/${session.id}/transcript-file`, { method: 'POST' })
      setNotice(`Saved ${r.name}`)
    } catch (e) {
      setNotice((e as Error).message)
    }
  }

  return (
    <section className="card timeline-card">
      <header className="card-header">
        <button className="btn btn-small btn-ghost" onClick={onBack}>← Sessions</button>
        <h2>Session {session.id}</h2>
        <span className="muted small">
          {formatDateTime(session.started_at)} to {session.ended_at ? formatDateTime(session.ended_at) : 'now'}
        </span>
      </header>

      <div className="timeline-controls">
        <input
          type="search"
          className="input"
          placeholder="Search voice, chat and events"
          aria-label="Search"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
        />
        <div className="chips">
          {(Object.keys(CATEGORY_LABELS) as Category[]).map((c) => (
            <button
              key={c}
              className={`chip${cats[c] ? ' chip-on' : ''}`}
              aria-pressed={cats[c]}
              onClick={() => setCats((cur) => ({ ...cur, [c]: !cur[c] }))}
            >
              {CATEGORY_LABELS[c]} ({counts[c]})
            </button>
          ))}
          <button className={`chip${showHidden ? ' chip-on' : ''}`} aria-pressed={showHidden} onClick={() => setShowHidden((v) => !v)}>
            Low-confidence voice
          </button>
          <button
            className={`chip${merge ? ' chip-on' : ''}`}
            aria-pressed={merge}
            title="Join voice segments said within a few seconds of each other"
            onClick={() => setMerge((v) => !v)}
          >
            Voice as paragraphs
          </button>
        </div>
      </div>

      <div className="timeline-controls">
        <label className="small muted">
          Times{' '}
          <select className="input input-compact" value={timeMode} onChange={(e) => setTimeMode(e.target.value as TimeDisplay)}>
            {(Object.keys(TIME_LABELS) as TimeDisplay[]).map((t) => (
              <option key={t} value={t}>{TIME_LABELS[t]}</option>
            ))}
          </select>
        </label>
        <span className="spacer" />
        <label className="small muted">
          Export as{' '}
          <select className="input input-compact" value={format} onChange={(e) => setFormat(e.target.value as ExportFormat)}>
            {(Object.keys(FORMAT_LABELS) as ExportFormat[]).map((f) => (
              <option key={f} value={f}>{FORMAT_LABELS[f]}</option>
            ))}
          </select>
        </label>
        <a className="btn btn-small" href={`/api/sessions/${session.id}/export?${exportParams}`} download title="Exports what's shown, with these filters and times">
          Export
        </a>
        {data.items.some((e) => e.kind === 'transcript') && (
          <button className="btn btn-small" onClick={() => void saveTranscript()} title="Rewrite this session's transcript text file">
            Save transcript
          </button>
        )}
      </div>
      {vodMissing && (
        <p className="warn small">
          {timeMode === 'twitch_vod' ? 'Twitch' : 'YouTube'} wasn't live this session, so times are shown as wall clock.
        </p>
      )}
      {notice && <p className="notice small">{notice}</p>}

      <div className="timeline-list">
        {filtered.length === 0 ? (
          <p className="muted empty">{data.items.length === 0 ? 'Nothing was recorded in this session.' : 'Nothing matches.'}</p>
        ) : (
          filtered.slice(0, limit).map((e) => <FeedRow key={e.id} e={e} time={timeFor(e)} dimBots={false} />)
        )}
      </div>
      {filtered.length > limit && (
        <div className="button-row timeline-more">
          <span className="muted small">
            Showing {limit} of {filtered.length}
          </span>
          <button className="btn btn-small" onClick={() => setLimit((l) => l + PAGE)}>Show more</button>
        </div>
      )}
    </section>
  )
}

export function Timeline() {
  const [sessions, setSessions] = useState<SessionRow[] | null>(null)
  const [folder, setFolder] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [selected, setSelectedState] = useState<number | null>(() => {
    const v = Number(sessionStorage.getItem(SESSION_KEY))
    return Number.isInteger(v) && v > 0 ? v : null
  })

  const select = (id: number | null) => {
    if (id === null) sessionStorage.removeItem(SESSION_KEY)
    else sessionStorage.setItem(SESSION_KEY, String(id))
    setSelectedState(id)
  }

  useEffect(() => {
    if (selected !== null) return
    api<SessionRow[]>('/api/sessions').then(setSessions)
    api<{ folder: string }>('/api/transcripts').then((r) => setFolder(r.folder))
  }, [selected])

  if (selected !== null) return <SessionTimeline sessionId={selected} onBack={() => select(null)} />

  const saveTranscript = async (id: number) => {
    setNotice(null)
    try {
      const r = await api<{ name: string }>(`/api/sessions/${id}/transcript-file`, { method: 'POST' })
      setNotice(`Saved ${r.name}`)
    } catch (e) {
      setNotice((e as Error).message)
    }
  }

  return (
    <section className="card">
      <h2>Sessions</h2>
      <p className="muted">Open a session to see its voice, chat and events in order, search them and export them.</p>
      {folder && (
        <div className="button-row transcript-folder">
          <span className="muted small">
            Transcripts are saved to <code>{folder}</code>
          </span>
          <button className="btn btn-small" onClick={() => void api('/api/transcripts/open', { method: 'POST' })}>
            Open folder
          </button>
        </div>
      )}
      {notice && <p className="notice small">{notice}</p>}
      {sessions === null ? (
        <p className="muted">Loading…</p>
      ) : sessions.length === 0 ? (
        <p className="muted">No sessions yet. A session starts when Twitch or YouTube goes live.</p>
      ) : (
        <table className="table">
          <thead>
            <tr>
              <th>#</th>
              <th>Started</th>
              <th>Ended</th>
              <th>Platforms</th>
              <th className="num">Chat</th>
              <th className="num">Events</th>
              <th className="num">Voice</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {sessions.map((s) => (
              <tr key={s.id}>
                <td>{s.id}</td>
                <td>{formatDateTime(s.started_at)}</td>
                <td>{s.ended_at ? formatDateTime(s.ended_at) : <span className="live-text">In progress</span>}</td>
                <td>{[s.twitch_started_at && 'Twitch', s.youtube_started_at && 'YouTube'].filter(Boolean).join(', ')}</td>
                <td className="num">{s.chat_count}</td>
                <td className="num">{s.event_count}</td>
                <td className="num">{s.transcript_count}</td>
                <td className="num">
                  <div className="row-actions">
                    <button className="btn btn-small btn-primary" onClick={() => select(s.id)}>
                      Open
                    </button>
                    {s.transcript_count > 0 && (
                      <button className="btn btn-small" onClick={() => void saveTranscript(s.id)} title="Rewrite this session's transcript file">
                        Save transcript
                      </button>
                    )}
                  </div>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </section>
  )
}
