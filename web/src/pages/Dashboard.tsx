import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { api } from '../api'
import { FeedRow, TranscribingRow, VoiceGroupRow } from '../components/FeedRow'
import { ObsCard } from '../components/ObsCard'
import { StatusList } from '../components/StatusList'
import { type FeedRules, feedRules, formatTime, isBot, isPinnable, isShown } from '../format'
import type { HubEvent, ReplyTarget } from '../types'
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

function useStoredFlag(key: string, initial: boolean): [boolean, () => void] {
  const [value, setValue] = useState(() => {
    const stored = localStorage.getItem(key)
    return stored === null ? initial : stored === 'true'
  })
  const toggle = () =>
    setValue((cur) => {
      localStorage.setItem(key, String(!cur))
      return !cur
    })
  return [value, toggle]
}

function useNow(intervalMs: number): number {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    const id = setInterval(() => setNow(Date.now()), intervalMs)
    return () => clearInterval(id)
  }, [intervalMs])
  return now
}

const TARGET_LABELS: Record<ReplyTarget, string> = { live: 'All live', twitch: 'Twitch', youtube: 'YouTube' }
const MAX_REPLY = 500

function ReplyBox({ hub }: { hub: HubState }) {
  const [text, setText] = useState('')
  const [target, setTarget] = useState<ReplyTarget>(hub.replyDefault)
  const [sending, setSending] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const sb = hub.status.streamerbot
  const ready = sb?.state === 'connected'

  useEffect(() => setTarget(hub.replyDefault), [hub.replyDefault])

  const send = async () => {
    if (!text.trim() || sending) return
    setSending(true)
    setError(null)
    try {
      await api('/api/chat/send', { body: { message: text, target } })
      setText('')
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setSending(false)
    }
  }

  return (
    <>
      <form
        className="reply-box"
        onSubmit={(e) => {
          e.preventDefault()
          void send()
        }}
      >
        <select aria-label="Reply to" value={target} onChange={(e) => setTarget(e.target.value as ReplyTarget)}>
          {(Object.keys(TARGET_LABELS) as ReplyTarget[]).map((t) => (
            <option key={t} value={t}>{TARGET_LABELS[t]}</option>
          ))}
        </select>
        <input
          type="text"
          aria-label="Reply as your bot"
          placeholder={ready ? 'Reply as your bot…' : 'Connect Streamer.bot to reply (Settings, Streamer.bot)'}
          value={text}
          maxLength={MAX_REPLY}
          disabled={!ready}
          onChange={(e) => setText(e.target.value)}
        />
        {text.length > MAX_REPLY - 100 && <span className="reply-count">{MAX_REPLY - text.length}</span>}
        <button type="submit" className="btn btn-primary" disabled={!ready || sending || !text.trim()}>
          {sending ? 'Sending…' : 'Send'}
        </button>
      </form>
      {error && <p className="error small reply-error">{error}</p>}
    </>
  )
}

/** A voice entry starts a new one after this long, even if nothing else came in. */
const VOICE_ENTRY_MS = 60_000

/**
 * Runs of consecutive voice segments become one group, until chat or an event
 * comes in or the group is a minute old. Everything else stays as it is.
 */
function groupVoice(events: HubEvent[]): (HubEvent | HubEvent[])[] {
  const items: (HubEvent | HubEvent[])[] = []
  for (const e of events) {
    const last = items[items.length - 1]
    if (e.kind !== 'transcript') items.push(e)
    else if (Array.isArray(last) && Date.parse(e.ts) - Date.parse(last[0].ts) < VOICE_ENTRY_MS) last.push(e)
    else items.push([e])
  }
  return items
}

/**
 * compact: the bare feed for a small embedded view (the Touch Portal panel):
 * no header, filter chips, pinned rows or reply box, and its filters come from the caller.
 */
