import type { ChatPrefs, HubEvent, Platform } from './types'

export function formatTime(ts: string): string {
  return new Date(ts).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false })
}

export function formatDateTime(ts: string | null): string {
  if (!ts) return '—'
  return new Date(ts).toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' })
}

export function formatBytes(n: number): string {
  if (n < 1024) return `${n} B`
  if (n < 1024 ** 2) return `${(n / 1024).toFixed(1)} KB`
  if (n < 1024 ** 3) return `${(n / 1024 ** 2).toFixed(1)} MB`
  return `${(n / 1024 ** 3).toFixed(2)} GB`
}

export const PLATFORM_LABELS: Record<Platform, string> = {
  twitch: 'Twitch',
  youtube: 'YouTube',
  'youtube-vertical': 'YouTube (vertical)',
  obs: 'OBS',
  hub: 'Hub',
}

export function tierLabel(tier: unknown): string {
  const t = String(tier ?? '1000')
  if (t === 'prime') return 'Prime'
  const n = Number(t) / 1000
  return Number.isFinite(n) && n >= 1 ? `Tier ${n}` : 'Tier 1'
}

/** Kinds shown as a highlighted card rather than a single line. */
export const BIG_KINDS = new Set([
  'subscribe', 'resub', 'gift_subs', 'cheer', 'raid', 'member', 'member_milestone',
  'gift_members', 'superchat', 'supersticker',
])

export const EVENT_ICONS: Record<string, string> = {
  follow: '⭐',
  subscribe: '💜',
  resub: '💜',
  gift_subs: '🎁',
  cheer: '💎',
  raid: '🚀',
  redemption: '🎟️',
  member: '🟢',
  member_milestone: '🟢',
  gift_members: '🎁',
  superchat: '💰',
  supersticker: '💰',
  stream_state: '📡',
  marker: '📍',
  chat_notice: '🔔',
}

const NOTICE_ICONS: Record<string, string> = { watch_streak: '🔥', announcement: '📣', charity_donation: '💝' }

export function eventIcon(e: HubEvent): string {
  if (e.kind === 'chat_notice') return NOTICE_ICONS[e.payload.notice] ?? EVENT_ICONS.chat_notice
  return EVENT_ICONS[e.kind] ?? '•'
}

export function describeEvent(e: HubEvent): string {
  const p = e.payload
  switch (e.kind) {
    case 'follow':
      return 'followed'
    case 'subscribe':
      return `subscribed (${tierLabel(p.tier)})`
    case 'resub':
      return `resubscribed (${tierLabel(p.tier)}) · ${p.months ?? '?'} months`
    case 'gift_subs':
      return `gifted ${p.count} ${tierLabel(p.tier)} sub${p.count === 1 ? '' : 's'}`
    case 'cheer':
      return `cheered ${p.bits} bits`
    case 'raid':
      return `raided with ${p.viewers} viewer${p.viewers === 1 ? '' : 's'}`
    case 'redemption':
      return `redeemed ${p.reward}${p.cost ? ` (${p.cost})` : ''}`
    case 'member':
      return `${p.upgrade ? 'upgraded their membership' : 'became a member'}${p.level ? ` (${p.level})` : ''}`
    case 'member_milestone':
      return `member for ${p.months} months${p.level ? ` (${p.level})` : ''}`
    case 'gift_members':
      return `gifted ${p.count} membership${p.count === 1 ? '' : 's'}${p.level ? ` (${p.level})` : ''}`
    case 'superchat':
      return `Super Chat ${p.display ?? ''}`
    case 'supersticker':
      return `Super Sticker ${p.display ?? ''}${p.sticker ? `: ${p.sticker}` : ''}`
    case 'stream_state':
      return `${PLATFORM_LABELS[e.platform] ?? e.platform} went ${p.live ? 'live' : 'offline'}`
    case 'marker':
      return p.label ? `Marker: ${p.label}` : 'Marker'
    case 'chat_notice':
      return p.summary || p.system_message || 'chat notice'
    default:
      return e.kind
  }
}

function nameSet(csv: string): Set<string> {
  return new Set(csv.split(',').map((n) => n.trim().toLowerCase().replace(/^@/, '')).filter(Boolean))
}

/** Feed rules from the Chat feed settings, prepared once per settings change. */
export interface FeedRules {
  prefs: ChatPrefs
  bots: Set<string>
  ignored: Set<string>
}

export function feedRules(prefs: ChatPrefs): FeedRules {
  return { prefs, bots: nameSet(prefs.bot_names), ignored: nameSet(prefs.ignored_users) }
}

export function isBot(e: HubEvent, rules: FeedRules): boolean {
  return Boolean(e.user && (e.user.is_bot || rules.bots.has(e.user.login.toLowerCase())))
}

/** Whether an item shows in the feed. Hidden items are still saved. */
export function isShown(e: HubEvent, rules: FeedRules): boolean {
  const p = rules.prefs
  const login = e.user?.login.toLowerCase() ?? ''
  switch (e.kind) {
    case 'chat':
      if (rules.ignored.has(login)) return false
      return !(p.bot_messages === 'hide' && isBot(e, rules))
    case 'follow':
      return p.show_follows
    case 'chat_notice':
      return p.show_chat_notices ?? true
    case 'subscribe':
    case 'resub':
      return p.show_subs
    case 'gift_subs':
      return p.show_gift_subs
    case 'cheer':
      return p.show_cheers && Number(e.payload.bits ?? 0) >= p.min_cheer_bits
    case 'raid':
      return p.show_raids && Number(e.payload.viewers ?? 0) >= p.min_raid_viewers
    case 'redemption':
      return p.show_redemptions
    case 'member':
    case 'member_milestone':
    case 'gift_members':
      return p.show_memberships
    case 'superchat':
    case 'supersticker':
      return p.show_superchats && Number(e.payload.amount ?? 0) >= p.min_superchat_amount
    default:
      return true
  }
}

export function isPinnable(e: HubEvent, rules: FeedRules): boolean {
  const p = rules.prefs
  if (e.kind === 'raid') return p.pin_raids
  if (e.kind === 'gift_subs') return p.pin_gift_subs_at > 0 && Number(e.payload.count) >= p.pin_gift_subs_at
  if (e.kind === 'gift_members') return p.pin_gift_members_at > 0 && Number(e.payload.count) >= p.pin_gift_members_at
  if (e.kind === 'superchat' || e.kind === 'supersticker') {
    return p.pin_superchats_at > 0 && Number(e.payload.amount ?? 0) >= p.pin_superchats_at
  }
  return false
}
