/**
 * Touch Portal web view pages (/tp/scenes, /tp/mixer, /tp/obs, /tp/mark, /tp/actions).
 * Each fills its web view, shows OBS's real state live, and acts through
 * Stream Hub's REST API, so the tablet needs no Touch Portal plugin.
 */
import { useEffect, useRef, useState } from 'react'
import { api } from '../api'
import type { DeckButton, DeckInfo, ObsOutput, ObsState } from '../types'
import { useObsMeter } from '../useHub'

/** Runs a command and keeps its last error for a few seconds. */
function useAction(): [(path: string, body?: unknown) => Promise<boolean>, string | null] {
  const [error, setError] = useState<string | null>(null)
  useEffect(() => {
    if (!error) return
    const id = setTimeout(() => setError(null), 4000)
    return () => clearTimeout(id)
  }, [error])
  const run = async (path: string, body?: unknown) => {
    setError(null)
    try {
      await api(path, { method: 'POST', body })
      return true
    } catch (e) {
      setError((e as Error).message)
      return false
    }
  }
  return [run, error]
}

function Offline({ obs, connected }: { obs: ObsState; connected: boolean }) {
  return <div className="tp-offline">{!connected ? 'Stream Hub offline' : !obs.connected ? 'OBS not connected' : null}</div>
}

// ----- scenes ---------------------------------------------------------------

/**
 * Scenes used inside other scenes (like "overlays" or "cameras") are building
 * blocks, not scenes you switch to, so they're left out unless named in ?scenes=.
 */
function switchableScenes(obs: ObsState, wanted: string[]): string[] {
  const names = obs.scenes.map((s) => s.name)
  if (wanted.length > 0) {
    const lower = new Map(names.map((n) => [n.toLowerCase(), n]))
    return wanted.map((w) => lower.get(w.toLowerCase())).filter((n): n is string => Boolean(n))
  }
  const nested = new Set(obs.scenes.flatMap((s) => s.items.map((i) => i.name)))
  return names.filter((n) => !nested.has(n))
}

export function TpScenes({ obs, connected, params }: { obs: ObsState; connected: boolean; params: URLSearchParams }) {
  const [run, error] = useAction()
  const [pending, setPending] = useState<string | null>(null)
  const wanted = (params.get('scenes') ?? '').split(',').map((s) => s.trim()).filter(Boolean)
  const scenes = switchableScenes(obs, wanted)
  if (!connected || !obs.connected) return <Offline obs={obs} connected={connected} />
  return (
    <div className="tp-view tp-scenes">
      <div className="tp-scene-grid">
        {scenes.map((name) => (
          <button
            key={name}
            type="button"
            className={`tp-scene${name === obs.current_scene ? ' on' : ''}${pending === name ? ' pending' : ''}`}
            onClick={async () => {
              setPending(name)
              await run('/api/obs/scene', { scene: name })
              setPending(null)
            }}
          >
            {name}
          </button>
        ))}
      </div>
      {error && <div className="tp-error">{error}</div>}
    </div>
  )
}

// ----- mixer ----------------------------------------------------------------

/** Slider position (0..1) to OBS's volume multiplier, and back: a cube feels like OBS's own fader. */
const toMul = (pos: number) => pos ** 3
const toPos = (mul: number) => Math.cbrt(Math.max(0, mul))

function formatDb(mul: number): string {
  if (mul <= 0.00001) return '-∞'
  const db = 20 * Math.log10(mul)
  return `${db > 0 ? '+' : ''}${db.toFixed(1)}`
}

/** Audio inputs in a scene and the scenes nested in it, in order, without repeats. */
function sceneAudio(obs: ObsState, scene: string | null): string[] {
  const audio = new Set(obs.inputs.map((i) => i.name))
  const byName = new Map(obs.scenes.map((s) => [s.name, s.items]))
  const out: string[] = []
  const seen = new Set<string>()
  const walk = (name: string) => {
    if (seen.has(name)) return
    seen.add(name)
    for (const item of byName.get(name) ?? []) {
      if (audio.has(item.name) && !out.includes(item.name)) out.push(item.name)
      else if (byName.has(item.name)) walk(item.name)
    }
  }
  if (scene) walk(scene)
  return out
}

