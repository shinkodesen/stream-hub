# Stream Hub — Project Plan

A locally hosted streaming companion app that runs on the streaming PC. It merges Twitch and YouTube chat and events into one personal feed, controls OBS, works with Touch Portal, sends all outgoing chat through Streamer.bot, and keeps a timestamped transcript of your voice alongside chat and events.

---

## 1. Goals and non-goals

### Goals
- **Unified personal chat feed:** Twitch and YouTube chat with events (follows, subs, gifts, cheers, raids, redemptions, memberships, Super Chats) shown inline. Only you see it.
- **Voice transcript:** live mic transcription on the local NVIDIA GPU, saved with exact timestamps and shown in the feed and on a session timeline.
- **OBS control and monitoring** through obs-websocket v5.
- **Touch Portal integration:** actions, states and events, for a tablet that connects over LAN.
- **Outgoing chat through Streamer.bot** (separate bot account).
- **Per-platform live detection:** works with Aitum simulcasting to both platforms or streaming to only one.
- **A settings page** for every configurable option, including OAuth connections.

### Non-goals
- OBS browser-source overlays (chat, alerts, goals, ticker).
- On-stream alerts, alert sounds or animations.
- A captions overlay or voice commands.
- Sending chat directly from the hub. All outgoing chat goes through Streamer.bot.

---

## 2. Tech stack

| Area | Choice |
|---|---|
| Language (backend) | **Python 3.11+**, a single asyncio application |
| Web server | `fastapi` + `uvicorn[standard]` (REST + WebSocket) |
| Models / validation | `pydantic`, `pydantic-settings` |
| Twitch | `twitchAPI` (OAuth, Helix, EventSub WebSocket) |
| YouTube | `google-auth-oauthlib` (loopback OAuth) + `httpx` (async REST) |
| OBS | `simpleobsws` (async, obs-websocket v5) |
| Streamer.bot | `websockets` client |
| Touch Portal | Custom asyncio TCP client (newline-delimited JSON) |
| Storage | SQLite via `aiosqlite` |
| Secrets | `keyring` (Windows Credential Manager) |
| Transcription | `faster-whisper` (CUDA, bundled Silero VAD), `sounddevice`, `numpy` |
| Logging | `structlog` or `loguru`, rotating files |
| Env / packaging | `uv` |
| Frontend | **React + Vite**. Built to static files served by FastAPI; Node is only needed at build time. |

---

## 3. Architecture

```
┌──────────────────────────── stream-hub (Python, asyncio) ─────────────────────────────┐
│                                                                                       │
│  Twitch connector ──────┐  EventSub WS + Helix (read only)                           │
│  YouTube connector ─────┤  Broadcast watcher + live chat (read only)                  │
│  OBS connector ─────────┤◄─► ws://127.0.0.1:4455                                      │
│  Touch Portal plugin ───┤◄─► tcp://127.0.0.1:12136                                    │
│  Streamer.bot client ───┤◄─► ws://127.0.0.1:8080  (outgoing chat, run actions)        │
│                         ▼                                                             │
│                   Event Bus (typed pydantic events) ──► SQLite                        │
│                         ▲                                                             │
│  Transcription bridge ──┘◄── multiprocessing queue ◄── Transcription worker process   │
│                                                        (GPU, faster-whisper)          │
│                                                                                       │
│  FastAPI: /dashboard  /timeline  /settings  /api/*  /auth/*  /ws   (127.0.0.1:3000)    │
└───────────────────────────────────────────────────────────────────────────────────────┘
```

- **One command:** `uv run stream-hub` starts everything.
- **Transcription runs in a separate OS process,** started and supervised by the main app (auto-restart). This keeps GPU and CPU work from blocking the event loop.
- **Connectors** share one interface: `start()`, `stop()`, `status`, and a reaction to settings changes. Each uses exponential-backoff reconnects and reports its status on the bus.
- **The dashboard** is the only WebSocket client. It receives the event stream and sends commands.

---

## 4. Normalized event model

