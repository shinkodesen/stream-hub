import { useEffect, useRef, useState } from 'react'
import { DEFAULT_CHAT_PREFS, DEFAULT_NOTIFY_PREFS, EMPTY_OBS } from './types'
import type { ChatPrefs, NotifyPrefs, ConnectorStatus, HubEvent, LiveState, ObsMeter, ObsState, ReplyTarget, Snapshot, YouTubeInfo, YouTubeQuota } from './types'

export interface HubState {
  connected: boolean
  ready: boolean
  version: string
  feed: HubEvent[]
  status: Record<string, ConnectorStatus>
  live: LiveState
  restartRequired: string[]
  wizardCompleted: boolean
  chatPrefs: ChatPrefs
  notifyPrefs: NotifyPrefs
  replyDefault: ReplyTarget
  /** Start time of the phrase being transcribed, or null. */
  transcribingSince: string | null
  transcribing: boolean
  youtube: YouTubeInfo | null
  obs: ObsState
}

const initial: HubState = {
  connected: false,
  ready: false,
  version: '',
  feed: [],
  status: {},
  live: { platforms: {}, unconfirmed: [], session_id: null, session_started_at: null },
  restartRequired: [],
  wizardCompleted: true,
  chatPrefs: DEFAULT_CHAT_PREFS,
  notifyPrefs: DEFAULT_NOTIFY_PREFS,
  replyDefault: 'live',
  transcribing: false,
  transcribingSince: null,
  youtube: null,
  obs: EMPTY_OBS,
}

type Message =
  | { type: 'hello'; data: Snapshot }
  | { type: 'event'; data: HubEvent }
  | { type: 'status'; data: ConnectorStatus }
  | { type: 'live_state'; data: LiveState }
  | { type: 'transcription'; data: { processing: boolean; since: string | null } }
  | { type: 'youtube.info'; data: YouTubeInfo }
  | { type: 'youtube.quota'; data: YouTubeQuota }
  | { type: 'obs'; data: Omit<ObsState, 'stats' | 'warnings'> }
  | { type: 'obs.stats'; data: Pick<ObsState, 'stats' | 'warnings'> }
  | { type: 'settings.changed'; data: { section: string; values: Record<string, unknown>; restart_required: string[] } }

/** Insert keeping time order. Voice segments can arrive after newer chat. */
function insertSorted(feed: HubEvent[], e: HubEvent, max: number): HubEvent[] {
  if (feed.some((f) => f.id === e.id)) return feed
  let i = feed.length
  while (i > 0 && feed[i - 1].ts > e.ts) i--
  const next = [...feed.slice(0, i), e, ...feed.slice(i)]
  return next.length > max ? next.slice(next.length - max) : next
}

/**
 * A moderator removed chat: mark those messages (struck through) instead of adding a row.
 * chat_delete names one message; chat_clear names a user (timeout or ban) or, without one, all chat.
 * Removals aren't stored, so after a reload the messages show normally again.
 */
function applyRemoval(feed: HubEvent[], e: HubEvent): HubEvent[] {
  const userId: string | undefined = e.payload.user_id
  const hit = (f: HubEvent) =>
    f.kind === 'chat' &&
    !f.payload.removed &&
    (e.kind === 'chat_delete'
      ? f.id === e.payload.message_id
      : f.platform === e.platform && (!userId || f.user?.id === userId))
  return feed.some(hit) ? feed.map((f) => (hit(f) ? { ...f, payload: { ...f.payload, removed: true } } : f)) : feed
}

