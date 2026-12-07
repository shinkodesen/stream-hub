import { useEffect, useState } from 'react'
import { ApiError, api } from '../api'
import { formatDateTime } from '../format'
import type { AutomationRule, AutomationsInfo, ObsState } from '../types'

type Draft = Omit<AutomationRule, 'id'> & { id?: string }

const NEW_RULE: Draft = {
  name: '',
  enabled: true,
  trigger: 'raid',
  platform: 'any',
  min_amount: 0,
  reward: '',
  action: 'obs_scene',
  target: '',
  scene: '',
  mode: 'toggle',
  message: '',
  chat_target: 'live',
  cooldown_seconds: 30,
}

const PLATFORMS: Record<string, string> = { any: 'Any platform', twitch: 'Twitch', youtube: 'YouTube' }
const CHAT_TARGETS: Record<string, string> = { live: 'All live platforms', twitch: 'Twitch', youtube: 'YouTube' }
const MODES: Record<string, Record<string, string>> = {
  obs_source: { toggle: 'Toggle', on: 'Show', off: 'Hide' },
  obs_mute: { toggle: 'Toggle', on: 'Mute', off: 'Unmute' },
  obs_record: { toggle: 'Toggle', on: 'Start', off: 'Stop' },
}
const TARGET_LABELS: Record<string, string> = {
  obs_scene: 'Scene',
  obs_source: 'Source',
  obs_mute: 'Audio source (empty: your mic)',
  sb_action: 'Streamer.bot action',
}

function summary(r: AutomationRule, info: AutomationsInfo): string {
  const trigger = info.triggers.find((t) => t.id === r.trigger)
  const action = info.actions.find((a) => a.id === r.action)
  const parts = [trigger?.label ?? r.trigger]
  if (r.platform !== 'any') parts.push(`on ${PLATFORMS[r.platform]}`)
  if (trigger?.amount_label && r.min_amount > 0) parts.push(`from ${r.min_amount}`)
  if (r.trigger === 'redemption' && r.reward) parts.push(`"${r.reward}"`)
  const what = `${action?.label ?? r.action}${r.target ? `: ${r.target}` : ''}${r.action === 'chat' ? `: "${r.message}"` : ''}`
  return `${parts.join(' ')} → ${what}${r.cooldown_seconds ? ` · cooldown ${r.cooldown_seconds}s` : ''}`
}

