"""Load, validate, save and broadcast settings."""

from __future__ import annotations

import logging
from typing import Any, TypeVar, cast

from pydantic import ValidationError

from ..bus import EventBus
from ..config import Bootstrap, save_bootstrap
from ..db import Database
from .models import (
    SECTIONS,
    SECTIONS_BY_ID,
    AccountsSettings,
    AutomationsSettings,
    DeckSettings,
    ChatSettings,
    ObsSettings,
    PlatformsSettings,
    StreamerbotSettings,
    DataSettings,
    NotificationSettings,
    SectionModel,
    SectionSpec,
    ServerSettings,
    TouchPortalSettings,
    TranscriptionSettings,
    WizardState,
    describe_fields,
)

log = logging.getLogger(__name__)

M = TypeVar("M", bound=SectionModel)
EXPORT_VERSION = 1


class SettingsError(Exception):
    """Validation failure. `errors` maps field name (or "_") to a message."""

    def __init__(self, errors: dict[str, str]) -> None:
        super().__init__("; ".join(f"{k}: {v}" for k, v in errors.items()))
        self.errors = errors


def _errors_from(exc: ValidationError) -> dict[str, str]:
    errors: dict[str, str] = {}
    for err in exc.errors():
        key = ".".join(str(p) for p in err["loc"]) or "_"
        errors[key] = err["msg"]
    return errors