/** dB (-60..0, like OBS's meters) to 0..1 up the bar. */
const meterPos = (db: number | null | undefined) => (db == null ? 0 : Math.min(1, Math.max(0, (db + 60) / 60)))
const PEAK_HOLD_MS = 1500
const SCALE = [0, -10, -20, -30, -40, -50, -60]

/**
 * OBS-style meters: one bar per channel (left and right for stereo), green up
 * to -20 dB, yellow to -9 dB, red above, drawn dim behind and bright up to the
 * peak, with a line holding each channel's recent peak.
 *
 * Kept light for the tablet's web view: two moving parts per channel (the
 * level and the peak line), each a short CSS transform glide between the
 * 10-a-second updates.
 */
function DualMeter({ channels, muted, scale, mono, horizontal = false }: { channels: (number | null)[][] | undefined; muted: boolean; scale: boolean; mono: boolean; horizontal?: boolean }) {
  const holds = useRef<{ db: number; at: number }[]>([])
  const now = Date.now()
  const peaks = (channels ?? []).map(([, p]) => p).filter((p): p is number => p != null)
  // Mono: one bar at the loudest channel's peak, and no peak line (one moving part).
  const chans = mono
    ? [[null, peaks.length ? Math.max(...peaks) : null]]
    : channels && channels.length ? channels.slice(0, 2) : [[null, null], [null, null]]
  const bars = chans.map(([, peak], i) => {
    const h = holds.current[i]
    if (peak != null && (!h || peak >= h.db || now - h.at > PEAK_HOLD_MS)) holds.current[i] = { db: peak, at: now }
    else if (h && now - h.at > PEAK_HOLD_MS) holds.current[i] = { db: -60, at: now }
    return { peak: meterPos(peak), hold: meterPos(holds.current[i]?.db) }
  })
  return (
    <div className={`tp-meters${muted ? ' muted' : ''}`} aria-hidden>
      {scale && (
        <div className="tp-scale">
          {SCALE.map((db) => (
            <span key={db} style={{ bottom: `${meterPos(db) * 100}%` }}>{db}</span>
          ))}
        </div>
      )}
      {bars.map((b, i) => (
        <div key={i} className="tp-meter-bar">
          <span className="tp-meter-cover" style={{ transform: horizontal ? `translateX(${b.peak * 100}%)` : `translateY(${-b.peak * 100}%)` }} />
          {!mono && (
            <span className="tp-meter-track hold" style={{ transform: horizontal ? `translateX(${b.hold * 100}%)` : `translateY(${(1 - b.hold) * 100}%)`, opacity: b.hold > 0 ? 1 : 0 }}>
              <span className="tp-meter-hold" />
            </span>
          )}
        </div>
      ))}
    </div>
  )
}

/**
 * A vertical fader: drag anywhere on it (pointer events, so it works the same
 * with a finger in Touch Portal's web view and with a mouse). Drawn thin like
 * OBS's slider; the touch area is wider than the groove.
 */
