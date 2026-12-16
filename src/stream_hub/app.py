"""Application container and FastAPI factory."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from . import __version__
from .access import TOKEN_COOKIE, host_header_allowed, is_loopback, token_valid
from .automations.engine import AutomationEngine
from .bus import EventBus
from .connectors.obs import ObsConnector
from .connectors.streamerbot import StreamerbotConnector
from .connectors.touchportal import TouchPortalConnector
from .deck import Deck
from .commands import HubCommands
from .config import Bootstrap
from .db import Database
from .logging_setup import set_level
from .maintenance import Maintenance
from .models import HubEvent, Platform
from .obs_commands import ObsCommands
from .secret_store import KeyringSecretStore, SecretStore, ensure_lan_token, regenerate_lan_token
from .sessions import SessionManager
from .settings import SettingsService
from . import startup as startup_mod
from .status import StatusRegistry
from .transcription.connector import TranscriptionConnector
from .transcripts import TranscriptFiles
from .twitch import TwitchAuth, TwitchConnector
from .youtube import QuotaTracker, YouTubeAuth, YouTubeConnector

if TYPE_CHECKING:
    import uvicorn

log = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).parent / "static"
TP_VIEWS = frozenset({"chat", "mic", "scenes", "mixer", "obs", "mark", "actions"})  # /tp/<view> pages for Touch Portal web views


class Hub:
    """Owns every service. One instance per app run."""

    def __init__(
        self,
        bootstrap: Bootstrap,
        secrets: SecretStore | None = None,
        db_path: Path | str | None = None,
        http_transport: httpx.AsyncBaseTransport | None = None,
        startup: startup_mod.StartupEntry | None = None,
    ) -> None:
        self.bootstrap = bootstrap
        self.secrets: SecretStore = secrets or KeyringSecretStore()
        self.bus = EventBus()
        self.db = Database(db_path if db_path is not None else bootstrap.db_path)
        self.settings = SettingsService(self.db, self.bus, bootstrap)
        self.status = StatusRegistry(self.bus)
        self.sessions = SessionManager(
            self.db, self.bus, resume_window=lambda: timedelta(minutes=self.settings.server.session_resume_minutes)
        )
        self.maintenance = Maintenance(self.db, self.settings, bootstrap)
        self.transcripts = TranscriptFiles(self.db, self.settings, bootstrap)
        self.startup = startup_mod.StartupManager(startup or startup_mod.default_startup(), bootstrap)
        self.http = httpx.AsyncClient(
            transport=http_transport, timeout=15.0, headers={"User-Agent": f"stream-hub/{__version__}"}
        )
        self.twitch_auth = TwitchAuth(self.secrets, self.settings, bootstrap, self.bus, self.http)
        self.twitch = TwitchConnector(
            self.bus, self.status, self.settings, self.twitch_auth,
            is_live=lambda: Platform.TWITCH in self.sessions.live,
        )
        self.youtube_quota = QuotaTracker(self.db, self.settings, self.bus)
        self.youtube_auth = YouTubeAuth(self.secrets, self.settings, bootstrap, self.bus, self.http, self.youtube_quota)
        self.youtube = YouTubeConnector(
            self.bus, self.status, self.settings, self.youtube_auth, is_live=lambda p: p in self.sessions.live,
        )
        self.streamerbot = StreamerbotConnector(self.bus, self.status, self.settings, self.secrets)
        self.transcription = TranscriptionConnector(
            self.bus, self.status, self.settings, is_live=lambda: bool(self.sessions.live),
        )
        self.obs = ObsConnector(
            self.bus, self.status, self.settings, self.secrets,
            live_since=lambda: min(self.sessions.live.values(), default=None),
        )
        self.obs_commands = ObsCommands(self.obs)  # shared by the REST API and Touch Portal
        self.commands = HubCommands(self)  # chat, Streamer.bot actions and markers, also shared
        self.touchportal = TouchPortalConnector(self)
        self.automations = AutomationEngine(self)
        self.deck = Deck(self)
        self.lan_active = False  # whether this run accepts LAN clients
        self.lan_token: str | None = None
        self.restart_requested = False
        self.server: uvicorn.Server | None = None

    async def start(self) -> None:
        if str(self.db.path) != ":memory:":
            try:
                self.maintenance.apply_pending_restore(Path(self.db.path))
            except Exception as exc:  # noqa: BLE001 - never let a restore stop the app starting
                log.exception("Restoring the database failed")
                self.maintenance.restored = {"name": "", "ok": False, "detail": str(exc)}
        await self.db.open()
        await self.settings.load()
        set_level(self.settings.server.log_level)
        await self.sessions.start()

        self.bus.add_processor(self.sessions.process)
        self.bus.on_event(self._store_event)
        self.bus.on_event(self.transcripts.handle)
        self.bus.on_event(self.touchportal.handle_event)  # after _store_event, so it can count stored events
        self.bus.on_event(self.automations.handle_event)
        self.bus.on_notice("settings.changed", self._on_settings_changed)

        self.lan_active = self.settings.server.lan_dashboard
        if self.lan_active:
            self.lan_token = ensure_lan_token(self.secrets)
        await self.maintenance.start()
        await self.twitch_auth.start()
        await self.twitch.start()
        await self.youtube.start()
        await self.streamerbot.start()
        await self.transcription.start()
        await self.obs.start()
        await self.touchportal.start()
        await self.automations.start()
        log.info("Stream Hub %s started", __version__)

    async def stop(self) -> None:
        await self.automations.stop()
        await self.touchportal.stop()
        await self.obs.stop()
        await self.transcription.stop()
        await self.streamerbot.stop()
        await self.youtube.stop()
        await self.twitch.stop()
        await self.twitch_auth.stop()
        await self.maintenance.stop()
        await self.sessions.stop()
        await self.db.close()
        await self.http.aclose()

    async def _store_event(self, event: HubEvent) -> None:
        await self.db.store_event(event)

    async def _on_settings_changed(self, data: dict[str, Any]) -> None:
        section, changed = data["section"], data["changed"]
        if section == "server":
            if "log_level" in changed:
                set_level(self.settings.server.log_level)
            if "lan_dashboard" in changed and self.settings.server.lan_dashboard:
                ensure_lan_token(self.secrets)  # ready for the restart
        elif section == "data" and "retention_days" in changed:
            await self.maintenance.apply_retention()

    def regenerate_lan_token(self) -> str:
        token = regenerate_lan_token(self.secrets)
        if self.lan_active:
            self.lan_token = token
        return token

    def request_restart(self) -> None:
        self.restart_requested = True
        if self.server is not None:
            self.server.should_exit = True

    async def snapshot(self) -> dict[str, Any]:
        return {
            "version": __version__,
            "feed": await self.db.feed(limit=self.settings.chat.feed_history),
            "status": self.status.snapshot(),
            "live": self.sessions.snapshot(),
            "restart_required": self.settings.restart_required(),
            "wizard_completed": self.settings.wizard.completed,
            "chat_prefs": self.settings.chat.model_dump(),
            "notify_prefs": self.settings.notifications.model_dump(),
            "reply_default": self.settings.streamerbot.default_reply_target,
            "transcribing": self.transcription.processing,
            "youtube": await self.youtube.info(),
            "obs": self.obs.snapshot(),
        }


class OverlayFiles(StaticFiles):
    """Overlay files with `Cache-Control: no-cache`: OBS's browser keeps pages
    cached for a long time, and an edited widget should show up on the next refresh."""

    async def get_response(self, path: str, scope: Any) -> Response:
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache"
        return response


NOT_BUILT_PAGE = """<!doctype html><meta charset="utf-8"><title>Stream Hub</title>
<body style="font-family:system-ui;background:#111;color:#ddd;padding:3rem;max-width:40rem">
<h1>Stream Hub is running</h1>
<p>The dashboard hasn't been built yet. From the project folder run:</p>
<pre style="background:#222;padding:1rem">cd web
npm install
npm run build</pre>
<p>Then reload this page. The API is available at <a style="color:#9cf" href="/api/docs">/api/docs</a>.</p>
</body>"""

LAN_DENIED_PAGE = """<!doctype html><meta charset="utf-8"><title>Stream Hub</title>
<body style="font-family:system-ui;background:#111;color:#ddd;padding:3rem;max-width:40rem">
<h1>Access token needed</h1>
<p>Open the LAN link shown under Settings &rarr; Server and access on your streaming PC.
It includes the access token.</p></body>"""


def create_app(
    bootstrap: Bootstrap,
    secrets: SecretStore | None = None,
    db_path: Path | str | None = None,
    http_transport: httpx.AsyncBaseTransport | None = None,
    startup: startup_mod.StartupEntry | None = None,
) -> FastAPI:
    hub = Hub(bootstrap, secrets=secrets, db_path=db_path, http_transport=http_transport, startup=startup)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        await hub.start()
        try:
            yield
        finally:
            await hub.stop()

    app = FastAPI(
        title="Stream Hub",
        version=__version__,
        lifespan=lifespan,
        docs_url="/api/docs",
        redoc_url=None,
        openapi_url="/api/openapi.json",
    )
    app.state.hub = hub

    @app.middleware("http")
    async def access_guard(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        if not host_header_allowed(request.headers.get("host"), hub.lan_active):
            return PlainTextResponse("Host not allowed", status_code=400)
        client = request.client.host if request.client else None
        if is_loopback(client):
            return await call_next(request)
        if not hub.lan_active:
            return PlainTextResponse("Forbidden", status_code=403)
        query_token = request.query_params.get("token")
        if token_valid(query_token, hub.lan_token):
            response = await call_next(request)
            response.set_cookie(
                TOKEN_COOKIE, query_token or "", httponly=True, samesite="strict", max_age=60 * 60 * 24 * 365
            )
            return response
        if token_valid(request.cookies.get(TOKEN_COOKIE), hub.lan_token):
            return await call_next(request)
        return HTMLResponse(LAN_DENIED_PAGE, status_code=401)

    from .api.auth import router as auth_router
    from .api.automations import router as automations_router
    from .api.chat import router as chat_router
    from .api.deck import router as deck_router
    from .api.obs import router as obs_router
    from .api.routes import router as api_router
    from .api.timeline import router as timeline_router
    from .api.transcription import router as transcription_router
    from .api.touchportal import router as touchportal_router
    from .api.ws import router as ws_router

    app.include_router(api_router)
    app.include_router(auth_router)
    app.include_router(chat_router)
    app.include_router(transcription_router)
    app.include_router(timeline_router)
    app.include_router(obs_router)
    app.include_router(touchportal_router)
    app.include_router(automations_router)
    app.include_router(deck_router)
    app.include_router(ws_router)

    # OBS overlay pages, served as-is (no build step). Mounted before the
    # dashboard's catch-all "/" so it isn't shadowed.
    overlay_dir = bootstrap.overlay_path
    if overlay_dir.is_dir():

        @app.get("/overlay", include_in_schema=False)
        async def overlay_root(request: Request) -> RedirectResponse:
            query = f"?{request.url.query}" if request.url.query else ""
            return RedirectResponse(f"/overlay/{query}")

        app.mount("/overlay", OverlayFiles(directory=overlay_dir, html=True), name="overlay")
    else:
        log.info("No overlay folder at %s; /overlay/ is off", overlay_dir)

    if (STATIC_DIR / "index.html").exists():

        # Touch Portal web view pages (/tp/chat, /tp/mic): the dashboard app,
        # which shows just that view for these paths. Registered before the "/" mount.
        @app.get("/tp/{view}", include_in_schema=False)
        async def touchportal_view(view: str) -> FileResponse:
            if view not in TP_VIEWS:
                raise HTTPException(404, "Unknown Touch Portal view")
            return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-cache"})

        app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="static")
    else:

        @app.get("/", include_in_schema=False)
        async def not_built() -> HTMLResponse:
            return HTMLResponse(NOT_BUILT_PAGE)

    return app
