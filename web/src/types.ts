export type Platform = 'twitch' | 'youtube' | 'youtube-vertical' | 'obs' | 'hub'

export interface User {
  id: string
  login: string
  display_name: string
  platform: Platform
  badges: string[]
  color: string | null
  is_bot: boolean
}

export interface HubEvent {
  id: string
  session_id: number | null
  ts: string
  platform: Platform
  kind: string
  user: User | null
  payload: Record<string, any>
}

export type ConnectorState = 'unavailable' | 'disabled' | 'connecting' | 'connected' | 'error' | 'disconnected'

export interface ConnectorStatus {
  name: string
  label: string
  state: ConnectorState
  detail: string | null
  updated_at: string
}

export interface LiveState {
  platforms: Record<string, boolean>
  /** Platforms restored after a restart that haven't confirmed they're still live. */
  unconfirmed: string[]
  session_id: number | null
  session_started_at: string | null
}

export interface Snapshot {
  version: string
  feed: HubEvent[]
  status: ConnectorStatus[]
  live: LiveState
  restart_required: string[]
  wizard_completed: boolean
}

export type FieldType = 'bool' | 'int' | 'number' | 'str' | 'enum' | 'json'
export type ApplyMode = 'live' | 'reconnect' | 'restart'
export type SettingValue = string | number | boolean | null | string[]

export interface FieldDesc {
  name: string
  type: FieldType
  nullable: boolean
  options: string[] | null
  labels: Record<string, string> | null
  min: number | null
  max: number | null
  title: string
  description: string | null
  apply: ApplyMode
  default: SettingValue
}

export interface SectionDesc {
  id: string
  title: string
  description: string
  phase: number
  available: boolean
  fields?: FieldDesc[]
  values?: Record<string, SettingValue>
}

export interface SectionDetail {
  id: string
  title: string
  fields: FieldDesc[]
  values: Record<string, SettingValue>
  restart_required: string[]
}

export interface SessionRow {
  id: number
  started_at: string
  ended_at: string | null
  twitch_started_at: string | null
  youtube_started_at: string | null
  chat_count: number
  event_count: number
  transcript_count: number
}
