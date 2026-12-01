"""Per-creator numbers for the coach pages. One row per active creator on the campaign, for the
rolling 7 days ending on day d (Eastern):

  posting      unique videos per day, views, earned $, CPM inputs, 10k+/1M+ videos, last post,
               median likes / shares / engagement rate per platform post
  responds     coach/staff messages in the creator's space that end with a question or action step (Claude decides),
               answered by the creator within 24 h
  calls        office-hours slots the coach hosted that the creator attended 10+ min; Mon/Thu group calls 10+ min
  buy-in       0–100 in sent_detail["buyin"]: messages in the server, unique videos per day, minutes on calls, minutes
               stayed in office hours + group calls (5th part, Nov 12) and
               posts reacted to in channels creators can’t post in (7 days), each a percentile against all creators in the run. If the reactions can't be read, it's the other three.
  sentiment    0–100, four equal parts: talking outside their own channel, posting in wins, encouraging other creators,
               tone of their own messages (Claude)
  goals        goals the creator set in their channel, with status (Claude, checked against posting numbers)
  follow-through   "I'll…" commitments about posting cadence or attending calls only, kept / (kept + broken) (Claude, checked against posts, calls and later messages)

Goals and open commitments carry over from the previous day's snapshot, so they aren't lost when the message that set
them falls out of the ~10-day Discord window.
"""
import json
import statistics
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

from . import ai, config, db, voice
from .metrics import at, day_bounds, short
from .reactions import announcement_reacts

H = 3600
KINDS = ("posting", "call")     # commitments tracked: posting cadence and attending calls
# Nov 14: posting commitments are video counts only, never formats ("post 5 pixar a day" isn't tracked).
# Commitments found under older rules are dropped (no "rule" tag), so every one shown follows this rule.
COMMIT_RULE = 2