function Feed({ hub, compact }: { hub: HubState; compact?: { filters: Record<Filter, boolean> } }) {
  const feed = hub.feed
  const [storedFilters, toggle] = useFilters()
  const filters = compact?.filters ?? storedFilters
  const [storedLowConfidence, toggleLowConfidence] = useStoredFlag('feedShowLowConfidence', false)
  const showLowConfidence = compact ? false : storedLowConfidence
  const listRef = useRef<HTMLDivElement>(null)
  const [atBottom, setAtBottom] = useState(true)
  const now = useNow(1000)
  const rules = useMemo(() => feedRules(hub.chatPrefs), [hub.chatPrefs])

  const visible = useMemo(
    () =>
      feed.filter(
        (e) => filters[category(e)] && isShown(e, rules) && (showLowConfidence || !(e.kind === 'transcript' && e.payload.hidden)),
      ),
    [feed, filters, rules, showLowConfidence],
  )
  // Your voice reads as one entry until chat or an event comes in.
  const items = useMemo(() => groupVoice(visible), [visible])
  const transcribing = hub.transcribing && filters.voice
  const pinned = compact ? [] : visible.filter((e) => isPinnable(e, rules) && now - Date.parse(e.ts) < PIN_MS)
  const row = (e: HubEvent, key: string) => (
    <FeedRow key={key} e={e} bot={isBot(e, rules)} dimBots={rules.prefs.bot_messages === 'dim'} />
  )

  useLayoutEffect(() => {
    const el = listRef.current
    if (el && atBottom) el.scrollTop = el.scrollHeight
  }, [visible, atBottom, transcribing])

  const onScroll = () => {
    const el = listRef.current
    if (el) setAtBottom(el.scrollHeight - el.scrollTop - el.clientHeight < 40)
  }

  if (compact) {
    return (
      <section className="feed-card panel-feed">
        <div className="feed" ref={listRef} onScroll={onScroll}>
          {visible.length === 0 && !transcribing ? (
            <p className="panel-empty muted">{hub.connected ? 'Waiting for chat…' : 'Connecting to Stream Hub…'}</p>
          ) : (
            items.map((item) =>
              Array.isArray(item) ? <VoiceGroupRow key={item[0].id} segments={item} /> : row(item, item.id),
            )
          )}
          {transcribing && <TranscribingRow since={hub.transcribingSince} />}
        </div>
        {!atBottom && (
          <button className="jump" onClick={() => setAtBottom(true)}>
            Latest
          </button>
        )}
      </section>
    )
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
          {filters.voice && (
            <button
              className={`chip${showLowConfidence ? ' chip-on' : ''}`}
              aria-pressed={showLowConfidence}
              title="Voice segments that are probably not speech, or misheard. Hidden by default."
              onClick={toggleLowConfidence}
            >
              Low-confidence voice
            </button>
          )}
        </div>
      </header>
      {pinned.length > 0 && (
        <div className="pinned">
          {pinned.map((e) => row(e, `pin-${e.id}`))}
        </div>
      )}
      <div className="feed" ref={listRef} onScroll={onScroll}>
        {visible.length === 0 && !transcribing ? (
          <div className="empty">
            <p>Your feed is empty.</p>
            <p className="muted">Chat, events and your voice show up here. Try a fake event from the panel on the right.</p>
          </div>
        ) : (
          items.map((item) =>
            Array.isArray(item) ? <VoiceGroupRow key={item[0].id} segments={item} /> : row(item, item.id),
          )
        )}
        {transcribing && <TranscribingRow since={hub.transcribingSince} />}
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
      <ReplyBox hub={hub} />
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
  const yt = hub.youtube
  const ytLive = Boolean(platforms.youtube || platforms['youtube-vertical'])
  return (
    <section className="card">
      <h2>Live</h2>
      <div className="live-badges">
        <LiveBadge label="Twitch" cls="twitch" live={Boolean(platforms.twitch)} checking={unconfirmed.includes('twitch')} />
        <LiveBadge label="YouTube" cls="youtube" live={Boolean(platforms.youtube)} checking={unconfirmed.includes('youtube')} />
        {platforms['youtube-vertical'] && (
          <LiveBadge label="Vertical" cls="youtube" live checking={unconfirmed.includes('youtube-vertical')} />
        )}
      </div>
      <p className="muted small">
        {session_started_at ? `Session started at ${formatTime(session_started_at)}` : 'No session in progress'}
        {ytLive && yt?.subscribers_gained != null && (
          <span title="YouTube rounds subscriber counts over 1,000, so this is approximate.">
            {' · '}
            {yt.subscribers_gained >= 0 ? '+' : ''}
            {yt.subscribers_gained} YouTube subs
          </span>
        )}
      </p>
      {yt && yt.quota.state !== 'ok' && (
        <p className={`${yt.quota.state === 'exhausted' ? 'error' : 'warn'} small`}>
          {yt.quota.state === 'exhausted'
            ? "YouTube's daily quota budget is used up. YouTube chat pauses until midnight Pacific time."
            : `YouTube quota: ${yt.quota.used.toLocaleString()} of ${yt.quota.budget.toLocaleString()} units used today. Checking chat less often.`}
        </p>
      )}
      {unconfirmed.length > 0 && (
        <p className="warn small">Resumed after a restart. Waiting for the platforms to confirm they're still live.</p>
      )}
    </section>
  )
}

function RecentEvents({ feed, rules }: { feed: HubEvent[]; rules: FeedRules }) {
  const recent = feed
    .filter((e) => category(e) === 'events' && e.kind !== 'stream_state' && isShown(e, rules))
    .slice(-20)
    .reverse()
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

/**
 * The chat feed alone, filling the window: for Touch Portal's web view control
 * (or any small embedded browser), at /tp/chat. Options are query parameters:
 * hide=events,voice,chat (comma-separated), font=16 (px), time=1 (show clock times).
 */
export function ChatPanel({ hub, params }: { hub: HubState; params: URLSearchParams }) {
  const hidden = new Set((params.get('hide') ?? '').split(',').map((s) => s.trim()))
  const filters: Record<Filter, boolean> = { voice: !hidden.has('voice'), chat: !hidden.has('chat'), events: !hidden.has('events') }
  const font = Number(params.get('font'))
  const style = font >= 8 && font <= 40 ? { fontSize: `${font}px` } : undefined
  return (
    <div className={`chat-panel${params.get('time') === '1' ? '' : ' no-time'}`} style={style}>
      <Feed hub={hub} compact={{ filters }} />
    </div>
  )
}

export function Dashboard({ hub, tablet = false }: { hub: HubState; tablet?: boolean }) {
  return (
    <div className="dashboard">
      <Feed hub={hub} />
      <aside className="side">
        <LiveCard hub={hub} />
        <ObsCard obs={hub.obs} status={hub.status.obs} />
        <RecentEvents feed={hub.feed} rules={feedRules(hub.chatPrefs)} />
        <section className="card">
          <h2>Connections</h2>
          <StatusList statuses={Object.values(hub.status)} />
        </section>
        {!tablet && <FakeEvents />}
      </aside>
    </div>
  )
}
