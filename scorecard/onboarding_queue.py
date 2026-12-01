"""Coach metrics from LaunchPoint's onboarding queue.

  onboard_queue   creators mapped to the coach who are still in the campaign's LaunchPoint onboarding queue (approved, but
                  onboarding not finished). value = all of them, total = how many are waiting for review (proofs sent);
                  the rest are getting ready (still have steps to do). Lower is better.
  onboard_viral   unique videos at 10k+ views (VIRAL_VIEWS, any platform, cross-posts once) by those creators that
                  have earned $0 so far: views stuck until onboarding is done. Most queued creators were onboarded
                  before and re-queued; their older 10k+ videos are already paid and are left out (Nov 12: 188 of 267).

A snapshot as of the run, saved on the latest scored day. Creators are matched to coaches like the other LaunchPoint
metrics: their Discord handle on LaunchPoint → their coach team role. Queued creators who can't be matched are
counted in the log only.
"""
from datetime import datetime

from . import config, db
from . import clock as sclock      # the scan's clock (not the clock() time formatter below)
from .launchpoint import discord_handles

STATUS = {"waiting_for_review": "waiting for review", "getting_ready": "getting ready"}


def _queue(client):
    out, page = [], 1
    while True:
        b = client.get("/onboarding", {"programId": config.PROGRAM_ID, "limit": 100, "page": page})
        out += b.get("data", [])
        if page >= b.get("totalPages", 1) or not b.get("data"):
            return out
        page += 1


def _posts(client, ids):
    out = []
    for i in range(0, len(ids), 40):
        page = 1
        while True:
            b = client.get("/posts", {"program": config.PROGRAM_ID, "creator": ids[i:i + 40],
                                      "limit": 500, "page": page})
            out += b.get("data", [])
            if page >= b.get("totalPages", 1) or not b.get("data"):
                break
            page += 1
    return out


def save(world, client, creators, d, log=print):
    queue = _queue(client)
    by_username = {m["username"].lower(): uid for uid, m in world.members.items() if m.get("username")}
    info = {c["id"]: c for c in creators}
    coach_of, unmapped = {}, 0
    for q in queue:
        c = info.get(q["creatorId"]) or {}
        slug = next((world.team_of(by_username[h]) for h in discord_handles(c)
                     if h in by_username and world.team_of(by_username[h])), None)
        if slug:
            coach_of[q["creatorId"]] = slug
        else:
            unmapped += 1
    # unique videos (cross-post group) at 10k+ by queued creators
    best = {}
    for p in _posts(client, list(coach_of)):
        if (p.get("payment") or {}).get("earnedCents") or p.get("earnings"):
            continue                     # already earning: not stuck
        g = p.get("crossPostGroupId") or p["id"]
        if p.get("views", 0) > best.get(g, (0,))[0]:
            best[g] = (p["views"], p["creatorId"], p.get("title") or "", p.get("url") or "")
    now = sclock.now_et()
    for slug in world.teams:
        mine = [q for q in queue if coach_of.get(q["creatorId"]) == slug]
        waiting = [q for q in mine if q["status"] == "waiting_for_review"]

        def name(cid):
            return (info.get(cid) or {}).get("name") or "unknown creator"

        def line(q):
            last = datetime.fromtimestamp(q["lastActivityAt"] / 1000, config.ET) if q.get("lastActivityAt") else None
            proofs = f", {q['pendingProofCount']} proof{'s' if q['pendingProofCount'] != 1 else ''} to review" \
                if q.get("pendingProofCount") else ""
            return (f"{name(q['creatorId'])}: {STATUS.get(q['status'], q['status'])}{proofs}"
                    + (f", last activity {last:%b %-d}" if last else ""))
        detail = [f"As of {now:%b %-d %-I:%M %p}: {len(waiting)} waiting for review, {len(mine) - len(waiting)} getting ready"]
        detail += [line(q) for q in sorted(mine, key=lambda q: (q["status"] != "waiting_for_review", -(q.get("lastActivityAt") or 0)))]
        db.save_metric(d.isoformat(), slug, "onboard_queue", len(mine), len(waiting), None, detail[:80])
        ids = {q["creatorId"] for q in mine}
        viral = sorted((v for v in best.values() if v[1] in ids and v[0] >= config.VIRAL_VIEWS), reverse=True)
        db.save_metric(d.isoformat(), slug, "onboard_viral", len(viral), None, None,
                       [f"As of {now:%b %-d %-I:%M %p}: 10k+ videos, $0 earned so far, by creators still in the onboarding queue"]
                       + [f"{name(c)}: {v:,} views — {t[:60]} {u}".strip() for v, c, t, u in viral[:60]])
    log(f"  Onboarding queue: {len(queue)} creators, {len(coach_of)} matched to coaches ({unmapped} unmatched), "
        f"{sum(1 for v in best.values() if v[0] >= config.VIRAL_VIEWS)} 10k+ videos")
