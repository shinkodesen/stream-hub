import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { api } from '../api'
import { FeedRow } from '../components/FeedRow'
import { StatusList } from '../components/StatusList'
import { formatTime, isPinnable } from '../format'
import type { HubEvent } from '../types'
import type { HubState } from '../useHub'

type Filter = 'voice' | 'chat' | 'events'
const FILTER_LABELS: Record<Filter, string> = { voice: 'My voice', chat: 'Chat', events: 'Events' }
const PIN_MS = 30_000

function category(e: HubEvent): Filter {
  if (e.kind === 'chat') return 'chat'
  if (e.kind === 'transcript') return 'voice'
  return 'events'
}

function useFilters(): [Record<Filter, boolean>, (f: Filter) => void] {
  const [filters, setFilters] = useState<Record<Filter, boolean>>(() => {
    try {
      return { voice: true, chat: true, events: true, ...JSON.parse(localStorage.getItem('feedFilters') ?? '{}') }
    } catch {
      return { voice: true, chat: true, events: true }
    }
  })
  const toggle = (f: Filter) =>
    setFilters((cur) => {
      const next = { ...cur, [f]: !cur[f] }
      localStorage.setItem('feedFilters', JSON.stringify(next))
      return next
    })
  return [filters, toggle]
}

function useNow(intervalMs: number): number {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    const id = setInterval(() => setNow(Date.now()), intervalMs)
    return () => clearInterval(id)
  }, [intervalMs])
  return now
}

function Feed({ feed }: { feed: HubEvent[] }) {
  const [filters, toggle] = useFilters()
  const listRef = useRef<HTMLDivElement>(null)
  const [atBottom, setAtBottom] = useState(true)
  const now = useNow(1000)

  const visible = useMemo(() => feed.filter((e) => filters[category(e)]), [feed, filters])
  const pinned = visible.filter((e) => isPinnable(e) && now - Date.parse(e.ts) < PIN_MS)

  useLayoutEffect(() => {
    const el = listRef.current
    if (el && atBottom) el.scrollTop = el.scrollHeight
  }, [visible, atBottom])

  const onScroll = () => {
    const el = listRef.current
    if (el) setAtBottom(el.scrollHeight - el.scrollTop - el.clientHeight < 40)
  }

  return (
    <section className="card feed-card">
      <header className="card-header">
        <h2>Chat feed</h2>
        <div className="chips">
          {(Object.keys(FILTER_LABELS) as Filter[]).map((f) => (
            <button
              key={f}
              className={`chip${filters[f] ? ' chip-on' : ''}`}
              aria-pressed={filters[f]}
              onClick={() => toggle(f)}
            >
              {FILTER_LABELS[f]}
            </button>
          ))}
        </div>
      </header>
      {pinned.length > 0 && (
        <div className="pinned">
          {pinned.map((e) => (
            <FeedRow key={`pin-${e.id}`} e={e} />
          ))}
        </div>
      )}
      <div className="feed" ref={listRef} onScroll={onScroll}>
        {visible.length === 0 ? (
          <div className="empty">
            <p>Your feed is empty.</p>
            <p className="muted">Chat, events and your voice show up here. Try a fake event from the panel on the right.</p>
          </div>
        ) : (
          visible.map((e) => <FeedRow key={e.id} e={e} />)
        )}
      </div>
      {!atBottom && (
        <button
          className="jump"
          onClick={() => {
            setAtBottom(true)
          }}
        >
          Jump to latest
        </button>
      )}
    </section>
  )
}

function LiveBadge({ label, cls, live, checking }: { label: string; cls: string; live: boolean; checking: boolean }) {
  const text = !live ? 'offline' : checking ? 'live (checking…)' : 'live'
  return (
    <span
      className={`live-badge${live ? ` on ${cls}` : ''}${checking ? ' checking' : ''}`}
      title={checking ? 'Restored after a restart. Waiting for the platform to confirm it is still live.' : undefined}
    >
      {label} {text}
    </span>
  )
}

function LiveCard({ hub }: { hub: HubState }) {
  const { platforms, unconfirmed = [], session_started_at } = hub.live
  const ytKey = platforms.youtube ? 'youtube' : 'youtube-vertical'
  return (
    <section className="card">
      <h2>Live</h2>
      <div className="live-badges">
        <LiveBadge label="Twitch" cls="twitch" live={Boolean(platforms.twitch)} checking={unconfirmed.includes('twitch')} />
        <LiveBadge
          label="YouTube"
          cls="youtube"
          live={Boolean(platforms.youtube || platforms['youtube-vertical'])}
          checking={unconfirmed.includes(ytKey)}
        />
      </div>
      <p className="muted small">
        {session_started_at ? `Session started at ${formatTime(session_started_at)}` : 'No session in progress'}
      </p>
      {unconfirmed.length > 0 && (
        <p className="warn small">Resumed after a restart. Waiting for the platforms to confirm they're still live.</p>
      )}
    </section>
  )
}

function RecentEvents({ feed }: { feed: HubEvent[] }) {
  const recent = feed.filter((e) => category(e) === 'events' && e.kind !== 'stream_state').slice(-20).reverse()
  return (
    <section className="card">
      <h2>Recent events</h2>
      {recent.length === 0 ? (
        <p className="muted small">No events yet this session.</p>
      ) : (
        <div className="recent">{recent.map((e) => <FeedRow key={`recent-${e.id}`} e={e} />)}</div>
      )}
    </section>
  )
}

function FakeEvents() {
  const [kinds, setKinds] = useState<{ kind: string; label: string }[]>([])
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    api<{ kind: string; label: string }[]>('/api/dev/fake-kinds').then(setKinds, (e: Error) => setError(e.message))
  }, [])

  const send = async (kind: string) => {
    setError(null)
    try {
      await api('/api/dev/fake-event', { body: { kind } })
    } catch (e) {
      setError((e as Error).message)
    }
  }

  const burst = async () => {
    for (let i = 0; i < 10; i++) {
      await send(i % 4 === 3 ? 'transcript' : 'chat')
      await new Promise((r) => setTimeout(r, 150))
    }
  }

  return (
    <section className="card">
      <h2>Fake events</h2>
      <p className="muted small">Test the feed without a live stream. Fake events are saved like real ones.</p>
      <div className="fake-grid">
        {kinds.map((k) => (
          <button key={k.kind} className="btn btn-small" onClick={() => send(k.kind)}>
            {k.label}
          </button>
        ))}
        <button className="btn btn-small" onClick={burst}>Chat burst</button>
      </div>
      {error && <p className="error small">{error}</p>}
    </section>
  )
}

export function Dashboard({ hub }: { hub: HubState }) {
  return (
    <div className="dashboard">
      <Feed feed={hub.feed} />
      <aside className="side">
        <LiveCard hub={hub} />
        <RecentEvents feed={hub.feed} />
        <section className="card">
          <h2>Connections</h2>
          <StatusList statuses={Object.values(hub.status)} />
        </section>
        <FakeEvents />
      </aside>
    </div>
  )
}
