import { useCallback, useEffect, useState } from 'react'
import { api } from '../api'
import type { AudioDevice, ConnectorStatus, GpuInfo, SectionDetail, TranscriptionInfo } from '../types'

const STATE_TEXT: Record<ConnectorStatus['state'], string> = {
  unavailable: 'Not available',
  disabled: 'Off',
  connecting: 'Starting…',
  connected: 'Listening',
  error: 'Needs attention',
  disconnected: 'Stopped, retrying',
}

function formatMb(mb: number | null | undefined): string {
  if (mb === null || mb === undefined) return '—'
  return mb >= 1024 ? `${(mb / 1024).toFixed(1)} GB` : `${mb} MB`
}

function GpuResult({ gpu }: { gpu: GpuInfo }) {
  return (
    <dl className="kv">
      <dt>GPU</dt>
      <dd>{gpu.name ?? 'No NVIDIA GPU found'}</dd>
      <dt>CUDA</dt>
      <dd>{gpu.cuda_devices > 0 ? <span className="badge-ok">Ready ({gpu.cuda_devices} device{gpu.cuda_devices === 1 ? '' : 's'})</span> : 'Not available'}</dd>
      <dt>Free memory</dt>
      <dd>
        {formatMb(gpu.vram_free_mb)} of {formatMb(gpu.vram_total_mb)}
      </dd>
      {gpu.driver && (
        <>
          <dt>Driver</dt>
          <dd>{gpu.driver}</dd>
        </>
      )}
      {gpu.error && (
        <>
          <dt>Problem</dt>
          <dd className="warn">{gpu.error} The transcriber will use the CPU instead.</dd>
        </>
      )}
    </dl>
  )
}

