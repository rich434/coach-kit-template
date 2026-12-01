"""What a coach needs to act on now (Nov 30, 2026): the coach page's inbox, welcomes, posting checks, creator flags
and today-so-far numbers.

Built from creator_spaces (the last full scan) and the Discord messages the kit saves (live capture keeps them current
between scans). Reads only; the one thing the page writes is inbox_read (the coach's own "Mark read").
"""
import json
import re
import time
from datetime import datetime, timedelta

from sqlalchemy import select

from . import config, db

H = 3600
# same "doesn't need a reply" rule as the scorer (metrics.ACK_RE), kept here so the page doesn't load the scorer
ACK_RE = re.compile(r"^(thanks?( you)?|ty|tysm|ok(ay)?|k|bet|got it|gotcha|sounds good|no worries|appreciate (it|you)|"
                    r"will do|for sure|lol|lmao|haha|yes|yep|👍|🙏|🔥|❤️|💯|[\W_])+[\s!.]*$", re.I)
FIRST_POST_WARN_DAY = 3        # P4: warn by day 5; list from day 3
FIRST_POST_DUE_DAY = 5
WARMUP_DAYS = 2                # P4: warmup targets 2 days
IDLE_DAYS = 3


def _day_start(d):
    return datetime(d.year, d.month, d.day, tzinfo=config.ET).timestamp()


def spaces(coach):
    with db.engine().connect() as c:
        rows = c.execute(select(db.creator_spaces).where(db.creator_spaces.c.coach == coach)).mappings().all()
    out = []
    for r in rows:
        r = dict(r)
        r["creator_ids"] = json.loads(r["creator_ids"] or "[]")
        out.append(r)
    return out


def messages(unit_ids, since_ts):
    """{unit id: [message dict, oldest first]} from the saved copy (deleted ones left out)."""
    out = {u: [] for u in unit_ids}
    ids = list(unit_ids)
    with db.engine().connect() as c:
        for i in range(0, len(ids), 300):
            q = (select(db.discord_msgs.c.channel_id, db.discord_msgs.c.data)
                 .where(db.discord_msgs.c.channel_id.in_(ids[i:i + 300]), db.discord_msgs.c.ts >= since_ts)
                 .order_by(db.discord_msgs.c.ts))
            for ch, data in c.execute(q):
                m = json.loads(data)
                if not m.get("_deleted"):
                    out[ch].append(m)
    return out


def _ts(m):
    return ((int(m["id"]) >> 22) + 1420070400000) / 1000


def _text(m):
    t = (m.get("content") or "").strip()
    if not t and m.get("attachments"):
        t = "[attachment]"
    return t


ASK_RE = re.compile(r"\?|\b(can i|could i|can you|could you|should i|do i|any update|help|issue|problem|not working|"
                    r"broken|stuck|paid|payment|payout|offboard|quit|leave|leaving|sustainable)\b", re.I)
_MENTION = re.compile(r"<@!?(\d+)>")


def readable(text, names, coach_id=""):
    """<@123> → @Name (the coach's own id → @you)."""
    return _MENTION.sub(lambda m: "@you" if m.group(1) == coach_id else "@" + names.get(m.group(1), "someone"), text or "")


def asks(run, coach_id):
    """True when the creator's waiting messages ask for something: a question, an @ of the coach, a problem or
    payment/offboarding word, or a long message (150+ characters)."""
    for m in run:
        t = _text(m)
        if ASK_RE.search(t) or (coach_id and f"<@{coach_id}>" in t) or len(t) >= 150:
            return True
    return False


def _read_marks(unit_ids):
    with db.engine().connect() as c:
        return {r[0]: r[1] for r in c.execute(select(db.inbox_read.c.unit_id, db.inbox_read.c.last_id)
                                              .where(db.inbox_read.c.unit_id.in_(list(unit_ids))))}


def context(coach):
    staff = set(db.kv_get("staff_ids") or [])
    coach_id = (db.kv_get("coach_ids") or {}).get(coach) or ""
    return staff, coach_id, db.kv_get("creator_guild") or ""


def link(guild, channel, msg=None):
    return f"https://discord.com/channels/{guild}/{channel}" + (f"/{msg}" if msg else "")


def inbox(coach, now=None, days=7):
    """Creators who spoke last and still need an answer, longest wait first.

    The wait starts at the first message in the creator's trailing run that needs a reply ("ok", "thanks", emoji don't).
    A reaction from the coach on a later creator message, or the coach's Mark read, clears it."""
    now = now or time.time()
    sp = spaces(coach)
    staff, coach_id, guild = context(coach)
    msgs = messages([s["unit_id"] for s in sp], now - days * 86400)
    marks = _read_marks([s["unit_id"] for s in sp])
    run_ids = []
    items = []
    for s in sp:
        ms = [m for m in msgs[s["unit_id"]] if not m["author"].get("bot")]
        if not ms or ms[-1]["author"]["id"] in staff:
            continue
        run = []
        for m in reversed(ms):
            if m["author"]["id"] in staff:
                break
            run.append(m)
        run.reverse()
        clock = next((m for m in run if not ACK_RE.match(_text(m) or "x")), None)
        if clock is None:
            continue
        mark = marks.get(s["unit_id"])
        if mark and int(mark) >= int(ms[-1]["id"]):
            continue
        last_staff = next((m for m in reversed(ms) if m["author"]["id"] in staff), None)
        items.append({"unit": s, "clock": clock, "run": run[run.index(clock):], "last_staff": last_staff,
                      "asks": asks(run[run.index(clock):], coach_id),
                      "wait_h": (now - _ts(clock)) / H, "link": link(guild, s["unit_id"], clock["id"])})
        run_ids += [m["id"] for m in run[run.index(clock):]]
    # a coach reaction on any message of the waiting run counts as an answer
    if coach_id and run_ids:
        reacted = {mid for (mid, _), users in db.reacts_for(run_ids).items() if any(u == coach_id for u, _, _ in users)}
        items = [i for i in items if not any(m["id"] in reacted for m in i["run"])]
    return sorted(items, key=lambda i: -i["wait_h"])


