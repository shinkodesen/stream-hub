import type { FieldDesc, SettingValue } from '../types'

interface Props {
  field: FieldDesc
  value: SettingValue
  onChange: (value: SettingValue) => void
  invalid?: boolean
}

export function FieldInput({ field, value, onChange, invalid }: Props) {
  const id = `field-${field.name}`
  const cls = invalid ? 'input input-invalid' : 'input'

  switch (field.type) {
    case 'bool':
      return (
        <label className="toggle">
          <input id={id} type="checkbox" checked={Boolean(value)} onChange={(e) => onChange(e.target.checked)} />
          <span className="toggle-track" aria-hidden />
          <span className="toggle-text">{value ? 'On' : 'Off'}</span>
        </label>
      )
    case 'enum':
      return (
        <select id={id} className={cls} value={String(value ?? '')} onChange={(e) => onChange(e.target.value)}>
          {field.nullable && <option value="">—</option>}
          {(field.options ?? []).map((opt) => (
            <option key={opt} value={opt}>
              {field.labels?.[opt] ?? opt}
            </option>
          ))}
        </select>
      )
    case 'int':
    case 'number':
      return (
        <input
          id={id}
          className={cls}
          type="number"
          inputMode="numeric"
          step={field.type === 'int' ? 1 : 'any'}
          min={field.min ?? undefined}
          max={field.max ?? undefined}
          placeholder={field.nullable ? 'Empty' : undefined}
          value={value === null || value === undefined ? '' : String(value)}
          onChange={(e) => {
            const raw = e.target.value
            if (raw === '') onChange(field.nullable ? null : raw)
            else onChange(field.type === 'int' ? Number.parseInt(raw, 10) : Number(raw))
          }}
        />
      )
    default:
      return (
        <input
          id={id}
          className={cls}
          type="text"
          value={value === null || value === undefined ? '' : String(value)}
          onChange={(e) => onChange(e.target.value)}
        />
      )
  }
}
