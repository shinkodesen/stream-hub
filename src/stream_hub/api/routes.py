"""REST API for the dashboard, settings page and (later) Touch Portal's HTTP actions."""

from __future__ import annotations

import os
import sys
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from .. import __version__
from ..access import is_loopback, lan_urls
from ..fake import FAKE_KINDS, make_fake
from ..logging_setup import tail
from ..maintenance import RestoreError
from ..secret_store import KNOWN_SECRETS, secret_status
from ..settings import SettingsError
from ..startup import StartupError

if TYPE_CHECKING:
    from ..app import Hub

router = APIRouter(prefix="/api")


def get_hub(request: Request) -> Hub:
    return request.app.state.hub  # type: ignore[no-any-return]


def require_local(request: Request) -> None:
    if not is_loopback(request.client.host if request.client else None):
        raise HTTPException(403, "Only available on the streaming PC")


def _settings_error(exc: SettingsError) -> JSONResponse:
    return JSONResponse({"errors": exc.errors}, status_code=422)


# ----- general ---------------------------------------------------------------


@router.get("/health")
async def health() -> dict[str, Any]:
    return {"ok": True, "version": __version__}


@router.get("/snapshot")
async def snapshot(hub: Hub = Depends(get_hub)) -> dict[str, Any]:
    return await hub.snapshot()


@router.get("/feed")
async def feed(
    limit: int = Query(200, ge=1, le=2000),
    session_id: int | None = None,
    hub: Hub = Depends(get_hub),
) -> list[dict[str, Any]]:
    return await hub.db.feed(limit=limit, session_id=session_id)


@router.get("/sessions")
async def sessions(limit: int = Query(50, ge=1, le=500), hub: Hub = Depends(get_hub)) -> list[dict[str, Any]]:
    return await hub.db.list_sessions(limit)


@router.post("/sessions/{session_id}/transcript-file")
async def write_transcript_file(session_id: int, hub: Hub = Depends(get_hub)) -> dict[str, Any]:
    try:
        path = await hub.transcripts.write_session(session_id)
    except KeyError:
        raise HTTPException(404, "Unknown session") from None
    return {"path": str(path), "name": path.name}


@router.get("/transcripts")
async def transcripts_info(hub: Hub = Depends(get_hub)) -> dict[str, Any]:
    return {
        "enabled": hub.settings.transcription.save_text_files,
        "folder": str(hub.transcripts.folder()),
    }


@router.post("/transcripts/open", dependencies=[Depends(require_local)])
async def open_transcripts(hub: Hub = Depends(get_hub)) -> dict[str, Any]:
    folder = hub.transcripts.folder()
    folder.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        os.startfile(folder)  # noqa: S606 - opens Explorer on the local machine
        return {"ok": True}
    return {"ok": False, "path": str(folder)}


@router.post("/restart", dependencies=[Depends(require_local)])
async def restart(hub: Hub = Depends(get_hub)) -> dict[str, Any]:
    hub.request_restart()
    return {"ok": True}


# ----- start with Windows ------------------------------------------------------


@router.get("/startup")
async def startup_info(hub: Hub = Depends(get_hub)) -> dict[str, Any]:
    return hub.startup.info()


@router.put("/startup", dependencies=[Depends(require_local)])
async def set_startup(enabled: bool = Body(..., embed=True), hub: Hub = Depends(get_hub)) -> dict[str, Any]:
    """Add Stream Hub to (or remove it from) the programs Windows starts when you sign in."""
    if enabled and not hub.startup.entry.supported:
        raise HTTPException(409, "Starting with the computer is only available on Windows")
    try:
        return hub.startup.set_enabled(enabled)
    except StartupError as exc:
        raise HTTPException(500, str(exc)) from None


# ----- settings --------------------------------------------------------------


@router.get("/settings")
async def list_settings(hub: Hub = Depends(get_hub)) -> dict[str, Any]:
    return {"sections": hub.settings.describe(), "restart_required": hub.settings.restart_required()}


@router.get("/settings-export")
async def export_settings(hub: Hub = Depends(get_hub)) -> JSONResponse:
    return JSONResponse(
        hub.settings.export(),
        headers={"Content-Disposition": 'attachment; filename="stream-hub-settings.json"'},
    )


@router.post("/settings-import")
async def import_settings(data: dict[str, Any] = Body(...), hub: Hub = Depends(get_hub)) -> Any:
    try:
        imported = await hub.settings.import_(data)
    except SettingsError as exc:
        return _settings_error(exc)
    return {"imported": imported, "restart_required": hub.settings.restart_required()}


@router.get("/settings/{section_id}")
async def get_section(section_id: str, hub: Hub = Depends(get_hub)) -> dict[str, Any]:
    try:
        return hub.settings.describe_section(section_id)
    except KeyError:
        raise HTTPException(404, "Unknown settings section") from None


@router.put("/settings/{section_id}")
async def update_section(
    section_id: str, changes: dict[str, Any] = Body(...), hub: Hub = Depends(get_hub)
) -> Any:
    try:
        await hub.settings.update(section_id, changes)
    except KeyError:
        raise HTTPException(404, "Unknown settings section") from None
    except SettingsError as exc:
        return _settings_error(exc)
    return hub.settings.describe_section(section_id)


@router.post("/settings/{section_id}/reset")
async def reset_section(section_id: str, hub: Hub = Depends(get_hub)) -> Any:
    try:
        await hub.settings.reset(section_id)
    except KeyError:
        raise HTTPException(404, "Unknown settings section") from None
    return hub.settings.describe_section(section_id)


