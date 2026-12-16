# Stream overlay

OBS browser-source overlays fed by Stream Hub. The full plan is in [PLAN.md](PLAN.md).

Stream Hub serves this folder at `http://localhost:3000/overlay/`. There's no build step: edit a file, then refresh the source in OBS.

## Pages (Phase 1)

| Page | Address | What it is |
|---|---|---|
| All-in-one | `http://localhost:3000/overlay/` | One 1920×1080 source with every widget in a layout. Widgets appear here as they are built. Add `?debug=1` to see the boxes. |
| Chat | `http://localhost:3000/overlay/chat/` | Twitch and YouTube chat. Options in the address, e.g. `?max=12&fade=30&layout=stacked&bots=hide` (full list at the top of `chat/chat.js`). In the all-in-one page, prefix with `chat.`: `?chat.max=12`. |
| Debug | `http://localhost:3000/overlay/debug/` | Connection state, live state and every event the overlay receives |
| Test panel | `http://localhost:3000/overlay/test-panel/` | Buttons that send fake events (through Stream Hub, or to `?mock=1` pages) |

Any page works without Stream Hub when opened with `?mock=1`. It then makes its own fake events every few seconds (`&mockEvery=0` turns that off).

## Adding a page to OBS

Add a **Browser Source**, leave "Local file" unticked, and paste the address. Tick **Control audio via OBS** on sources that play sound.

## Where things live

- `core/`: shared code: the Stream Hub connection, mock events, settings from the address, theme (`base.css`).
- One folder per widget (`chat/`, `debug/`), each with a standalone `index.html`.
- `index.html`, `layout.js`, `layouts/`: the all-in-one page and its layouts.
- Stream Hub only sends the overlay audience-facing events: never your voice transcript, markers, connector status or settings (`src/stream_hub/overlay.py`).
- To serve a different folder, add this to `stream-hub.toml` and restart Stream Hub:

  ```toml
  [overlay]
  dir = 'C:\path\to\overlay'
  ```
