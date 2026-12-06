import { useEffect, useState } from 'react'
import { api } from '../api'

type SecretStatus = Record<string, { label: string; set: boolean }>

/** Write-only secret: the value is never read back, only whether one is saved. */
export function SecretField({ name, label, onChange }: { name: string; label: string; onChange?: (set: boolean) => void }) {
  const [isSet, setIsSet] = useState<boolean | null>(null)
  const [editing, setEditing] = useState(false)
  const [value, setValue] = useState('')
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    api<SecretStatus>('/api/secrets').then((s) => setIsSet(Boolean(s[name]?.set)), (e: Error) => setError(e.message))
  }, [name])

  const apply = (s: SecretStatus) => {
    const now = Boolean(s[name]?.set)
    setIsSet(now)
    onChange?.(now)
  }

  const save = async () => {
    setError(null)
    try {
      apply(await api<SecretStatus>(`/api/secrets/${name}`, { method: 'PUT', body: { value } }))
      setValue('')
      setEditing(false)
    } catch (e) {
      setError((e as Error).message)
    }
  }

  const remove = async () => {
    if (!confirm(`Remove the saved ${label.toLowerCase()}?`)) return
    setError(null)
    try {
      apply(await api<SecretStatus>(`/api/secrets/${name}`, { method: 'DELETE' }))
    } catch (e) {
      setError((e as Error).message)
    }
  }

  if (isSet === null) return error ? <p className="error small">{error}</p> : null
  return (
    <div>
      {isSet && !editing ? (
        <div className="secret-field">
          <span className="badge-ok">✓ Saved</span>
          <button type="button" className="btn btn-small" onClick={() => setEditing(true)}>Replace</button>
          <button type="button" className="btn btn-small btn-ghost" onClick={() => void remove()}>Remove</button>
        </div>
      ) : (
        <form
          className="secret-field"
          onSubmit={(e) => {
            e.preventDefault()
            void save()
          }}
        >
          <input
            type="password"
            aria-label={label}
            autoComplete="off"
            placeholder={label}
            value={value}
            onChange={(e) => setValue(e.target.value)}
          />
          <button type="submit" className="btn btn-small" disabled={!value}>Save</button>
          {editing && (
            <button type="button" className="btn btn-small btn-ghost" onClick={() => setEditing(false)}>Cancel</button>
          )}
        </form>
      )}
      {error && <p className="error small">{error}</p>}
    </div>
  )
}
