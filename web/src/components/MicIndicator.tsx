import type { ObsState } from '../types'

/** Top-bar mic state from OBS, shown on every page. Muted is loud on purpose. */
export function MicIndicator({ obs }: { obs: ObsState }) {
  const mic = obs.mic
  let state: 'muted' | 'live' | 'unknown' = 'unknown'
  let label = 'Mic ?'
  let title = 'OBS isn\'t connected, so the mic state is unknown. Check Settings, OBS.'
  if (obs.connected && mic && !mic.found) {
    title = `OBS has no audio source named "${mic.name}". Pick your mic in Settings, OBS.`
  } else if (obs.connected && mic) {
    state = mic.muted ? 'muted' : 'live'
    label = mic.muted ? 'MUTED' : 'Mic on'
    title = `${mic.name} is ${mic.muted ? 'muted' : 'not muted'} in OBS`
  } else if (obs.connected) {
    title = 'OBS has no mic source. Pick your mic in Settings, OBS.'
  }
  return (
    <span className={`mic-ind mic-${state}`} role="status" aria-live="polite" title={title}>
      <span aria-hidden>{state === 'muted' ? '🔇' : '🎙️'}</span> {label}
    </span>
  )
}