function reduce(state: HubState, msg: Message): HubState {
  switch (msg.type) {
    case 'hello':
      return {
        ...state,
        ready: true,
        version: msg.data.version,
        feed: msg.data.feed,
        status: Object.fromEntries(msg.data.status.map((s) => [s.name, s])),
        live: msg.data.live,
        restartRequired: msg.data.restart_required,
        wizardCompleted: msg.data.wizard_completed,
        chatPrefs: { ...DEFAULT_CHAT_PREFS, ...msg.data.chat_prefs },
        notifyPrefs: { ...DEFAULT_NOTIFY_PREFS, ...msg.data.notify_prefs },
        replyDefault: msg.data.reply_default ?? 'live',
        transcribing: Boolean(msg.data.transcribing),
        transcribingSince: null,
        youtube: msg.data.youtube ?? null,
        obs: msg.data.obs ?? EMPTY_OBS,
      }
    case 'youtube.info':
      return { ...state, youtube: msg.data }
    case 'youtube.quota':
      return state.youtube ? { ...state, youtube: { ...state.youtube, quota: msg.data } } : state
    case 'event':
      if (msg.data.kind === 'chat_delete' || msg.data.kind === 'chat_clear') {
        return { ...state, feed: applyRemoval(state.feed, msg.data) }
      }
      return { ...state, feed: insertSorted(state.feed, msg.data, state.chatPrefs.feed_history) }
    case 'status':
      return { ...state, status: { ...state.status, [msg.data.name]: msg.data } }
    case 'live_state':
      return { ...state, live: msg.data }
    case 'transcription':
      return { ...state, transcribing: msg.data.processing, transcribingSince: msg.data.processing ? msg.data.since : null }
    case 'obs':
      return { ...state, obs: { ...state.obs, ...msg.data } }
    case 'obs.stats':
      return { ...state, obs: { ...state.obs, ...msg.data } }
    case 'settings.changed':
      return {
        ...state,
        restartRequired: msg.data.restart_required,
        wizardCompleted:
          msg.data.section === 'wizard' ? Boolean(msg.data.values.completed) : state.wizardCompleted,
        chatPrefs:
          msg.data.section === 'chat' ? { ...DEFAULT_CHAT_PREFS, ...(msg.data.values as Partial<ChatPrefs>) } : state.chatPrefs,
        notifyPrefs:
          msg.data.section === 'notifications'
            ? { ...DEFAULT_NOTIFY_PREFS, ...(msg.data.values as Partial<NotifyPrefs>) }
            : state.notifyPrefs,
        replyDefault:
          msg.data.section === 'streamerbot'
            ? ((msg.data.values.default_reply_target as ReplyTarget) ?? state.replyDefault)
            : state.replyDefault,
      }
    default:
      return state
  }
}

// Live events (not the history in the hello snapshot), for notifications.
const eventListeners = new Set<(e: HubEvent) => void>()

export function useLiveEvents(fn: (e: HubEvent) => void): void {
  const ref = useRef(fn)
  ref.current = fn
  useEffect(() => {
    const listener = (e: HubEvent) => ref.current(e)
    eventListeners.add(listener)
    return () => {
      eventListeners.delete(listener)
    }
  }, [])
}

// The mic meter bypasses HubState so it doesn't re-render the whole dashboard.
const meterListeners = new Set<(m: ObsMeter | null) => void>()
let lastMeter: ObsMeter | null = null

function emitMeter(m: ObsMeter | null) {
  lastMeter = m
  meterListeners.forEach((fn) => fn(m))
}

export function useObsMeter(): ObsMeter | null {
  const [meter, setMeter] = useState<ObsMeter | null>(lastMeter)
  useEffect(() => {
    let stale: ReturnType<typeof setTimeout> | undefined
    const onMeter = (m: ObsMeter | null) => {
      setMeter(m)
      clearTimeout(stale)
      stale = setTimeout(() => setMeter(null), 1000) // OBS went quiet or away
    }
    meterListeners.add(onMeter)
    return () => {
      clearTimeout(stale)
      meterListeners.delete(onMeter)
    }
  }, [])
  return meter
}

export function useHub(): HubState {
  const [state, setState] = useState<HubState>(initial)

  useEffect(() => {
    let ws: WebSocket | null = null
    let closed = false
    let retry = 0
    let timer: ReturnType<typeof setTimeout> | undefined

    const connect = () => {
      const proto = location.protocol === 'https:' ? 'wss' : 'ws'
      ws = new WebSocket(`${proto}://${location.host}/ws`)
      ws.onopen = () => {
        retry = 0
        setState((s) => ({ ...s, connected: true }))
      }
      ws.onmessage = (m) => {
        const msg = JSON.parse(m.data as string) as Message | { type: 'obs.meter'; data: ObsMeter }
        if (msg.type === 'obs.meter') {
          emitMeter(msg.data) // 10 times a second: only the meter re-renders
          return
        }
        setState((s) => reduce(s, msg))
        if (msg.type === 'event') eventListeners.forEach((fn) => fn(msg.data))
      }
      ws.onclose = () => {
        setState((s) => ({ ...s, connected: false }))
        if (!closed) timer = setTimeout(connect, Math.min(10_000, 500 * 2 ** retry++))
      }
    }

    connect()
    return () => {
      closed = true
      clearTimeout(timer)
      ws?.close()
    }
  }, [])

  return state
}
