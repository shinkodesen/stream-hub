import { useEffect, useState } from 'react'
import { ApiError, api } from '../api'
import type { DeckButton, DeckInfo, ObsState } from '../types'

type Draft = Omit<DeckButton, 'id'> & { id?: string }

const NEW_BUTTON: Draft = {
  label: '',
  color: '#2a2e36',
  group: 'main',
  action: 'sound',
  target: '',
  scene: '',
  mode: 'toggle',
  message: '',
  chat_target: 'live',
  volume: 1,
  cooldown_seconds: 1,
}

const COLORS = ['#2a2e36', '#7c3aed', '#2563eb', '#0d9488', '#16a34a', '#ca8a04', '#ea580c', '#dc2626', '#db2777']
const CHAT_TARGETS: Record<string, string> = { live: 'All live platforms', twitch: 'Twitch', youtube: 'YouTube' }
const MODES: Record<string, Record<string, string>> = {
  obs_source: { toggle: 'Toggle', on: 'Show', off: 'Hide' },
  obs_mute: { toggle: 'Toggle', on: 'Mute', off: 'Unmute' },
}
const TARGET_LABELS: Record<string, string> = {
  obs_scene: 'Scene',
  obs_source: 'Source',
  obs_mute: 'Audio source (empty: your mic)',
  sb_action: 'Streamer.bot action',
}

function summary(b: DeckButton, info: DeckInfo): string {
  const action = info.actions.find((a) => a.id === b.action)?.label ?? b.action
  if (b.action === 'chat') return `${action}: "${b.message}"`
  if (b.action === 'sound') return `${action}: ${b.target}${b.volume < 1 ? ` at ${Math.round(b.volume * 100)}%` : ''}`
  return `${action}${b.target ? `: ${b.target}` : ''}`
}