function VFader({ name, mul, muted, onSet, horizontal = false }: { name: string; mul: number; muted: boolean; onSet: (mul: number) => void; horizontal?: boolean }) {
  // While dragging, the fader follows the finger, not OBS's echo of earlier values.
  const [drag, setDrag] = useState<number | null>(null)
  const track = useRef<HTMLDivElement>(null)
  const last = useRef(0)
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)
  const pos = drag ?? toPos(mul)
  const send = (p: number, final = false) => {
    clearTimeout(timer.current)
    const wait = final ? 0 : Math.max(0, 80 - (Date.now() - last.current))
    timer.current = setTimeout(() => {
      last.current = Date.now()
      onSet(toMul(p))
    }, wait)
  }
  const at = (e: { clientX: number; clientY: number }) => {
    const r = track.current!.getBoundingClientRect()
    const p = horizontal ? (e.clientX - r.left) / r.width : (r.bottom - e.clientY) / r.height
    return Math.min(1, Math.max(0, p))
  }
  const end = () => {
    if (drag !== null) send(drag, true)
    setTimeout(() => setDrag(null), 400)
  }
  return (
    <div
      ref={track}
      className={`tp-vfader${horizontal ? ' horiz' : ''}${muted ? ' muted' : ''}`}
      role="slider"
      tabIndex={0}
      aria-label={`${name} volume`}
      aria-orientation={horizontal ? 'horizontal' : 'vertical'}
      aria-valuemin={0}
      aria-valuemax={100}
      aria-valuenow={Math.round(pos * 100)}
      aria-valuetext={`${formatDb(toMul(pos))} dB`}
      onPointerDown={(e) => {
        e.currentTarget.setPointerCapture(e.pointerId)
        const p = at(e)
        setDrag(p)
        send(p)
      }}
      onPointerMove={(e) => {
        if (drag === null) return
        const p = at(e)
        setDrag(p)
        send(p)
      }}
      onPointerUp={end}
      onPointerCancel={end}
      onKeyDown={(e) => {
        const step = e.key === 'ArrowUp' || e.key === 'ArrowRight' ? 0.02 : e.key === 'ArrowDown' || e.key === 'ArrowLeft' ? -0.02 : 0
        if (!step) return
        e.preventDefault()
        send(Math.min(1, Math.max(0, toPos(mul) + step)), true)
      }}
    >
      <span className="tp-vfader-groove" aria-hidden>
        <span className="tp-vfader-fill" style={horizontal ? { width: `${pos * 100}%` } : { height: `${pos * 100}%` }} />
      </span>
      <span className="tp-vfader-knob" style={horizontal ? { left: `${pos * 100}%` } : { bottom: `${pos * 100}%` }} aria-hidden />
    </div>
  )
}

/**
 * Channel strips side by side, laid out like OBS's vertical mixer: name, volume,
 * the meters next to the fader, then mute. The mic first, then the current
 * scene's audio. ?inputs=a,b,c shows exactly those audio sources instead, in
 * that order, whatever the scene. ?labels=x,y,z gives them short names (same
 * order), for a narrow tile; the mic is always "Mic".
 */
export function TpMixer({ obs, connected, params }: { obs: ObsState; connected: boolean; params?: URLSearchParams }) {
  const [run, error] = useAction()
  const meter = useObsMeter()
  if (!connected || !obs.connected) return <Offline obs={obs} connected={connected} />

  const inputs = new Map(obs.inputs.map((i) => [i.name, i]))
  const mic = obs.mic?.found ? obs.mic.name : null
  const pinned = (params?.get('inputs') ?? '').split(',').map((s) => s.trim()).filter(Boolean)
  const others = pinned.length ? pinned.filter((n) => inputs.has(n)) : sceneAudio(obs, obs.current_scene)
  const strips = [...(mic ? [mic] : []), ...others.filter((n) => n !== mic)]
  const short = (params?.get('labels') ?? '').split(',').map((s) => s.trim())
  const label = (name: string) => (name === mic ? 'Mic' : short[pinned.indexOf(name)] || name)
  const micMuted = Boolean(mic && inputs.get(mic)?.muted)
  // The dB scale only on the first strip, as OBS does once per mixer, and not when strips are narrow.
  const wide = typeof window !== 'undefined' && window.innerWidth / Math.max(1, strips.length) >= 52
  // One bar per source by default (lightest for a tablet); ?meters=2 for left and right.
  const mono = params?.get('meters') !== '2'
  // ?layout=h: one row per source, like OBS's horizontal mixer.
  const horizontal = params?.get('layout') === 'h'

  return (
    <div className={`tp-view tp-mixer${horizontal ? ' horiz' : ''}${micMuted ? ' mic-muted' : ''}`}>
      <div className="tp-mixer-head">
        <span>{obs.current_scene ?? 'Mixer'}</span>
        {micMuted && <span className="tp-mixer-alert">MIC MUTED</span>}
      </div>
      <div className="tp-strips">
        {strips.map((name, i) => {
          const input = inputs.get(name)
          const muted = Boolean(input?.muted)
          const mul = input?.volume_mul ?? 1
          return (
            <div key={name} className={`tp-strip${muted ? ' muted' : ''}${name === mic ? ' mic' : ''}`}>
              <span className="tp-strip-name" title={name}>{label(name)}</span>
              <span className="tp-strip-db">{formatDb(mul)}<span className="tp-unit"> dB</span></span>
              <div className="tp-strip-body">
                <DualMeter channels={meter?.channels?.[name]} muted={muted} scale={!horizontal && wide && i === 0} mono={mono} horizontal={horizontal} />
                {/* The mic gets no fader: its level is set once, it only needs mute. */}
                {name !== mic && (
                  <VFader name={name} mul={mul} muted={muted} horizontal={horizontal} onSet={(m) => void run('/api/obs/volume', { input: name, mul: m })} />
                )}
              </div>
              <button
                type="button"
                className={`tp-mute${muted ? ' on' : ''}`}
                aria-pressed={muted}
                aria-label={muted ? `Unmute ${name}` : `Mute ${name}`}
                onClick={() => void run('/api/obs/mute', { input: name, muted: !muted })}
              >
                {muted ? '🔇' : '🔊'}
              </button>
            </div>
          )
        })}
      </div>
      {error && <div className="tp-error">{error}</div>}
    </div>
  )
}

