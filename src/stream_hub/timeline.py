"""Session timeline: filtering, time display and exports (JSON, Markdown, CSV).

Items have the feed's shape ({id, ts, platform, kind, user, payload}).
Times can be shown as the local wall-clock time or as an offset into the
Twitch or YouTube VOD (from when that platform went live this session).
"""

from __future__ import annotations

import csv
import io
import json
from collections.abc import Iterable
from datetime import datetime
from typing import Any, Literal

from .models import parse_iso

TimeDisplay = Literal["wall_clock", "twitch_vod", "youtube_vod"]
ExportFormat = Literal["json", "markdown", "csv"]
CATEGORIES = ("chat", "events", "voice")

PLATFORM_LABELS = {
    "twitch": "Twitch", "youtube": "YouTube", "youtube-vertical": "YouTube (vertical)", "obs": "OBS", "hub": "Hub",
}
TIME_LABELS = {"wall_clock": "Wall clock (local time)", "twitch_vod": "Twitch VOD offset",
               "youtube_vod": "YouTube VOD offset"}
VOD_COLUMNS = {"twitch_vod": "twitch_started_at", "youtube_vod": "youtube_started_at"}
EXTENSIONS = {"json": "json", "markdown": "md", "csv": "csv"}
MEDIA_TYPES = {"json": "application/json", "markdown": "text/markdown; charset=utf-8",
               "csv": "text/csv; charset=utf-8"}


def category(kind: str) -> str:
    if kind == "chat":
        return "chat"
    if kind == "transcript":
        return "voice"
    return "events"


def _tier(tier: Any) -> str:
    t = str(tier or "1000")
    if t == "prime":
        return "Prime"
    try:
        n = int(t) // 1000
    except ValueError:
        return "Tier 1"
    return f"Tier {n}" if n >= 1 else "Tier 1"