# ----- secrets (write-only) --------------------------------------------------


@router.get("/secrets")
async def list_secrets(hub: Hub = Depends(get_hub)) -> dict[str, Any]:
    return secret_status(hub.secrets)


@router.put("/secrets/{name}", dependencies=[Depends(require_local)])
async def set_secret(name: str, value: str = Body(..., embed=True), hub: Hub = Depends(get_hub)) -> dict[str, Any]:
    if name not in KNOWN_SECRETS:
        raise HTTPException(404, "Unknown secret")
    if not value:
        raise HTTPException(422, "Value can't be empty")
    hub.secrets.set(name, value)
    if name == "lan_token" and hub.lan_active:
        hub.lan_token = value
    await hub.bus.notify("secret.changed", {"name": name})
    return secret_status(hub.secrets)


@router.delete("/secrets/{name}", dependencies=[Depends(require_local)])
async def delete_secret(name: str, hub: Hub = Depends(get_hub)) -> dict[str, Any]:
    if name not in KNOWN_SECRETS:
        raise HTTPException(404, "Unknown secret")
    hub.secrets.delete(name)
    await hub.bus.notify("secret.changed", {"name": name})
    return secret_status(hub.secrets)


# ----- LAN access ------------------------------------------------------------


@router.get("/lan")
async def lan_info(request: Request, hub: Hub = Depends(get_hub)) -> dict[str, Any]:
    local = is_loopback(request.client.host if request.client else None)
    token = hub.secrets.get("lan_token") if local else None
    urls = lan_urls(hub.bootstrap.port)
    return {
        "enabled": hub.settings.server.lan_dashboard,
        "active": hub.lan_active,
        "urls": urls,
        "links": [f"{u}/?token={token}" for u in urls] if token else [],
        "token_set": hub.secrets.get("lan_token") is not None,
    }


@router.post("/lan/regenerate", dependencies=[Depends(require_local)])
async def lan_regenerate(hub: Hub = Depends(get_hub)) -> dict[str, Any]:
    hub.regenerate_lan_token()
    return {"ok": True}


# ----- data ------------------------------------------------------------------


@router.get("/data")
async def data_info(hub: Hub = Depends(get_hub)) -> dict[str, Any]:
    db_path = hub.bootstrap.db_path
    size = 0
    for suffix in ("", "-wal", "-shm"):
        p = db_path.with_name(db_path.name + suffix)
        if p.exists():
            size += p.stat().st_size
    return {
        "db_path": str(db_path),
        "db_size": size,
        "data_dir": str(hub.bootstrap.data_dir),
        "backup_dir": str(hub.maintenance.backup_dir),
        "backups": hub.maintenance.list_backups(),
        "pending_restore": hub.maintenance.pending_restore(),
        "restored": hub.maintenance.restored,
    }


@router.post("/data/backup")
async def backup_now(hub: Hub = Depends(get_hub)) -> dict[str, Any]:
    path = await hub.maintenance.backup_now()
    return {"name": path.name, "backups": hub.maintenance.list_backups()}


@router.post("/data/backups/open", dependencies=[Depends(require_local)])
async def open_backups(hub: Hub = Depends(get_hub)) -> dict[str, Any]:
    folder = hub.maintenance.backup_dir
    folder.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        os.startfile(folder)  # noqa: S606 - opens Explorer on the local machine
        return {"ok": True}
    return {"ok": False, "path": str(folder)}


@router.post("/data/restore", dependencies=[Depends(require_local)])
async def restore_backup(name: str = Body(..., embed=True), hub: Hub = Depends(get_hub)) -> dict[str, Any]:
    """Replace the database with a backup at the next start (Restart now applies it)."""
    try:
        pending = await hub.maintenance.request_restore(name)
    except RestoreError as exc:
        raise HTTPException(422, str(exc)) from None
    return {"pending_restore": pending}


@router.delete("/data/restore", dependencies=[Depends(require_local)])
async def cancel_restore(hub: Hub = Depends(get_hub)) -> dict[str, Any]:
    hub.maintenance.cancel_restore()
    return {"pending_restore": None}


@router.post("/data/purge")
async def purge_now(hub: Hub = Depends(get_hub)) -> dict[str, Any]:
    counts = await hub.maintenance.apply_retention()
    return {"removed": counts or {}}


# ----- logs ------------------------------------------------------------------


@router.get("/logs")
async def logs(lines: int = Query(200, ge=1, le=2000), hub: Hub = Depends(get_hub)) -> dict[str, Any]:
    return {"lines": tail(hub.bootstrap.log_dir, lines)}


@router.post("/logs/open", dependencies=[Depends(require_local)])
async def open_logs(hub: Hub = Depends(get_hub)) -> dict[str, Any]:
    folder = hub.bootstrap.log_dir
    folder.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        os.startfile(folder)  # noqa: S606 - opens Explorer on the local machine
        return {"ok": True}
    return {"ok": False, "path": str(folder)}


# ----- dev tools ---------------------------------------------------------------


@router.get("/dev/fake-kinds")
async def fake_kinds() -> list[dict[str, str]]:
    return [{"kind": k, "label": label} for k, (label, _) in FAKE_KINDS.items()]


@router.post("/dev/fake-event")
async def fake_event(kind: str = Body(..., embed=True), hub: Hub = Depends(get_hub)) -> dict[str, Any]:
    if kind not in FAKE_KINDS:
        raise HTTPException(404, "Unknown fake event kind")
    event = make_fake(kind)
    event.payload["fake"] = True  # automation rules never send chat for these
    await hub.bus.publish(event)
    return event.model_dump(mode="json")
