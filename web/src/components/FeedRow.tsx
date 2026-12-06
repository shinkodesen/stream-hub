import type { HubEvent } from '../types'
import { BIG_KINDS, EVENT_ICONS, PLATFORM_LABELS, describeEvent, formatTime } from '../format'

function PlatformTag({ platform }: { platform: HubEvent['platform'] }) {
  if (platform === 'hub' || platform === 'obs') return null
  const cls = platform === 'twitch' ? 'tag-twitch' : 'tag-youtube'
  return <span className={`tag ${cls}`}>{PLATFORM_LABELS[platform]}</span>
}

function UserName({ e }: { e: HubEvent }) {
  if (!e.user) return null
  return (
    <span className="user" style={e.user.color ? { color: e.user.color } : undefined}>
      {e.user.display_name}
    </span>
  )
}

export function FeedRow({ e }: { e: HubEvent }) {
  const time = <span className="ts">{formatTime(e.ts)}</span>

  if (e.kind === 'chat') {
    const bot = e.user?.is_bot
    return (
      <div className={`row row-chat${bot ? ' row-bot' : ''}`}>
        {time}
        <span className="icon" aria-hidden>{bot ? '🤖' : '💬'}</span>
        <span className="body">
          <PlatformTag platform={e.platform} />
          <UserName e={e} />
          <span className="sep">: </span>
          <span className="text">{e.payload.text}</span>
        </span>
      </div>
    )
  }

  if (e.kind === 'transcript') {
    return (
      <div className="row row-voice">
        {time}
        <span className="icon" aria-hidden>🎙️</span>
        <span className="body text">{e.payload.text}</span>
      </div>
    )
  }

  const big = BIG_KINDS.has(e.kind)
  const message: string | undefined = e.payload.message
  const recipients: string[] | undefined = e.payload.recipients
  return (
    <div className={`row row-event${big ? ' row-big' : ''} kind-${e.kind}`}>
      {time}
      <span className="icon" aria-hidden>{EVENT_ICONS[e.kind] ?? '•'}</span>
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
