import { useEffect, useState } from 'react'
import { api } from '../api'
import { formatDateTime } from '../format'
import type { SessionRow } from '../types'

export function Timeline() {
  const [sessions, setSessions] = useState<SessionRow[] | null>(null)

  useEffect(() => {
    api<SessionRow[]>('/api/sessions').then(setSessions)
  }, [])

  return (
    <section className="card">
      <h2>Sessions</h2>
      <p className="muted">The full session timeline with search and export arrives in Phase 6.</p>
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
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </section>
  )
}
