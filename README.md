# Stream Hub

A locally hosted streaming companion app that runs on your streaming PC. It combines Twitch and YouTube chat and events into one personal feed, controls OBS, works with Touch Portal, sends outgoing chat through Streamer.bot, and keeps a timestamped transcript of your voice alongside chat.

> **Status:** All seven phases are built: Twitch and YouTube chat and events in the feed, replies through Streamer.bot, your voice transcribed on your GPU with a searchable session timeline, an OBS card on the dashboard, a Touch Portal plugin for your tablet deck, and the Phase 7 polish (notifications, a tablet layout, automation rules, backup restore and Start with Windows). They're tested against fakes only (fake Twitch, Google, YouTube, Streamer.bot, OBS and Touch Portal servers, fake audio and a fake speech engine, an in-memory Windows startup entry) and haven't been checked live yet: that needs your own Twitch and Google apps, the Streamer.bot action, OBS, Touch Portal, a real microphone and GPU, and a real Windows sign-in (below). See [PLAN.md](PLAN.md) for the full design and build phases.

## Features

- **Unified chat feed:** Twitch and YouTube chat in one view, with follows, subs, gift subs, cheers, raids, redemptions, memberships and Super Chats shown inline. Only you see it; nothing appears on stream.
- **Voice transcript:** live transcription of your mic on your NVIDIA GPU (faster-whisper), saved with exact timestamps and shown alongside chat and events. Each session's transcript is also saved as a text file. A session timeline lets you search and export (JSON, Markdown, CSV).
- **Outgoing chat through Streamer.bot:** replies are sent as your bot account through a Streamer.bot action.
- **OBS control:** scenes, sources, mute, stream and record, replay buffer, and stats warnings through obs-websocket v5.
- **Touch Portal plugin:** actions, live states and events for your tablet deck.
- **Simulcast-aware:** detects whether Twitch and YouTube are each live, so it works with Aitum multistreaming or single-platform streams.
- **Restart-safe sessions:** if Stream Hub restarts mid-stream, it picks the same session back up once the platforms confirm they're still live.
- **Notifications:** a chime and Windows notifications for the events you pick (raids, subs, gifts, Super Chats…), turned on per device with the bell at the top. Only you get them; nothing goes on stream.
- **Tablet layout:** bigger buttons for touch screens, on by default when you open the dashboard from your tablet over the LAN (the tablet button at the top switches it).
- **Automation rules:** "when a raid of 10+ comes in, switch to my raid scene", "when Twitch goes live, run a Streamer.bot action", "when someone gifts 5 subs, fire a Touch Portal event". Rules have filters, a cooldown and an on/off switch, and can be tested from Settings, Automations. No rule sends chat unless you make one that does.
- **Backups:** automatic daily or weekly database backups, restore from Settings, Data (applied at the next restart; the old database is kept), and retention by age.
- **Start with Windows:** one switch under Settings, Server and access.
- **Settings page:** OAuth connect buttons, connection tests, a transcription on/off switch, and every other option, so you don't edit config files by hand.

## Architecture at a glance

```
Twitch (EventSub) ─┐
YouTube (Live API) ─┤
OBS (websocket) ◄──►├─ Event bus ─► SQLite ─► Dashboard / Timeline / Settings (React)
Touch Portal (TCP) ◄►┤
Streamer.bot (ws) ◄─►┤
Transcriber (GPU) ──┘   (separate process)
```

- **Backend:** Python 3.11+, FastAPI, asyncio, managed with `uv`
- **Frontend:** React + Vite, built to static files served by the backend
- **Storage:** SQLite for data, Windows Credential Manager for secrets
- **Network:** listens only on `127.0.0.1:3000` by default; LAN access is opt-in

## Requirements