// ----- OBS outputs ----------------------------------------------------------

const STATE_LABELS: Record<string, string> = {
  on: 'LIVE',
  off: 'Off',
  starting: 'Starting…',
  stopping: 'Stopping…',
  reconnecting: 'Reconnecting…',
  paused: 'Paused',
}

/** Stream or record: tap once to arm, again within 3 s to start or stop. A stray tap does nothing. */
function Output({ label, output, timecode, path, onLabel }: { label: string; output: ObsOutput; timecode?: string | null; path: string; onLabel: string }) {
  const [run, error] = useAction()
  const [armed, setArmed] = useState(false)
  useEffect(() => {
    if (!armed) return
    const id = setTimeout(() => setArmed(false), 3000)
    return () => clearTimeout(id)
  }, [armed])
  const state = output.state === 'on' ? onLabel : STATE_LABELS[output.state] ?? output.state
  const busy = output.state === 'starting' || output.state === 'stopping'
  return (
    <button
      type="button"
      className={`tp-output${output.active ? ' on' : ''}${armed ? ' armed' : ''}`}
      disabled={busy}
      onClick={async () => {
        if (!armed) return setArmed(true)
        setArmed(false)
        await run(path, { action: output.active ? 'stop' : 'start' })
      }}
    >
      <span className="tp-output-label">{label}</span>
      <span className="tp-output-state">
        {error ?? (armed ? `Tap again to ${output.active ? 'stop' : 'start'}` : state)}
        {!armed && !error && output.active && timecode ? ` · ${timecode.split('.')[0]}` : ''}
      </span>
    </button>
  )
}

export function TpObs({ obs, connected }: { obs: ObsState; connected: boolean }) {
  if (!connected || !obs.connected) return <Offline obs={obs} connected={connected} />
  const stats = obs.stats
  return (
    <div className="tp-view tp-obs">
      <div className="tp-outputs">
        <Output label="Stream" onLabel="LIVE" output={obs.stream} timecode={stats?.stream_timecode} path="/api/obs/stream" />
        <Output label="Record" onLabel="REC" output={obs.record} timecode={stats?.record_timecode} path="/api/obs/record" />
      </div>
      <div className={`tp-obs-foot${obs.warnings.length ? ' warn' : ''}`}>
        {obs.warnings.length
          ? obs.warnings.map((w) => w.text).join(' · ')
          : stats
            ? `${stats.fps} fps · CPU ${stats.cpu}%${stats.dropped_pct !== null ? ` · dropped ${stats.dropped_pct}%` : ''}`
            : ''}
      </div>
    </div>
  )
}

// ----- mark -----------------------------------------------------------------

