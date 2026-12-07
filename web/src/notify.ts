import { type FeedRules, PLATFORM_LABELS, describeEvent, isBot, isShown } from './format'
import type { HubEvent, NotifyPrefs } from './types'

/**
 * Whether a live event should ping. Follows the feed rules first: anything the
 * feed hides (by kind, threshold, ignored user or bot) never notifies.
 */
export function shouldNotify(e: HubEvent, prefs: NotifyPrefs, rules: FeedRules): boolean {
  if (!isShown(e, rules) || isBot(e, rules)) return false
  const p = e.payload
  const num = (v: unknown) => Number(v ?? 0)
  switch (e.kind) {
    case 'follow':
      return prefs.notify_follows
    case 'subscribe':
    case 'resub':
      return prefs.notify_subs
    case 'gift_subs':
      return prefs.notify_gift_subs && num(p.count) >= prefs.min_gift_count
    case 'cheer':
      return prefs.notify_cheers && num(p.bits) >= prefs.min_cheer_bits
    case 'raid':
      return prefs.notify_raids && num(p.viewers) >= prefs.min_raid_viewers
    case 'redemption':
      return prefs.notify_redemptions
    case 'member':
    case 'member_milestone':
      return prefs.notify_memberships
    case 'gift_members':
      return prefs.notify_memberships && num(p.count) >= prefs.min_gift_count
    case 'superchat':
    case 'supersticker':
      return prefs.notify_superchats && num(p.amount) >= prefs.min_superchat_amount
    case 'stream_state':
      return prefs.notify_live
    default:
      return false // chat, voice, markers and system rows never ping
  }
}

export function notificationText(e: HubEvent): { title: string; body: string } {
  const platform = PLATFORM_LABELS[e.platform] ?? e.platform
  const who = e.user?.display_name
  const what = describeEvent(e)
  const message = typeof e.payload.message === 'string' ? e.payload.message : ''
  return { title: who ? `${who} ${what}` : what, body: [platform, message].filter(Boolean).join(' · ') }
}

let audio: AudioContext | null = null

/** A soft two-note chime made with Web Audio, so there's no sound file to ship. */
export function playChime(volumePercent: number): void {
  if (volumePercent <= 0) return
  try {
    audio ??= new AudioContext()
    if (audio.state === 'suspended') void audio.resume()
    const now = audio.currentTime
    const peak = 0.25 * (Math.min(100, volumePercent) / 100)
    ;[880, 1320].forEach((freq, i) => {
      const osc = audio!.createOscillator()
      const gain = audio!.createGain()
      osc.type = 'sine'
      osc.frequency.value = freq
      const start = now + i * 0.12
      gain.gain.setValueAtTime(0, start)
      gain.gain.linearRampToValueAtTime(peak, start + 0.02)
      gain.gain.exponentialRampToValueAtTime(0.0001, start + 0.5)
      osc.connect(gain).connect(audio!.destination)
      osc.start(start)
      osc.stop(start + 0.55)
    })
  } catch {
    // No audio device or Web Audio: nothing to do.
  }
}

export function desktopSupported(): boolean {
  return typeof Notification !== 'undefined' && window.isSecureContext
}
