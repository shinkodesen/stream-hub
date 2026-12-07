import { useMemo, useRef, useState } from 'react'
import { feedRules } from '../format'
import { desktopSupported, notificationText, playChime, shouldNotify } from '../notify'
import type { HubState } from '../useHub'
import { useLiveEvents } from '../useHub'

const STORAGE_KEY = 'notifyOnThisDevice'
const CHIME_GAP_MS = 1500 // a burst (like a gift bomb) chimes once

/**
 * The per-device switch for notifications, in the top bar. What notifies is
 * set under Settings, Notifications; whether this browser pings is set here,
 * so the tablet and the PC can differ.
 */
export function NotificationBell({ hub }: { hub: HubState }) {
  const [on, setOn] = useState(() => localStorage.getItem(STORAGE_KEY) === 'true')
  const [permission, setPermission] = useState<NotificationPermission | 'unsupported'>(() =>
    desktopSupported() ? Notification.permission : 'unsupported',
  )
  const lastChime = useRef(0)
  const rules = useMemo(() => feedRules(hub.chatPrefs), [hub.chatPrefs])
  const prefs = hub.notifyPrefs

  useLiveEvents((e) => {
    if (!on || !shouldNotify(e, prefs, rules)) return
    const now = Date.now()
    if (prefs.sound && now - lastChime.current > CHIME_GAP_MS) {
      lastChime.current = now
      playChime(prefs.sound_volume)
    }
    const away = document.visibilityState !== 'visible' || !document.hasFocus()
    if (prefs.desktop && away && permission === 'granted') {
      const { title, body } = notificationText(e)
      try {
        new Notification(title, { body, tag: e.id, silent: prefs.sound })
      } catch {
        // Some browsers only allow notifications from a service worker.
      }
    }
  })

  const toggle = async () => {
    const next = !on
    setOn(next)
    localStorage.setItem(STORAGE_KEY, String(next))
    if (next) {
      if (prefs.sound) playChime(prefs.sound_volume) // also unlocks audio, which needs a click
      if (prefs.desktop && permission === 'default') setPermission(await Notification.requestPermission())
    }
  }

  const title = !on
    ? 'Notifications are off on this device. Click to turn them on.'
    : [
        'Notifications are on for this device.',
        prefs.desktop && permission === 'unsupported' ? 'This browser only allows sounds here (desktop notifications need this PC or HTTPS).' : '',
        prefs.desktop && permission === 'denied' ? 'Desktop notifications are blocked in the browser settings.' : '',
        'Click to turn them off. Pick events under Settings, Notifications.',
      ]
        .filter(Boolean)
        .join(' ')

  return (
    <button
      type="button"
      className={`bell${on ? ' bell-on' : ''}`}
      aria-pressed={on}
      aria-label="Notifications on this device"
      title={title}
      onClick={() => void toggle()}
    >
      <span aria-hidden>{on ? '🔔' : '🔕'}</span>
    </button>
  )
}
