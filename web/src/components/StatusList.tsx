import type { ConnectorStatus } from '../types'

const STATE_LABELS: Record<ConnectorStatus['state'], string> = {
  unavailable: 'Not built yet',
  disabled: 'Off',
  connecting: 'Connecting…',
  connected: 'Connected',
  error: 'Error',
  disconnected: 'Disconnected',
}

export function StatusList({ statuses }: { statuses: ConnectorStatus[] }) {
  return (
    <ul className="status-list">
      {statuses.map((s) => (
        <li key={s.name} title={s.detail ?? undefined}>
          <span className={`dot dot-${s.state}`} aria-hidden />
          <span className="status-label">{s.label}</span>
          <span className="status-state">{s.state === 'unavailable' && s.detail ? s.detail : STATE_LABELS[s.state]}</span>
        </li>
      ))}
    </ul>
  )
}
