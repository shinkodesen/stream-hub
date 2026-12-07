import { useState } from 'react'
import { api } from '../api'
import type { ConnectorStatus, ObsOutput, ObsState } from '../types'
import { useObsMeter } from '../useHub'

const OUTPUT_LABELS: Record<string, string> = {
  off: 'Off',
  starting: 'Starting…',
  stopping: 'Stopping…',
  reconnecting: 'Reconnecting…',
  paused: 'Paused',
}

/** Runs a command; `busy(path)` is true while one for that endpoint is in flight. */
function useCommand(): [(path: string, body?: unknown) => Promise<void>, string | null, (path: string) => boolean] {
  const [error, setError] = useState<string | null>(null)
  const [inFlight, setInFlight] = useState<string[]>([])
  const run = async (path: string, body?: unknown) => {
    setError(null)
    setInFlight((cur) => [...cur, path])
    try {
      await api(path, { method: 'POST', body })
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setInFlight((cur) => {
        const i = cur.indexOf(path)
        return i < 0 ? cur : [...cur.slice(0, i), ...cur.slice(i + 1)]
      })
    }
  }
  return [run, error, (path: string) => inFlight.includes(path)]
}

function MicMeter({ mic }: { mic: NonNullable<ObsState['mic']> }) {
  const meter = useObsMeter()
  const live = meter && meter.input === mic.name ? meter : null
  const level = mic.muted || !live ? 0 : live.level
  const hot = live && live.db !== null && live.db > -3
  return (
    <div
      className={`obs-meter${mic.muted ? ' muted' : ''}`}
      role="meter"
      aria-label={`${mic.name} level`}
      aria-valuemin={0}
      aria-valuemax={1}
      aria-valuenow={level}
      title={live?.db != null ? `${live.db} dB` : undefined}
    >
      <div className={`obs-meter-fill${hot ? ' hot' : ''}`} style={{ width: `${Math.round(level * 100)}%` }} />
    </div>
  )
}

function OutputButton({
  label,
  onLabel,
  output,
  timecode,
  confirmFirst,
  onRun,
  busy,
}: {
  label: string
  onLabel: string
  output: ObsOutput
  timecode: string | null | undefined
  confirmFirst: boolean
  onRun: (action: 'start' | 'stop') => void
  busy: boolean
}) {
  const action = output.active ? 'stop' : 'start'
  const verb = output.active ? 'Stop' : 'Start'
  const state = output.state === 'on' ? onLabel : OUTPUT_LABELS[output.state] ?? output.state
  return (
    <div className={`obs-output${output.active ? ' on' : ''}`}>
      <div>
        <div className="obs-output-label">{label}</div>
        <div className="small muted">
          {state}
          {output.active && timecode ? ` · ${timecode.split('.')[0]}` : ''}
        </div>
      </div>
      <button
        type="button"
        className={`btn btn-small${output.active ? ' btn-danger' : ''}`}
        disabled={busy || output.state === 'starting' || output.state === 'stopping'}
        onClick={() => {
          if (confirmFirst && !confirm(`${verb} ${label.toLowerCase()}?`)) return
          onRun(action)
        }}
      >
        {verb}
      </button>
    </div>
  )
}

