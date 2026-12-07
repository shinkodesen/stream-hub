"""Automation rules, against fake OBS, Streamer.bot and Touch Portal servers only."""

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError
from test_touchportal import Env, make_env, publish
from test_twitch_eventsub import until

from stream_hub.automations.rules import AutomationRule, Context, context_for, matches, render
from stream_hub.models import EventKind, HubEvent, Platform
from stream_hub.touchportal import entry as tp


def rule(**fields: Any) -> AutomationRule:
    return AutomationRule.model_validate({"name": "Rule", "trigger": "raid", "action": "marker", **fields})


# ----- rules (pure) ------------------------------------------------------------


def test_rule_validation():
    with pytest.raises(ValidationError, match="Name the scene"):
        rule(action="obs_scene")
    with pytest.raises(ValidationError, match="Type the chat message"):
        rule(action="chat", cooldown_seconds=60)
    with pytest.raises(ValidationError, match="cooldown of at least 10"):
        rule(action="chat", message="hi", cooldown_seconds=5)
    with pytest.raises(ValidationError):
        rule(action="obs_stream")  # starting or stopping the stream isn't an action
    with pytest.raises(ValidationError):
        rule(trigger="chat")  # chat is never a trigger
    assert rule(action="chat", message=" hi ", cooldown_seconds=10).message == "hi"
    assert rule().id != rule().id


def test_matching_filters():
    raid = Context("raid", Platform.TWITCH, user="Pal", amount=20)
    assert matches(rule(), raid)
    assert not matches(rule(min_amount=21), raid)
    assert matches(rule(min_amount=20), raid)
    assert not matches(rule(platform="youtube"), raid)
    assert not matches(rule(enabled=False), raid)
    assert not matches(rule(trigger="follow"), raid)
    vertical = Context("superchat", Platform.YOUTUBE_VERTICAL, amount=5)
    assert matches(rule(trigger="superchat", platform="youtube", min_amount=5), vertical)
    hydrate = Context("redemption", Platform.TWITCH, reward="Hydrate")
    assert matches(rule(trigger="redemption", reward="hydrate"), hydrate)
    assert not matches(rule(trigger="redemption", reward="Song"), hydrate)
    assert matches(rule(trigger="redemption"), hydrate)  # no reward named: any reward


def test_context_and_templates():
    event = HubEvent(platform=Platform.YOUTUBE, kind=EventKind.SUPERSTICKER, payload={"amount": 2.5})
    ctx = context_for(event)
    assert ctx is not None and ctx.trigger == "superchat" and ctx.amount == 2.5
    assert render("{platform}: {amount} from {user}! {unknown}", ctx) == "YouTube: 2.5 from ! {unknown}"
    assert context_for(HubEvent(platform=Platform.TWITCH, kind=EventKind.CHAT, payload={"text": "x"})) is None
    live = context_for(HubEvent(platform=Platform.TWITCH, kind=EventKind.STREAM_STATE, payload={"live": True}), True)
    assert live is not None and live.trigger == "went_live"


# ----- engine ------------------------------------------------------------------------


@pytest.fixture
async def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Env]:
    async with make_env(tmp_path, monkeypatch) as e:
        yield e


@pytest.fixture
async def full_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Env]:
    async with make_env(tmp_path, monkeypatch, with_obs=True, with_sb=True) as e:
        await until(lambda: e.hub.obs.is_connected and e.hub.streamerbot.is_connected)
        yield e


async def add_rule(env: Env, **fields: Any) -> dict[str, Any]:
    r = await env.api.post("/api/automations", json={"name": "Rule", **fields})
    assert r.status_code == 200, r.text
    return r.json()["rules"][-1]


async def markers(env: Env) -> list[str]:
    feed = (await env.api.get("/api/feed")).json()
    return [i["payload"]["label"] for i in feed if i["kind"] == "marker"]