- Windows 10/11
- Python 3.11+ and [uv](https://docs.astral.sh/uv/)
- Node.js (only to build the frontend)
- NVIDIA GPU with an up-to-date driver (for transcription; falls back to CPU)
- OBS Studio 28+ with WebSocket server enabled
- Streamer.bot with WebSocket server enabled
- Touch Portal desktop (optional)

## Accounts you'll need to set up

- A **Twitch developer app** with the redirect URI `http://localhost:3000/auth/twitch/callback`
- A **Google Cloud project** with the YouTube Data API v3 enabled and a Desktop OAuth client. Set the consent screen to **In production** so refresh tokens don't expire after 7 days. Step-by-step instructions are under Settings, Accounts.

### YouTube quota

YouTube gives each Google Cloud project 10,000 quota units a day, reset at midnight Pacific time. Stream Hub counts what it uses and shows it under Settings, Platforms.

- **Not live:** one broadcast check a minute, about 60 units an hour. Chat isn't read.
- **Live:** about 1,820 units an hour for one broadcast at the default chat setting (chat at most every 10 seconds), so about 5 hours a day. A vertical broadcast's chat doubles that. Raise "check chat at most every" to stretch it.
- Past the warning level (80% by default) chat is checked half as often. At the budget Stream Hub stops calling YouTube until the reset.

### Vertical broadcasts (Aitum Vertical)

Stream Hub follows every active broadcast on your channel. It treats one as vertical, and tags its chat "YouTube (vertical)", when the broadcast title or the stream key's name in YouTube Studio contains a keyword from Settings, Platforms (`vertical` or `shorts` by default). The simplest setup is naming the stream key Aitum Vertical uses "Vertical".
- A **Streamer.bot action** named `Hub: Send Chat` (setup steps are under Settings, Streamer.bot)
- **OBS WebSocket server** turned on with a password (OBS: Tools, WebSocket Server Settings). Save the password under Settings, OBS.
- Optional: the **Stream Hub plugin for Touch Portal**. Download `StreamHub.tpp` from Settings, Touch Portal, import it in Touch Portal (Settings, Import plug-in), then turn on Connect to Touch Portal. The plugin has no program of its own: Stream Hub connects to Touch Portal by itself whenever both are running. If you imported it before Phase 7, import it again to get the *Automation rule fired* event.

## Getting started

Install [uv](https://docs.astral.sh/uv/) (`pip install uv` works) and Node.js, then from the project folder:

```powershell
cd web
npm install
npm run build
cd ..
uv run stream-hub
```

The dashboard opens at http://localhost:3000. On first run the setup wizard walks you through connecting each service. Use the **Fake events** panel on the dashboard to try the feed without going live.

- **Data** (database, logs, backups, transcript text files) is stored in `%LOCALAPPDATA%\StreamHub` by default.
- **Bootstrap config** (`stream-hub.toml`) is created in the folder you run from. It holds only the bind address, port and data folder; everything else is on the settings page.
- **Secrets** go in Windows Credential Manager under `stream-hub`.
- `uv run stream-hub --no-browser` starts without opening the browser. `--config PATH` uses a `stream-hub.toml` elsewhere (Start with Windows uses this).
- **Start with Windows:** Settings, Server and access, Start with Windows. It adds a `StreamHub` entry to your user's startup list (the `HKCU\...\Run` registry key, no admin needed) that runs this project's Python without a console window. If you move the project folder, open that page again and click "Point it at this one". Turn it off there or in Windows Settings, Apps, Startup.
- **Restoring a backup:** Settings, Data, Backups, Restore, then Restart now. Everything (chat, events, transcripts, sessions and settings) goes back to that backup; the database from before is kept as `backupsefore-restore.db`.

### Voice transcription (optional)

Transcription needs a few large extra packages (faster-whisper and NVIDIA's CUDA libraries, over 1 GB), so they aren't installed by default. To add them:

```powershell
uv sync --extra transcription
```

Then turn it on under **Settings, Transcription** (or in the setup wizard), pick your microphone and press **Check GPU**. The speech model (about 1.6 GB for Large v3 Turbo) downloads the first time transcription starts. Without an NVIDIA GPU it falls back to the smaller `small.en` model on the CPU, which is less accurate.

For the cleanest transcript, pick your processed mic (after noise suppression), for example through a virtual audio cable or OBS's monitor output.

### Development

```powershell
uv run pytest
```

```powershell
cd web; npm run dev
```

`npm run dev` serves the UI with hot reload on http://localhost:5173 and proxies the API to a hub running on port 3000.

Environment overrides for testing against mock servers: `STREAM_HUB_TWITCH_AUTH_URL`, `STREAM_HUB_TWITCH_API_URL`, `STREAM_HUB_TWITCH_EVENTSUB_URL` (for example the Twitch CLI mock), `STREAM_HUB_STREAMERBOT_URL`, `STREAM_HUB_GOOGLE_AUTH_URL`, `STREAM_HUB_GOOGLE_TOKEN_URL`, `STREAM_HUB_YOUTUBE_API_URL`, `STREAM_HUB_OBS_URL` and `STREAM_HUB_TOUCHPORTAL_ADDR` (`host:port`).

Automation rules are also available over REST: `GET/POST /api/automations`, `PUT/DELETE /api/automations/{id}` and `POST /api/automations/{id}/test` (see [PLAN.md §12a](PLAN.md#12a-automation-rules-phase-7)).

OBS controls are also available over REST for Touch Portal's HTTP action, for example `POST /api/obs/scene` with `{"scene": "Game"}` or `POST /api/obs/mute` with no body to toggle the mic. Chat, Streamer.bot actions and timestamps work the same way: `POST /api/chat/send` with `{"message": "brb"}`, `POST /api/streamerbot/action` with `{"action": "Shoutout"}`, and `POST /api/markers` with `{"label": "Big play"}`. The full list is in [PLAN.md](PLAN.md#10-obs-obs-websocket-v5), [PLAN.md §11](PLAN.md#11-touch-portal) and at `/api/docs`.

## Roadmap

1. ~~Foundation: server, event bus, database, settings, dashboard shell~~ ✅
2. ~~Twitch + Streamer.bot: sign-in, chat and events, replies as your bot~~ ✅ (awaiting a live check)
3. ~~Transcription and session timeline~~ ✅ (awaiting a check with a real mic and GPU)
4. ~~OBS: scenes, sources, mic mute and meter, stream and recording, stats warnings~~ ✅ (awaiting a check against real OBS)
5. ~~Touch Portal: plugin with actions, states and events~~ ✅ (awaiting a check against real Touch Portal)
6. ~~YouTube: sign-in, broadcasts (including vertical), chat, memberships, Super Chats, quota~~ ✅ (awaiting a live check)
7. ~~Polish: notifications, tablet layout, automation rules, backup restore, Start with Windows~~ ✅ (awaiting a check in daily use: a real Windows sign-in, browser notifications, and rules against real OBS, Streamer.bot and Touch Portal)

Details for each phase are in [PLAN.md](PLAN.md#17-build-phases).
