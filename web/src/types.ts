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

export type ReplyTarget = 'live' | 'twitch' | 'youtube'

export interface ChatPrefs {
  bot_messages: 'show' | 'dim' | 'hide'
  bot_names: string
  ignored_users: string
  show_follows: boolean
  show_chat_notices: boolean
  show_subs: boolean
  show_gift_subs: boolean
  show_cheers: boolean
  show_raids: boolean
  show_redemptions: boolean
  show_memberships: boolean
  show_superchats: boolean
  min_superchat_amount: number
  min_cheer_bits: number
  min_raid_viewers: number
  pin_raids: boolean
  pin_gift_subs_at: number
  pin_superchats_at: number
  pin_gift_members_at: number
  feed_history: number
}

export const DEFAULT_CHAT_PREFS: ChatPrefs = {
  bot_messages: 'dim',
  bot_names: '',
  ignored_users: '',
  show_follows: true,
  show_chat_notices: true,
  show_subs: true,
  show_gift_subs: true,
  show_cheers: true,
  show_raids: true,
  show_redemptions: true,
  show_memberships: true,
  show_superchats: true,
  min_superchat_amount: 0,
  min_cheer_bits: 0,
  min_raid_viewers: 0,
  pin_raids: true,
  pin_gift_subs_at: 5,
  pin_superchats_at: 0,
  pin_gift_members_at: 5,
  feed_history: 500,
}

export interface TwitchAuthStatus {
  configured: boolean
  client_id_set: boolean
  client_secret_set: boolean
  connected: boolean
  login: string | null
  display_name: string | null
  user_id: string | null
  missing_scopes: { scope: string; label: string }[]
  redirect_uri: string
  scopes: { scope: string; label: string }[]
  error: string | null
}

export interface YouTubeAuthStatus {
  configured: boolean
  client_id_set: boolean
  client_secret_set: boolean
  connected: boolean
  channel_id: string | null
  channel_title: string | null
  missing_scopes: { scope: string; label: string }[]
  redirect_uri: string
  scopes: { scope: string; label: string }[]
  error: string | null
}

export interface YouTubeQuota {
  day: string
  used: number
  budget: number
  warn_at: number
  state: 'ok' | 'warn' | 'exhausted'
  resets_at: string
}

export interface YouTubeInfo {
  broadcasts: { id: string; title: string; platform: Platform; started_at: string | null; chat: boolean }[]
  quota: YouTubeQuota
  subscribers: number | null
  subscribers_gained: number | null
  chat_interval_seconds: number
}

export interface StreamerbotInfo {
  connected: boolean
  url: string
  version: string | null
  send_action: string
  send_action_found: boolean | null
  actions: { id: string; name: string; group: string; enabled: boolean }[]
}

export interface TouchPortalInfo {
  connected: boolean
  /** Touch Portal sent closePlugin; stays off until Reconnect. */
  paused: boolean
  address: string
  plugin_id: string
  plugin_version: number
  api_version: number
  touchportal_version: string | null
  touchportal_api: number | null
  installed_plugin_version: number | null
  states: Record<string, string>
  status: ConnectorStatus | null
  download: string
}