async def test_raid_switches_scene_above_threshold(full_env: Env):
    env = full_env
    assert env.obs is not None
    await add_rule(env, trigger="raid", min_amount=10, action="obs_scene", target="game", cooldown_seconds=0)
    await publish(env.hub, EventKind.RAID, "Small", viewers=5)
    await env.hub.automations.idle()
    assert env.obs.program == "Starting" and not env.hub.automations.history

    await publish(env.hub, EventKind.RAID, "Big", viewers=20)
    await env.hub.automations.idle()
    await until(lambda: env.obs.program == "Game")
    [run] = (await env.api.get("/api/automations")).json()["history"]
    assert run["ok"] and run["detail"] == "Switched to Game" and run["user"] == "Big" and not run["test"]


async def test_cooldown_and_switches(env: Env):
    now = [1000.0]
    env.hub.automations.clock = lambda: now[0]
    created = await add_rule(env, trigger="follow", action="marker", message="Follow from {user}", cooldown_seconds=60)
    for name in ("a", "b"):
        await publish(env.hub, EventKind.FOLLOW, name)
    await env.hub.automations.idle()
    assert await markers(env) == ["Follow from a"]  # b was during the cooldown

    now[0] += 61
    await publish(env.hub, EventKind.FOLLOW, "c")
    await env.hub.automations.idle()
    assert await markers(env) == ["Follow from a", "Follow from c"]

    now[0] += 61
    await env.hub.settings.update("automations", {"enabled": False})  # master switch
    await publish(env.hub, EventKind.FOLLOW, "d")
    await env.hub.settings.update("automations", {"enabled": True})
    r = await env.api.put(f"/api/automations/{created['id']}", json={"enabled": False})  # this rule only
    assert r.status_code == 200 and r.json()["rules"][0]["enabled"] is False
    await publish(env.hub, EventKind.FOLLOW, "e")
    await env.hub.automations.idle()
    assert len(await markers(env)) == 2


async def test_went_live_runs_streamerbot_action_once_per_change(full_env: Env):
    env = full_env
    assert env.sb is not None
    await add_rule(env, trigger="went_live", platform="twitch", action="sb_action", target="shoutout",
                   cooldown_seconds=0)
    await publish(env.hub, EventKind.STREAM_STATE, platform=Platform.YOUTUBE, live=True)  # other platform
    await publish(env.hub, EventKind.STREAM_STATE, platform=Platform.TWITCH, live=True)
    await publish(env.hub, EventKind.STREAM_STATE, platform=Platform.TWITCH, live=True)  # re-confirmation
    await env.hub.automations.idle()
    await until(lambda: len(env.sb.did) == 1)
    assert env.sb.did[0]["action"] == {"id": "a-2"}
    assert env.sb.did[0]["args"] == {"source": "automation", "rule": "Rule", "trigger": "went_live", "user": "",
                                     "amount": "", "platform": "Twitch", "reward": ""}
    await publish(env.hub, EventKind.STREAM_STATE, platform=Platform.TWITCH, live=False)
    await publish(env.hub, EventKind.STREAM_STATE, platform=Platform.TWITCH, live=True)
    await env.hub.automations.idle()
    await until(lambda: len(env.sb.did) == 2)


async def test_chat_rule_skips_fake_events(full_env: Env):
    env = full_env
    assert env.sb is not None
    await add_rule(env, trigger="raid", action="chat", message="Welcome raiders from {user}!", chat_target="twitch",
                   cooldown_seconds=10)
    r = await env.api.post("/api/dev/fake-event", json={"kind": "raid"})
    assert r.status_code == 200
    await env.hub.automations.idle()
    [run] = env.hub.automations.history
    assert run["ok"] and run["detail"].startswith("Skipped") and env.sb.did == []

    env.hub.automations._last_fired.clear()  # past the cooldown
    await publish(env.hub, EventKind.RAID, "Pal", viewers=3)
    await env.hub.automations.idle()
    await until(lambda: len(env.sb.did) == 1)
    assert env.sb.did[0]["args"] == {"message": "Welcome raiders from Pal!", "platform": "twitch"}


