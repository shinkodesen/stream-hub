"""Runs automation rules when matching events arrive on the bus.

The bus handler only decides which rules match and starts their actions as
background tasks, so a slow OBS or Streamer.bot never holds up the feed. Each
action has a timeout. Cooldowns are per rule and start when the rule fires;
events during a cooldown are skipped. The last ``HISTORY_SIZE`` runs are kept
in memory and sent to the dashboard as ``automation.run`` notices.

Actions reuse the code the REST API and Touch Portal use: ``ObsCommands`` for
OBS, ``HubCommands`` for Streamer.bot actions, chat and markers, and the Touch
Portal connector for its event.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections import deque
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from ..commands import CommandError
from ..models import EventKind, HubEvent, Platform, iso, utcnow
from ..obs_commands import ObsCommandError
from .rules import ACTIONS, AutomationRule, Context, context_for, matches, render, sample_context

if TYPE_CHECKING:
    from ..app import Hub

log = logging.getLogger(__name__)

ACTION_TIMEOUT_SECONDS = 15.0
HISTORY_SIZE = 50
LIVE_PLATFORMS = (Platform.TWITCH, Platform.YOUTUBE, Platform.YOUTUBE_VERTICAL)
MODE_BOOL = {"toggle": None, "on": True, "off": False}
MODE_OUTPUT = {"toggle": "toggle", "on": "start", "off": "stop"}


class AutomationEngine:
    def __init__(self, hub: Hub, clock: Callable[[], float] = time.monotonic) -> None:
        self.hub = hub
        self.clock = clock
        self.history: deque[dict[str, Any]] = deque(maxlen=HISTORY_SIZE)
        self._last_fired: dict[str, float] = {}
        self._tasks: set[asyncio.Task[Any]] = set()
        self._live_known: dict[Platform, bool] = {}

    @property
    def rules(self) -> list[AutomationRule]:
        return self.hub.settings.automations.rules

    async def start(self) -> None:
        # What's live now (restored after a restart), so "went live" fires only on a real change.
        self._live_known = {p: True for p in self.hub.sessions.live}

    async def stop(self) -> None:
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        self._tasks.clear()

    async def idle(self) -> None:
        """Wait for running actions (used by tests)."""
        while self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)

    # ----- matching ---------------------------------------------------------

    async def handle_event(self, event: HubEvent) -> None:
        went: bool | None = None
        if event.kind == EventKind.STREAM_STATE and event.platform in LIVE_PLATFORMS:
            live = bool(event.payload.get("live"))
            if self._live_known.get(event.platform, False) != live:
                went = live
            self._live_known[event.platform] = live
            if went is None:
                return  # a re-confirmation, not a change
        cfg = self.hub.settings.automations
        if not cfg.enabled or not cfg.rules:
            return
        ctx = context_for(event, went)
        if ctx is None:
            return
        now = self.clock()
        for rule in cfg.rules:
            if not matches(rule, ctx):
                continue
            last = self._last_fired.get(rule.id)
            if last is not None and now - last < rule.cooldown_seconds:
                log.debug("Automation %r skipped: cooling down", rule.name)
                continue
            self._last_fired[rule.id] = now
            self._spawn(rule, ctx)

    def _spawn(self, rule: AutomationRule, ctx: Context) -> None:
        task = asyncio.create_task(self.run(rule, ctx), name=f"automation-{rule.id}")
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    # ----- running ----------------------------------------------------------

    async def test(self, rule: AutomationRule) -> dict[str, Any]:
        """Run a rule's action now with made-up details. Ignores the switches and the cooldown."""
        return await self.run(rule, sample_context(rule), test=True)

    async def run(self, rule: AutomationRule, ctx: Context, test: bool = False) -> dict[str, Any]:
        ok, detail = True, ""
        try:
            async with asyncio.timeout(ACTION_TIMEOUT_SECONDS):
                detail = await self._perform(rule, ctx)
        except (ObsCommandError, CommandError) as exc:
            ok, detail = False, exc.message
        except TimeoutError:
            ok, detail = False, f"Didn't finish within {ACTION_TIMEOUT_SECONDS:g} seconds"
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - one broken rule mustn't affect others
            log.exception("Automation %r failed", rule.name)
            ok, detail = False, str(exc) or exc.__class__.__name__
        entry = {
            "rule_id": rule.id, "rule": rule.name, "trigger": ctx.trigger, "action": rule.action,
            "user": ctx.user, "platform": ctx.platform_label, "ts": iso(utcnow()), "ok": ok,
            "detail": detail, "test": test,
        }
        self.history.appendleft(entry)
        (log.info if ok else log.warning)(
            "Automation %r%s: %s%s", rule.name, " (test)" if test else "", "done" if ok else "failed",
            f" ({detail})" if detail else "",
        )
        await self.hub.bus.notify("automation.run", entry)
        return entry

    async def _perform(self, rule: AutomationRule, ctx: Context) -> str:
        obs, commands = self.hub.obs_commands, self.hub.commands
        a = rule.action
        if a == "obs_scene":
            return f'Switched to {(await obs.set_scene(rule.target))["scene"]}'
        if a == "obs_source":
            r = await obs.set_source_visible(rule.target, rule.scene or None, MODE_BOOL[rule.mode])
            return f'{r["source"]} {"shown" if r["visible"] else "hidden"} in {r["scene"]}'
        if a == "obs_mute":
            r = await obs.set_mute(rule.target or None, MODE_BOOL[rule.mode])
            return f'{r["input"]} {"muted" if r["muted"] else "unmuted"}'
        if a == "obs_record":
            r = await obs.record(MODE_OUTPUT[rule.mode])  # type: ignore[arg-type]
            state = "Recording" if r["active"] else "Not recording"
            return state if r["changed"] else f"{state} already"
        if a == "obs_replay":
            await obs.save_replay()
            return "Replay saved"
        if a == "sb_action":
            args = {"source": "automation", "rule": rule.name, "trigger": ctx.trigger, **ctx.fields()}
            r = await commands.run_action(name=rule.target, args=args)
            return f'Ran {r["action"]}'
        if a == "tp_event":
            self.hub.touchportal.fire_automation(rule.name, {"trigger": ctx.trigger, **ctx.fields()})
            return "Touch Portal event fired"
        if a == "marker":
            label = render(rule.message, ctx) or rule.name
            await commands.mark(label, source="automation")
            return f"Marked: {label}"
        if a == "chat":
            if ctx.fake:
                return "Skipped: chat isn't sent for fake events from the dashboard"
            r = await commands.send_chat(render(rule.message, ctx), rule.chat_target)
            return f'Sent to {", ".join(r["platforms"])}'
        raise CommandError(422, f"Unknown action {a!r} (known: {', '.join(ACTIONS)})")
