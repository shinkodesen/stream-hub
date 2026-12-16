import type { HubEvent } from '../types'
import { BIG_KINDS, PLATFORM_LABELS, describeEvent, eventIcon, formatTime } from '../format'

function PlatformTag({ platform }: { platform: HubEvent['platform'] }) {
  if (platform === 'hub' || platform === 'obs') return null
  const cls = platform === 'twitch' ? 'tag-twitch' : 'tag-youtube'
  return <span className={`tag ${cls}`}>{PLATFORM_LABELS[platform]}</span>
}

/** Chat icon: a speech bubble in the platform's color (purple Twitch, red YouTube) instead of a text tag. */
function ChatBubble({ platform }: { platform: HubEvent['platform'] }) {
  const label = PLATFORM_LABELS[platform] ?? platform
  const cls = platform === 'twitch' ? 'bubble-twitch' : platform.startsWith('youtube') ? 'bubble-youtube' : 'bubble-other'
  return (
    <span className={`icon chat-bubble ${cls}`} role="img" aria-label={label} title={label}>
      <svg viewBox="0 0 24 24" width="16" height="16" aria-hidden>
        <path fill="currentColor" d="M4 3h16a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2h-8l-5 4v-4H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2z" />
      </svg>
    </span>
  )
}

function UserName({ e }: { e: HubEvent }) {
  if (!e.user) return null
  return (
    <span className="user" style={e.user.color ? { color: e.user.color } : undefined}>
      {e.user.display_name}
    </span>
  )
}

interface Fragment {
  type: 'text' | 'emote' | 'mention' | 'cheermote'
  text: string
  url?: string
}

function ChatText({ e }: { e: HubEvent }) {
  const fragments: Fragment[] | undefined = e.payload.fragments
  if (!fragments) return <span className="text">{e.payload.text}</span>
  return (
    <span className="text">
      {fragments.map((f, i) => {
        if (f.type === 'emote' && f.url) {
          return <img key={i} className="emote" src={f.url} alt={f.text} title={f.text} loading="lazy" />
        }
        if (f.type === 'mention') return <span key={i} className="mention">{f.text}</span>
        if (f.type === 'cheermote') return <span key={i} className="cheermote">{f.text}</span>
        return <span key={i}>{f.text}</span>
      })}
    </span>
  )
}

/** Shown in the feed while a phrase of your voice is being transcribed. */
export function TranscribingRow({ since }: { since: string | null }) {
  return (
    <div className="row row-voice row-transcribing" role="status">
      <span className="ts">{since ? formatTime(since) : ''}</span>
      <span className="icon" aria-hidden>🎙️</span>
      <span className="body text">Transcribing…</span>
    </div>
  )
}

/**
 * Several voice segments in a row, shown as one entry (the dashboard merges
 * them until chat or an event comes in). Low-confidence parts are dimmed.
 */
export function VoiceGroupRow({ segments }: { segments: HubEvent[] }) {
  const allLow = segments.every((s) => s.payload.hidden)
  return (
    <div className={`row row-voice${allLow ? ' row-voice-low' : ''}`}>
      <span className="ts">{formatTime(segments[0].ts)}</span>
      <span className="icon" aria-hidden>🎙️</span>
      <span className="body text">
        {segments.map((s, i) => (
          <span
            key={s.id}
            className={s.payload.hidden && !allLow ? 'voice-part-low' : undefined}
            title={`${formatTime(s.ts)}${s.payload.hidden ? ' · low confidence' : ''}`}
          >
            {i > 0 && ' '}
            {s.payload.text}
          </span>
        ))}
        {allLow && <span className="low-tag">low confidence</span>}
      </span>
    </div>
  )
}

/**
 * bot: how a bot message shows ('show' or 'dim'; hidden ones aren't rendered).
 * time: replaces the clock time (e.g. a VOD offset on the timeline).
 */
export function FeedRow({ e, bot = false, dimBots = true, time: timeText }: { e: HubEvent; bot?: boolean; dimBots?: boolean; time?: string }) {
  const time = <span className="ts">{timeText ?? formatTime(e.ts)}</span>

  if (e.kind === 'chat') {
    const reply: { user?: string; text?: string } | undefined = e.payload.reply_to
    const removed = Boolean(e.payload.removed)
    return (
      <div className={`row row-chat${bot && dimBots ? ' row-bot' : ''}${removed ? ' row-deleted' : ''}`}>
        {time}
        {bot ? (
          <span className="icon" role="img" aria-label={`${PLATFORM_LABELS[e.platform] ?? e.platform} bot`} title={PLATFORM_LABELS[e.platform]}>🤖</span>
        ) : (
          <ChatBubble platform={e.platform} />
        )}
        <span className="body">
          {reply && (
            <span className="reply-to" title={reply.text}>
              ↪ {reply.user}: {reply.text}
            </span>
          )}
          <UserName e={e} />
          <span className="sep">: </span>
          <span className="chat-text"><ChatText e={e} /></span>
          {removed && <span className="removed">removed by a moderator</span>}
        </span>
      </div>
    )
  }

  if (e.kind === 'transcript') {
    const low = Boolean(e.payload.hidden)
    return (
      <div className={`row row-voice${low ? ' row-voice-low' : ''}`} title={low ? 'Low confidence: probably not speech, or misheard' : undefined}>
        {time}
        <span className="icon" aria-hidden>🎙️</span>
        <span className="body text">
          {e.payload.text}
          {low && <span className="low-tag">low confidence</span>}
        </span>
      </div>
    )
  }

  const big = BIG_KINDS.has(e.kind)
  const message: string | undefined = e.payload.message
  const recipients: string[] | undefined = e.payload.recipients
  return (
    <div className={`row row-event${big ? ' row-big' : ''} kind-${e.kind}`}>
      {time}
      <span className="icon" aria-hidden>{eventIcon(e)}</span>
      <span className="body">
        <PlatformTag platform={e.platform} />
        <UserName e={e} /> {describeEvent(e)}
        {message && <span className="event-message">“{message}”</span>}
        {recipients && recipients.length > 0 && (
          <details className="recipients">
            <summary>
              To {recipients.slice(0, 3).join(', ')}
              {recipients.length > 3 ? ` and ${recipients.length - 3} more` : ''}
            </summary>
            {recipients.join(', ')}
          </details>
        )}
      </span>
    </div>
  )
}
