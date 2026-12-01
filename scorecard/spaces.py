"""Snapshot of each coach's creator spaces for the coach page (Nov 30, 2026).

Saved by every full scan (run_daily.py) into creator_spaces, plus three kv entries the page needs to read Discord
messages live: staff_ids (who counts as staff), coach_ids ({slug: Discord id}) and creator_guild (for message links).
Read-only on Discord and LaunchPoint: it only uses what the scan already read.
"""
import json
import re
import time
from datetime import datetime, timedelta

from . import config, db

WARM_RE = re.compile(r"\bwarm(ing)?[\s-]?up\b|\bwarming\b|\bwarmup\b", re.I)


def _day_start(d):
    return datetime(d.year, d.month, d.day, tzinfo=config.ET).timestamp()


def _name(world, ids, fallback):
    """Server nickname of the creator; the channel name when they're no longer in the server."""
    for i in ids:
        if world.members.get(i):
            return world.display(i)
    return fallback.replace("-", " ").title() if fallback and fallback == fallback.lower() else fallback


def build(world, uploads, lp_linked, now=None):
    """Rows for creator_spaces. uploads: {discord uid: [upload ts]} from metrics.launchpoint_uploads (None = not read)."""
    now = now or time.time()
    today = datetime.fromtimestamp(now, config.ET).date()
    t0, y0 = _day_start(today), _day_start(today - timedelta(days=1))
    rows = []
    for slug, t in world.teams.items():
        for u in t.units:
            if not u.open:
                continue
            ids = sorted(i for i in u.creator_ids if not world.is_staff(i))
            ups = sorted({round(x) for i in ids for x in (uploads or {}).get(i, [])})
            first = next((x for x in ups if x >= u.created - 86400), None)
            joined = [world.members[i]["joined"] for i in ids if world.members.get(i, {}).get("joined")]
            warm = [m.ts for m in u.msgs if m.author in ids and WARM_RE.search(m.text or "")]
            rows.append({
                "unit_id": u.id, "coach": slug, "kind": u.kind, "name": u.name,
                "creator_ids": json.dumps(ids),
                "creator_name": _name(world, ids, u.name),
                "creator_users": json.dumps([world.members[i]["username"].lower() for i in ids if world.members.get(i)]),
                "created": u.created, "joined": min(joined) if joined else None,
                "first_post": first, "last_post": ups[-1] if ups else None,
                "posts_today": sum(1 for x in ups if x >= t0),
                "posts_yesterday": sum(1 for x in ups if y0 <= x < t0),
                "warm_said": max(warm) if warm else None,
                "lp_linked": int(bool(set(ids) & (lp_linked or set()))) if uploads is not None else None,
                "scanned_at": now,
            })
    return rows


def save(world, uploads, lp_linked, log=print):
    rows = build(world, uploads, lp_linked)
    db.save_creator_spaces(rows)
    staff = sorted(uid for uid in world.members if world.is_staff(uid))
    db.kv_put("staff_ids", staff)
    db.kv_put("coach_ids", {slug: t.coach_id for slug, t in world.teams.items()})
    db.kv_put("creator_guild", world.higgs)
    db.kv_put("member_names", {uid: world.display(uid) for uid in world.members})   # for @-mentions on the page
    log(f"  {len(rows)} open creator spaces saved for the coach pages")
