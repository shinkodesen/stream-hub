# Stream Hub

A locally hosted streaming companion app that runs on your streaming PC. It combines Twitch and YouTube chat and events into one personal feed, controls OBS, works with Touch Portal, sends outgoing chat through Streamer.bot, and keeps a timestamped transcript of your voice alongside chat.

> **Status:** planning. No code yet. See [PLAN.md](PLAN.md) for the full design and build phases.

## Features (planned)

- **Unified chat feed:** Twitch and YouTube chat in one view, with follows, subs, gift subs, cheers, raids, redemptions, memberships and Super Chats shown inline. Only you see it; nothing appears on stream.
- **Voice transcript:** live transcription of your mic on your NVIDIA GPU (faster-whisper), saved with exact timestamps and shown alongside chat and events. A session timeline lets you search and export (JSON, Markdown, CSV).
- **Outgoing chat through Streamer.bot:** replies are sent as your bot account through a Streamer.bot action.
- **OBS control:** scenes, sources, mute, stream and record, replay buffer, and stats warnings through obs-websocket v5.
- **Touch Portal plugin:** actions, live states and events for your tablet deck.
- **Simulcast-aware:** detects whether Twitch and YouTube are each live, so it works with Aitum multistreaming or single-platform streams.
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
- A **Streamer.bot action** named `Hub: Send Chat` (setup steps will be in the app)

## Getting started

*Coming in Phase 1.* The intended workflow:

```powershell
uv sync
uv run stream-hub
```

Then open http://localhost:3000. The first-run wizard walks you through connecting each service.

## Roadmap

1. Foundation: server, event bus, database, settings, dashboard shell
2. Twitch + Streamer.bot
3. OBS
4. Touch Portal
5. YouTube
6. Transcription and session timeline
7. Polish

Details for each phase are in [PLAN.md](PLAN.md#17-build-phases).
