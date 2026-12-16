import { useEffect, useState } from 'react'
import { api } from '../api'
import type { ObsState } from '../types'
import { useObsMeter } from '../useHub'

/**
 * A full-window mic mute button (/tp/mic), for Touch Portal's web view control.
 * It shows OBS's real mute state, so it stays right however the mic was muted
 * (OBS, a hotkey, an automation), and a tap toggles it through Stream Hub.
 */
export function MicButton({ obs, connected }: { obs: ObsState; connected: boolean }) {
  const mic = obs.mic
  const meter = useObsMeter()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    if (!error) return
    const id = setTimeout(() => setError(null), 4000)
    return () => clearTimeout(id)
  }, [error])

  let state: 'muted' | 'live' | 'unknown' = 'unknown'
  let label = 'MIC ?'
  let detail = 'OBS not connected'
  if (!connected) detail = 'Stream Hub offline'
  else if (obs.connected && mic && !mic.found) detail = `No "${mic.name}" in OBS`
  else if (obs.connected && mic) {
    state = mic.muted ? 'muted' : 'live'
    label = mic.muted ? 'MUTED' : 'MIC LIVE'
    detail = mic.name
  } else if (obs.connected) detail = 'Pick your mic in Settings, OBS'

  const live = state === 'live' && meter && mic && meter.input === mic.name ? meter : null
  const level = live ? live.level : 0

  const toggle = async () => {
    if (state === 'unknown' || busy || !mic) return
    setBusy(true)
    setError(null)
    try {
      await api('/api/obs/mute', { method: 'POST', body: { muted: !mic.muted } })
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <button
      type="button"
      className={`mic-button mic-button-${state}${busy ? ' busy' : ''}`}
      aria-pressed={state === 'muted'}
      disabled={state === 'unknown'}
      onClick={() => void toggle()}
    >
      <span className="mic-button-icon" aria-hidden>
        <svg viewBox="0 0 24 24">
          <path fill="currentColor" d="M12 14a3 3 0 0 0 3-3V5a3 3 0 0 0-6 0v6a3 3 0 0 0 3 3zm5-3a5 5 0 0 1-10 0H5a7 7 0 0 0 6 6.92V21h2v-3.08A7 7 0 0 0 19 11h-2z" />
          {state === 'muted' && <path stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" d="M4 3l16 18" />}
        </svg>
      </span>
      <span className="mic-button-label">{label}</span>
      <span className="mic-button-detail">{error ?? detail}</span>
      {state === 'live' && (
        <span className="mic-button-meter" aria-hidden>
          <span style={{ width: `${Math.round(level * 100)}%` }} />
        </span>
      )}
    </button>
  )
}
