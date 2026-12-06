import type { HubEvent, Platform } from './types'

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
      return `became a member${p.level ? ` (${p.level})` : ''}`
    case 'member_milestone':
      return `member for ${p.months} months`
    case 'gift_members':
      return `gifted ${p.count} membership${p.count === 1 ? '' : 's'}`
    case 'superchat':
      return `Super Chat ${p.display ?? ''}`
    case 'supersticker':
      return `Super Sticker ${p.display ?? ''}`
    case 'stream_state':
      return `${PLATFORM_LABELS[e.platform] ?? e.platform} went ${p.live ? 'live' : 'offline'}`
    default:
      return e.kind
  }
}

export function isPinnable(e: HubEvent): boolean {
  return e.kind === 'raid' || (e.kind === 'gift_subs' && Number(e.payload.count) >= 5)
}
