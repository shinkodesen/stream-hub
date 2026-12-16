# Stream Overlay: Plan

A standard streamer overlay kit for OBS, fed and hosted by **Stream Hub**. It lives in the stream-hub repo under `overlay/` and is served at `http://localhost:3000/overlay/`. It can be used two ways, built from the same widget code:

- **All-in-one overlay**: one 1920×1080 Browser Source with chat, alerts, goals, ticker and the rest already laid out. Add one source and you're done.
- **Standalone widgets**: each widget as its own Browser Source, to place in any scene (for example your own starting soon / BRB screens).

Stream Hub already reads Twitch and YouTube, turns their events into one standard format, tracks live state and sessions, and has Touch Portal, automations and a Streamer.bot link. The overlay builds on that instead of repeating it. Stream Hub's own plan lists browser-source overlays and on-stream alerts as non-goals, so this project fills that gap. Streamer.bot remains a **fallback source** for when the hub isn't running.

## 1. Goals

- **Chat box**: live chat with badges, emotes and name colors. Deleted messages, timeouts and bans remove themselves.
- **Full-page alert system**: follows, subs, resubs, gift subs, cheers/bits, raids, redeems, YouTube memberships and Super Chats. Alerts wait in a queue and play one at a time over the whole 1920×1080 canvas.
- **And more**: goal bars, a recent-events ticker, "latest" labels, timer widgets (countdown, count-up, uptime, clock), a stat widget and a shoutout card.
- **An all-in-one overlay page** with a ready-made layout that you can rearrange and switch parts on or off. See 4.0.
- **Every widget also stands alone**, so you can drop it into any scene, including your own starting soon / BRB / ending scenes. See 2.2.
- **Controlled from the tools you already use**: the Stream Hub dashboard, Touch Portal, automation rules and chat commands.
- Plain HTML, CSS and JS with **no build step**. You can edit it in any text editor.
- A **mock mode**, so every widget can be built and tested without going live or running anything else.

## 2. Architecture

```
   Twitch (EventSub)      YouTube (Data API)
           │                     │
           ▼                     ▼
 ┌──────────────────── Stream Hub (127.0.0.1:3000) ─────────────────────┐
 │ connectors → event bus (HubEvent) → SQLite (sessions, events, state)  │
 │                                                                       │
 │ NEW  overlay state    goals, timers, counters, TTS on/off, alerts     │
 │                       paused, layouts (saved in the hub's settings)   │
 │ NEW  chat commands    !timer !tts !so !alerts !setgoal !<counter>     │
 │ NEW  /overlay/*       serves the overlay files (static)               │
 │ NEW  /ws/overlay      read-only feed: snapshot + public events +      │
 │                       overlay control messages                        │
 │ NEW  /api/overlay/*   control: test alert, pause/skip, timers, ...    │
 │                                                                       │
 │ existing: dashboard /ws, Touch Portal, automations, Streamer.bot link  │
 └───────────────┬───────────────────────────────────────────────────────┘
                 │ http://localhost:3000/overlay/...   ws://localhost:3000/ws/overlay
                 ▼
 ┌──────────── overlay core/ (shared) ────────────────┐
 │ source-hub.js   connect to /ws/overlay (default)    │
 │ source-sb.js    Streamer.bot fallback (ws :8080)    │
 │ events.js       Streamer.bot payloads → HubEvent    │
 │ config.js       URL params + defaults               │
 │ mock.js         fake event generator                │
 │ widgets         chat, alerts, goals, ticker,        │
 │                 timer, stat, shoutout               │
 │                 (each one: mount(el, options))      │
 └─────────────────────────────────────────────────────┘
        │
        ├── index.html           ALL-IN-ONE at /overlay/ (1920×1080): one connection, many widgets in a layout
        │
        │   …or each widget on its own:
        ├── chat/index.html      (e.g. 450×800)
        ├── alerts/index.html    (1920×1080)
        ├── goals/index.html     (e.g. 600×80)
        ├── ticker/index.html    (e.g. 1920×50)
        ├── timer/index.html     (countdown / count-up / uptime / clock, any size)
        ├── stat/index.html      (single live number or label, any size)
        └── shoutout/index.html  (e.g. 800×300)
```

