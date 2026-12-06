import { useState } from 'react'
import { api } from '../api'
import { AccountsPanel } from '../components/AccountsPanel'
import { ObsPanel } from '../components/ObsPanel'
import { StreamerbotPanel } from '../components/StreamerbotPanel'
import { TranscriptionSetup } from '../components/TranscriptionSetup'
import type { ConnectorState } from '../types'
import { YouTubePanel } from '../components/YouTubePanel'
import { TouchPortalPanel } from '../components/TouchPortalPanel'
import type { HubState } from '../useHub'
import { SectionForm } from './Settings'

interface Step {
  id: string
  title: string
  /** Not built yet: the step only offers to skip. */
  phase?: number
  /** A connector the step sets up; it counts as skipped unless that's connected. */
  connector?: string
  /** Connector states that count as set up (default: connected). */
  readyStates?: ConnectorState[]
  blurb: string
}

const STEPS: Step[] = [
  {
    id: 'welcome',
    title: 'Welcome to Stream Hub',
    blurb:
      "This walks you through connecting each service. You can skip anything and set it up later in Settings.",
  },
  { id: 'twitch', title: 'Twitch', connector: 'twitch', blurb: 'Connect your broadcaster account so chat and events show up in your feed.' },
  { id: 'youtube', title: 'YouTube', connector: 'youtube', blurb: 'Connect your channel for live chat, memberships and Super Chats.' },
  { id: 'streamerbot', title: 'Streamer.bot', connector: 'streamerbot', blurb: 'Send replies as your bot account through Streamer.bot.' },
  { id: 'obs', title: 'OBS', connector: 'obs', blurb: 'Switch scenes, mute your mic and see stream warnings from the dashboard through obs-websocket.' },
  {
    id: 'touchportal',
    title: 'Touch Portal',
    connector: 'touchportal',
    blurb: "Install the plugin so your tablet deck can switch scenes, mute your mic, send chat and show live states. Skip this if you don't use Touch Portal.",
  },
  {
    id: 'transcription',
    title: 'Transcription',
    connector: 'transcription',
    readyStates: ['connected', 'connecting'],
    blurb: 'Transcribe your voice on your NVIDIA GPU, so it shows up alongside chat and on the session timeline.',
  },
  { id: 'done', title: "You're set", blurb: 'Open the dashboard to see your feed. Try a fake event to see how it looks.' },
]

const STEP_KEY = 'wizardStep'

export function Wizard({ hub, onDone }: { hub: HubState; onDone: () => void }) {
  // Remembered so returning from Twitch's sign-in page lands on the same step.
  const [index, setIndexState] = useState(() => Math.min(Number(sessionStorage.getItem(STEP_KEY) ?? 0), STEPS.length - 1))
  const [skipped, setSkipped] = useState<string[]>([])
  const [error, setError] = useState<string | null>(null)
  const step = STEPS[index]
  const last = index === STEPS.length - 1
  const connectorState = step.connector ? hub.status[step.connector]?.state : undefined
  const isConnected = connectorState !== undefined && (step.readyStates ?? ['connected']).includes(connectorState)
  const skippable = step.phase !== undefined || (step.connector !== undefined && !isConnected)

  const setIndex = (i: number) => {
    sessionStorage.setItem(STEP_KEY, String(i))
    setIndexState(i)
  }

  const finish = async (skippedSteps: string[]) => {
    setError(null)
    try {
      await api('/api/settings/wizard', { method: 'PUT', body: { completed: true, skipped_steps: skippedSteps } })
      sessionStorage.removeItem(STEP_KEY)
      onDone()
    } catch (e) {
      setError((e as Error).message)
    }
  }

  const next = () => {
    const nextSkipped = skippable ? [...skipped.filter((s) => s !== step.id), step.id] : skipped.filter((s) => s !== step.id)
    setSkipped(nextSkipped)
    if (last) void finish(nextSkipped)
    else setIndex(index + 1)
  }

  return (
    <div className="wizard">
      <ol className="wizard-steps" aria-label="Setup steps">
        {STEPS.map((s, i) => (
          <li key={s.id} className={i === index ? 'current' : i < index ? 'done' : ''}>
            {s.title}
          </li>
        ))}
      </ol>
      <section className="card wizard-card">
        <p className="muted small">Step {index + 1} of {STEPS.length}</p>
        <h2>{step.title}</h2>
        <p>{step.blurb}</p>
        {step.phase !== undefined && (
          <div className="placeholder">
            <p>This step arrives in Phase {step.phase}.</p>
            <p className="muted small">Skip it for now. It'll be under Settings once it's built.</p>
          </div>
        )}
        {step.id === 'twitch' && <AccountsPanel status={hub.status.twitch} then="wizard" />}
        {step.id === 'youtube' && <YouTubePanel status={hub.status.youtube} then="wizard" />}
        {step.id === 'streamerbot' && (
          <>
            <SectionForm sectionId="streamerbot" restartRequired={hub.restartRequired} />
            <StreamerbotPanel status={hub.status.streamerbot} />
          </>
        )}
        {step.id === 'obs' && (
          <>
            <SectionForm sectionId="obs" restartRequired={hub.restartRequired} />
            <ObsPanel status={hub.status.obs} obs={hub.obs} />
          </>
        )}
        {step.id === 'touchportal' && (
          <>
            <SectionForm sectionId="touchportal" restartRequired={hub.restartRequired} />
            <TouchPortalPanel status={hub.status.touchportal} />
          </>
        )}
        {step.id === 'transcription' && (
          <>
            <TranscriptionSetup status={hub.status.transcription} withEnable />
            <p className="muted small">Model, language and the other options are under Settings, Transcription.</p>
          </>
        )}
        {error && <p className="error">{error}</p>}
        <div className="form-actions">
          {index > 0 && (
            <button className="btn btn-ghost" onClick={() => setIndex(index - 1)}>
              Back
            </button>
          )}
          <span className="spacer" />
          {!last && index > 0 && (
            <button
              className="btn btn-ghost"
              onClick={() => void finish(STEPS.filter((s) => s.phase || s.connector).map((s) => s.id))}
            >
              Skip setup
            </button>
          )}
          <button className="btn btn-primary" onClick={next}>
            {last ? 'Open dashboard' : index === 0 ? 'Get started' : skippable ? 'Skip for now' : 'Next'}
          </button>
        </div>
      </section>
    </div>
  )
}