export function ObsCard({ obs, status }: { obs: ObsState; status?: ConnectorStatus }) {
  const [run, error, busy] = useCommand()
  const [showSources, setShowSources] = useState(false)

  if (!obs.connected) {
    return (
      <section className="card">
        <h2>OBS</h2>
        <p className="muted small">{status?.detail ?? 'Not connected'}</p>
        {status?.state === 'disabled' || status?.state === 'error' ? (
          <a className="btn btn-small" href="#/settings" onClick={() => sessionStorage.setItem('settingsSection', 'obs')}>
            Open OBS settings
          </a>
        ) : (
          <button type="button" className="btn btn-small" onClick={() => void run('/api/obs/reconnect')}>
            Try now
          </button>
        )}
      </section>
    )
  }

  const scene = obs.scenes.find((s) => s.name === obs.current_scene)
  const confirmFirst = obs.prefs.confirm_stream_controls
  const replaySaved = obs.last_replay && Date.now() - Date.parse(obs.last_replay.ts) < 10_000

  return (
    <section className="card obs-card">
      <header className="card-header">
        <h2>OBS</h2>
        {obs.studio_mode && <span className="tag obs-tag">Studio mode</span>}
      </header>

      {obs.warnings.length > 0 && (
        <ul className="obs-warnings" role="alert">
          {obs.warnings.map((w) => (
            <li key={w.key}>{w.text}</li>
          ))}
        </ul>
      )}

      <div className="obs-scenes" role="group" aria-label="Scenes">
        {obs.scenes.map((s) => (
          <button
            key={s.name}
            type="button"
            className={`obs-scene${s.name === obs.current_scene ? ' program' : ''}${s.name === obs.preview_scene ? ' preview' : ''}`}
            aria-pressed={s.name === obs.current_scene}
            disabled={busy('/api/obs/scene')}
            onClick={() =>
              void run('/api/obs/scene', { scene: s.name, target: obs.studio_mode ? 'preview' : 'program' })
            }
          >
            {s.name}
          </button>
        ))}
      </div>
      {obs.studio_mode && (
        <button
          type="button"
          className="btn btn-small obs-transition"
          disabled={busy('/api/obs/studio/transition') || !obs.preview_scene}
          onClick={() => void run('/api/obs/studio/transition')}
        >
          Transition {obs.preview_scene ? `to ${obs.preview_scene}` : ''}
        </button>
      )}

      {obs.mic && (
        <div className="obs-mic">
          <button
            type="button"
            className={`btn btn-small obs-mute${obs.mic.muted ? ' muted' : ''}`}
            aria-pressed={Boolean(obs.mic.muted)}
            disabled={busy('/api/obs/mute') || !obs.mic.found}
            onClick={() => void run('/api/obs/mute', { muted: !obs.mic?.muted })}
          >
            {obs.mic.muted ? '🔇 Unmute mic' : '🎙️ Mute mic'}
          </button>
          {obs.mic.found ? (
            <MicMeter mic={obs.mic} />
          ) : (
            <span className="warn small">No source named "{obs.mic.name}"</span>
          )}
        </div>
      )}

      <div className="obs-outputs">
        <OutputButton
          label="Stream"
          onLabel="Live"
          output={obs.stream}
          timecode={obs.stats?.stream_timecode}
          confirmFirst={confirmFirst}
          busy={busy('/api/obs/stream')}
          onRun={(action) => void run('/api/obs/stream', { action })}
        />
        <OutputButton
          label="Recording"
          onLabel="Recording"
          output={obs.record}
          timecode={obs.stats?.record_timecode}
          confirmFirst={confirmFirst}
          busy={busy('/api/obs/record')}
          onRun={(action) => void run('/api/obs/record', { action })}
        />
      </div>
      {obs.replay.available && (
        <div className="button-row">
          <button
            type="button"
            className="btn btn-small"
            disabled={busy('/api/obs/replay/save') || !obs.replay.active}
            title={obs.replay.active ? undefined : 'Start the replay buffer in OBS first'}
            onClick={() => void run('/api/obs/replay/save')}
          >
            Save replay
          </button>
          {replaySaved && <span className="notice small">Replay saved</span>}
        </div>
      )}

      {scene && scene.items.length > 0 && (
        <details className="obs-sources" open={showSources} onToggle={(e) => setShowSources(e.currentTarget.open)}>
          <summary className="small">Sources in {scene.name}</summary>
          <ul>
            {scene.items.map((item) => (
              <li key={item.id}>
                <label className="toggle">
                  <input
                    type="checkbox"
                    checked={item.enabled}
                    disabled={busy('/api/obs/source')}
                    onChange={(e) =>
                      void run('/api/obs/source', { scene: scene.name, source: item.name, visible: e.target.checked })
                    }
                  />
                  <span className="toggle-track" aria-hidden />
                  <span className="toggle-text">{item.name}</span>
                </label>
              </li>
            ))}
          </ul>
        </details>
      )}

      {obs.stats && (
        <p className="obs-stats small muted">
          CPU {obs.stats.cpu}% · {obs.stats.fps} fps · render {obs.stats.render_ms} ms
          {obs.stats.dropped_pct !== null && ` · dropped ${obs.stats.dropped_pct}%`}
        </p>
      )}
      {error && <p className="error small">{error}</p>}
    </section>
  )
}
