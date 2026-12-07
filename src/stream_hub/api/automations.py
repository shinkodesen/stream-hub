"""Automation rules: list, create, change, delete and test.

Rules live in the ``automations`` settings section; these endpoints edit its
``rules`` list through ``SettingsService``, so validation, ``settings.changed``
notices and settings export work as for any other setting. Same access rules
as the settings endpoints.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, Body, Depends, HTTPException
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from ..automations.rules import AutomationRule, describe
from ..settings import SettingsError
from .routes import get_hub

if TYPE_CHECKING:
    from ..app import Hub

router = APIRouter(prefix="/api/automations", tags=["automations"])


def _errors(exc: ValidationError) -> JSONResponse:
    errors: dict[str, str] = {}
    for err in exc.errors():
        key = ".".join(str(p) for p in err["loc"]) or "_"
        errors[key] = err["msg"].removeprefix("Value error, ")
    return JSONResponse({"errors": errors}, status_code=422)


def _state(hub: Hub) -> dict[str, Any]:
    cfg = hub.settings.automations
    return {
        "enabled": cfg.enabled,
        "rules": [r.model_dump(mode="json") for r in cfg.rules],
        "history": list(hub.automations.history),
        **describe(),
    }


async def _save(hub: Hub, rules: list[AutomationRule]) -> Any:
    try:
        await hub.settings.update("automations", {"rules": [r.model_dump() for r in rules]})
    except SettingsError as exc:
        return JSONResponse({"errors": exc.errors}, status_code=422)
    return _state(hub)


def _find(hub: Hub, rule_id: str) -> AutomationRule:
    rule = next((r for r in hub.settings.automations.rules if r.id == rule_id), None)
    if rule is None:
        raise HTTPException(404, "Unknown rule")
    return rule


@router.get("")
async def list_rules(hub: Hub = Depends(get_hub)) -> dict[str, Any]:
    return _state(hub)


@router.post("")
async def create_rule(body: dict[str, Any] = Body(...), hub: Hub = Depends(get_hub)) -> Any:
    body.pop("id", None)  # new rules get a fresh id
    try:
        rule = AutomationRule.model_validate(body)
    except ValidationError as exc:
        return _errors(exc)
    return await _save(hub, [*hub.settings.automations.rules, rule])


@router.put("/{rule_id}")
async def update_rule(rule_id: str, body: dict[str, Any] = Body(...), hub: Hub = Depends(get_hub)) -> Any:
    current = _find(hub, rule_id)
    try:
        rule = AutomationRule.model_validate({**current.model_dump(), **body, "id": rule_id})
    except ValidationError as exc:
        return _errors(exc)
    return await _save(hub, [rule if r.id == rule_id else r for r in hub.settings.automations.rules])


@router.delete("/{rule_id}")
async def delete_rule(rule_id: str, hub: Hub = Depends(get_hub)) -> Any:
    _find(hub, rule_id)
    return await _save(hub, [r for r in hub.settings.automations.rules if r.id != rule_id])


@router.post("/{rule_id}/test")
async def test_rule(rule_id: str, hub: Hub = Depends(get_hub)) -> dict[str, Any]:
    """Run the rule's action once now, with made-up details (TestViewer). Ignores cooldown and switches."""
    return await hub.automations.test(_find(hub, rule_id))