/** Marks this moment on the session timeline (it also shows in the chat panel). */
export function TpMark({ connected }: { connected: boolean }) {
  const [run, error] = useAction()
  const [done, setDone] = useState<string | null>(null)
  useEffect(() => {
    if (!done) return
    const id = setTimeout(() => setDone(null), 2500)
    return () => clearTimeout(id)
  }, [done])
  return (
    <button
      type="button"
      className={`tp-view tp-mark${done ? ' done' : ''}`}
      disabled={!connected}
      onClick={async () => {
        if (await run('/api/markers', { label: '' })) {
          setDone(new Date().toLocaleTimeString([], { hour: 'numeric', minute: '2-digit', second: '2-digit' }))
        }
      }}
    >
      <span className="tp-mark-icon" aria-hidden>🔖</span>
      <span className="tp-mark-label">{done ? 'Marked' : 'Mark'}</span>
      <span className="tp-mark-sub">{error ?? (done ? done : connected ? 'this moment' : 'Stream Hub offline')}</span>
    </button>
  )
}

// ----- deck buttons -----------------------------------------------------------

const ACTION_ICONS: Record<string, string> = {
  sound: '🔊', chat: '💬', sb_action: '⚡', obs_scene: '🎬', obs_source: '👁', obs_mute: '🔇', marker: '🔖',
}

/** Black or white text, whichever reads better on the button colour. */
function textOn(hex: string): string {
  const n = parseInt(hex.slice(1), 16)
  const [r, g, b] = [(n >> 16) & 255, (n >> 8) & 255, n & 255]
  return 0.299 * r + 0.587 * g + 0.114 * b > 150 ? '#111' : '#fff'
}

function DeckKey({ button }: { button: DeckButton }) {
  const [state, setState] = useState<'idle' | 'busy' | 'ok' | 'error'>('idle')
  const [message, setMessage] = useState('')
  useEffect(() => {
    if (state !== 'ok' && state !== 'error') return
    const id = setTimeout(() => setState('idle'), state === 'ok' ? 900 : 3000)
    return () => clearTimeout(id)
  }, [state])
  return (
    <button
      type="button"
      className={`tp-key tp-key-${state}`}
      style={{ background: button.color, color: textOn(button.color) }}
      onClick={async () => {
        if (state === 'busy') return
        setState('busy')
        try {
          await api(`/api/deck/${button.id}/press`, { method: 'POST' })
          setState('ok')
        } catch (e) {
          setMessage((e as Error).message)
          setState('error')
        }
      }}
    >
      <span className="tp-key-icon" aria-hidden>{ACTION_ICONS[button.action] ?? '•'}</span>
      <span className="tp-key-label">{button.label}</span>
      {state === 'error' && <span className="tp-key-msg">{message}</span>}
    </button>
  )
}

/**
 * A grid of deck buttons from Settings, Deck buttons. ?group= picks which ones
 * (default "main"); ?cols= sets the columns (default: fit about 110 px each).
 * Re-reads the list every few seconds, so edits show up without touching the tablet.
 */
export function TpActions({ connected, params }: { connected: boolean; params: URLSearchParams }) {
  const group = (params.get('group') || 'main').toLowerCase()
  const cols = Number(params.get('cols')) || 0
  const [buttons, setButtons] = useState<DeckButton[] | null>(null)
  useEffect(() => {
    const load = () => api<DeckInfo>('/api/deck').then((r) => setButtons(r.buttons.filter((b) => b.group === group)), () => {})
    void load()
    const id = setInterval(load, 5000)
    return () => clearInterval(id)
  }, [group])
  if (!connected && !buttons) return <div className="tp-offline">Stream Hub offline</div>
  if (buttons && buttons.length === 0) {
    return <div className="tp-offline">No buttons in "{group}" yet. Add them in Stream Hub: Settings, Deck buttons.</div>
  }
  return (
    <div className="tp-view tp-actions">
      <div className="tp-key-grid" style={cols ? { gridTemplateColumns: `repeat(${cols}, minmax(0, 1fr))` } : undefined}>
        {(buttons ?? []).map((b) => (
          <DeckKey key={b.id} button={b} />
        ))}
      </div>
    </div>
  )
}