async def test_no_rules_no_chat(full_env: Env):
    """Out of the box there are no rules, so nothing is ever sent."""
    env = full_env
    assert env.sb is not None
    assert env.hub.settings.automations.rules == []
    for kind in ("raid", "follow", "superchat", "twitch_live"):
        await env.api.post("/api/dev/fake-event", json={"kind": kind})
    await publish(env.hub, EventKind.RAID, "Pal", viewers=50)
    await env.hub.automations.idle()
    assert env.sb.did == [] and not env.hub.automations.history


async def test_touch_portal_event(env: Env):
    await add_rule(env, name="Hype", trigger="gift_subs", min_amount=5, action="tp_event", cooldown_seconds=0)
    await publish(env.hub, EventKind.GIFT_SUBS, "Gifter", count=10)
    await env.hub.automations.idle()
    [run] = env.hub.automations.history
    assert not run["ok"] and run["detail"] == "Touch Portal isn't connected"

    await env.enable()
    await publish(env.hub, EventKind.GIFT_SUBS, "Gifter", count=10)
    await env.hub.automations.idle()
    await until(lambda: bool(env.tp.triggers(tp.E_AUTOMATION)))
    [fired] = env.tp.triggers(tp.E_AUTOMATION)
    assert fired["states"][f"{tp.E_AUTOMATION}.rule"] == "Hype"
    assert fired["states"][f"{tp.E_AUTOMATION}.amount"] == "10"
    assert fired["states"][f"{tp.E_AUTOMATION}.user"] == "Gifter"
    await until(lambda: env.tp.states().get(tp.S_LAST_AUTOMATION) == "Hype")


async def test_test_button_reports_failures(env: Env):
    created = await add_rule(env, trigger="raid", action="obs_replay")
    r = await env.api.post(f"/api/automations/{created['id']}/test")
    assert r.status_code == 200
    assert r.json()["ok"] is False and r.json()["detail"] == "OBS isn't connected" and r.json()["test"]
    marker = await add_rule(env, trigger="redemption", action="marker", message="{user} redeemed {reward}")
    r = await env.api.post(f"/api/automations/{marker['id']}/test")
    assert r.json()["ok"] and await markers(env) == ["TestViewer redeemed Test reward"]
    assert (await env.api.post("/api/automations/nope/test")).status_code == 404


async def test_rule_api_and_settings_export(env: Env):
    r = await env.api.post("/api/automations", json={"name": "", "trigger": "raid", "action": "obs_scene"})
    assert r.status_code == 422 and "name" in r.json()["errors"]
    r = await env.api.post("/api/automations", json={"name": "x", "trigger": "raid", "action": "chat",
                                                     "message": "hi", "cooldown_seconds": 1})
    assert r.status_code == 422 and "cooldown" in r.json()["errors"]["_"]

    created = await add_rule(env, name="Scene", id="chosen", trigger="raid", action="obs_scene", target="Game")
    assert created["id"] != "chosen"
    info = (await env.api.get("/api/automations")).json()
    assert {t["id"] for t in info["triggers"]} >= {"raid", "went_live"} and info["min_chat_cooldown"] == 10
    assert "chat" in {a["id"] for a in info["actions"]}

    r = await env.api.put(f"/api/automations/{created['id']}", json={"target": "Ending", "id": "other"})
    assert r.json()["rules"][0]["target"] == "Ending" and r.json()["rules"][0]["id"] == created["id"]
    assert (await env.api.put(f"/api/automations/{created['id']}", json={"target": ""})).status_code == 422
    assert (await env.api.put("/api/automations/nope", json={})).status_code == 404

    exported = (await env.api.get("/api/settings-export")).json()
    assert exported["sections"]["automations"]["rules"][0]["name"] == "Scene"
    # The settings page lists the section with only its master switch as a plain field.
    section = (await env.api.get("/api/settings/automations")).json()
    assert [f["name"] for f in section["fields"]] == ["enabled"]

    assert (await env.api.delete(f"/api/automations/{created['id']}")).json()["rules"] == []
    assert (await env.api.delete(f"/api/automations/{created['id']}")).status_code == 404
    r = await env.api.post("/api/settings-import", json=exported)
    assert r.status_code == 200 and env.hub.settings.automations.rules[0].name == "Scene"
