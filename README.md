# Stream Hub

A locally hosted streaming companion app that runs on your streaming PC. It combines Twitch and YouTube chat and events into one personal feed, controls OBS, works with Touch Portal, sends outgoing chat through Streamer.bot, and keeps a timestamped transcript of your voice alongside chat.

> **Status:** Phase 2 (Twitch + Streamer.bot) built: Twitch sign-in, live chat and events in the feed, and replies through Streamer.bot. It's tested against fake Twitch and Streamer.bot servers; trying it live needs your own Twitch app and Streamer.bot action (below). Phase 4 (OBS) is built too: a dashboard OBS card with scene buttons, mic mute and meter, stream, recording and replay controls, and dropped-frame, lag and CPU warnings. It's tested against a fake obs-websocket server and hasn't been checked against a real OBS yet. Phase 5 (Touch Portal) is built: a downloadable plugin with deck actions (scenes, sources, mic, stream, recording, replay, chat, Streamer.bot actions, timestamps), live states and events. It's tested against a fake Touch Portal server and hasn't been checked against the real Touch Portal yet. See [PLAN.md](PLAN.md) for the full design and build phases.

## Features (planned)

- **Unified chat feed:** Twitch and YouTube chat in one view, with follows, subs, gift subs, cheers, raids, redemptions, memberships and Super Chats shown inline. Only you see it; nothing appears on stream.
- **Voice transcript:** live transcription of your mic on your NVIDIA GPU (faster-whisper), saved with exact timestamps and shown alongside chat and events. Each session's transcript is also saved as a text file. A session timeline lets you search and export (JSON, Markdown, CSV).
- **Outgoing chat through Streamer.bot:** replies are sent as your bot account through a Streamer.bot action.
- **OBS control:** scenes, sources, mute, stream and record, replay buffer, and stats warnings through obs-websocket v5.
- **Touch Portal plugin:** actions, live states and events for your tablet deck.
- **Simulcast-aware:** detects whether Twitch and YouTube are each live, so it works with Aitum multistreaming or single-platform streams.
- **Restart-safe sessions:** if Stream Hub restarts mid-stream, it picks the same session back up once the platforms confirm they're still live.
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
- A **Google Cloud project** with the YouTube Data API v3 enabled and a Desktop OAuth client. Set the consent screen to **In production** so refresh tokens don't expire after 7 days.
- A **Streamer.bot action** named `Hub: Send Chat` (setup steps are under Settings, Streamer.bot)
- **OBS WebSocket server** turned on with a password (OBS: Tools, WebSocket Server Settings). Save the password under Settings, OBS.
- Optional: the **Stream Hub plugin for Touch Portal**. Download `StreamHub.tpp` from Settings, Touch Portal, import it in Touch Portal (Settings, Import plug-in), then turn on Connect to Touch Portal. The plugin has no program of its own: Stream Hub connects to Touch Portal by itself whenever both are running.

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
- `uv run stream-hub --no-browser` starts without opening the browser.

### Development

```powershell
uv run pytest
```

```powershell
cd web; npm run dev
```

`npm run dev` serves the UI with hot reload on http://localhost:5173 and proxies the API to a hub running on port 3000.

Environment overrides for testing against mock servers: `STREAM_HUB_TWITCH_AUTH_URL`, `STREAM_HUB_TWITCH_API_URL`, `STREAM_HUB_TWITCH_EVENTSUB_URL` (for example the Twitch CLI mock) `STREAM_HUB_STREAMERBOT_URL`, `STREAM_HUB_OBS_URL` and `STREAM_HUB_TOUCHPORTAL_ADDR` (`host:port`).

OBS controls are also available over REST for Touch Portal's HTTP action, for example `POST /api/obs/scene` with `{"scene": "Game"}` or `POST /api/obs/mute` with no body to toggle the mic. Chat, Streamer.bot actions and timestamps work the same way: `POST /api/chat/send` with `{"message": "brb"}`, `POST /api/streamerbot/action` with `{"action": "Shoutout"}`, and `POST /api/markers` with `{"label": "Big play"}`. The full list is in [PLAN.md](PLAN.md#10-obs-obs-websocket-v5), [PLAN.md §11](PLAN.md#11-touch-portal) and at `/api/docs`.

## Roadmap

1. ~~Foundation: server, event bus, database, settings, dashboard shell~~ ✅
2. ~~Twitch + Streamer.bot: sign-in, chat and events, replies as your bot~~ ✅ (awaiting a live check)
3. Transcription and session timeline
4. ~~OBS: scenes, sources, mic mute and meter, stream and recording, stats warnings~~ ✅ (awaiting a check against real OBS)
5. ~~Touch Portal: plugin with actions, states and events~~ ✅ (awaiting a check against real Touch Portal)
6. YouTube
7. Polish

Details for each phase are in [PLAN.md](PLAN.md#17-build-phases).