export interface Snapshot {
  version: string
  feed: HubEvent[]
  status: ConnectorStatus[]
  live: LiveState
  restart_required: string[]
  wizard_completed: boolean
  chat_prefs: ChatPrefs
  notify_prefs?: NotifyPrefs
  reply_default: ReplyTarget
  /** A phrase is being transcribed right now. */
  transcribing?: boolean
  youtube?: YouTubeInfo
  obs?: ObsState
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

export interface AudioDevice {
  id: string
  name: string
  hostapi: string
  channels: number
  samplerate: number
  default: boolean
}

export interface GpuInfo {
  cuda_devices: number
  name: string | null
  vram_total_mb: number | null
  vram_free_mb: number | null
  driver: string | null
  cuda_libraries?: boolean
  error: string | null
}

export interface TranscriptionInfo {
  installed: boolean
  missing: string[]
  install_command: string
  enabled: boolean
  /** The worker's "ready" message while it runs. */
  running: { model?: string; device?: string; compute_type?: string; input?: string; gpu?: Partial<GpuInfo>; warning?: string | null }
  processing: boolean
}

export type TimeDisplay = 'wall_clock' | 'twitch_vod' | 'youtube_vod'
export type ExportFormat = 'json' | 'markdown' | 'csv'

export interface TimelineResponse {
  session: SessionRow
  items: HubEvent[]
  defaults: { time_display: TimeDisplay; export_format: ExportFormat }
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

export interface DeckButton {
  id: string
  label: string
  color: string
  group: string
  action: 'sound' | 'chat' | 'sb_action' | 'obs_scene' | 'obs_source' | 'obs_mute' | 'marker'
  target: string
  scene: string
  mode: 'toggle' | 'on' | 'off'
  message: string
  chat_target: 'live' | 'twitch' | 'youtube'
  volume: number
  cooldown_seconds: number
}

export interface DeckInfo {
  buttons: DeckButton[]
  sounds: string[]
  sounds_folder: string
  actions: { id: string; label: string }[]
  min_chat_cooldown: number
  max_buttons: number
}

export interface ObsSceneItem {
  id: number
  name: string
  enabled: boolean
  kind: string | null
  group: boolean
}

export interface ObsOutput {
  active: boolean
  /** on, off, starting, stopping, reconnecting, paused */
  state: string
  reconnecting?: boolean
  paused?: boolean
  available?: boolean
}

export interface ObsStats {
  cpu: number
  memory_mb: number
  fps: number
  render_ms: number
  disk_mb: number | null
  render_lag_pct: number | null
  encoding_lag_pct: number | null
  dropped_pct: number | null
  dropped_frames: number | null
  stream_timecode: string | null
  record_timecode: string | null
}

export interface ObsState {
  connected: boolean
  obs_version: string | null
  ws_version: string | null
  studio_mode: boolean
  current_scene: string | null
  preview_scene: string | null
  scenes: { name: string; items: ObsSceneItem[] }[]
  inputs: { name: string; kind: string | null; muted: boolean; volume_mul?: number; volume_db?: number | null }[]
  mic: { name: string; found: boolean; muted: boolean | null } | null
  stream: ObsOutput
  record: ObsOutput
  replay: ObsOutput
  last_replay: { path: string | null; ts: string } | null
  prefs: { confirm_stream_controls: boolean }
  stats: ObsStats | null
  warnings: { key: string; text: string }[]
}

export interface ObsMeter {
  /** the mic's name, or null when the mic isn't in this update */
  input: string | null
  /** 0..1 bar position (-60 dBFS to 0) */
  level: number
  db: number | null
  /** every audio input's level (0..1), for the mixer */
  levels?: Record<string, number>
  /** every audio input's [magnitude dB, peak dB] per channel (null: silent), for OBS-style meters */
  channels?: Record<string, (number | null)[][]>
}

export const EMPTY_OBS: ObsState = {
  connected: false,
  obs_version: null,
  ws_version: null,
  studio_mode: false,
  current_scene: null,
  preview_scene: null,
  scenes: [],
  inputs: [],
  mic: null,
  stream: { active: false, state: 'off' },
  record: { active: false, state: 'off' },
  replay: { active: false, state: 'off', available: false },
  last_replay: null,
  prefs: { confirm_stream_controls: true },
  stats: null,
  warnings: [],
}

export interface AutomationRule {
  id: string
  name: string
  enabled: boolean
  trigger: string
  platform: 'any' | 'twitch' | 'youtube'
  min_amount: number
  reward: string
  action: string
  target: string
  scene: string
  mode: 'toggle' | 'on' | 'off'
  message: string
  chat_target: 'live' | 'twitch' | 'youtube'
  cooldown_seconds: number
}

export interface AutomationRun {
  rule_id: string
  rule: string
  trigger: string
  action: string
  user: string
  platform: string
  ts: string
  ok: boolean
  detail: string
  test: boolean
}

export interface AutomationsInfo {
  enabled: boolean
  rules: AutomationRule[]
  history: AutomationRun[]
  triggers: { id: string; label: string; amount_label: string | null }[]
  actions: { id: string; label: string }[]
  template_fields: string[]
  min_chat_cooldown: number
  max_rules: number
}

export interface NotifyPrefs {
  sound: boolean
  sound_volume: number
  desktop: boolean
  notify_follows: boolean
  notify_subs: boolean
  notify_gift_subs: boolean
  notify_cheers: boolean
  notify_raids: boolean
  notify_redemptions: boolean
  notify_memberships: boolean
  notify_superchats: boolean
  notify_live: boolean
  min_cheer_bits: number
  min_gift_count: number
  min_raid_viewers: number
  min_superchat_amount: number
}

export const DEFAULT_NOTIFY_PREFS: NotifyPrefs = {
  sound: true,
  sound_volume: 60,
  desktop: true,
  notify_follows: false,
  notify_subs: true,
  notify_gift_subs: true,
  notify_cheers: true,
  notify_raids: true,
  notify_redemptions: false,
  notify_memberships: true,
  notify_superchats: true,
  notify_live: false,
  min_cheer_bits: 0,
  min_gift_count: 1,
  min_raid_viewers: 0,
  min_superchat_amount: 0,
}