```python
class User(BaseModel):
    id: str; login: str; display_name: str; platform: Platform
    badges: list[str] = []; color: str | None = None; is_bot: bool = False

class HubEvent(BaseModel):
    id: str                      # platform message id (dedupe key)
    session_id: int | None
    ts: datetime                 # UTC, ms precision, platform-provided where possible
    platform: Literal["twitch", "youtube", "youtube-vertical", "obs", "hub"]
    kind: Literal[
        "chat", "follow", "subscribe", "resub", "gift_subs", "cheer", "raid",
        "redemption", "member", "member_milestone", "gift_members",
        "superchat", "supersticker",
        "transcript", "obs", "stream_state", "system", "marker",
    ]
    user: User | None = None
    payload: dict                # kind-specific fields (amount, tier, months, viewers, text, ...)
```

- **Deduplication** uses the platform message ID. EventSub can deliver the same message twice.
- **Timestamps** come from the platform: Twitch EventSub `message_timestamp`, YouTube `snippet.publishedAt`. Transcript times are anchored to when the audio was captured (see §9).
- **Bot messages** (from your Streamer.bot bot account) are tagged `is_bot` for styling and filtering.

---

## 5. Twitch (read only)

**Authentication**
- Twitch developer app with the redirect URI `http://localhost:3000/auth/twitch/callback`.
- Authorization Code flow using the **broadcaster** account, with a single-use `state`.
- Tokens are stored in keyring (`twitch_tokens`), validated hourly as Twitch requires, and refreshed on a 401. A rejected refresh disconnects with a message; Disconnect revokes the token.
- Scopes (read only):
  - `user:read:chat`
  - `moderator:read:followers`
  - `channel:read:subscriptions`
  - `bits:read`
  - `channel:read:redemptions`
- Missing scopes are reported on the Accounts page and in the connector status.
- HTTP goes through `httpx` and the socket through `websockets` directly, rather than a Twitch library, so every step is visible and testable.

**EventSub WebSocket** (`wss://eventsub.wss.twitch.tv/ws`)
- After the welcome message, create these subscriptions within 10 seconds:
  - `channel.chat.message`
  - `channel.follow` (v2)
  - `channel.subscribe` (gifted ones are skipped; the gift event names the gifter), `channel.subscription.message`, `channel.subscription.gift`
  - `channel.cheer`, `channel.raid` (`to_broadcaster_user_id` = you)
  - `channel.channel_points_custom_reward_redemption.add`
  - `stream.online`, `stream.offline`
- `channel.chat.notification` is **not** subscribed: subs, gifts and raids already arrive as their own events, and it would duplicate them.
- Handle keepalive timeouts, `session_reconnect` (connect to the new URL before closing the old one), revocations and redelivered notifications.
- On connect, `GET /helix/streams` reports the live state. This confirms a session resumed after a restart, or ends it as of the last heartbeat if the stream went offline while Stream Hub was down.
- Rejected chat access needs a reconnect; any other rejected subscription is listed in the status ("Not receiving: cheers").