### 2.1 Why the hub serves the overlay

- **The hub accepts no other way.** Its WebSocket guard (`access.py`, `origin_allowed`) rejects pages opened as `file:///`, because they send the origin `null`. That is correct, since it stops random local files from reading your feed. Pages served by the hub itself are same-origin and pass.
- **Local-file limits go away**: data files can be loaded, the layout helper can save layouts, and a two-PC setup works (with the hub's LAN token).
- **One YouTube reader.** The hub already polls YouTube chat under its own quota. The overlay adds no second poller.

**The overlay feed is separate from the dashboard's `/ws`.** The dashboard feed carries your voice transcript, markers, connector status and settings. `/ws/overlay` sends only what is safe to put on stream (see 5.2).

### 2.2 Widget rules (apply to every widget, standalone or in the all-in-one page)

The overlay is a **toolbox of widgets**, not a scene. Each widget should work when dropped into any scene, next to your own graphics:

1. **Transparent background.** Only the widget's own content is drawn.
2. **No fixed size.** The widget fills whatever size you give the Browser Source and scales to fit it. The sizes in this plan are only suggestions.
3. **No dependence on other widgets.** Each page connects itself and gets the current state from the hub's snapshot when it starts. Adding it to a new scene, or refreshing it, shows the right values at once.
4. **Many copies, each with its own settings.** Everything is set in the page address, so the same widget can appear several times with different looks and settings, for example a big countdown on your starting soon scene and a small one in a corner.
5. **Named copies.** An optional `?id=` parameter lets commands target one copy (`!timer brb 5m` only changes the timer whose `id=brb`). Copies with no `id` respond to commands sent to everyone.
6. **Style overrides in the address.** Common options on every widget: `font`, `size`, `color`, `align`, `shadow`, `bg` (optional background color, transparent by default). Anything deeper is done with OBS's "Custom CSS" box on the source.
7. **Audio stays local to the source.** A widget that makes sound (alerts, a timer that ends with a horn) plays it through its own source, so you control it in the OBS mixer per scene.

### 2.3 Shared code, plain scripts

Each widget is written once, as a script that registers a `mount(element, options, source)` function. A standalone page like `chat/index.html` mounts one widget filling the page. The all-in-one page mounts many widgets into positioned boxes and shares one connection between them.

Widgets use ordinary `<script>` tags that register on one global object (`window.SBO.widgets.chat = { mount }`), not JavaScript modules. The overlay is served by the hub, but the same files must also open as `file:///` for the Streamer.bot fallback, and Chromium blocks modules there.

### 2.4 Event format: the hub's `HubEvent`

Widgets handle exactly the hub's event shape, so hub events pass straight through:

```js
{ id, ts, platform: 'twitch'|'youtube'|'youtube-vertical', kind,
  user: { id, login, display_name, platform, badges, color, is_bot },
  payload: { ... } }
```

| `kind` | `payload` (from the hub's `models.py`) | Overlay use |
|---|---|---|
| `chat` | `text`, `fragments` (text, emote with image URL, mention) | Chat box, emote extras |
| `chat_notice` | Twitch notices (watch streaks, announcements) | Chat box (optional) |
| `chat_delete` / `chat_clear` | **New, see 5.4** | Chat box removals |
| `follow` | — | Alert, latest, goals |
| `subscribe` / `resub` | `tier`, `gifted`, `months`, `streak`, `message` | Alert, latest, goals |
| `gift_subs` | `count`, `tier`, `recipients` | One combined alert |
| `cheer` | `bits`, `message` | Alert by tier, TTS |
| `raid` | `viewers` (user is the raider) | Alert, auto shoutout |
| `redemption` | `reward`, `cost`, `input` | Alert for chosen rewards |
| `member` / `member_milestone` | `level` / `months`, `message` | Alert |
| `gift_members` | `count` | One combined alert |
| `superchat` / `supersticker` | `amount`, `currency`, `display`, `message` / `sticker` | Alert by tier, TTS, chat highlight |

- Messages from a vertical YouTube broadcast (`youtube-vertical`) are shown by default and can be filtered out per widget (`?platforms=twitch,youtube`).
- **Fallback:** `events.js` converts Streamer.bot payloads (`Twitch.ChatMessage`, `Twitch.Follow`, `YouTube.SuperChat`, …) into this same shape. Exact Streamer.bot event names get checked against the installed version when the fallback is built.

### 2.5 Choosing the source

| Address | Source | Notes |
|---|---|---|
| `http://localhost:3000/overlay/chat/` | Stream Hub (default) | Everything works |
| `file:///C:/Users/loco/projects/stream-hub/overlay/chat/index.html?source=streamerbot` | Streamer.bot `ws://127.0.0.1:8080` | Fallback for when the hub is off. Chat and alerts only, no hub controls, goals or session stats |
| any page with `?mock=1` | Mock generator | No connection at all |

A widget that loses its connection shows nothing on stream (no error boxes) and keeps retrying with backoff. With `?debug=1` it shows its connection state.

## 3. Folder layout

```
stream-hub/overlay/            served at http://localhost:3000/overlay/
├── PLAN.md
├── README.md                  setup guide (OBS sources, hub settings)
├── index.html                 ALL-IN-ONE page (/overlay/)
├── layout.js                  places widgets from a layout
├── layouts/                   default.js and your own layouts
├── core/
│   ├── source-hub.js          /ws/overlay client, snapshot, reconnect
│   ├── source-sb.js           Streamer.bot fallback client
│   ├── streamerbot-client.js  local copy of @streamerbot/client (fallback only)
│   ├── events.js              Streamer.bot → HubEvent
│   ├── config.js
│   ├── mock.js
│   └── base.css               fonts, colors, CSS variables (the theme)
├── chat/        index.html (standalone wrapper), chat.js (the widget), chat.css
├── alerts/      index.html, alerts.js, alerts.css, alerts.config.js,
│                assets/sounds/ (train horns), assets/media/ (gifs/webm)
├── goals/       ...
├── ticker/      ...
├── timer/       ...
├── stat/        ...
├── shoutout/    ...
├── test-panel/  buttons that fire fake events at every widget (mock mode)
└── debug/       connection state and a raw event log
```

Hub-side code goes under `src/stream_hub/`, following the hub's existing layout (section 5). The overlay folder isn't Python and isn't part of the Vite build. The hub serves it as-is.

## 4. Components

### 4.0 All-in-one overlay (`index.html`, at `/overlay/`)
One 1920×1080 Browser Source that puts the widgets in a standard layout on a transparent page, so it sits over your game or camera.

**Default layout** (`layouts/default.js`):

```
┌──────────────────────────────────────────────────────────────┐
│ [goal bar]                                      [stat: uptime]│
│                                                               │
│                                                   ┌─────────┐ │
│                                                   │  chat   │ │
│              (full-page alerts play over          │         │ │
│               everything, centred)                │         │ │
│                                                   │         │ │
│ [shoutout card slides in here]                    └─────────┘ │
│ ═══════════ recent-events ticker ════════════════════════════ │
└──────────────────────────────────────────────────────────────┘
```

- **Layouts are files.** A layout lists each widget with its position and size (as percentages of the canvas, so it also works at other resolutions) and its options. For example `{ widget: 'chat', x: 74, y: 15, w: 24, h: 60, options: { max: 20 } }`. Choose one with `?layout=mine`. There can be several layouts, such as one for gameplay and one for "just chatting".
- **Switch parts on or off from the address**: `?hide=ticker,goals` or `?only=chat,alerts`. Options for one widget can be given with a prefix, for example `?chat.max=15&alerts.volume=0.5`.
- **Layering**: alerts are always on top, then the shoutout card, then everything else.
- **One connection, one audio source.** All widgets on the page share a single connection. Horns and TTS all come through this one source in the OBS mixer.
- **Avoid doubles.** If you also add a standalone alerts source in the same scene, hide alerts here (`?hide=alerts`) or both would play. The README will point this out.
- **Layout helper (Phase 6)**: `?edit=1` outlines every box and lets you drag and resize them in a normal browser, then **saves the layout through the hub** (`PUT /api/overlay/layouts/{name}`). Layouts saved this way live in the hub's database and appear next to the file-based ones.

### 4.1 Chat box
- Twitch and YouTube chat in one combined feed, each message marked with a small platform icon.
- Renders name colors, badges and emotes from the hub's `fragments` (Twitch and BetterTTV emotes already arrive with image URLs). YouTube messages get member badges. Super Chats are highlighted in chat as well as raising an alert.
- **Removals**: deleted messages, timeouts, bans and chat clears remove the matching messages (needs 5.4).
- Options: maximum messages shown, fade-out after N seconds, hide `!commands`, hide or dim bots (`user.is_bot`, using the hub's bot list), extra ignored users, font size, and layout (stacked or side-by-side).
- Escapes all HTML to block injection. Long words wrap.
- Channel-point "highlight my message" gets an accent edge, and cheers a purple one. Twitch's chat events have no first-time-chatter flag, so that highlight isn't possible from EventSub.
- **YouTube delay:** the hub checks YouTube chat at most every 10 s by default, to save quota. On stream, YouTube messages arrive in small bursts. Lowering the hub's *check chat at most every* setting reduces this but costs more quota (see the hub's §6 quota numbers).

### 4.2 Full-page alert system
- Events: every alert kind in the table in 2.4, plus custom alerts sent from the hub (dashboard button, automation rule, Touch Portal).
- **Only live events trigger alerts.** The snapshot a page receives on connect never plays alerts, so a refresh or reconnect replays nothing. Alerts are also de-duplicated by event `id`.
- **Sounds**: your train horns. `alerts.config.js` maps each kind and tier to a file in `assets/sounds/`, with a volume per kind. For example, a short honk for follows and the long horn for big cheers, raids and Super Chats.
- **Queue**: one alert at a time, with a configurable gap. `gift_subs` and `gift_members` arrive from the hub as one event, so a gift bomb is one alert.
- **Templates per kind**: a media file (webm/gif/png), a sound, a headline template (`{user} just subscribed!`), the user's message, and a duration.
- **Tiers by amount**: for example, cheers of 1–99, 100–999 and 1000+ get different media and sounds. Super Chats use YouTube's own tier, since amounts come in different currencies.
- Full-screen layout with enter and exit animations in CSS (`@keyframes`).
- **TTS (on/off)**: reads the user's message out after the horn (sub, cheer and Super Chat messages).
  - **Off by default.** The on/off switch lives in the hub's overlay state, so it survives restarts and every alerts source follows it. Turn it on or off with `!tts on|off` (mods and broadcaster), the dashboard's Overlay card, or Touch Portal. `?tts=0` forces it off for one source.
  - Engine: the browser's `speechSynthesis` (built in, nothing to install), with voice, rate and volume in config.
  - Safeguards: a minimum amount before a message is read (for example ≥100 bits or any Super Chat), a maximum length, links removed, and a blocklist of words.
- **Controls** (dashboard, Touch Portal, `!alerts`): pause or resume the queue, skip the current alert, replay the last one, send a test alert of any kind.

### 4.3 Goal bars
- Follower, sub, bit, member or Super Chat goals with an animated fill, "x / y" text and a label.
- Goals (label, target, current count, which events count, Twitch, YouTube or both) are kept in the hub's overlay state. The hub raises the count as matching events arrive. Overlays read it from the snapshot and get updates live. Values survive restarts.
- Set with `!setgoal subs 50`, the dashboard, or Touch Portal.

### 4.4 Recent-events ticker and "latest" labels
- A scrolling bar: latest follower, latest sub, top cheer, last raid, latest Super Chat.
- Also usable as small single-line labels (`?mode=latest&kind=follow`).
- Values come from the hub's database (the same data that feeds the Touch Portal "last follower" states), so they're correct right after a restart.

### 4.5 Timer widget
One widget with several modes, meant for your own starting soon / BRB / ending scenes or anywhere else.

| Mode | Example address | Shows |
|---|---|---|
| Countdown (length) | `timer/?mode=countdown&from=5m&id=start` | 05:00 → 00:00 |
| Countdown (to a time) | `timer/?mode=countdown&to=19:30` | Time left until 7:30 pm local time |
| Count-up | `timer/?mode=countup&id=brb` | Time since it was started (for example "away for 03:12") |
| Stream uptime | `timer/?mode=uptime&platform=twitch` | Time since going live, from the hub's live state (`twitch_started_at` / `youtube_started_at`, or the session start). Correct after a refresh or a hub restart |
| Clock | `timer/?mode=clock&format=h:mm a` | Current local time |

- **Text around the number**: `prefix` / `suffix` (for example `prefix=Starting in `), and an `endText` shown when a countdown finishes (for example "Starting now!").
- **Formats**: `mm:ss`, `h:mm:ss`, or automatic (hours appear only when needed).
- **Control**: `!timer <id> 5m`, `!timer <id> +1m`, `!timer <id> pause|resume|reset`, the dashboard, Touch Portal, or an automation rule.
- **Survives refreshes**: a named timer's end time is stored in the hub's overlay state, so switching scenes or refreshing the source doesn't reset it.
- **When a countdown ends** (optional): play a horn and/or hide itself. The hub also emits a `timer_done` notice that automation rules can use, for example to switch to your main scene.

### 4.6 Stat widget
A single live value with a label, for placing anywhere.

- `stat/?show=` `latest-follower`, `latest-sub`, `latest-cheer`, `latest-raid`, `latest-superchat`, `session-follows`, `session-subs`, `session-members`, `live` (Twitch, YouTube or both), `counter&name=deaths`.
- Session values come from the hub's open session (the same numbers as the Touch Portal states) and reset when the stream ends.
- **Counters** are named numbers in the hub's overlay state. You make new ones in the dashboard, and each can get a chat command (`!deaths +1`) without new code.
- Total follower, sub and viewer counts are a later extra. They need Helix and YouTube calls the hub doesn't make yet.
- The value animates when it changes (a pop or count-up), which can be turned off.
- Twitch and YouTube values can be shown separately or added together (`platform=twitch|youtube|both`).

### 4.7 Shoutout card
- Triggered by `!so @user`, a dashboard or Touch Portal button, or automatically on a raid (an automation rule: *raid → show shoutout*).
- The hub looks up the user's avatar, last game and stream title through Helix with its existing Twitch login (no new scopes), then sends a `shoutout` control message.
- The card slides in for N seconds. Optionally the hub also sends the chat shoutout text through Streamer.bot's `Hub: Send Chat`. Playing a clip is a later extra.

### 4.8 Optional extras (later)
- An emote wall or rain (emotes from chat fall across the screen).
- A "now playing" song widget.
- Hype train and poll/prediction bars (needs new EventSub subscriptions in the hub).
- Total follower, sub and viewer counts.
- Sound commands and a stream credits roll at the end (the hub already has the session's events).

## 5. Stream Hub changes

All in the stream-hub repo, following its existing patterns (connector interface, settings sections, `HubCommands`, tests against fakes).

### 5.1 Serve the overlay
- Mount the overlay folder at `/overlay/` with `StaticFiles`, **before** the `/` catch-all that serves the dashboard (`app.py`).
- The folder defaults to the repo's `overlay/` folder. Another folder can be set in `stream-hub.toml` (`[overlay] dir = '…'`, read at start, like the port). It isn't on the settings page, because changing the mount needs a restart anyway. *(Built in Phase 1.)*
- Overlay files are sent with `Cache-Control: no-cache`, so OBS picks up edited files on the next source refresh. `/overlay` without a slash redirects to `/overlay/` and keeps the query. *(Built in Phase 1.)*
- Same access rules as the rest of the hub: open on this PC, LAN only with LAN access on and the token.

### 5.2 `/ws/overlay` (read-only)
- Same authorization as `/ws` (`_authorized`): loopback, or the LAN token.
- **On connect**, a `hello` with:
  - live state per platform and start times (for uptime)
  - the open session's counts (follows, subs, members)
  - latest follower, sub, cheer, raider and Super Chat
  - overlay state: goals, timers, counters, TTS on/off, alerts paused
  - Twitch badge images (see 5.4)
- **After that**, three message types:
  - `event`: only the kinds in 2.4. **Never** `transcript`, `marker`, `system`, `obs`, settings or connector status.
  - `overlay`: control messages such as `alert.test`, `alerts.pause`, `alerts.skip`, `tts`, `timer`, `goal`, `counter`, `shoutout` and `layout`, each optionally aimed at a widget `id`.
  - `stats`: updated latest values and session counts.
- A filter function decides what is public, with tests proving transcripts and markers never pass.

### 5.3 Overlay state and controls
- A new **`overlay` settings section** (pydantic model, stored like every other section) holds goals, named timers (end time or start time, paused remainder), counters, TTS on/off, alerts paused and saved layouts. Changes publish an `overlay` notice to `/ws/overlay`.
- **`OverlayCommands`**, shared by REST, Touch Portal, automations and chat commands, like `ObsCommands`:
  - `GET /api/overlay` returns the state.
  - `POST /api/overlay/alert` sends a test or custom alert (`kind`, `user`, `amount`, `message`).
  - `POST /api/overlay/alerts` takes `pause`, `resume`, `skip` or `replay`.
  - `POST /api/overlay/tts` takes `on`, `off` or `toggle`.
  - `POST /api/overlay/timer` takes `id`, and `set`, `add`, `pause`, `resume` or `reset`.
  - `POST /api/overlay/goal` and `POST /api/overlay/counter` change goals and counters.
  - `POST /api/overlay/shoutout` takes `user`.
  - `GET` and `PUT /api/overlay/layouts/{name}` read and save layouts.
- **Dashboard**: an **Overlay card** with test-alert buttons, pause/skip/replay, TTS switch, running timers, counters and goals. Plus a **Settings, Overlay** section: folder, chat commands (each on or off, who may use them), TTS limits and goal definitions.
- **Touch Portal** (plugin version 3):
  - Actions: test alert, pause/resume/skip alerts, TTS on/off/toggle, start/add/pause a timer, counter +1/−1, show shoutout.
  - States: *Alerts paused*, *TTS*, *Timer &lt;id&gt; remaining*, *Counter &lt;name&gt;*.
- **Automation rule actions** (new): show custom alert, start timer, change counter, show shoutout. Also a new trigger: *timer finished*.

### 5.4 Event additions the overlay needs
- **Chat removals:**
  - Twitch: subscribe to `channel.chat.message_delete`, `channel.chat.clear` and `channel.chat.clear_user_messages` (covers timeouts and bans). They need `user:read:chat`, which the hub already asks for; check this against Twitch's docs when building.
  - YouTube: stop skipping `messageDeletedEvent` and `userBannedEvent`.
  - Both map to new kinds `chat_delete` (`message_id`) and `chat_clear` (`user_id`, or everyone). They're live-only (not stored). The dashboard feed strikes the messages through ("removed by a moderator") rather than hiding them, so the streamer still sees what was removed.
- **Twitch badge images:** the hub currently keeps only each badge's `set_id` (`eventsub.py`), which drops the version (for example the sub-badge month tier). It needs to keep `set_id/id` too, in a new field so the dashboard isn't affected. It then fetches the global and channel badge sets from Helix once (and on reconnect) and gives the overlay a lookup from badge and version to image URL.
- **Chat commands:** a command handler on the bus reads `chat` events from Twitch and YouTube. It checks permissions from badges (broadcaster/owner, moderator), applies a per-command cooldown, and calls `OverlayCommands`. Optional confirmation replies go through Streamer.bot's `Hub: Send Chat`, never directly. Commands never trigger from the bot's own messages.

### 5.5 Hub plan updates
- Remove "OBS browser-source overlays" and "on-stream alerts, alert sounds or animations" from the hub's non-goals. "A captions overlay" stays a non-goal: the transcript never goes on stream.
- Add an overlay phase (8) to the hub's build table that points to this plan.

## 6. OBS setup

1. Stream Hub running (it already starts with Windows), with Twitch and YouTube connected.
2. Add the all-in-one page or any widget as a **Browser Source** (URL, not "Local file"), for example `http://localhost:3000/overlay/?layout=default` or `http://localhost:3000/overlay/timer/?mode=countdown&from=5m&id=start`.
3. Tick **"Control audio via OBS"** on any source that plays sound (alerts, all-in-one), so horns and TTS show in the OBS mixer.
4. Leave "Shutdown source when not visible" **off** for alerts and chat, so nothing is missed while hidden.
5. **Fallback** (hub off): turn on Streamer.bot's WebSocket Server (127.0.0.1:8080) with Twitch and YouTube connected, and point the source at `file:///C:/Users/loco/projects/stream-hub/overlay/alerts/index.html?source=streamerbot` (Browser Source with "Local file" **off**, so the settings in the address are kept).

## 7. Build order (phases)

Each phase has a hub side (stream-hub repo, with tests against fakes as usual) and an overlay side.

| Phase | Work | Done when |
|---|---|---|
| 1. Pipe ✅ built | Hub: `/overlay/` static mount, `/ws/overlay` with the public filter and `hello` snapshot. Overlay: `core/` (hub source, config, mock, widget registry), debug page, test panel, empty all-in-one page that reads layouts | An OBS source at `/overlay/debug/` logs the hub dashboard's fake events live, and tests prove transcripts, markers and status never reach `/ws/overlay` |
| 2. Chat | Hub: chat removal events, Twitch badge images. Overlay: chat widget | Real Twitch and YouTube chat shows correctly in OBS, standalone and in the all-in-one page, and deleted, timed-out and banned messages disappear |
| 3. Alerts | Hub: overlay settings section, `OverlayCommands` (alerts, TTS), REST, dashboard Overlay card. Overlay: queue, templates, tiers, horns, animation, TTS | Each alert kind plays from the dashboard test buttons and from the Twitch CLI mock, a gift bomb is one alert, a refresh replays nothing, and TTS follows the switch |
| 4. Goals, ticker, stat | Hub: goals and counters, latest values and session counts in the snapshot and `stats`. Overlay: goal bar, ticker, latest labels, stat widget | Values update live and are correct right after an OBS refresh and a hub restart |
| 5. Timers, shoutout, commands, Touch Portal, automations | Hub: timers, shoutout lookup, chat command handler, Touch Portal plugin v3, new automation actions and trigger. Overlay: timer and shoutout widgets | Timers in your own starting soon / BRB scenes survive scene switches and refreshes. `!timer`, `!tts`, `!so` and `!deaths` work from Twitch and YouTube chat. Touch Portal buttons and an automation rule (raid → shoutout) work |
| 6. Fallback and polish | Overlay: Streamer.bot source and payload conversion, shared theme, finished default layout, layout helper saving through the hub, README. Hub: plan updates (5.5) | A fresh setup works by following only the README, the all-in-one page looks right over gameplay, and chat and alerts work from Streamer.bot with the hub off |
| 7. Extras | Pick from 4.8 | — |

**Phase 1 status:** built on the branch `overlay-phase-1`.
- **Hub**: `overlay.py` (public filter, `hello` snapshot with per-platform live start times), `/ws/overlay` in `api/ws.py`, the `/overlay/` mount in `app.py`, and `[overlay] dir` in `config.py`. The config file may now carry a byte-order mark. `tests/test_overlay.py` checks:
  - private kinds and notices are dropped, and a new event kind stays private until it is listed
  - `hello` has no events
  - `null` (file) and cross-site origins are refused
  - the folder setting round-trips
- **Overlay**: `core/` (`sbo.js`, `config.js`, `source-hub.js`, `mock.js`, `source.js`, `base.css`), `debug/`, `test-panel/`, and the all-in-one `index.html` + `layout.js` + `layouts/default.js`.
- **Checked in a browser** against a separate test hub (port 3017, in-memory secrets, no outside connections):
  - fake events reach the debug page and a voice segment does not
  - going live shows uptime
  - mock mode and the test panel's mock buttons work
  - `?only=`, `?debug=1` boxes and a missing layout behave correctly
  - after the hub restarts the page reconnects and replays nothing
- **Not checked yet**: a real OBS browser source, and real Twitch or YouTube events.

Each widget is added to the all-in-one default layout in the phase it is built. Every phase is also checked against the rules in 2.2: the widget is placed at an odd size in a scene of your own, with two copies using different settings, and inside the all-in-one page.

## 8. Testing approach

- **Overlay alone**: mock mode (`?mock=1`) on every widget, and the test panel, which drives all open widgets at once.
- **Through the hub**: the dashboard's existing fake-event button sends events through the real pipeline (bus → `/ws/overlay` → widgets). The Twitch CLI mock EventSub server (`twitch event trigger …`) sends real-shaped Twitch events. Remember it defaults to port 8080, like Streamer.bot.
- **Hub tests** (pytest, against fakes, as the hub already does): the public filter, overlay state and commands, chat command permissions and cooldowns, the chat removal mappings, and that `hello` never triggers alerts.
- **Edge cases**:
  - very long messages and names, emote-only messages, RTL text
  - 50 gift subs at once
  - the hub restarting mid-stream (widgets must reconnect and get the snapshot)
  - OBS refreshing a source mid-alert
  - a YouTube chat burst after the polling gap
- **Not to be claimed until checked live**: real Twitch removal events, real YouTube deletions and bans, and OBS audio routing of horns and TTS.

## 9. Decisions

| Topic | Decision |
|---|---|
| Source | **Stream Hub** feeds and serves the overlay. Streamer.bot is the fallback when the hub is off. |
| Platforms | **Twitch and YouTube** (vertical YouTube included, filterable). No Kick. |
| Alert sounds | **Train horns** (your existing sounds). They go in `alerts/assets/sounds/`, and each kind and tier points to a file by name. Volume can be set overall and per kind. |
| Hosting | **Served by Stream Hub** at `http://localhost:3000/overlay/`. `file:///` only for the Streamer.bot fallback. |
| TTS | **Optional, off by default**, switched in the hub's overlay state (chat, dashboard, Touch Portal). See 4.2. |
| Chat commands | Handled by **Stream Hub**. Replies (optional) go through Streamer.bot. |
| Look / theme | Still open. Placeholder theme through CSS variables in `core/base.css`, easy to change later. |
| Code location | **In the stream-hub repo**: overlay files in `overlay/`, hub changes in `src/stream_hub/`. The hub's *Overlay folder* setting defaults to `overlay/` and can point elsewhere. |

**Phase 2 status:** built on the branch `overlay-phase-2`.
- **Hub**:
  - Twitch subscribes to `channel.chat.message_delete`, `channel.chat.clear_user_messages` and `channel.chat.clear` (v1, `user:read:chat`, already granted). They map to `chat_delete` (`message_id` is the hub id of the chat message, `twitch-chat-…`) and `chat_clear` (`user_id`, or none for the whole chat).
  - YouTube maps `messageDeletedEvent` to `chat_delete` (`youtube-…`) and `userBannedEvent` to `chat_clear` (with `ban` and `seconds`).
  - Chat users carry `badge_ids` (`subscriber/12`) next to `badges`, and channel-point highlighted messages carry `highlighted`.
  - `twitch/badges.py` loads the global and channel badge images from Helix every 6 hours (channel badges win), keeping the old images if Helix fails. The overlay `hello` includes them, and changes arrive as a `badges` message.
  - Fakes: "Delete last chat message", "Time out last chatter" and "Clear Twitch chat".
  - Tests for all of the above; 313 pass.
- **Dashboard**: removals strike the message through, live only (a reload shows it normally again).
- **Overlay**: `chat/` (standalone page + widget), in the all-in-one page. Options: `max`, `fade`, `hideCommands`, `bots` (show/dim/hide), `ignore`, `platforms`, `layout` (inline/stacked), `rows` (boxed/plain), `badges`, `icons`, `notices`, `superchats`. Badges without an image (YouTube, or before Twitch images load) show as small coloured letters. The mock and test panel gained removals, a long message and a highlighted message.
- **Checked in a browser** against the test hub: fake chat, emotes, replies, bot, Super Chat and notice render; delete removes one message, a timeout removes that user's messages, a Twitch clear leaves YouTube chat; `max`, `fade`, `stacked` and `hideCommands` work; badge images replace labels; the narrow all-in-one chat box wraps the Super Chat amount; the dashboard strikes deleted messages through.
- **Not checked yet**: real Twitch and YouTube chat (real badge images, real deletions) and OBS itself. These need the real hub restarted on this branch.
