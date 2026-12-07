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
| YouTube | `httpx` directly: loopback OAuth with PKCE and async REST polling |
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
│  Transcription bridge ──┘◄── JSON lines on stdout ◄── Transcription worker process   │
│                                                        (GPU, faster-whisper)          │
│                                                                                       │
│  FastAPI: /dashboard  /timeline  /settings  /api/*  /auth/*  /ws   (127.0.0.1:3000)    │
└───────────────────────────────────────────────────────────────────────────────────────┘
```

- **One command:** `uv run stream-hub` starts everything.
- **Transcription runs in a separate OS process,** started and supervised by the main app (auto-restart). This keeps GPU and CPU work from blocking the event loop. It speaks JSON lines over stdout (see `transcription/protocol.py`).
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

> **Built in Phase 6, tested against a fake Google and YouTube only.** It hasn't been checked against a real channel yet.

**Authentication** (`youtube/auth.py`)
- Google Cloud project with the YouTube Data API v3 enabled and a **Desktop app** OAuth client. The client ID is in Accounts settings; the client secret is write-only (`youtube_client_secret`). The downloaded client JSON can be uploaded instead (`POST /api/youtube/client-json`).
- Loopback redirect `http://localhost:{port}/auth/youtube/callback` (desktop clients accept any loopback port without registering it), single-use `state`, PKCE (S256), `access_type=offline` and `prompt=consent` so a refresh token always comes back.
- Scope: `youtube.readonly`. A sign-in without it, or with an account that has no channel, is refused with a message.
- Tokens are stored in keyring (`youtube_tokens`) with the channel ID and title. Access tokens are refreshed two minutes before expiry and once on a 401. A rejected refresh disconnects and says why, mentioning Testing mode. Disconnect revokes the refresh token.
- ⚠️ **The OAuth app must be set to "In production".** In Testing mode, refresh tokens expire after 7 days. For personal use it doesn't need verification; you click past the unverified-app screen once. The setup steps on the Accounts page say this.
- `STREAM_HUB_GOOGLE_AUTH_URL`, `STREAM_HUB_GOOGLE_TOKEN_URL` and `STREAM_HUB_YOUTUBE_API_URL` override the endpoints. Tests block them and use an httpx `MockTransport` fake (`tests/youtube_fake.py`).

**Broadcast watcher** (`youtube/connector.py`)
- Polls `liveBroadcasts.list?broadcastStatus=active&mine=true` (1 unit): every 60 s while offline (setting, 30–900 s) and every 5 minutes once live.
- A chat that ends (`liveChatEnded`, `liveChatNotFound`, `liveChatDisabled`, or `offlineAt` in the response) triggers an immediate check, then every 30 s until the broadcast is gone, so going offline is noticed quickly without frequent polling.
- Picks up **all** active broadcasts (for example Aitum's horizontal and vertical outputs). `youtube` is live while any horizontal broadcast is active; `youtube-vertical` while any vertical one is.
- **Vertical detection:** the API has no reliable orientation (stream keys usually have "variable" resolution and broadcasts carry no dimensions). A broadcast is vertical when its title, or the name of its bound stream key (`liveStreams.list`, 1 unit, looked up once per broadcast), contains one of the *vertical broadcast keywords* (default `vertical, shorts`). The easiest setup is naming Aitum Vertical's stream key "Vertical" in YouTube Studio. Vertical broadcasts can be ignored entirely with a setting.
- The first check after connecting publishes `stream_state` live for each live platform. This confirms a session resumed after a restart, or ends it (`not_live_on_connect`) if the broadcast finished while Stream Hub was down.

**Chat reader**
- One task per broadcast polls `liveChatMessages.list` (5 units, `maxResults=2000`), waiting the longer of `pollingIntervalMillis` and the *check chat at most every* setting (default 10 s, minimum 2 s), doubled past the quota warning level.
- `liveChatMessages.streamList` is **not** used: it needs a long-lived gRPC-style stream. There's no chat method setting.
- Messages are deduplicated by message ID. Bot accounts come from the Chat feed settings (YouTube display names, with or without `@`). Author badges: owner, moderator, member, verified.
- Mapping:
  - `textMessageEvent` → `chat` `{text}`
  - `newSponsorEvent` → `member` `{level, upgrade}`
  - `memberMilestoneChatEvent` → `member_milestone` `{months, level, message}`
  - `membershipGiftingEvent` → `gift_members` `{count, level}`
  - `superChatEvent` → `superchat` `{amount, currency, display, message, tier}`
  - `superStickerEvent` → `supersticker` `{amount, currency, display, sticker, sticker_id, tier}`
  - `giftMembershipReceivedEvent` (one per recipient), deletions, bans, polls and members-only mode changes are skipped.
- Network errors and 5xx responses retry inside the chat task with backoff (up to 60 s). Sign-in problems stop the connector with an error.

**Quota** (`youtube/quota.py`)
- Every Data API call is counted before it's sent, per Pacific day (YouTube's reset is midnight Pacific), in `quota_usage`. Costs: `liveBroadcasts.list` 1, `liveStreams.list` 1, `channels.list` 1, `liveChatMessages.list` 5.
- Settings: daily budget (default 10,000, Google's default allocation) and warning threshold (default 80%). Past the warning, chat is checked half as often and the dashboard warns. At the budget, or when Google answers `quotaExceeded`, nothing is called until midnight Pacific.
- No chat polling while you're not live; only the broadcast check runs (60 units an hour at the default interval).
- **Cost while live**, at the defaults (10 s chat floor, when YouTube suggests a shorter interval): about 1,800 units an hour per chat, plus 12 for broadcast checks and 6 for the subscriber count: roughly **1,820 units an hour** for one broadcast, about 5 hours a day on the default allocation. A vertical broadcast doubles the chat cost (about 3,620 an hour). A slower chat setting stretches this; 20 s halves it.
- `GET /api/youtube/status` returns active broadcasts, today's quota and the session's subscriber change. The quota bar is on the Platforms settings page.

**Known API limits**
- There are no per-user "new subscriber" events and no raid equivalent. While live, the subscriber count is polled every 10 minutes (`channels.list`, 1 unit) for a session "+N subs" figure. YouTube rounds counts above 1,000 to three significant figures, so it's approximate, and the baseline resets if Stream Hub restarts mid-stream.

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

**Optional mic recording** (not built yet; left out of Phase 3)
- Saves your mic audio per session as Opus or FLAC.
- Lets you re-transcribe later with a different model, replacing that session's segments. Timestamps stay correct because they're based on sample offsets.

**As built (Phase 3)**
- **Install:** the heavy libraries are an optional extra, `uv sync --extra transcription` (faster-whisper with its bundled Silero VAD, sounddevice, numpy, `nvidia-cublas-cu12`, `nvidia-cudnn-cu12`). Without it the hub runs normally and the transcription status says how to install it. The model downloads the first time the worker starts.
- **Process:** the hub runs `python -m stream_hub.transcription.worker` and sends its config as one JSON line on stdin. The worker answers with JSON lines on stdout (`loading`, `ready`, `processing`, `segment`, `idle`, `error`); logs go to stderr and into the hub's log. The hub stops it by ending the process, which frees VRAM straight away; there's nothing in it to save. The worker exits by itself if the hub process dies. It doesn't keep reading stdin, because on Windows a thread blocked on a pipe stalls DLL loading in other threads.
- **Capture:** 16 kHz mono, or the device's own rate resampled to 16 kHz when it can't do 16 kHz (WASAPI usually can't). Devices are saved by "name (host API)", since indexes change.
- **Phrases:** every 0.5 s Silero VAD runs over a rolling buffer (at most ~30 s). A speech region is finished when enough silence follows it or the next region starts; it's cut out with 200 ms padding. Speech longer than the maximum is cut there.
- **Timestamps:** the anchor is re-synced every 60 s to the median of recent (sample offset, ADC wall time) observations, and reset when audio is lost. Lost audio advances the sample offset, so later times stay right.
- **Decoding:** `beam_size`, `language`, `word_timestamps=True`, `vad_filter=False`. "Condition on previous text" passes the previous phrase as the prompt, since each phrase is transcribed separately.
- **GPU fallback:** no CUDA device, a failed load or a failed warm-up on one second of silence each fall back to CPU `small.en` (`small` for other languages) with a warning in the status. If the worker process dies during the GPU warm-up (a broken CUDA install can crash it outright), the hub restarts it on the CPU instead of crash-looping.
- **Hiding:** `no_speech_prob` above the "no-speech" threshold (default 0.6) or `avg_logprob` below the "confidence" threshold (default −1.0) sets `hidden: true`. Hidden segments are stored and shown on request (dashboard chip, timeline toggle), and skipped in text files.
- **Placeholder:** a `transcription` notice (`{processing, since}`) drives the feed's "Transcribing…" row.
- **Settings page helpers:** the microphone list and GPU check run in a short-lived probe process (`python -m stream_hub.transcription.probe devices|gpu`) with a timeout, so the hub never loads PortAudio or CUDA.
- **Not checked yet on real hardware:** a real microphone, a real NVIDIA GPU, CUDA wheel loading on Windows and model downloads. Everything is tested with a fake audio source, fake VAD and fake engine.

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
- **Phase 7 addition (plugin version 2):** the event *Automation rule fired* (local states: rule name, trigger, user, platform, amount) and the state *Last automation rule fired*, both driven by automation rules whose action is "Fire the Touch Portal event" (§12a). Re-import the `.tpp` to get them; the settings page already flags an out-of-date plugin.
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

**As built (Phase 7):**
- **Notifications** (`web/src/notify.ts`, `components/NotificationBell.tsx`, settings section *Notifications*). Personal only: they play in the dashboard tab and never reach OBS or the stream. The section picks the events (subs, gift subs, cheers, raids, memberships and Super Chats on by default; follows, redemptions and going live or offline off), minimums for cheers, gifts, raids and Super Chats, a chime with a volume, and Windows notifications through the browser's Notification API. A bell in the top bar turns notifications on **per device** (browser `localStorage`, off until clicked), so the tablet and the PC can differ; turning it on plays the chime (which also unlocks audio) and asks for notification permission. Only live `event` messages ping, never the history in the `hello` snapshot, and anything the feed rules hide (§13.7: hidden kinds, thresholds, ignored users, bots) never pings. The chime is generated with Web Audio (no sound file) and plays at most once per 1.5 s, so a gift bomb chimes once. Desktop notifications show only when the dashboard isn't the focused window, and browsers only allow them in a secure context: on this PC (`localhost`) yes, over the LAN (`http://192.168…`) only the chime works.
- **Tablet layout:** on by default when the dashboard is opened from another device (any host other than `localhost`, `127.0.0.1`, `[::1]`), and switchable per device with the tablet button in the top bar. Bigger touch targets (44 px buttons, larger scene buttons and switches), no fake-event panel or footer. Width rules apply to every layout: a 300 px side column up to 1280 px; below 960 px the feed stacks above the side cards (two-column grid), the nav wraps and the settings sections become a wrapping row. LAN access rules (`access.py`) are unchanged.

### 12a. Automation rules (Phase 7)

"When this happens, do that", for things that should happen without a button press. Code: `automations/rules.py` (the rule model and matching, pure) and `automations/engine.py` (running them); UI under Settings, Automations.

- **Storage:** the `automations` settings section: a master switch (`enabled`) and `rules`, a list of at most 100 rules. Settings export and import include them. No migration was needed.
- **A rule:** name, on/off, **trigger**, filters, one **action**, and a **cooldown** (seconds, default 30). Triggers: follow; new sub or resub; gift subs; cheer; raid; channel point redemption; new YouTube member; gifted memberships; Super Chat or Super Sticker; a platform went live; a platform went offline. Filters: platform (any, Twitch, YouTube including vertical), a minimum amount where it means something (gift count, bits, raid viewers, Super Chat amount in its own currency), and a reward name for redemptions (any case).
- **Actions:** switch OBS scene; show, hide or toggle a source; mute, unmute or toggle an audio source (empty: the mic); start, stop or toggle recording; save the replay buffer; run a Streamer.bot action (arguments `source=automation`, `rule`, `trigger`, `user`, `amount`, `platform`, `reward`); fire the Touch Portal event *Automation rule fired*; mark a timestamp; send chat as the bot. Starting or stopping the stream is deliberately not an action. Marker labels and chat messages fill in `{user}`, `{amount}`, `{platform}` and `{reward}`.
- **Chat safety:** there are no rules until you make one, so nothing is sent by default. Chat is its own action you have to pick (the UI asks before saving it, and before testing it), needs a cooldown of at least 10 s, is skipped for dashboard fake events (they carry `payload.fake`), and chat messages are never a trigger, so a rule can't answer its own message.
- **Running:** the bus handler only matches rules and starts each action as a background task with a 15 s timeout, so a slow OBS or Streamer.bot never holds up the feed. Cooldowns are per rule, in memory, and start when the rule fires; events during a cooldown are skipped. "Went live" and "went offline" fire on real changes only, not when a platform re-confirms after a restart. The last 50 runs (rule, user, result) are kept in memory, sent as `automation.run` notices and shown under *Recent runs*.
- **REST** (same access rules as settings): `GET /api/automations` (master switch, rules, recent runs, trigger and action lists), `POST /api/automations` (create; a new id is assigned), `PUT /api/automations/{id}` (change any fields), `DELETE /api/automations/{id}`, `POST /api/automations/{id}/test` (run the action once now with made-up details, ignoring the switches and the cooldown). Validation errors come back as `{"errors": {...}}` with status 422.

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
  - **Connect YouTube** button, then channel, status, Connect again and Disconnect (revokes the token).
  - Warning about Testing mode and 7-day token expiry.
- **Flow:** `/auth/{platform}/start` (CSRF `state`) → provider → `/auth/{platform}/callback` → keyring → page updates live.

**2. Platforms**
- **Twitch:** enable, channel.
- **YouTube:**
  - enable
  - offline broadcast check interval
  - minimum chat check interval
  - include vertical broadcasts, and the keywords that mark one as vertical
  - count new subscribers
  - daily quota budget and warning threshold, with a usage bar and hourly cost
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
- auto-start: always, only while live, or manual (not built; it runs whenever enabled)
- show voice in live feed (on/off)
- **Transcript text files** (available now): on/off, folder, timestamps on/off, save voice outside a stream to a daily file
- microphone device with refresh (the live level meter isn't built)
- model (with VRAM estimate; the Download button isn't built, the model downloads on first start)
- device (auto, CUDA, CPU; compute type is float16 on the GPU and int8 on the CPU), plus a GPU check (name, CUDA status, free VRAM)
- language
- **Advanced:**
  - beam size
  - VAD threshold
  - minimum silence to end a segment
  - maximum segment length
  - condition on previous text
  - low-confidence hiding thresholds (no-speech probability and average log probability)
- **Mic recording:** on/off, format, folder, retention (not built)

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
- notifications: sound (volume, minimum level), Windows notifications (built as its own section, *Notifications*; see §12)
- feed history length

**8. Data**
- database location and size
- retention (keep forever, or N days)
- **As built (Phase 7):** backups list with **Restore**, **Open backups folder**, and a pending-restore notice with Restart now and Cancel (see §15)
- backup now and automatic backup schedule
- default export format and time display

**9. Server and access**
- bind address and port (restart required)
- **LAN dashboard access** (off by default): LAN URL, QR code access token, Regenerate token
- session resume window after a restart (minutes)
- start with Windows (built in Phase 7, see §15), open dashboard on start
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

**Retention and backups (as built through Phase 7, `maintenance.py`):**
- An hourly check applies retention and the automatic backup. Retention (Data settings, off by default) deletes chat, events and transcript segments older than N days, and sessions that ended before then; it also runs as soon as the setting changes, and from *Apply retention now*. Transcript text files are left alone; they're your files.
- Backups use `VACUUM INTO` on a separate connection (see `db.py`), daily or weekly (default weekly), plus *Back up now*. Only the newest *backups to keep* (default 8) `stream-hub-*.db` files are kept; other files in the folder are left alone.
- **Restore:** `POST /api/data/restore {name}` checks the backup (SQLite `quick_check` and Stream Hub's tables) and writes `restore-pending.json` in the data folder. The next start applies it before the database opens: the current database is saved as `backups/before-restore.db` (not counted as a backup and not pruned), then the backup is copied in place. A restore replaces everything, settings included. One attempt per request: a missing or damaged backup is skipped and reported on the Data page. The backup a restore is waiting for is never pruned. `DELETE /api/data/restore` cancels. `POST /api/data/backups/open` opens the folder in Explorer. Restore, cancel and opening the folder only work on this PC.

**Start with Windows (Phase 7, `startup.py`):**
- A switch under Settings, Server and access writes the value `StreamHub` under `HKCU\Software\Microsoft\Windows\CurrentVersion\Run` (no admin rights). The command is the project's own `pythonw.exe` (no console window; `python.exe` if there's no `pythonw.exe`), `-m stream_hub --config "<full path of stream-hub.toml>"`, because Windows starts it from another folder. `--config` is a new command-line option. Under `pythonw.exe` logs go only to the log file. Whether the browser opens still follows *Open dashboard on start*.
- The page shows when the entry points at another copy or folder (for example after moving the project) and offers to point it at this one. It can also be turned off in Windows Settings, Apps, Startup.
- `GET /api/startup`, `PUT /api/startup {enabled}` (this PC only). The registry sits behind the `StartupEntry` interface; tests use an in-memory one, and an autouse fixture makes the real registry class refuse to run.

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
    transcription/ worker.py  bridge.py  connector.py  protocol.py  audio.py  clock.py
                   segmenter.py  engine.py  gpu.py  pipeline.py  probe.py  fakes.py
    timeline.py                 # timeline filters, time display, exports
    api/        routes.py  ws.py  settings.py  timeline.py
    automations/ rules.py  engine.py
    startup.py  maintenance.py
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
| **6. YouTube** ✅ built, not yet checked on a real channel | OAuth, broadcast watcher, chat, member and Super Chat events, per-platform live state, quota tracking | Simulcast and single-platform streams both work correctly |
| **7. Polish** | Notifications, tablet layout, automation rules (OBS, Touch Portal, Streamer.bot triggers), retention and backups, start with Windows | Ready for daily use. **Built; tested against fakes, awaiting a check in daily use (see below).** |

**Phase 7 status:** built and covered by tests against fake OBS, Streamer.bot and Touch Portal servers, an in-memory Windows startup entry and temporary data folders. The frontend parts (notifications, tablet layout, rule editor) are type-checked and were looked at in a browser on this PC at desktop and tablet sizes, but have no automated tests. **Not verified yet:** the Run key starting Stream Hub at a real Windows sign-in (and running under `pythonw.exe` without a console); browser notification permission and Windows notifications in a real browser; the chime on a real tablet over the LAN (browsers need a tap first, which the bell provides); automation actions against real OBS, Streamer.bot and Touch Portal (including the new Touch Portal event); restoring a large real database.

**Phase 3 status:** built, and tested with fake audio, a fake VAD and a fake speech engine. Not yet checked with a real microphone and NVIDIA GPU. Optional mic recording and re-transcription were left out.

---

## 18. Setup checklist (for you)

- [ ] Twitch developer app (client ID and secret) with the redirect `http://localhost:3000/auth/twitch/callback`
- [ ] Google Cloud project: YouTube Data API v3 enabled, Desktop OAuth client, consent screen set to **In production**
- [ ] OBS: Tools → WebSocket Server Settings → enable, set a password
- [ ] Streamer.bot: enable the WebSocket server, create the `Hub: Send Chat` action
- [ ] Touch Portal desktop installed; import the generated `.tpp`
- [ ] NVIDIA driver up to date
- [ ] Optional: a virtual audio cable to route processed mic audio to the transcriber