function ButtonEditor({
  initial,
  info,
  obs,
  sbActions,
  groups,
  onSave,
  onCancel,
}: {
  initial: Draft
  info: DeckInfo
  obs: ObsState
  sbActions: string[]
  groups: string[]
  onSave: (d: Draft) => Promise<Record<string, string> | null>
  onCancel: () => void
}) {
  const [d, setD] = useState<Draft>(initial)
  const [errors, setErrors] = useState<Record<string, string>>({})
  const [saving, setSaving] = useState(false)
  const set = <K extends keyof Draft>(k: K, v: Draft[K]) => {
    setD((cur) => {
      const next = { ...cur, [k]: v }
      // Chat buttons need a longer cooldown; raise it for the user instead of failing the save.
      if (k === 'action' && v === 'chat' && next.cooldown_seconds < info.min_chat_cooldown) next.cooldown_seconds = info.min_chat_cooldown
      return next
    })
    setErrors({})
  }

  const options: string[] =
    d.action === 'obs_scene'
      ? obs.scenes.map((s) => s.name)
      : d.action === 'obs_source'
        ? [...new Set(obs.scenes.flatMap((s) => s.items.map((i) => i.name)))]
        : d.action === 'obs_mute'
          ? obs.inputs.map((i) => i.name)
          : d.action === 'sb_action'
            ? sbActions
            : []

  const save = async () => {
    setSaving(true)
    const errs = await onSave(d)
    setSaving(false)
    if (errs) setErrors(errs)
  }
  const err = (k: string) => errors[k] && <p className="error small">{errors[k]}</p>

  return (
    <form
      className="rule-editor"
      onSubmit={(e) => {
        e.preventDefault()
        void save()
      }}
    >
      <div className="rule-row">
        <label className="rule-field">
          <span>Label</span>
          <input className="input" value={d.label} maxLength={40} onChange={(e) => set('label', e.target.value)} placeholder="Airhorn" />
          {err('label')}
        </label>
        <label className="rule-field">
          <span>Page (group)</span>
          <input className="input" list="deck-groups" value={d.group} maxLength={40} onChange={(e) => set('group', e.target.value)} />
          <datalist id="deck-groups">
            {groups.map((g) => (
              <option key={g} value={g} />
            ))}
          </datalist>
        </label>
      </div>
      <div className="rule-field">
        <span>Colour</span>
        <div className="deck-swatches">
          {COLORS.map((c) => (
            <button
              key={c}
              type="button"
              className={`deck-swatch${d.color.toLowerCase() === c ? ' on' : ''}`}
              style={{ background: c }}
              aria-label={`Colour ${c}`}
              aria-pressed={d.color.toLowerCase() === c}
              onClick={() => set('color', c)}
            />
          ))}
        </div>
      </div>
      <label className="rule-field">
        <span>Do</span>
        <select className="input" value={d.action} onChange={(e) => set('action', e.target.value as Draft['action'])}>
          {info.actions.map((a) => (
            <option key={a.id} value={a.id}>{a.label}</option>
          ))}
        </select>
      </label>

      {d.action === 'sound' && (
        <>
          <div className="rule-row">
            <label className="rule-field">
              <span>Sound</span>
              <select className="input" value={d.target} onChange={(e) => set('target', e.target.value)}>
                <option value="">Pick a sound…</option>
                {info.sounds.map((s) => (
                  <option key={s} value={s}>{s}</option>
                ))}
              </select>
            </label>
            <label className="rule-field">
              <span>Volume {Math.round(d.volume * 100)}%</span>
              <input type="range" min={0} max={100} value={Math.round(d.volume * 100)} onChange={(e) => set('volume', Number(e.target.value) / 100)} />
            </label>
          </div>
          <p className="muted small">
            Sounds come from <code>{info.sounds_folder}</code>. They play through the overlay's sound source: add{' '}
            <code>http://localhost:3000/overlay/sound/</code> to OBS as a Browser Source with "Control audio via OBS" ticked.
            {d.target && (
              <>
                {' '}
                <button type="button" className="btn btn-small" onClick={() => void api('/api/deck/sound', { body: { file: d.target, volume: d.volume } })}>
                  Preview on stream
                </button>
              </>
            )}
          </p>
        </>
      )}

      {TARGET_LABELS[d.action] && (
        <label className="rule-field">
          <span>{TARGET_LABELS[d.action]}</span>
          <input className="input" list="deck-targets" value={d.target} maxLength={200} onChange={(e) => set('target', e.target.value)} />
          <datalist id="deck-targets">
            {options.map((o) => (
              <option key={o} value={o} />
            ))}
          </datalist>
        </label>
      )}
      {d.action === 'obs_source' && (
        <label className="rule-field">
          <span>In scene (empty: the current scene)</span>
          <input className="input" list="deck-scenes" value={d.scene} maxLength={200} onChange={(e) => set('scene', e.target.value)} />
          <datalist id="deck-scenes">
            {obs.scenes.map((s) => (
              <option key={s.name} value={s.name} />
            ))}
          </datalist>
        </label>
      )}
      {MODES[d.action] && (
        <label className="rule-field">
          <span>How</span>
          <select className="input" value={d.mode} onChange={(e) => set('mode', e.target.value as Draft['mode'])}>
            {Object.entries(MODES[d.action]).map(([k, v]) => (
              <option key={k} value={k}>{v}</option>
            ))}
          </select>
        </label>
      )}
      {(d.action === 'marker' || d.action === 'chat') && (
        <label className="rule-field">
          <span>{d.action === 'chat' ? 'Message' : 'Marker label (empty: the button label)'}</span>
          <input className="input" value={d.message} maxLength={500} onChange={(e) => set('message', e.target.value)} placeholder={d.action === 'chat' ? '!discord' : ''} />
        </label>
      )}
      {d.action === 'chat' && (
        <>
          <label className="rule-field">
            <span>Send to</span>
            <select className="input" value={d.chat_target} onChange={(e) => set('chat_target', e.target.value as Draft['chat_target'])}>
              {Object.entries(CHAT_TARGETS).map(([k, v]) => (
                <option key={k} value={k}>{v}</option>
              ))}
            </select>
          </label>
          <p className="warn small">
            Sends a real chat message as your bot through Streamer.bot, so chat commands like !discord work. Needs the
            "Hub: Send Chat" action in Streamer.bot (Settings, Streamer.bot) and a cooldown of at least {info.min_chat_cooldown} seconds.
          </p>
        </>
      )}
      <label className="rule-field">
        <span>Cooldown (seconds)</span>
        <input className="input" type="number" min={0} max={3600} step="any" value={d.cooldown_seconds} onChange={(e) => set('cooldown_seconds', Number(e.target.value))} />
        <span className="field-desc">The button ignores taps for this long after it fires.</span>
        {err('cooldown_seconds')}
      </label>
      {Object.entries(errors)
        .filter(([k]) => !['label', 'cooldown_seconds'].includes(k))
        .map(([k, v]) => (
          <p key={k} className="error small">{v}</p>
        ))}
      <div className="form-actions">
        <button type="submit" className="btn btn-primary" disabled={saving}>
          {saving ? 'Saving…' : d.id ? 'Save button' : 'Add button'}
        </button>
        <button type="button" className="btn btn-ghost" onClick={onCancel}>
          Cancel
        </button>
      </div>
    </form>
  )
}