function RuleEditor({
  initial,
  info,
  obs,
  sbActions,
  onSave,
  onCancel,
}: {
  initial: Draft
  info: AutomationsInfo
  obs: ObsState
  sbActions: string[]
  onSave: (d: Draft) => Promise<Record<string, string> | null>
  onCancel: () => void
}) {
  const [d, setD] = useState<Draft>(initial)
  const [errors, setErrors] = useState<Record<string, string>>({})
  const [saving, setSaving] = useState(false)
  const set = <K extends keyof Draft>(k: K, v: Draft[K]) => {
    setD((cur) => ({ ...cur, [k]: v }))
    setErrors({})
  }
  const trigger = info.triggers.find((t) => t.id === d.trigger)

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
    if (
      d.action === 'chat' &&
      !confirm('This rule sends a chat message as your bot every time it runs (at most once per cooldown). Save it?')
    )
      return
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
      <label className="rule-field">
        <span>Name</span>
        <input className="input" value={d.name} maxLength={80} onChange={(e) => set('name', e.target.value)} placeholder="Raid scene" />
        {err('name')}
      </label>
      <div className="rule-row">
        <label className="rule-field">
          <span>When</span>
          <select className="input" value={d.trigger} onChange={(e) => set('trigger', e.target.value)}>
            {info.triggers.map((t) => (
              <option key={t.id} value={t.id}>{t.label}</option>
            ))}
          </select>
        </label>
        <label className="rule-field">
          <span>On</span>
          <select className="input" value={d.platform} onChange={(e) => set('platform', e.target.value as Draft['platform'])}>
            {Object.entries(PLATFORMS).map(([k, v]) => (
              <option key={k} value={k}>{v}</option>
            ))}
          </select>
        </label>
      </div>
      {trigger?.amount_label && (
        <label className="rule-field">
          <span>{trigger.amount_label}</span>
          <input className="input" type="number" min={0} step="any" value={d.min_amount} onChange={(e) => set('min_amount', Number(e.target.value))} />
          {err('min_amount')}
        </label>
      )}
      {d.trigger === 'redemption' && (
        <label className="rule-field">
          <span>Only for the reward (empty: any reward)</span>
          <input className="input" value={d.reward} maxLength={100} onChange={(e) => set('reward', e.target.value)} />
        </label>
      )}
      <label className="rule-field">
        <span>Do</span>
        <select className="input" value={d.action} onChange={(e) => set('action', e.target.value)}>
          {info.actions.map((a) => (
            <option key={a.id} value={a.id}>{a.label}</option>
          ))}
        </select>
      </label>
      {TARGET_LABELS[d.action] && (
        <label className="rule-field">
          <span>{TARGET_LABELS[d.action]}</span>
          <input className="input" list="rule-targets" value={d.target} maxLength={200} onChange={(e) => set('target', e.target.value)} />
          <datalist id="rule-targets">
            {options.map((o) => (
              <option key={o} value={o} />
            ))}
          </datalist>
        </label>
      )}
      {d.action === 'obs_source' && (
        <label className="rule-field">
          <span>In scene (empty: the current scene)</span>
          <input className="input" list="rule-scenes" value={d.scene} maxLength={200} onChange={(e) => set('scene', e.target.value)} />
          <datalist id="rule-scenes">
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
          <span>{d.action === 'chat' ? 'Message' : 'Marker label (empty: the rule name)'}</span>
          <input className="input" value={d.message} maxLength={500} onChange={(e) => set('message', e.target.value)} />
          <span className="field-desc">
            Fills in {info.template_fields.map((f) => `{${f}}`).join(', ')}.
          </span>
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
            Sends a real chat message as your bot through Streamer.bot. Needs a cooldown of at least{' '}
            {info.min_chat_cooldown} seconds, and isn't sent for fake events from the dashboard.
          </p>
        </>
      )}
      {d.action === 'tp_event' && (
        <p className="muted small">
          In Touch Portal, use the Stream Hub event "Automation rule fired". Its local states carry the rule name, user,
          platform and amount. Import the plugin again from Settings, Touch Portal if the event is missing.
        </p>
      )}
      <label className="rule-field">
        <span>Cooldown (seconds)</span>
        <input className="input" type="number" min={0} max={86400} value={d.cooldown_seconds} onChange={(e) => set('cooldown_seconds', Number(e.target.value))} />
        <span className="field-desc">After running, the rule waits this long before it can run again.</span>
        {err('cooldown_seconds')}
      </label>
      {Object.entries(errors)
        .filter(([k]) => !['name', 'min_amount', 'cooldown_seconds'].includes(k))
        .map(([k, v]) => (
          <p key={k} className="error small">{v}</p>
        ))}
      <div className="form-actions">
        <button type="submit" className="btn btn-primary" disabled={saving}>
          {saving ? 'Saving…' : d.id ? 'Save rule' : 'Add rule'}
        </button>
        <button type="button" className="btn btn-ghost" onClick={onCancel}>
          Cancel
        </button>
      </div>
    </form>
  )
}

