import { useState } from 'react'
import { api } from '../api'

interface Step {
  id: string
  title: string
  phase?: number
  blurb: string
}

const STEPS: Step[] = [
  {
    id: 'welcome',
    title: 'Welcome to Stream Hub',
    blurb:
      "This walks you through connecting each service. You can skip anything and set it up later in Settings.",
  },
  { id: 'twitch', title: 'Twitch', phase: 2, blurb: 'Connect your broadcaster account so chat and events show up in your feed.' },
  { id: 'youtube', title: 'YouTube', phase: 5, blurb: 'Connect your channel for live chat, memberships and Super Chats.' },
  { id: 'streamerbot', title: 'Streamer.bot', phase: 2, blurb: 'Send replies as your bot account through Streamer.bot.' },
  { id: 'obs', title: 'OBS', phase: 3, blurb: 'Control scenes and see stream stats through obs-websocket.' },
  { id: 'touchportal', title: 'Touch Portal', phase: 4, blurb: 'Install the plugin so your tablet deck can control the hub.' },
  { id: 'transcription', title: 'Transcription', phase: 6, blurb: 'Pick your microphone and model for the voice transcript.' },
  { id: 'done', title: "You're set", blurb: 'Open the dashboard to see your feed. Try a fake event to see how it looks.' },
]

export function Wizard({ onDone }: { onDone: () => void }) {
  const [index, setIndex] = useState(0)
  const [skipped, setSkipped] = useState<string[]>([])
  const [error, setError] = useState<string | null>(null)
  const step = STEPS[index]
  const last = index === STEPS.length - 1

  const finish = async (skippedSteps: string[]) => {
    setError(null)
    try {
      await api('/api/settings/wizard', { method: 'PUT', body: { completed: true, skipped_steps: skippedSteps } })
      onDone()
    } catch (e) {
      setError((e as Error).message)
    }
  }

  const next = () => {
    let nextSkipped = skipped
    if (step.phase !== undefined) {
      nextSkipped = [...skipped.filter((s) => s !== step.id), step.id]
      setSkipped(nextSkipped)
    }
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
        {error && <p className="error">{error}</p>}
        <div className="form-actions">
          {index > 0 && (
            <button className="btn btn-ghost" onClick={() => setIndex(index - 1)}>
              Back
            </button>
          )}
          <span className="spacer" />
          {!last && index > 0 && (
            <button className="btn btn-ghost" onClick={() => void finish(STEPS.filter((s) => s.phase).map((s) => s.id))}>
              Skip setup
            </button>
          )}
          <button className="btn btn-primary" onClick={next}>
            {last ? 'Open dashboard' : step.phase !== undefined ? 'Skip for now' : 'Get started'}
          </button>
        </div>
      </section>
    </div>
  )
}