def _median(xs):
    """Median of a list, None when empty."""
    if not xs:
        return None
    xs = sorted(xs)
    n = len(xs)
    return float(xs[n // 2]) if n % 2 else (xs[n // 2 - 1] + xs[n // 2]) / 2


def _map_creators(world, creators):
    """{LaunchPoint creator id: {coach, name, uid, discord}} for active creators linked to a coach's team."""
    from .launchpoint import active_on_program, discord_handles
    by_username = {m["username"].lower(): uid for uid, m in world.members.items() if m.get("username")}
    out = {}
    for c in creators:
        if not active_on_program(c):
            continue
        for h in discord_handles(c):
            uid = by_username.get(h)
            slug = uid and world.team_of(uid)
            if slug:
                out[c["id"]] = {"coach": slug, "name": c.get("name") or world.display(uid), "uid": uid,
                                "discord": world.members[uid]["username"]}
                break
    return out


def _bursts(world, unit, uid):
    """Coach/staff message bursts in a creator's space: consecutive staff messages with no creator message between.
    [{id, first, last, text, reply_ts}]"""
    out, cur = [], None
    for m in sorted(unit.msgs, key=lambda m: m.ts):
        if m.bot:
            continue
        if world.is_staff(m.author):
            if cur is None:
                cur = {"id": m.id, "first": m.ts, "last": m.ts, "text": [], "reply_ts": None}
                out.append(cur)
            cur["last"] = m.ts
            if m.text:
                cur["text"].append(m.text)
        elif m.author == uid:
            if cur is not None and cur["reply_ts"] is None:
                cur["reply_ts"] = m.ts
            cur = None
    for b in out:
        b["text"] = short(" / ".join(b["text"]) or "[attachment]", 400)
    return out


FIRST = {c["slug"]: c["first"] for c in config.COACHES}

class _Calls:
    """Office hours and group calls per creator from the voice log."""

    def __init__(self, scorer, world, days, now):
        self.now = now
        lo, hi = day_bounds(days[0])[0], day_bounds(days[-1])[1]
        first = db.voice_first()
        self.start = datetime.fromisoformat(first).timestamp() if first else None
        self.rows = db.voice_rows(datetime.fromtimestamp(lo, timezone.utc).isoformat(),
                                  datetime.fromtimestamp(hi, timezone.utc).isoformat()) if first else []
        self.by_user = {}
        for r in self.rows:
            self.by_user.setdefault(r["user_id"], []).append(r)
        self.slots = {}       # coach slug → [(lo, hi, coach voice spans)] hosted OH slots that are over
        for slug, t in world.teams.items():
            hosted = []
            for d in days:
                sched, _ = scorer.schedule_for(t, d)
                if not sched:
                    continue
                day, tz = scorer.sched_day(sched, d)
                for slot in (day or {}).get("office_hours") or []:
                    s = at(d, slot["start"], tz)
                    e = at(d, slot["end"], tz) if slot.get("end") else s + H
                    if e > now or self.start is None or s < self.start:
                        continue
                    spans = voice.coach_spans(self.by_user.get(t.coach_id, []), t.coach_id, s, e, now)
                    coach = sum(b - a for _, _, a, b in spans)
                    if coach >= config.CALL_MIN_SECONDS:        # only slots the coach actually hosted
                        hosted.append((s, e, spans))
            self.slots[slug] = hosted
        self.group = []
        for d in days:
            if d.weekday() in config.GROUP_CALL_DAYS:
                s, e = at(d, config.GROUP_CALL_START, config.ET), at(d, config.GROUP_CALL_END, config.ET)
                if e <= now and self.start is not None and s >= self.start:
                    self.group.append((s, e))

    def _secs(self, r, lo, hi):
        a = max(datetime.fromisoformat(r["joined_at"]).timestamp(), lo)
        b = min(datetime.fromisoformat(r["left_at"]).timestamp() if r["left_at"] else self.now, hi)
        return max(0, b - a)

    def minutes(self, uid, lo, hi):
        """Minutes this member spent in any voice channel between lo and hi."""
        return sum(self._secs(r, lo, hi) for r in self.by_user.get(uid, [])) / 60

    def creator(self, slug, uid):
        """(oh_hit, oh_due, gc_hit, gc_due, [missed lines], {"oh": [[when, min]], "gc": [[when, min]]})
        Minutes per call:
        every office-hours slot the coach hosted and every Mon/Thu group call, attended or not."""
        rows = self.by_user.get(uid, [])
        oh = self.slots.get(slug, [])
        oh_hit, missed, mins = 0, [], {"oh": [], "gc": []}
        when = lambda s: f"{datetime.fromtimestamp(s, config.ET):%a %b %-d %-I:%M %p}"
        for s, e, spans in oh:
            # only time in the coach's channel while the coach was there (voice.py)
            secs = sum(voice.with_coach(r, spans, self.now) for r in rows)
            mins["oh"].append([when(s), round(secs / 60), s])
            if secs >= config.CALL_MIN_SECONDS:
                oh_hit += 1
            else:
                missed.append(f"Missed office hours {datetime.fromtimestamp(s, config.ET):%a %-I:%M %p}")
        # another coach's office hours count too: a hosted slot of any other coach where the creator
        # spent 10+ min in that coach's channel with them is added as attended. Skipped ones aren't held against them.
        extra = 0
        for other, slots in self.slots.items():
            if other == slug:
                continue
            for s, e, spans in slots:
                secs = sum(voice.with_coach(r, spans, self.now) for r in rows)
                if secs >= config.CALL_MIN_SECONDS:
                    extra += 1
                    mins["oh"].append([when(s), round(secs / 60), s, FIRST.get(other, other)])
        mins["oh"].sort(key=lambda x: x[2])
        mins["oh"] = [[x[0], x[1]] + x[3:] for x in mins["oh"]]      # [when, min] or [when, min, host coach]
        oh_hit += extra
        gc_hit = 0
        for s, e in self.group:
            name_ok = lambda n: "stage" in (n or "") or "weekly-meeting" in (n or "")
            secs = sum(self._secs(r, s, e) for r in rows if name_ok(r["channel_name"]))
            mins["gc"].append([when(s), round(secs / 60)])
            if secs >= config.CALL_MIN_SECONDS:
                gc_hit += 1
            else:
                missed.append(f"Missed group call {datetime.fromtimestamp(s, config.ET):%a %-I:%M %p}")
        return oh_hit, len(oh) + extra, gc_hit, len(self.group), missed, mins


def build(world, scorer, creators, posts, d, now, use_ai=True, log=print, only=None):
    mine = {k: v for k, v in _map_creators(world, creators).items() if not only or v["coach"] == only}
    days = [d - timedelta(days=i) for i in range(6, -1, -1)]
    bounds = [day_bounds(x) for x in days]
    lo, hi = bounds[0][0], bounds[-1][1]
    ai_days = [d - timedelta(days=i) for i in range(9, -1, -1)]      # what Claude sees: ~10 days
    ai_lo = day_bounds(ai_days[0])[0]

    # posting
    acc = {cid: {"videos": set(), "posts": 0, "views": 0, "earned": 0.0, "gviews": {}, "last": 0, "day": {},
                 "m_videos": set(), "m_views": 0, "m_earned": 0.0, "m_gviews": {}} for cid in mine}
    m_lo = day_bounds(d.replace(day=1))[0]
    for p in posts:
        a = acc.get(p.get("creatorId"))
        up = (p.get("uploadedAt") or 0) / 1000
        if a is None or not up:
            continue
        a["last"] = max(a["last"], up)
        gid = p.get("crossPostGroupId") or p["id"]
        if m_lo <= up < hi:             # month to date
            a["m_videos"].add(gid)
            a["m_views"] += p.get("views") or 0
            a["m_earned"] += ((p.get("payment") or {}).get("earnedCents") or 0) / 100
            a["m_gviews"][gid] = max(a["m_gviews"].get(gid, 0), p.get("views") or 0)
        if ai_lo <= up < hi:
            dd = datetime.fromtimestamp(up, config.ET).date().isoformat()
            a["day"].setdefault(dd, set()).add(gid)
            a.setdefault("dviews", {})[dd] = a.setdefault("dviews", {}).get(dd, 0) + (p.get("views") or 0)
            t = (p.get("title") or "").strip()
            if t and gid not in a.setdefault("tseen", set()):
                a["tseen"].add(gid)
                a.setdefault("titles", {}).setdefault(dd, []).append(short(t, 60))
        if not (lo <= up < hi):
            continue
        a["videos"].add(gid)
        a["posts"] += 1
        a["views"] += p.get("views") or 0
        a["earned"] += ((p.get("payment") or {}).get("earnedCents") or 0) / 100
        a["gviews"][gid] = max(a["gviews"].get(gid, 0), p.get("views") or 0)
        # engagement per platform post: only posts with views; YouTube never reports shares
        v = p.get("views") or 0
        if v > 0:
            lk, cm, sh = p.get("likes") or 0, p.get("comments") or 0, p.get("shares") or 0
            a.setdefault("likes", []).append(lk)
            if p.get("platform") != "youtube":
                a.setdefault("shares", []).append(sh)
            a.setdefault("eng", []).append((lk + cm + sh) / v)
        # median views per platform account, last 7 days;
        # flagged under LOW_ACCOUNT_VIEWS on the coach page
        if p.get("platform") in config.TRACKED_PLATFORMS:
            a.setdefault("plat", {}).setdefault(p["platform"], []).append(v)

    # Discord: each creator's spaces, community messages, team general
    units_of, last_msg = {}, {}
    for slug, t in world.teams.items():
        for u in t.units:
            for c in u.creator_ids:
                units_of.setdefault(c, []).append(u)
        for m in t.team_msgs + [x for u in t.units for x in u.msgs]:
            last_msg[m.author] = max(last_msg.get(m.author, 0), m.ts)
    community = {}           # uid → [(channel name, msg)]
    for name, msgs in world.community.items():
        for m in msgs:
            community.setdefault(m.author, []).append((name, m))
            last_msg[m.author] = max(last_msg.get(m.author, 0), m.ts)
    for slug, t in world.teams.items():
        for m in t.team_msgs:
            if m.channel == t.general:
                community.setdefault(m.author, []).append(("team general", m))

    calls = _Calls(scorer, world, days, now)
    try:        # buy-in: posts each creator reacted to in read-only channels
        reacts = announcement_reacts(world.d, world.higgs, lo, hi, log)
    except Exception as e:
        log(f"  ! announcement reactions: {e}")
        reacts = None
    prev = db.creator_prev(d.isoformat())
    et = lambda ts: datetime.fromtimestamp(ts, config.ET)

    base = {}
    for cid, info in mine.items():
        uid, slug = info["uid"], info["coach"]
        a = acc[cid]
        bursts = [b for u in units_of.get(uid, []) for b in _bursts(world, u, uid)]
        comm = [(n, m) for n, m in community.get(uid, []) if ai_lo <= m.ts < hi]
        own = sorted((m for u in units_of.get(uid, []) for m in u.msgs if not m.bot and ai_lo <= m.ts < hi),
                     key=lambda m: m.ts)
        oh_hit, oh_due, gc_hit, gc_due, call_missed, call_mins = calls.creator(slug, uid)
        call_min = calls.minutes(uid, lo, hi) if uid else 0.0
        base[cid] = dict(info=info, a=a, bursts=bursts, comm=comm, own=own, call_min=call_min,
                         calls=(oh_hit, oh_due, gc_hit, gc_due, call_missed, call_mins))

    def payload(cid):
        x = base[cid]
        uid = x["info"]["uid"]
        who = lambda m: "Creator" if m.author == uid else ("Coach" if world.is_staff(m.author) else "Other")
        p = prev.get(cid, {})
        return {
            "creator": x["info"]["name"], "today": d.isoformat(),
            "own_channel": [{"when": f"{et(m.ts):%Y-%m-%d %H:%M}", "who": who(m), "text": short(m.text or "[attachment]", 300)}
                            for m in x["own"][-80:]],
            "community_messages": [{"id": m.id, "when": f"{et(m.ts):%Y-%m-%d %H:%M}", "channel": n,
                                    "text": short(m.text or "[attachment]", 300)} for n, m in x["comm"][-40:]],
            "coach_bursts": [{"id": b["id"], "text": b["text"]} for b in x["bursts"] if lo <= b["last"] < hi],
            "posting_per_day": {dd: {"videos": len(x["a"]["day"].get(dd, ())), "views": x["a"].get("dviews", {}).get(dd, 0),
                                     "titles": x["a"].get("titles", {}).get(dd, [])[:8]}
                                for dd in (y.isoformat() for y in ai_days)},
            "month_to_date": {"views": x["a"]["m_views"], "videos": len(x["a"]["m_videos"]),
                              "best_video_views": max(x["a"]["m_gviews"].values(), default=0)},
            "calls": {"office_hours_attended": f"{x['calls'][0]}/{x['calls'][1]}",
                      "group_calls_attended": f"{x['calls'][2]}/{x['calls'][3]}", "missed": x["calls"][4]},
            "known_goals": p.get("goals", []),
            "open_commitments": [c for c in p.get("commitments", []) if c.get("status") in ("pending", "unclear")
                                 and c.get("kind") in KINDS],
        }

    reviews = {}
    if use_ai:
        todo = [cid for cid, x in base.items() if x["own"] or x["comm"] or prev.get(cid)]

        def run(cid):
            try:
                return cid, ai.review_creator(payload(cid))
            except Exception as e:
                log(f"  ! creator review failed for {base[cid]['info']['name']}: {e}")
                return cid, None
        with ThreadPoolExecutor(config.CREATOR_AI_WORKERS) as ex:
            for cid, r in ex.map(run, todo):
                if r:
                    reviews[cid] = r
        log(f"  creator reviews: {len(reviews)} of {len(todo)} creators with messages")

    iso = lambda ts: datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="seconds") if ts else None
    rows = []
    for cid, x in base.items():
        info, a, r = x["info"], x["a"], reviews.get(cid)
        detail = list(x["calls"][4])
        # responds within 24 h: bursts in the window that need a reply (Claude; "?" at the end without AI)
        need = {b["id"]: b["needs_reply"] for b in (r or {}).get("bursts", [])}
        resp_hit = resp_due = 0
        for b in x["bursts"]:
            if not (lo <= b["last"] < hi):
                continue
            needs = need.get(b["id"], b["text"].rstrip().endswith("?"))
            if not needs:
                continue
            answered = b["reply_ts"] is not None and b["reply_ts"] - b["last"] <= config.CREATOR_REPLY_HOURS * H
            if answered:
                resp_hit += 1; resp_due += 1
            elif b["reply_ts"] is not None or b["last"] + config.CREATOR_REPLY_HOURS * H <= now:
                resp_due += 1
                detail.append(f"No reply within 24 h ({et(b['last']):%a %-I:%M %p}): {short(b['text'], 90)}")
        # sentiment: four equal parts
        comm7 = [(n, m) for n, m in x["comm"] if lo <= m.ts]
        out_days = len({et(m.ts).date() for _, m in comm7})
        wins = sum(1 for n, _ in comm7 if n in config.WINS_CHANNELS)
        sentiment, sent = None, {"outside_days": out_days, "wins": wins, "call_mins": x["calls"][5]}
        # buy-in raw parts, last 7 days; scored against the whole cohort after the loop
        sent["buyin_raw"] = {"msgs": len(comm7) + sum(1 for m in x["own"] if lo <= m.ts < hi),
                             "ppd": round(len(a["videos"]) / 7, 2), "call_min": round(x["call_min"], 1),
                             # minutes stayed in office hours + group calls, a 5th part
                             "ohgc_min": sum(c[1] for c in x["calls"][5]["oh"] + x["calls"][5]["gc"]),   # oh rows can carry a host coach (3rd field)
                             "reacts": None if reacts is None else reacts.get(info["uid"], 0)}
        # no messages anywhere this week = 0 sentiment, not "no data"
        silent = not comm7 and not any(lo <= m.ts < hi for m in x["own"])
        if silent:
            sentiment = 0.0
            sent.update(encouraging=0, tone=None, silent=True)
        elif r:
            enc = len(set(r.get("encouraging_ids", [])) & {m.id for _, m in comm7})
            sent.update(encouraging=enc, tone=r.get("tone_score"), tone_label=r.get("tone_label"),
                        tone_reason=r.get("tone_reason"))
            parts = [min(out_days / 3, 1), min(wins / 2, 1), min(enc / 3, 1), (r.get("tone_score") or 0) / 100]
            sentiment = round(25 * sum(parts), 1)
        goals = r.get("goals", []) if r else prev.get(cid, {}).get("goals", [])
        if r:
            commits = [{**c, "rule": COMMIT_RULE} for c in r.get("commitments", [])]
        else:
            commits = prev.get(cid, {}).get("commitments", [])
        # posting cadence and call attendance only; older ones without a kind are dropped
        commits = [c for c in commits if c.get("kind") in KINDS and c.get("rule") == COMMIT_RULE]
        # keep resolved commitments from the last 14 days that the review didn't repeat
        seen = {c["said"].lower() for c in commits}
        cutoff = (d - timedelta(days=13)).isoformat()
        for c in prev.get(cid, {}).get("commitments", []):
            if c.get("kind") in KINDS and c.get("rule") == COMMIT_RULE and c.get("status") in ("kept", "broken") and c.get("said_on", "") >= cutoff and c["said"].lower() not in seen:
                commits.append(c)
        recent = [c for c in commits if c.get("said_on", "") >= cutoff]
        kept = sum(c["status"] == "kept" for c in recent)
        broken = sum(c["status"] == "broken" for c in recent)
        rows.append({
            "creator_id": cid, "coach": info["coach"], "name": info["name"][:120], "discord": info["discord"][:80],
            "videos": len(a["videos"]), "posts": a["posts"], "views": float(a["views"]), "earned": round(a["earned"], 2),
            "days_posted": sum(1 for y in days if a["day"].get(y.isoformat())),
            "v10k": sum(v >= config.VIRAL_VIEWS for v in a["gviews"].values()),
            "v1m": sum(v >= config.MEGA_VIEWS for v in a["gviews"].values()),
            "last_msg": iso(last_msg.get(info["uid"], 0)), "last_post": iso(a["last"]),
            "per_day": json.dumps([len(a["day"].get(y.isoformat(), ())) for y in days]),
            "resp_hit": resp_hit, "resp_due": resp_due,
            "oh_hit": x["calls"][0], "oh_due": x["calls"][1], "gc_hit": x["calls"][2], "gc_due": x["calls"][3],
            "sentiment": sentiment, "sent_detail": json.dumps(sent, ensure_ascii=False),
            "goals": json.dumps(goals, ensure_ascii=False), "commitments": json.dumps(commits, ensure_ascii=False),
            "kept": kept, "kept_due": kept + broken,
            "mtd_views": float(a["m_views"]), "mtd_videos": len(a["m_videos"]), "mtd_earned": round(a["m_earned"], 2),
            "mtd_v10k": sum(v >= config.VIRAL_VIEWS for v in a["m_gviews"].values()),
            "mtd_v1m": sum(v >= config.MEGA_VIEWS for v in a["m_gviews"].values()), "detail": json.dumps(detail[:30], ensure_ascii=False),
            "med_likes": _median(a.get("likes")), "med_shares": _median(a.get("shares")),
            "med_eng": _median(a.get("eng")),
            "plat_avg": json.dumps({k: [round(statistics.median(vs)), len(vs)] for k, vs in a.get("plat", {}).items() if vs}),
        })
    _score_buyin(rows)      # creator Summary removed
    return rows


PLATS = (("instagram", "Instagram"), ("tiktok", "TikTok"), ("youtube", "YouTube"), ("facebook", "Facebook"))


def _score_buyin(rows):
    """Buy-in 0–100: messages in the server, unique videos per day, minutes on calls and
    posts reacted to in channels creators can’t post in, last 7 days. Each part is a percentile against every creator in this run (zero
    scores 0); buy-in is the average of the parts (reactions left out if they couldn't be read)."""
    sds = [json.loads(r["sent_detail"]) for r in rows]
    parts = ("msgs", "ppd", "call_min", "ohgc_min") + (("reacts",) if any(sd["buyin_raw"].get("reacts") is not None for sd in sds) else ())
    vals = {k: sorted(sd["buyin_raw"].get(k) or 0 for sd in sds) for k in parts}

    def pct(k, v):
        if not v:
            return 0.0
        xs = vals[k]
        below = sum(1 for x in xs if x < v)
        same = sum(1 for x in xs if x == v)
        return round(100 * (below + 0.5 * same) / len(xs), 1)
    for r, sd in zip(rows, sds):
        p = {k: pct(k, sd["buyin_raw"].get(k) or 0) for k in parts}
        sd["buyin"] = {**sd.pop("buyin_raw"), "pct": p, "score": round(sum(p.values()) / len(p), 1)}
        r["sent_detail"] = json.dumps(sd, ensure_ascii=False)