/** The rule list, editor and recent runs, under Settings, Automations. */
export function AutomationsPanel({ obs }: { obs: ObsState }) {
  const [info, setInfo] = useState<AutomationsInfo | null>(null)
  const [editing, setEditing] = useState<Draft | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [sbActions, setSbActions] = useState<string[]>([])

  const load = () => api<AutomationsInfo>('/api/automations').then(setInfo, (e: Error) => setError(e.message))
  useEffect(() => {
    void load()
    api<{ actions: { name: string }[] }>('/api/streamerbot').then((r) => setSbActions(r.actions.map((a) => a.name)), () => {})
    const id = setInterval(() => void load(), 5000) // picks up runs and changes made elsewhere
    return () => clearInterval(id)
  }, [])

  if (!info) return error ? <p className="error small">{error}</p> : null

  const act = async (fn: () => Promise<AutomationsInfo | unknown>) => {
    setError(null)
    try {
      await fn()
    } catch (e) {
      setError((e as Error).message)
    }
    await load()
  }

  const save = async (d: Draft): Promise<Record<string, string> | null> => {
    try {
      const { id, ...body } = d
      const r = id
        ? await api<AutomationsInfo>(`/api/automations/${id}`, { method: 'PUT', body })
        : await api<AutomationsInfo>('/api/automations', { body })
      setInfo(r)
      setEditing(null)
      return null
    } catch (e) {
      if (e instanceof ApiError && e.errors) {
        // Rule errors come back as "rules.0.name" from settings, or "name" directly.
        return Object.fromEntries(Object.entries(e.errors).map(([k, v]) => [k.split('.').pop() ?? k, v]))
      }
      return { _: (e as Error).message }
    }
  }

  return (
    <>
      {!info.enabled && <p className="warn small">Automation rules are paused (switch above).</p>}
      <div className="subpanel">
        <div className="card-header">
          <h3>Rules</h3>
          <span className="spacer" />
          {!editing && info.rules.length < info.max_rules && (
            <button type="button" className="btn btn-small btn-primary" onClick={() => setEditing({ ...NEW_RULE })}>
              Add rule
            </button>
          )}
        </div>
        {editing && !editing.id && (
          <RuleEditor initial={editing} info={info} obs={obs} sbActions={sbActions} onSave={save} onCancel={() => setEditing(null)} />
        )}
        {info.rules.length === 0 && !editing ? (
          <p className="muted small">
            No rules yet. For example: when a raid of at least 10 viewers comes in, switch OBS to your raid scene; when
            Twitch goes live, run a Streamer.bot action; when someone gifts 5 subs, fire a Touch Portal event.
          </p>
        ) : (
          <ul className="rule-list">
            {info.rules.map((r) =>
              editing?.id === r.id ? (
                <li key={r.id}>
                  <RuleEditor initial={editing} info={info} obs={obs} sbActions={sbActions} onSave={save} onCancel={() => setEditing(null)} />
                </li>
              ) : (
                <li key={r.id} className={r.enabled ? undefined : 'rule-off'}>
                  <label className="toggle" title={r.enabled ? 'On' : 'Off'}>
                    <input
                      type="checkbox"
                      checked={r.enabled}
                      aria-label={`${r.name} on`}
                      onChange={(e) => void act(() => api(`/api/automations/${r.id}`, { method: 'PUT', body: { enabled: e.target.checked } }))}
                    />
                    <span className="toggle-track" aria-hidden />
                  </label>
                  <div className="rule-text">
                    <strong>{r.name}</strong>
                    {r.action === 'chat' && <span className="tag tag-twitch">sends chat</span>}
                    <span className="muted small">{summary(r, info)}</span>
                  </div>
                  <div className="row-actions">
                    <button
                      type="button"
                      className="btn btn-small"
                      title="Run the action once now, with a made-up viewer"
                      onClick={() =>
                        void act(async () => {
                          if (r.action === 'chat' && !confirm('Testing this rule sends a real chat message. Send it?')) return
                          await api(`/api/automations/${r.id}/test`, { method: 'POST' })
                        })
                      }
                    >
                      Test
                    </button>
                    <button type="button" className="btn btn-small" onClick={() => setEditing({ ...r })}>
                      Edit
                    </button>
                    <button
                      type="button"
                      className="btn btn-small btn-ghost"
                      onClick={() => void act(async () => {
                        if (confirm(`Delete the rule "${r.name}"?`)) await api(`/api/automations/${r.id}`, { method: 'DELETE' })
                      })}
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

      <div className="subpanel">
        <h3>Recent runs</h3>
        {info.history.length === 0 ? (
          <p className="muted small">Nothing has run since Stream Hub started.</p>
        ) : (
          <table className="table">
            <tbody>
              {info.history.slice(0, 20).map((h, i) => (
                <tr key={`${h.ts}-${i}`}>
                  <td className="small">{formatDateTime(h.ts)}</td>
                  <td>
                    {h.rule}
                    {h.test && <span className="muted small"> (test)</span>}
                    {h.user && <span className="muted small"> · {h.user}</span>}
                  </td>
                  <td className={`small ${h.ok ? 'notice' : 'error'}`}>{h.detail || (h.ok ? 'Done' : 'Failed')}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </>
  )
}
