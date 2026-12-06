import { useEffect, useState } from 'react'
import { api } from '../api'
import { formatDateTime } from '../format'
import type { SessionRow } from '../types'

export function Timeline() {
  const [sessions, setSessions] = useState<SessionRow[] | null>(null)
  const [folder, setFolder] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)

  useEffect(() => {
    api<SessionRow[]>('/api/sessions').then(setSessions)
    api<{ folder: string }>('/api/transcripts').then((r) => setFolder(r.folder))
  }, [])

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
      <p className="muted">The full session timeline with search and export arrives in Phase 3.</p>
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
                  {s.transcript_count > 0 && (
                    <button className="btn btn-small" onClick={() => void saveTranscript(s.id)} title="Rewrite this session's transcript file">
                      Save transcript
                    </button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </section>
  )
}