def _plural(n: Any, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def describe_event(kind: str, platform: str, p: dict[str, Any]) -> str:
    """Same wording as the dashboard (web/src/format.ts)."""
    match kind:
        case "follow":
            return "followed"
        case "subscribe":
            return f"subscribed ({_tier(p.get('tier'))})"
        case "resub":
            return f"resubscribed ({_tier(p.get('tier'))}) · {p.get('months', '?')} months"
        case "gift_subs":
            return f"gifted {p.get('count')} {_tier(p.get('tier'))} sub{'' if p.get('count') == 1 else 's'}"
        case "cheer":
            return f"cheered {p.get('bits')} bits"
        case "raid":
            return f"raided with {_plural(p.get('viewers'), 'viewer')}"
        case "redemption":
            cost = f" ({p['cost']})" if p.get("cost") else ""
            return f"redeemed {p.get('reward')}{cost}"
        case "member":
            level = p.get("level")
            return f"became a member ({level})" if level else "became a member"
        case "member_milestone":
            return f"member for {p.get('months')} months"
        case "gift_members":
            return f"gifted {_plural(p.get('count'), 'membership')}"
        case "superchat":
            return f"Super Chat {p.get('display') or ''}".strip()
        case "supersticker":
            return f"Super Sticker {p.get('display') or ''}".strip()
        case "stream_state":
            return f"{PLATFORM_LABELS.get(platform, platform)} went {'live' if p.get('live') else 'offline'}"
    return kind


def user_name(item: dict[str, Any]) -> str:
    user = item.get("user") or {}
    return str(user.get("display_name") or user.get("login") or "")


def item_text(item: dict[str, Any]) -> str:
    """One line of text for the item: what was said, or what happened."""
    p = item.get("payload") or {}
    kind = item["kind"]
    if kind in ("chat", "transcript"):
        return " ".join(str(p.get("text", "")).split())
    text = describe_event(kind, item.get("platform", ""), p)
    if p.get("message"):
        text += f": “{p['message']}”"
    return text


def filter_items(
    items: Iterable[dict[str, Any]],
    *,
    categories: Iterable[str] = CATEGORIES,
    query: str = "",
    include_hidden: bool = False,
) -> list[dict[str, Any]]:
    cats = set(categories)
    q = query.strip().lower()
    out = []
    for item in items:
        if category(item["kind"]) not in cats:
            continue
        if item["kind"] == "transcript" and (item.get("payload") or {}).get("hidden") and not include_hidden:
            continue
        if q and q not in item_text(item).lower() and q not in user_name(item).lower():
            continue
        out.append(item)
    return out


def vod_start(session: dict[str, Any], mode: str) -> datetime | None:
    column = VOD_COLUMNS.get(mode)
    value = session.get(column) if column else None
    return parse_iso(value) if value else None


def format_offset(seconds: float) -> str:
    sign = "-" if seconds < 0 else ""
    s = int(abs(seconds))
    return f"{sign}{s // 3600}:{s // 60 % 60:02d}:{s % 60:02d}"


def format_time(ts: str, mode: str, session: dict[str, Any]) -> str:
    start = vod_start(session, mode)
    when = parse_iso(ts)
    if start is not None:
        return format_offset((when - start).total_seconds())
    return when.astimezone().strftime("%H:%M:%S")


def effective_mode(mode: str, session: dict[str, Any]) -> str:
    """VOD offsets need that platform's start time; otherwise wall-clock is used."""
    return mode if mode == "wall_clock" or vod_start(session, mode) is not None else "wall_clock"


# ----- exports ---------------------------------------------------------------------


def _rows(items: list[dict[str, Any]], mode: str, session: dict[str, Any]) -> list[dict[str, Any]]:
    rows = []
    for item in items:
        p = item.get("payload") or {}
        row = {
            "time": format_time(item["ts"], mode, session),
            "timestamp_utc": item["ts"],
            "type": category(item["kind"]),
            "kind": item["kind"],
            "platform": item["platform"],
            "user": user_name(item),
            "text": item_text(item),
        }
        if item["kind"] == "transcript":
            row["end_utc"] = p.get("end_ts")
            row["low_confidence"] = bool(p.get("hidden"))
        rows.append(row)
    return rows


def _local(ts: str | None) -> str:
    return parse_iso(ts).astimezone().strftime("%a %d %b %Y, %H:%M") if ts else "in progress"


def _md_escape(text: str) -> str:
    for ch in "\\`*_[]<>|":
        text = text.replace(ch, f"\\{ch}")
    return text


def export(
    session: dict[str, Any], items: list[dict[str, Any]], fmt: str, mode: str
) -> tuple[str, str, str]:
    """Returns (content, media type, file name)."""
    used = effective_mode(mode, session)
    rows = _rows(items, used, session)
    started = parse_iso(session["started_at"]).astimezone()
    name = f"stream-hub_session-{session['id']}_{started:%Y-%m-%d}.{EXTENSIONS[fmt]}"
    note = ""
    if used != mode:
        platform = "Twitch" if mode == "twitch_vod" else "YouTube"
        note = f"{platform} wasn't live this session, so times are wall-clock."

    if fmt == "json":
        doc = {
            "session": {k: session.get(k) for k in ("id", "started_at", "ended_at", "twitch_started_at",
                                                     "youtube_started_at")},
            "time_display": used,
            **({"note": note} if note else {}),
            "items": rows,
        }
        content = json.dumps(doc, ensure_ascii=False, indent=2)
    elif fmt == "csv":
        buf = io.StringIO()
        fields = ["time", "timestamp_utc", "type", "kind", "platform", "user", "text", "end_utc", "low_confidence"]
        writer = csv.DictWriter(buf, fieldnames=fields, extrasaction="ignore", lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
        # A byte-order mark so Excel opens it as UTF-8.
        content = "\ufeff" + buf.getvalue()
    else:
        lines = [
            f"# Stream Hub session {session['id']}",
            "",
            f"Started {_local(session['started_at'])} · Ended {_local(session.get('ended_at'))} · "
            f"Times: {TIME_LABELS[used]}",
        ]
        if note:
            lines += ["", f"_{note}_"]
        lines.append("")
        for row in rows:
            platform = PLATFORM_LABELS.get(row["platform"], row["platform"])
            text = _md_escape(row["text"])
            who = _md_escape(row["user"])
            if row["type"] == "voice":
                flag = " _(low confidence)_" if row.get("low_confidence") else ""
                lines.append(f"- **{row['time']}** Voice: {text}{flag}")
            elif row["type"] == "chat":
                lines.append(f"- **{row['time']}** {who} ({platform}): {text}")
            else:
                subject = f"{who} " if who else ""
                lines.append(f"- **{row['time']}** Event ({platform}): {subject}{text}")
        content = "\n".join(lines) + "\n"
    return content, MEDIA_TYPES[fmt], name