**Extras**
- Twitch emotes come from the chat message fragments (image URLs on Twitch's CDN). Badges are their set IDs. 7TV, BTTV and FFZ emotes are optional, later.

**Testing**
- Unit tests use a fake Twitch (httpx `MockTransport`) and a fake EventSub WebSocket server.
- `STREAM_HUB_TWITCH_AUTH_URL`, `STREAM_HUB_TWITCH_API_URL` and `STREAM_HUB_TWITCH_EVENTSUB_URL` point the hub at the Twitch CLI mock server (`twitch event websocket start-server`, then `twitch event trigger ... --transport=websocket`). The mock uses port 8080 by default, like Streamer.bot, so give one of them another port.

---

## 6. YouTube (read only)

**Authentication**
- Google Cloud project with the YouTube Data API v3 enabled and a Desktop OAuth client.
- Scope: `youtube.readonly`.
- ⚠️ **The OAuth app must be set to "In production".** In Testing mode, refresh tokens expire after 7 days. For personal use it doesn't need verification; you click past the unverified-app screen once.

**Broadcast watcher**
- Polls `liveBroadcasts.list?broadcastStatus=active&mine=true`: every 60 s while offline, less often once live.
- Picks up **all** active broadcasts (for example Aitum's horizontal and vertical outputs). Vertical chat is tagged `youtube-vertical`.

**Chat reader**
- Prefers `liveChatMessages.streamList`. Falls back to polling `liveChatMessages.list`, following `pollingIntervalMillis`.
- Events come from message types:
  - `newSponsorEvent`
  - `memberMilestoneChatEvent`
  - `membershipGiftingEvent`, `giftMembershipReceivedEvent`
  - `superChatEvent`, `superStickerEvent`

**Quota**
- No polling while you're not live on YouTube.
- Units used are tracked per day, with a configurable budget and warning threshold.

**Known API limits**
- There are no per-user "new subscriber" events and no raid equivalent. Subscriber count is polled periodically to show a session "+N subs" figure.

---

## 7. Streamer.bot (all outgoing chat)

- Connects to Streamer.bot's WebSocket server (default `ws://127.0.0.1:8080`, optional password: `Hello` carries a challenge and salt, answered with `Authenticate`).
- Calls `GetActions` on connect to find action IDs by name, and again if the send action is missing when a reply is sent.

**Sending chat** runs the action named **`Hub: Send Chat`** with `DoAction`, once per target platform, with the arguments `{ message, platform }` (`platform` is `twitch` or `youtube`):
- A Twitch send-message sub-action (`%message%`, bot account), when `%platform%` is `twitch`.
- A YouTube send-message sub-action (`%message%`, bot account), when `%platform%` is `youtube`.
- The reply box target "All live" means every live platform, or Twitch when you're not live anywhere. Messages are limited to 500 characters.

**Other features**
- Any Streamer.bot action can be run from the dashboard or Touch Portal.
- The hub can optionally subscribe to Streamer.bot events (custom events, action-completed).
- **Optional event source:** a setting lets Streamer.bot supply follows, subs and raids instead of the direct APIs. Direct APIs are the default.

---

## 8. Per-platform live state (Aitum simulcast)

Each platform has its own state machine:

```
offline ──(Twitch stream.online | YouTube broadcast found)──► live ──(stream.offline | broadcast ended)──► offline
```

**Sessions**
- A session starts when the first platform goes live and ends when the last one goes offline.
- Each session stores `twitch_started_at` and `youtube_started_at`, for VOD offsets.

**Restarts mid-stream**
- Live state is saved in the database (`live_state`) with a heartbeat every minute.
- If Stream Hub comes back within the **session resume window** (Server setting, default 15 minutes), the open session continues. Its platforms show as "live (checking…)" until they confirm.
- Connectors confirm by reporting live again when they connect (Twitch `GET /streams`, YouTube broadcast watcher).
- A platform that doesn't confirm within the window goes offline as of its last heartbeat. Its heartbeat isn't refreshed while unconfirmed, so a second restart can't extend it.
- If the app was down longer than the window, the old session is closed at the later of its last activity and last heartbeat.

**Where live state is used**
- Dashboard live badges.
- The reply box defaults to the platforms that are live.
- Touch Portal states.
- Platform APIs are the source of truth. OBS `StreamStateChanged` doesn't reliably reflect Aitum outputs.

---

## 9. Voice transcription

**Purpose**
- An accurate, timestamped transcript of your voice, shown inline with chat and events: in the live dashboard feed (toggleable) and on the session timeline.
- No captions overlay and no voice commands.

**Worker process pipeline**
- `sounddevice` captures 16 kHz mono from the selected input. Recommended: your processed mic after noise suppression, through a virtual cable or OBS monitor output.
- Silero VAD splits audio into phrases (up to ~30 s).
- `faster-whisper`, `device="cuda"`, `compute_type="float16"`:
  - Model: `large-v3-turbo` (default), `large-v3` or `distil-large-v3`. Roughly 2–4 GB of VRAM.
  - `beam_size=5`, `condition_on_previous_text=True`, `word_timestamps=True`.
- **Final segments only.** No partial results.
- Expected latency is a few seconds. The feed shows a "Transcribing…" placeholder in the meantime.

**Timestamp accuracy**
- At capture start the worker records a wall-clock anchor, then counts samples.
- `segment.start_ts = anchor + sample_offset / 16000`, so transcription delay causes no drift. The anchor re-syncs periodically.
- Segments are placed in the feed at their **capture** time. That can put a segment slightly above chat that arrived while it was being transcribed.

**Quality filtering**
- Segments with high `no_speech_prob` or low `avg_logprob` are flagged and hidden by default.

**GPU**
- CUDA libraries come from pip (`nvidia-cublas-cu12`, `nvidia-cudnn-cu12`).
- A GPU check runs at startup. If it fails, the worker falls back to CPU `small.en` with a warning.
- NVENC uses a dedicated encoder chip, so it doesn't compete with Whisper. GPU-heavy games may call for a smaller model.

**Transcript text files**
- Each session's transcript is also written to a text file as segments arrive, named by local start time, for example `2026-12-06_1900_session-3.txt`.
- One line per segment, like `[19:02:08] what you said`, under a header line. Low-confidence segments are skipped.
- Voice outside a session goes to a daily file (`2026-12-06_no-session.txt`), if enabled.
- Default folder: `transcripts` inside the data folder. A session's file can be rewritten from the database from the Timeline page.

**Optional mic recording**
- Saves your mic audio per session as Opus or FLAC.
- Lets you re-transcribe later with a different model, replacing that session's segments. Timestamps stay correct because they're based on sample offsets.

---

## 10. OBS (obs-websocket v5)

- **Connection:** `ws://127.0.0.1:4455` with a password. Auto-reconnects when OBS isn't running.
- **Events:**
  - `CurrentProgramSceneChanged`
  - `StreamStateChanged`, `RecordStateChanged`
  - `InputMuteStateChanged`, `InputVolumeMeters` (dashboard mic meter)
  - `SceneItemEnableStateChanged`
  - `ReplayBufferSaved`
- **Commands:**
  - switch scene
  - toggle source visibility
  - mute or unmute
  - start or stop streaming and recording
  - save replay buffer
  - studio-mode transition
- **Stats:** `GetStats` every 2 s. The dashboard warns on dropped frames, CPU and render lag.

**As built (Phase 4, tested against a fake obs-websocket server, not yet against real OBS):**
- `connectors/obs.py` speaks obs-websocket v5 directly over `websockets`: Hello (op 0) with an optional challenge and salt, Identify (op 1) subscribing to General, Scenes, Inputs, Transitions, Outputs, SceneItems, Ui and the high-volume `InputVolumeMeters`, then Request (op 6) and RequestResponse (op 7) with request ids and a 5 s timeout. A wrong password (close code 4009) shows as an error until the password is changed.
- While OBS is closed it checks again quietly every *reconnect interval* seconds, with one log line and one status update.
- **State in memory:** scenes in OBS's order with their sources, the current program and preview scene, studio mode, audio inputs and mute, and stream, recording and replay buffer state. Structural events (scenes, inputs or scene items added, removed or renamed) trigger a short debounced reload.
- **Bus notices:** `obs` (whole state), `obs.stats` (stats and warnings) and `obs.meter` (mic level, at most 10 per second). The dashboard snapshot includes `obs`.
- **No feed rows:** OBS changes don't become feed or system events. Scene switches and mute toggles would clutter the chat feed, and going live already shows from the platforms. Everything OBS appears in the dashboard's OBS card.
- **Warnings:** dropped frames (network, from `GetStreamStatus`), render lag and encoding lag (from `GetStats`) as a percentage over a rolling window, OBS CPU use, the stream reconnecting, and low disk space while recording. Thresholds and the window are OBS settings and apply live.
- **Commands:** `ObsCommands` (`obs_commands.py`) is shared by the REST API and the Touch Portal plugin. It checks names against the live state (case-insensitive), and start and stop are idempotent. Errors carry a status: 503 not connected, 404 unknown scene, source or input, 409 not possible now, 502 OBS refused.
- **REST endpoints** (JSON bodies; every field optional unless noted):

  | Endpoint | Body | Does |
  |---|---|---|
  | `GET /api/obs` | | State, stats, warnings and the address |
  | `POST /api/obs/scene` | `scene` (required), `target`: `program` or `preview` | Switch scene |
  | `POST /api/obs/source` | `source` (required), `scene` (default: current), `visible` (default: toggle) | Show, hide or toggle a source |
  | `POST /api/obs/mute` | `input` (default: mic), `muted` (default: toggle) | Mute, unmute or toggle |
  | `POST /api/obs/stream` | `action`: `start`, `stop` or `toggle` (default) | Stream control |
  | `POST /api/obs/record` | `action`: `start`, `stop` or `toggle` (default) | Recording control |
  | `POST /api/obs/replay/save` | | Save the replay buffer |
  | `POST /api/obs/studio/transition` | `scene` (put in preview first) | Studio-mode transition |
  | `POST /api/obs/reconnect` | | Connect now instead of waiting for the next check |

- **Not covered yet:** sources inside groups aren't listed on the dashboard (they can still be toggled by exact name through the API), and starting or stopping the replay buffer or studio mode itself isn't offered.

---

## 11. Touch Portal

**Topology:** tablet ⇄ (LAN) ⇄ Touch Portal desktop ⇄ (localhost TCP 12136) ⇄ hub plugin. The hub needs no LAN exposure for Touch Portal.

**Plugin packaging**
- `.tpp` containing `entry.tp`. It can be built from the settings page.
- Handles the `info`, `action`, `settings`, `closePlugin` and `listChange` messages.

**Actions**
- switch scene
- toggle source
- mute or unmute mic
- start or stop stream and recording
- save replay buffer
- **send chat via Streamer.bot** (text + platform)
- **run a Streamer.bot action** (dropdown filled from `GetActions`)
- mark a timestamp

**States**
- last follower, last subscriber, last raider (with viewer count)
- session follow, sub and member counts
- Twitch live, YouTube live
- current scene
- mic muted
- connector health

**Events**
- raid received
- gift bomb ≥ N
- Super Chat ≥ amount
- platform went live or offline

**Fallback:** REST endpoints such as `POST /api/obs/scene` for Touch Portal's HTTP action. One way only.

**As built (Phase 5, tested against a fake Touch Portal server, not yet against real Touch Portal):**
- **Docs followed:** the Touch Portal plugin API at https://www.touch-portal.com/api/ (live version 13 at the time): "Setup connection", "The Plugin File", "Structure", "Categories", "Actions", "States", "Events", "Settings", and the Listen, Create, Update and Trigger message pages.
- **Connection** (`connectors/touchportal.py`, connector `touchportal`): TCP to `127.0.0.1:12136`, newline-delimited UTF-8 JSON. It sends `{"type":"pair","id":"stream_hub"}` and waits up to 5 s for `info`; no answer usually means the plugin isn't imported. While Touch Portal is closed it checks again quietly every *reconnect interval* seconds. Outgoing messages go through a bounded queue and one writer task with a 5 s write timeout, so a stuck Touch Portal can't block the event bus, and stopping only cancels tasks and closes the socket (bounded at 1 s). `STREAM_HUB_TOUCHPORTAL_ADDR` (`host:port`) overrides the address.
- **Incoming:** `action` (and `down`, so a hold press works like a tap; `up` is ignored), `listChange` (picking a scene in the source action narrows that button's source list with a per-instance `choiceUpdate`), `settings`, `broadcast` (ignored), and `closePlugin`, which disconnects and stays off until Reconnect, a settings change or a restart, so Stream Hub doesn't fight a user who stopped the plugin.
- **Outgoing:** `stateUpdate` (only when a value changes), `choiceUpdate` (scenes, sources, audio inputs, Streamer.bot actions), `triggerEvent` with local states, and `settingUpdate` (a read-only "Stream Hub status" plugin setting).
- **No start command.** `entry.tp` has no `plugin_start_cmd`. Stream Hub is a long-running app started on its own (and later with Windows), and it connects to Touch Portal by itself. If Touch Portal launched it, closing Touch Portal would stop the dashboard, chat feed and transcript, and Touch Portal would start a second copy next to the one already running. Touch Portal only sends `closePlugin` to plugins it started, so in practice the hub sees the socket close and goes back to waiting.
- **Plugin file:** `touchportal/entry.py` holds every id and builds `entry.tp` (`api: 10`, because events carry local states; actions use the API 7 `lines` format) and `StreamHub.tpp`: a zip with one `StreamHub/` folder holding `entry.tp` and an icon. Download it from Settings, Touch Portal, or `GET /api/touchportal/plugin.tpp` (`GET /api/touchportal/entry.tp` shows the JSON). It holds no secrets.
- **Actions** (category "Stream Hub"): switch scene; show, hide or toggle a source (in the current scene or a picked one); mute, unmute or toggle the mic or another audio input; start, stop or toggle the stream and the recording; save the replay buffer; send chat as the bot (text, and all live platforms, Twitch or YouTube); run a Streamer.bot action (dropdown from `GetActions`, with optional input passed as `%input%` and `%source%` = `touchportal`); mark a timestamp (optional label). OBS actions use `ObsCommands`, chat and Streamer.bot actions use `HubCommands` (`commands.py`), the same code as the REST API. A failed press sets the state *Last action error* to the reason (cleared by the next success).
- **States:** last follower, last subscriber (or sub gifter), last raider and raid viewer count, all restored from the database on connect; follows, subs (new, resubs and gifted) and YouTube members this stream (from the database for the open session, back to 0 when it ends); Twitch live and YouTube live (`Live`/`Offline`); OBS current scene, mic muted (`Muted`/`Unmuted`/`Unknown`), OBS streaming and recording (`On`/`Off`); each connector's state and a health summary (`OK`, or for example `OBS: disconnected`). Each group can be turned off in settings.
- **Events** (fired with `triggerEvent`; local states in brackets): Raid received at or above *raid viewers* (raider, viewers, platform); Gift bomb of subs or memberships at or above *gift bomb* (gifter, count, platform); Super Chat at or above *amount*, in its own currency (sender, amount, display amount, currency, message); Platform went live and Platform went offline (platform). Live and offline fire only on real changes, not when a platform re-confirms after a restart.
- **Timestamps:** marks are stored as `marker` events (`platform: hub`, payload `{label, source}`) in the existing `events` table, so no migration was needed. They show in the feed and the session's timeline data.
- **REST additions** for Touch Portal's HTTP action (same access rules as everything else: open on this PC, LAN only with LAN access on and the token): `POST /api/streamerbot/action` (`action` name or `id`, optional `args`), `POST /api/markers` (optional `label`), plus `GET /api/touchportal`, `POST /api/touchportal/reconnect` and the downloads above. Chat already had `POST /api/chat/send`.
- **Not verified yet:** everything against a real Touch Portal, in particular importing the `.tpp`, whether events with an empty `valueChoices` list show up as intended, local states, `parentCategory`, and per-instance list updates.

---

## 12. Dashboard and feed

### Pages
- `/dashboard`: chat feed, recent-events strip, OBS panel, connector status.
- `/timeline`: past sessions with search and export.
- `/settings`: see §13.

### Chat feed
- Twitch and YouTube chat, events and your voice segments, merged by timestamp.
- **Row types:**
  - Chat: one line with a platform tag.
  - Bot messages: dimmed or hidden.
  - Follows: a compact single line.
  - Subs, gift subs, Super Chats, raids and members: highlighted cards with any attached message.
  - Voice: a green row with a mic icon.
- **Raids and big gift bombs** are pinned to the top for 30 s.
- **Gift subs** are combined into one row; recipients can be expanded.
- **Filters:** voice, chat and events, each toggleable.
- **Recent events strip:** the last ~20 events.
- **Click a username** to see that user's messages and events this session.
- **Reply box:** sends through Streamer.bot to all live platforms, Twitch or YouTube.
- **Optional notifications:** sound ping and/or Windows desktop notifications above a threshold.
- **Compact tablet layout** when LAN dashboard access is on.

### Session timeline
- Same merged view as the feed, for any past session.
- Time shown as wall-clock or VOD offset (Twitch or YouTube).
- Full-text search across voice, chat and events.
- Voice segments shown individually or merged into paragraphs.
- **Export:** JSON, Markdown, CSV.

---

## 13. Settings page

### Where settings live

| Layer | Contents | Storage |
|---|---|---|
| Bootstrap | Bind address, port, data folder | `stream-hub.toml` (created on first run) |
| Settings | Everything on the settings page | SQLite `settings` table, one JSON document per section, validated by pydantic |
| Secrets | OAuth tokens, client secrets, OBS and Streamer.bot passwords, LAN token | Windows Credential Manager (`keyring`) |

**Behavior**
- Secrets are write-only in the UI ("● Set" / "Not set", with Replace and Clear).
- Each setting is labeled *Live*, *Reconnects* or *Restart required*.
- Each section has a status dot and a **Test connection** button where it applies.
- Settings can be exported and imported as JSON (no secrets). Each section can be reset to defaults.
- A **first-run wizard** walks through the sections in order. Each step can be skipped.

### Sections

**1. Accounts and OAuth**
- **Twitch:**
  - Link to dev.twitch.tv/console/apps and the redirect URI with a copy button.
  - Client ID and secret fields.
  - **Connect Twitch** button, then account name and avatar, scopes, token expiry.
  - Reconnect (turns amber when scopes are missing) and Disconnect (revokes the token).
- **YouTube:**
  - Links to console.cloud.google.com: project, API, consent screen, Desktop client.
  - Upload the client JSON or paste the ID and secret.
  - **Connect YouTube** button, then channel, scopes, token status, Reconnect and Disconnect.
  - Warning about Testing mode and 7-day token expiry.
- **Flow:** `/auth/{platform}/start` (CSRF `state`) → provider → `/auth/{platform}/callback` → keyring → page updates live.

**2. Platforms**
- **Twitch:** enable, channel.
- **YouTube:**
  - enable
  - offline broadcast check interval
  - include vertical or simultaneous broadcasts
  - chat method (auto, stream, poll)
  - daily quota budget and warning threshold, with a usage bar
- **Event source:** direct APIs or Streamer.bot.

**3. Streamer.bot**
- host, port, password, Test connection (lists actions)
- send-chat action (dropdown) and setup steps
- default reply target

**4. OBS** (built in Phase 4)
- enable, host, port, password, Try now
- reconnect interval
- microphone source (defaults to OBS's first Mic/Aux device), with the list of OBS audio sources
- confirm before the dashboard starts or stops the stream or recording
- stats interval, and warning thresholds for dropped frames, render lag, encoding lag and CPU, plus the warning window

**5. Touch Portal** (built in Phase 5)
- enable, host and port, reconnect interval, Reconnect
- **Download .tpp** and install steps
- which states to publish (last events, session counts, live, OBS, health)
- raid, gift bomb and Super Chat event thresholds
- the REST endpoints for Touch Portal's HTTP action

**6. Transcription**
- **Enable transcription** (master switch; turning it off stops the worker and frees VRAM)
- auto-start: always, only while live, or manual
- show voice in live feed (on/off)
- **Transcript text files** (available now): on/off, folder, timestamps on/off, save voice outside a stream to a daily file
- microphone device with a live level meter and refresh
- model (with VRAM estimate and Download button)
- device and compute type, plus a GPU check (name, CUDA status, free VRAM)
- language
- **Advanced:**
  - beam size
  - VAD threshold
  - minimum silence to end a segment
  - maximum segment length
  - condition on previous text
  - low-confidence hiding threshold
- **Mic recording:** on/off, format, folder, retention

**7. Chat feed**
- bot messages: show, dim or hide
- bot account names, ignored users
- emote providers (7TV, BTTV, FFZ)
- **For each event type:**
  - show or hide in feed
  - minimum threshold (bits, gift count, raid viewers, Super Chat amount)
  - highlight color
  - pin to top
- combine gift subs
- notifications: sound (volume, minimum level), Windows notifications
- feed history length

**8. Data**
- database location and size
- retention (keep forever, or N days)
- backup now and automatic backup schedule
- default export format and time display

**9. Server and access**
- bind address and port (restart required)
- **LAN dashboard access** (off by default): LAN URL, QR code access token, Regenerate token
- session resume window after a restart (minutes)
- start with Windows, open dashboard on start
- log level, open logs folder, log viewer

### Settings API
- `GET` / `PUT /api/settings/{section}` (per-field validation errors)
- `POST /api/settings/{section}/secret/{name}` (write-only)
- `POST /api/test/{connector}`
- `/auth/{platform}/start | callback | revoke`
- `SettingsService` saves changes and emits `settings.changed`. Connectors apply changes live, reconnect, or set the restart-required flag.

---

## 14. Data model (SQLite)

```sql
sessions(id, started_at, ended_at, twitch_started_at, youtube_started_at)
chat_messages(id, session_id, ts, platform, user_id, user_name, text, fragments_json, badges_json, is_bot)
events(id, session_id, ts, platform, kind, user_id, user_name, payload_json)
transcript_segments(id, session_id, start_ts, end_ts, text, words_json, avg_logprob, no_speech_prob, hidden)
settings(section PRIMARY KEY, json, updated_at)
quota_usage(date, platform, units)
live_state(platform PRIMARY KEY, since, heartbeat_at)
```

- All times are stored in UTC with millisecond precision. Indexes on `(session_id, ts)`.
- **Timeline query:** `UNION ALL` of chat, events and transcript, ordered by `ts`.

---

## 15. Security and reliability

- Binds to `127.0.0.1` by default. LAN access is opt-in and token-protected.
- Secrets never go into SQLite or logs, and are never sent to the browser.
- OAuth `state` parameter for CSRF protection. Tokens refresh automatically, and a failed refresh shows a Reconnect prompt.
- Every connector reconnects with backoff and reports health.
- **Testing tools:** a fake-event button on the dashboard, the Twitch CLI mock EventSub server, and recorded YouTube fixtures.
- Structured, rotating logs.

---

## 16. Project layout

```
stream-hub/
  pyproject.toml
  stream-hub.toml               # bootstrap (generated)
  src/stream_hub/
    __main__.py                 # boot: config, bus, db, connectors, uvicorn, worker
    bus.py  models.py  db.py  config.py  secrets.py  sessions.py
    settings/                   # pydantic section models, SettingsService
    auth/       twitch.py  youtube.py
    connectors/ twitch.py  youtube.py  obs.py  touchportal.py  streamerbot.py
    transcription/ worker.py  bridge.py  audio.py
    api/        routes.py  ws.py  settings.py  timeline.py
    automations/ rules.py
    static/                     # built frontend
  web/                          # React + Vite
    src/pages/  Dashboard  Timeline  Settings  Wizard
    src/components/  FeedRow  EventCard  VoiceRow  ReplyBox  ObsPanel ...
  (entry.tp and StreamHub.tpp are generated by src/stream_hub/touchportal/entry.py)
  tests/
```

---

## 17. Build phases

| Phase | Scope | Done when |
|---|---|---|
| **1. Foundation** | uv project, FastAPI, event bus, SQLite, sessions, settings framework + keyring, Server and Data settings, first-run wizard shell, dashboard shell, fake-event button | The dashboard shows fake events live, and settings save and reload |
| **2. Twitch + Streamer.bot** | Twitch OAuth, EventSub chat and events, Accounts, Platforms, Streamer.bot and Chat feed settings, feed rendering, reply box through Streamer.bot | Live Twitch chat and events appear in the feed, and replies post as the bot |
| **3. Transcription** | GPU worker, capture-anchored timestamps, transcript storage, voice rows in feed, timeline page, exports, optional mic recording | The voice transcript lines up with chat and events and exports cleanly |
| **4. OBS** | Connector, controls, stats, mic meter, OBS settings | Scene and mute control work, and stats warnings appear. **Built; tested against a fake obs-websocket server, awaiting a check against real OBS.** |
| **5. Touch Portal** | Plugin, actions, states, events, `.tpp` builder, settings | Tablet buttons control OBS and Streamer.bot, and states update. **Built; tested against a fake Touch Portal server, awaiting a check against real Touch Portal.** |
| **6. YouTube** | OAuth, broadcast watcher, chat, member and Super Chat events, per-platform live state, quota tracking | Simulcast and single-platform streams both work correctly |
| **7. Polish** | Notifications, tablet layout, automation rules (OBS, Touch Portal, Streamer.bot triggers), retention and backups, start with Windows | Ready for daily use |

---

## 18. Setup checklist (for you)

- [ ] Twitch developer app (client ID and secret) with the redirect `http://localhost:3000/auth/twitch/callback`
- [ ] Google Cloud project: YouTube Data API v3 enabled, Desktop OAuth client, consent screen set to **In production**
- [ ] OBS: Tools → WebSocket Server Settings → enable, set a password
- [ ] Streamer.bot: enable the WebSocket server, create the `Hub: Send Chat` action
- [ ] Touch Portal desktop installed; import the generated `.tpp`
- [ ] NVIDIA driver up to date
- [ ] Optional: a virtual audio cable to route processed mic audio to the transcriber