class SettingsService:
    def __init__(self, db: Database, bus: EventBus, bootstrap: Bootstrap) -> None:
        self.db = db
        self.bus = bus
        self.bootstrap = bootstrap
        self._values: dict[str, SectionModel] = {}
        self._running: dict[str, SectionModel] = {}  # values in effect since startup

    async def load(self) -> None:
        for spec in SECTIONS:
            if spec.model is None:
                continue
            stored = await self.db.get_setting(spec.id) or {}
            try:
                model = spec.model.model_validate(stored)
            except ValidationError:
                log.warning("Stored settings for %r are invalid; using defaults", spec.id, exc_info=True)
                model = spec.model()
            if spec.id == "server":
                model = model.model_copy(update={"host": self.bootstrap.host, "port": self.bootstrap.port})
            self._values[spec.id] = model
            self._running[spec.id] = model.model_copy()

    # ----- typed accessors --------------------------------------------------

    def get(self, section_id: str) -> SectionModel:
        self._spec(section_id)
        return self._values[section_id]

    def _typed(self, section_id: str, cls: type[M]) -> M:
        return cast(M, self._values[section_id])

    @property
    def server(self) -> ServerSettings:
        return self._typed("server", ServerSettings)

    @property
    def data(self) -> DataSettings:
        return self._typed("data", DataSettings)

    @property
    def accounts(self) -> AccountsSettings:
        return self._typed("accounts", AccountsSettings)

    @property
    def platforms(self) -> PlatformsSettings:
        return self._typed("platforms", PlatformsSettings)

    @property
    def streamerbot(self) -> StreamerbotSettings:
        return self._typed("streamerbot", StreamerbotSettings)

    @property
    def obs(self) -> ObsSettings:
        return self._typed("obs", ObsSettings)

    @property
    def touchportal(self) -> TouchPortalSettings:
        return self._typed("touchportal", TouchPortalSettings)

    @property
    def chat(self) -> ChatSettings:
        return self._typed("chat", ChatSettings)

    @property
    def transcription(self) -> TranscriptionSettings:
        return self._typed("transcription", TranscriptionSettings)

    @property
    def notifications(self) -> NotificationSettings:
        return self._typed("notifications", NotificationSettings)

    @property
    def automations(self) -> AutomationsSettings:
        return self._typed("automations", AutomationsSettings)

    @property
    def deck(self) -> DeckSettings:
        return self._typed("deck", DeckSettings)

    @property
    def wizard(self) -> WizardState:
        return self._typed("wizard", WizardState)

    # ----- queries ----------------------------------------------------------

    def restart_required(self) -> list[str]:
        """Restart-only fields whose saved value differs from what's running."""
        pending: list[str] = []
        for spec in SECTIONS:
            if spec.model is None:
                continue
            current, running = self._values[spec.id], self._running[spec.id]
            for name, field in spec.model.model_fields.items():
                extra = field.json_schema_extra if isinstance(field.json_schema_extra, dict) else {}
                if extra.get("apply") == "restart" and getattr(current, name) != getattr(running, name):
                    pending.append(f"{spec.id}.{name}")
        return pending

    def describe(self) -> list[dict[str, Any]]:
        out = []
        for spec in SECTIONS:
            if spec.hidden:
                continue
            entry: dict[str, Any] = {
                "id": spec.id,
                "title": spec.title,
                "description": spec.description,
                "phase": spec.phase,
                "available": spec.available,
            }
            if spec.model is not None:
                entry["fields"] = describe_fields(spec.model)
                entry["values"] = self._values[spec.id].model_dump(mode="json")
            out.append(entry)
        return out

    def describe_section(self, section_id: str) -> dict[str, Any]:
        spec = self._spec(section_id)
        assert spec.model is not None
        return {
            "id": spec.id,
            "title": spec.title,
            "fields": describe_fields(spec.model),
            "values": self._values[spec.id].model_dump(mode="json"),
            "restart_required": self.restart_required(),
        }

    # ----- updates ----------------------------------------------------------

    async def update(self, section_id: str, changes: dict[str, Any]) -> SectionModel:
        spec = self._spec(section_id)
        new = self._validate(spec, changes)
        current = self._values[section_id]
        assert spec.model is not None
        changed = [n for n in spec.model.model_fields if getattr(new, n) != getattr(current, n)]
        if not changed:
            return current

        await self.db.put_setting(
            section_id, new.model_dump(mode="json", exclude=set(spec.bootstrap_fields))
        )
        if spec.bootstrap_fields & set(changed):
            server = cast(ServerSettings, new)
            self.bootstrap.host = server.host
            self.bootstrap.port = server.port
            save_bootstrap(self.bootstrap)

        self._values[section_id] = new
        log.info("Settings %s updated: %s", section_id, ", ".join(changed))
        await self.bus.notify(
            "settings.changed",
            {
                "section": section_id,
                "changed": changed,
                "values": new.model_dump(mode="json"),
                "restart_required": self.restart_required(),
            },
        )
        return new

    async def reset(self, section_id: str) -> SectionModel:
        spec = self._spec(section_id)
        assert spec.model is not None
        return await self.update(section_id, spec.model().model_dump())

    def export(self) -> dict[str, Any]:
        return {
            "version": EXPORT_VERSION,
            "sections": {
                spec.id: self._values[spec.id].model_dump(mode="json")
                for spec in SECTIONS
                if spec.model is not None and not spec.hidden
            },
        }

    async def import_(self, data: dict[str, Any]) -> list[str]:
        """Validate every section first, then apply. Returns the sections imported."""
        sections = data.get("sections")
        if not isinstance(sections, dict):
            raise SettingsError({"_": "Not a Stream Hub settings export"})

        errors: dict[str, str] = {}
        validated: dict[str, dict[str, Any]] = {}
        for section_id, values in sections.items():
            spec = SECTIONS_BY_ID.get(section_id)
            if spec is None or spec.model is None or spec.hidden:
                errors[section_id] = "Unknown or unavailable section"
                continue
            if not isinstance(values, dict):
                errors[section_id] = "Expected an object"
                continue
            try:
                self._validate(spec, values)
            except SettingsError as exc:
                errors.update({f"{section_id}.{k}": v for k, v in exc.errors.items()})
                continue
            validated[section_id] = values
        if errors:
            raise SettingsError(errors)

        for section_id, values in validated.items():
            await self.update(section_id, values)
        return list(validated)

    # ----- helpers ----------------------------------------------------------

    def _spec(self, section_id: str) -> SectionSpec:
        spec = SECTIONS_BY_ID.get(section_id)
        if spec is None or spec.model is None:
            raise KeyError(section_id)
        return spec

    def _validate(self, spec: SectionSpec, changes: dict[str, Any]) -> SectionModel:
        assert spec.model is not None
        unknown = set(changes) - set(spec.model.model_fields)
        if unknown:
            raise SettingsError({name: "Unknown setting" for name in sorted(unknown)})
        merged = {**self._values[spec.id].model_dump(), **changes}
        try:
            return spec.model.model_validate(merged)
        except ValidationError as exc:
            raise SettingsError(_errors_from(exc)) from exc