def welcomes(coach, now=None, days=7):
    """Creator spaces opened in the last `days`: who still has no staff message, and how long the first one took."""
    now = now or time.time()
    sp = [s for s in spaces(coach) if s["created"] and s["created"] >= now - days * 86400]
    staff, _, guild = context(coach)
    msgs = messages([s["unit_id"] for s in sp], now - (days + 1) * 86400)
    todo, done = [], []
    for s in sorted(sp, key=lambda s: s["created"]):
        first = next((m for m in msgs[s["unit_id"]] if m["author"]["id"] in staff and not m["author"].get("bot")), None)
        row = {"unit": s, "link": link(guild, s["unit_id"]),
               "since_h": (now - s["created"]) / H,
               "took_h": (_ts(first) - s["created"]) / H if first else None}
        (done if first else todo).append(row)
    return todo, done


def first_name(s):
    n = (s.get("creator_name") or s.get("name") or "").replace("-", " ").strip()
    return n.split()[0].capitalize() if n else "there"


def posting(coach, now=None):
    """Posting checks as of the last scan: {group: [space rows]} (see GROUPS for the order shown)."""
    now = now or time.time()
    out = {k: [] for k in ("idle", "missed_yesterday", "warming", "first_post_due", "no_first_post")}
    for s in spaces(coach):
        if s["lp_linked"] == 0:
            continue                           # no Discord handle on LaunchPoint: posts unknown
        start = s["joined"] or s["created"] or now
        age_d = (now - start) / 86400
        if s["first_post"] is None:
            warm = s["warm_said"] is not None or age_d < WARMUP_DAYS
            if age_d >= FIRST_POST_DUE_DAY:
                out["no_first_post"].append({**s, "age_d": age_d})
            elif age_d >= FIRST_POST_WARN_DAY and not warm:
                out["first_post_due"].append({**s, "age_d": age_d})
            else:
                out["warming"].append({**s, "age_d": age_d})
            continue
        idle_d = (now - s["last_post"]) / 86400 if s["last_post"] else None
        if idle_d is not None and idle_d >= IDLE_DAYS:
            out["idle"].append({**s, "idle_d": idle_d})
        elif not s["posts_yesterday"] and age_d >= 2:
            out["missed_yesterday"].append(s)
    out["idle"].sort(key=lambda s: -s["idle_d"])
    out["no_first_post"].sort(key=lambda s: -s["age_d"])
    return out


GROUPS = [   # guidance only where an approved rule says so (P4); the rest just says what the list is
    ("idle", "🔴 3+ days with no post", "Find out what's blocking them."),
    ("no_first_post", "🔴 Past day 5, no first post", "P4: creators are warned they may be removed with no first post within 5 days of joining."),
    ("missed_yesterday", "🟠 Missed yesterday", "No video uploaded yesterday."),
    ("first_post_due", "🟡 Day 3–5, first post due", "No video yet. P4: the warmup targets 2 days; readiness is the gate."),
    ("warming", "⚪ Warming up", "Joined in the last 2 days, or said they're warming up, and no video yet."),
]


def flags(coach, now=None):
    """{creator Discord username (lower case): [flag labels]} for the creators table (it is keyed by LaunchPoint's
    Discord handle)."""
    now = now or time.time()
    p = posting(coach, now)
    waiting = {i["unit"]["unit_id"] for i in inbox(coach, now) if i["asks"]}
    label = {"idle": "3+ days idle", "no_first_post": "no first post", "missed_yesterday": "missed yesterday",
             "first_post_due": "first post due", "warming": "warming up"}
    out = {}
    for k, rows in p.items():
        for s in rows:
            for name in json.loads(s.get("creator_users") or "[]"):
                out.setdefault(name, []).append(label[k])
    for s in spaces(coach):
        if s["unit_id"] in waiting:
            for name in json.loads(s.get("creator_users") or "[]"):
                out.setdefault(name, []).append("asked you something")
    return out


def today(coach, now=None):
    """Today so far (ET): creators messaged by the coach, creators who posted (as of the last scan), replies waiting,
    new creators not welcomed."""
    now = now or time.time()
    t0 = _day_start(datetime.fromtimestamp(now, config.ET).date())
    sp = spaces(coach)
    _, coach_id, _ = context(coach)
    msgs = messages([s["unit_id"] for s in sp], t0)
    messaged = sum(1 for s in sp if any(m["author"]["id"] == coach_id for m in msgs[s["unit_id"]]))
    scanned = max((s["scanned_at"] or 0 for s in sp), default=0)
    posted = sum(1 for s in sp if s["posts_today"]) if scanned >= t0 else None
    return {"creators": len(sp), "messaged": messaged, "posted": posted, "scanned_at": scanned,
            "waiting": len(ib := inbox(coach, now)), "asks": sum(1 for i in ib if i["asks"]),
            "to_welcome": len(welcomes(coach, now)[0]),
            "live_at": (db.kv_get("live_heartbeat") or {}).get("at")}