/** The deck button list and editor, under Settings, Deck buttons. */
export function DeckPanel({ obs }: { obs: ObsState }) {
  const [info, setInfo] = useState<DeckInfo | null>(null)
  const [editing, setEditing] = useState<Draft | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [sbActions, setSbActions] = useState<string[]>([])

  const load = () => api<DeckInfo>('/api/deck').then(setInfo, (e: Error) => setError(e.message))
  useEffect(() => {
    void load()
    api<{ actions: { name: string }[] }>('/api/streamerbot').then((r) => setSbActions(r.actions.map((a) => a.name)), () => {})
  }, [])

  if (!info) return error ? <p className="error small">{error}</p> : null

  const groups = [...new Set(['main', ...info.buttons.map((b) => b.group)])]

  const saveAll = async (buttons: (DeckButton | Draft)[]): Promise<Record<string, string> | null> => {
    setError(null)
    try {
      setInfo(await api<DeckInfo>('/api/deck', { method: 'PUT', body: { buttons } }))
      return null
    } catch (e) {
      if (e instanceof ApiError && e.errors) {
        // Errors come back as "buttons.3.label": keep the field name.
        return Object.fromEntries(Object.entries(e.errors).map(([k, v]) => [k.split('.').pop() ?? k, String(v).replace(/^Value error, /, '')]))
      }
      setError((e as Error).message)
      return { _: (e as Error).message }
    }
  }

  const saveOne = async (d: Draft) => {
    const list = d.id ? info.buttons.map((b) => (b.id === d.id ? d : b)) : [...info.buttons, d]
    const errs = await saveAll(list)
    if (!errs) setEditing(null)
    return errs
  }

  const move = (id: string, by: number) => {
    const list = [...info.buttons]
    const i = list.findIndex((b) => b.id === id)
    const j = i + by
    if (i < 0 || j < 0 || j >= list.length) return
    ;[list[i], list[j]] = [list[j], list[i]]
    void saveAll(list)
  }

  return (
    <div className="subpanel">
      <div className="card-header">
        <h3>Buttons</h3>
        <span className="spacer" />
        {!editing && info.buttons.length < info.max_buttons && (
          <button type="button" className="btn btn-small btn-primary" onClick={() => setEditing({ ...NEW_BUTTON })}>
            Add button
          </button>
        )}
      </div>
      <p className="muted small">
        Show a page of buttons in a Touch Portal web view: <code>/tp/actions?group=main</code> (add <code>&amp;token=…</code>{' '}
        from Settings, Server and access when it's on your tablet).
      </p>
      {editing && !editing.id && (
        <ButtonEditor initial={editing} info={info} obs={obs} sbActions={sbActions} groups={groups} onSave={saveOne} onCancel={() => setEditing(null)} />
      )}
      {info.buttons.length === 0 && !editing ? (
        <p className="muted small">No buttons yet. For example: an airhorn sound, a !discord chat command, or a button that shows your BRB overlay.</p>
      ) : (
        <ul className="rule-list">
          {info.buttons.map((b, i) =>
            editing?.id === b.id ? (
              <li key={b.id}>
                <ButtonEditor initial={editing} info={info} obs={obs} sbActions={sbActions} groups={groups} onSave={saveOne} onCancel={() => setEditing(null)} />
              </li>
            ) : (
              <li key={b.id}>
                <span className="deck-chip" style={{ background: b.color }} aria-hidden />
                <div className="rule-text">
                  <strong>{b.label}</strong>
                  <span className="tag">{b.group}</span>
                  {b.action === 'chat' && <span className="tag tag-twitch">sends chat</span>}
                  <span className="muted small">{summary(b, info)}</span>
                </div>
                <div className="row-actions">
                  <button type="button" className="btn btn-small btn-ghost" disabled={i === 0} aria-label={`Move ${b.label} up`} onClick={() => move(b.id, -1)}>↑</button>
                  <button type="button" className="btn btn-small btn-ghost" disabled={i === info.buttons.length - 1} aria-label={`Move ${b.label} down`} onClick={() => move(b.id, 1)}>↓</button>
                  <button
                    type="button"
                    className="btn btn-small"
                    title="Press it now"
                    onClick={async () => {
                      if (b.action === 'chat' && !confirm('This sends a real chat message. Send it?')) return
                      setError(null)
                      try {
                        await api(`/api/deck/${b.id}/press`, { method: 'POST' })
                      } catch (e) {
                        setError((e as Error).message)
                      }
                    }}
                  >
                    Press
                  </button>
                  <button type="button" className="btn btn-small" onClick={() => setEditing({ ...b })}>
                    Edit
                  </button>
                  <button
                    type="button"
                    className="btn btn-small btn-ghost"
                    onClick={() => {
                      if (confirm(`Delete the button "${b.label}"?`)) void saveAll(info.buttons.filter((x) => x.id !== b.id))
                    }}
                  >
                    Delete
                  </button>
                </div>
              </li>
            ),
          )}
        </ul>
      )}
      {error && <p className="error small">{error}</p>}
    </div>
  )
}