/** Install status, on/off (in the wizard), microphone picker and GPU check. */
export function TranscriptionSetup({ status, withEnable = false }: { status?: ConnectorStatus; withEnable?: boolean }) {
  const [info, setInfo] = useState<TranscriptionInfo | null>(null)
  const [values, setValues] = useState<{ enabled: boolean; input_device: string } | null>(null)
  const [devices, setDevices] = useState<AudioDevice[] | null>(null)
  const [deviceError, setDeviceError] = useState<string | null>(null)
  const [loadingDevices, setLoadingDevices] = useState(false)
  const [gpu, setGpu] = useState<GpuInfo | null>(null)
  const [gpuError, setGpuError] = useState<string | null>(null)
  const [checking, setChecking] = useState(false)
  const [notice, setNotice] = useState<string | null>(null)

  const loadDevices = useCallback(async () => {
    setLoadingDevices(true)
    setDeviceError(null)
    try {
      const r = await api<{ devices: AudioDevice[]; error?: string }>('/api/transcription/devices')
      setDevices(r.devices)
      if (r.error) setDeviceError(r.error)
    } catch (e) {
      setDeviceError((e as Error).message)
    } finally {
      setLoadingDevices(false)
    }
  }, [])

  useEffect(() => {
    api<SectionDetail>('/api/settings/transcription').then((d) =>
      setValues({ enabled: Boolean(d.values.enabled), input_device: String(d.values.input_device ?? '') }),
    )
    api<TranscriptionInfo>('/api/transcription').then((i) => {
      setInfo(i)
      if (i.installed) void loadDevices()
    })
  }, [loadDevices])

  // Refresh what's running when the transcriber's status changes.
  useEffect(() => {
    if (status) void api<TranscriptionInfo>('/api/transcription').then(setInfo)
  }, [status?.state, status?.detail])

  const save = async (changes: Partial<{ enabled: boolean; input_device: string }>) => {
    setNotice(null)
    try {
      const d = await api<SectionDetail>('/api/settings/transcription', { method: 'PUT', body: changes })
      setValues({ enabled: Boolean(d.values.enabled), input_device: String(d.values.input_device ?? '') })
      setNotice('Saved')
    } catch (e) {
      setNotice((e as Error).message)
    }
  }

  const checkGpu = async () => {
    setChecking(true)
    setGpuError(null)
    try {
      const r = await api<{ gpu?: GpuInfo; error?: string }>('/api/transcription/gpu-check', { method: 'POST' })
      if (r.gpu) setGpu(r.gpu)
      if (r.error) setGpuError(r.error)
    } catch (e) {
      setGpuError((e as Error).message)
    } finally {
      setChecking(false)
    }
  }

  if (!info || !values) return <p className="muted">Loading…</p>

  const running = info.running ?? {}
  const selected = values.input_device
  const known = devices?.some((d) => d.id === selected) ?? true
  const byApi = new Map<string, AudioDevice[]>()
  for (const d of devices ?? []) byApi.set(d.hostapi, [...(byApi.get(d.hostapi) ?? []), d])

  return (
    <div className="transcription-setup">
      {status && (
        <div className="status-line">
          <span className={`dot dot-${status.state}`} aria-hidden />
          <strong>{STATE_TEXT[status.state]}</strong>
          {status.detail && <span className="muted small">{status.detail}</span>}
        </div>
      )}

      {!info.installed && (
        <div className="placeholder install-note">
          <p>Transcription isn't installed yet.</p>
          <p className="muted small">
            Close Stream Hub, then in the Stream Hub folder run the command below and start Stream Hub again. It
            downloads over 1 GB, mostly NVIDIA's CUDA libraries. The speech model downloads the first
            time transcription starts.
          </p>
          <div className="copy-row">
            <code>{info.install_command}</code>
            <button type="button" className="btn btn-small" onClick={() => void navigator.clipboard.writeText(info.install_command)}>
              Copy
            </button>
          </div>
        </div>
      )}

      {withEnable && (
        <div className="field">
          <div className="field-head">
            <span className="field-title">Enable transcription</span>
          </div>
          <label className="toggle">
            <input type="checkbox" checked={values.enabled} onChange={(e) => void save({ enabled: e.target.checked })} />
            <span className="toggle-track" aria-hidden />
            <span className="toggle-text">{values.enabled ? 'On' : 'Off'}</span>
          </label>
        </div>
      )}

      <div className="field">
        <div className="field-head">
          <label htmlFor="mic-picker" className="field-title">Microphone</label>
          <span className="apply apply-reconnect">Reconnects</span>
        </div>
        <p className="field-desc">
          Best: your processed mic after noise suppression, for example through a virtual audio cable or OBS's monitor
          output. MME devices work with the most hardware.
        </p>
        <div className="button-row mic-picker">
          <select
            id="mic-picker"
            className="input"
            value={selected}
            disabled={!info.installed}
            onChange={(e) => void save({ input_device: e.target.value })}
          >
            <option value="">Windows default input</option>
            {!known && <option value={selected}>{selected} (not found)</option>}
            {[...byApi.entries()].map(([hostapi, list]) => (
              <optgroup key={hostapi} label={hostapi}>
                {list.map((d) => (
                  <option key={d.id} value={d.id}>
                    {d.name}
                    {d.default ? ' (default)' : ''}
                  </option>
                ))}
              </optgroup>
            ))}
          </select>
          <button type="button" className="btn btn-small" disabled={!info.installed || loadingDevices} onClick={() => void loadDevices()}>
            {loadingDevices ? 'Looking…' : 'Refresh'}
          </button>
        </div>
        {!info.installed && <p className="muted small">The device list appears once transcription is installed.</p>}
        {deviceError && <p className="error small">{deviceError}</p>}
      </div>

      <div className="field">
        <div className="field-head">
          <span className="field-title">GPU check</span>
        </div>
        {running.model && (
          <p className="small">
            Running <strong>{running.model}</strong> on{' '}
            {running.device === 'cuda' ? (running.gpu?.name ?? 'the GPU') : 'the CPU'} ({running.compute_type}), listening
            to {running.input ?? 'the default input'}.
          </p>
        )}
        {running.warning && <p className="warn small">{running.warning}</p>}
        <div className="button-row">
          <button type="button" className="btn btn-small" disabled={!info.installed || checking} onClick={() => void checkGpu()}>
            {checking ? 'Checking…' : 'Check GPU'}
          </button>
        </div>
        {gpu && <GpuResult gpu={gpu} />}
        {gpuError && <p className="error small">{gpuError}</p>}
      </div>
      {notice && <p className="notice small">{notice}</p>}
    </div>
  )
}
