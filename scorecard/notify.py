"""Post-call recaps for coaches, posted to the coach's automations channel in the staff server (campaign settings).

Three kinds, each sent once, a few minutes after the call ends:
  office hours   after each office-hours slot on the coach's schedule ends; a second message lists creators from
                 other teams (other coaches, trial, no team) who were with the coach 10+ min, and staff
                 (admins, QCLs, CS, other coaches) who were there 1+ min; sent only if either list has anyone
  group call     after the Mon/Thu 9:00–9:30 PM ET Weekly Group Call
  1:1            when the creators in a 1:1 (coach + 1–4 of their creators, during a 1:1 slot) have left.
                 Paused: off unless RECAP_KINDS includes one_on_one.

Office-hours and group-call recaps also list every creator in the coach's cohort (team role, staff
excluded) who didn't attend 10+ min. Names are the creator-server nickname (falling back to display name, then
username). Each recap starts with an @-mention of the coach (voice_logger.py); no other pings. Long recaps are split into several messages (Discord's 2,000-character limit).
This module only builds the messages from voice_sessions + the schedules the daily job already read; voice_logger.py
runs it every couple of minutes and posts (or, in dry-run mode, only logs) the result.
"""
import json
import os
from datetime import date, datetime, time as Time, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import Column, String, Table, Text, select

from . import config, db, voice
from .stages import mostly_stage

DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
SETTLE = timedelta(minutes=3)          # wait this long after a call ends before sending (people rejoin)
LOOKBACK = timedelta(hours=2)          # calls that ended longer ago than this are skipped (no backlog after downtime)
OVERRUN_CAP = timedelta(minutes=60)    # office hours end when the coach leaves, at most this long after the slot end
MIN = config.CALL_MIN_SECONDS
# Camera logging started with the voice listener update on Nov 11, 2026 evening; calls before this show no camera stat.
CAMERA_SINCE = datetime(2026, 11, 12, tzinfo=ZoneInfo("America/New_York")).timestamp()

call_notices = Table(
    "call_notices", db.meta,
    Column("key", String(200), primary_key=True),   # e.g. oh:alex:2026-11-10:15:00
    Column("coach", String(40)),
    Column("kind", String(20)),                     # oh / group / one_on_one
    Column("ended_at", String(32)),
    Column("status", String(10)),                   # sent / dry / failed
    Column("text", Text),
    Column("created_at", String(32)),
)


# --- small helpers ------------------------------------------------------------------------------------------------
def ts(s):
    return datetime.fromisoformat(s).timestamp()

# Which recaps go out. Kinds: group, oh, one_on_one.
RECAP_KINDS = {k.strip() for k in os.environ.get("RECAP_KINDS", "group,oh").split(",") if k.strip()}


def et(t):
    return datetime.fromtimestamp(t, config.ET)


def clock(t):
    return et(t).strftime("%-I:%M %p")


def day_label(t):
    return et(t).strftime("%a %b %-d")


def at(d, hhmm, tz):
    h, m = (int(x) for x in hhmm.split(":")[:2])
    return datetime.combine(d, Time(h % 24, m), tz).timestamp()


def overlap(r, lo, hi, now):
    a = max(ts(r["joined_at"]), lo)
    b = min(ts(r["left_at"]) if r["left_at"] else now, hi)
    return max(0.0, b - a)


def team_label(role):
    """A coach's team role → "Alex's team", the trial role → "trial", None → "no team"."""
    if not role:
        return "no team"
    if "trial" in role:
        return "trial"
    coach = next((c for c in config.COACHES if config.team_role(c) == role), None)
    return f"{coach['first']}'s team" if coach else role


def team_order(label):
    """Sort key for the "Other teams" list: coach teams A–Z, then trial, then no team."""
    return (2 if label == "no team" else 1 if label == "trial" else 0, label.lower())


STAFF_ORDER = {"admin": 0, "QCL": 1, "CS": 2, "coach": 3}


def cam_colour(on, total):
    """ANSI colour for a camera fraction: green over 75%, yellow 50–75%, red under 50%."""
    f = on / total if total else 0
    return "32" if f > 0.75 else "33" if f >= 0.5 else "31"


def mins(sec):
    return f"{round(sec / 60)} min"


def is_group_chan(name):
    return "stage" in (name or "") or "weekly-meeting" in (name or "")


def notice_exists(key):
    with db.engine().connect() as c:
        return c.execute(select(call_notices.c.key).where(call_notices.c.key == key)).first() is not None


def record(key, coach, kind, ended_at, status, text):
    db._upsert(call_notices, {"key": key, "coach": coach, "kind": kind, "ended_at": ended_at, "status": status,
                              "text": text, "created_at": db.now_iso()}, ["key"])


def one_on_ones_this_week(slug, now):
    """Qualifying 1:1 recaps already recorded for this coach this week (Mon–Sun ET)."""
    d = et(now).date()
    monday = datetime.combine(d - timedelta(days=d.weekday()), Time(0), config.ET).astimezone(timezone.utc).isoformat()
    with db.engine().connect() as c:
        return len(c.execute(select(call_notices.c.key).where(call_notices.c.coach == slug,
                                                               call_notices.c.kind == "one_on_one",
                                                               call_notices.c.ended_at >= monday)).all())


def schedule_day(slug, d):
    """(day dict, tz) from the coach's latest schedule that applies to d's week (metrics.schedule_cutoff: a schedule
    covers its whole week; Sunday posts are for the next week), from the schedules the daily job read plus
    config.MANUAL_SCHEDULES, or (None, None)."""
    end = datetime.combine(d + timedelta(days=6 - d.weekday()), Time(0), config.ET)
    with db.engine().connect() as c:
        rows = c.execute(select(db.schedules.c.data, db.schedules.c.posted_at)
                         .where(db.schedules.c.coach == slug)).all()
    rows = [(db.clean_schedule(json.loads(data or "{}")), posted) for data, posted in rows]
    rows += [(x["data"], x["posted_at"]) for x in config.MANUAL_SCHEDULES if x["coach"] == slug]
    rows.sort(key=lambda r: datetime.fromisoformat(r[1]) if r[1] else datetime.min.replace(tzinfo=config.ET),
              reverse=True)
    for sched, posted in rows:
        if posted and datetime.fromisoformat(posted) >= end:
            continue
        if sched.get("is_schedule"):
            tz = ZoneInfo(sched.get("timezone") or "America/New_York")
            return next((x for x in sched.get("days", []) if x["day"] == DAYS[d.weekday()]), None), tz
    return None, None


class Roster:
    """Creator-server members from the Discord REST API: names, cohorts, staff. Built by voice_logger.py, refreshed hourly."""

    def __init__(self, members, role_names):
        self.m = {}
        for m in members:
            u = m["user"]
            self.m[u["id"]] = {"name": m.get("nick") or u.get("global_name") or u.get("username") or u["id"],
                               "full": {m.get("nick") or "", u.get("global_name") or "", u.get("username") or ""},
                               "roles": {role_names.get(r, "").lower() for r in m.get("roles", [])},
                               "bot": bool(u.get("bot"))}

    def name(self, uid):
        return self.m[uid]["name"] if uid in self.m else f"user {uid}"

    def staff_label(self, uid):
        """admin / QCL / CS / coach for staff members (bots and non-staff → None)."""
        m = self.m.get(uid)
        if not m or m["bot"]:
            return None
        r = m["roles"]
        if r & config.ADMIN_ROLES:
            return "admin"
        if "quality control lead" in r:
            return "QCL"
        if "content strategist" in r:
            return "CS"
        if "coach" in r:
            return "coach"
        return None

    def is_staff(self, uid):
        m = self.m.get(uid)
        return bool(m) and (m["bot"] or bool(m["roles"] & config.STAFF_ROLES))

    def cohort(self, slug):
        role = config.team_role(slug)
        return {u for u, m in self.m.items() if role in m["roles"] and not m["bot"] and not self.is_staff(u)}

    def coach_id(self, coach):
        """Same rule as the scorecard: a member with the coach role whose name matches the coach's."""
        import re
        norm = lambda x: re.sub(r"[^a-z0-9]", "", (x or "").lower())
        full, first, best = norm(coach["name"]), norm(coach["first"]), None
        for uid, m in self.m.items():
            if "coach" not in m["roles"]:
                continue
            names = {norm(n) for n in m["full"]}
            if full in names or any(n.startswith(full) for n in names if n):
                return uid
            if any(n.startswith(first) for n in names if n):
                best = best or uid
        return best or ""


def no_shows(roster, slug, attended, also_exclude=()):
    missing = sorted((roster.cohort(slug) - set(attended) - set(also_exclude)), key=lambda u: roster.name(u).lower())
    if not missing:
        return []
    return [f"### ❌ Didn't attend ({len(missing)})\n-# " + ", ".join(roster.name(u) for u in missing)]


def short_line(name, short):
    if not short:
        return []
    return [f"### ⏱️ Under 10 min ({len(short)})\n-# " + ", ".join(f"{name(u)} ({mins(s)})" for u, s in short)]


def split_message(text, limit=1900):
    """Split on line breaks (and on ", " inside a very long line) so each part fits in one Discord message."""
    parts, cur = [], ""
    pieces = []
    for line in text.split("\n"):
        while len(line) > limit:
            cut = line.rfind(", ", 0, limit)
            cut = cut if cut > 0 else limit
            pieces.append(line[:cut + 1])
            line = line[cut + 2:]
        pieces.append(line)
    for line in pieces:
        if cur and len(cur) + 1 + len(line) > limit:
            parts.append(cur)
            cur = line
        else:
            cur = f"{cur}\n{line}" if cur else line
    if cur:
        parts.append(cur)
    return parts


# --- the three recaps -----------------------------------------------------------------------------------------------
class Recaps:
    """Find calls that just ended and build their messages. `name(uid)` returns a member's server nickname."""

    def __init__(self, rows, now, roster, cams=()):
        self.rows = rows
        self.cams = list(cams)
        self.now = now
        self.roster = roster
        self.name = roster.name

    def due(self, end):
        return end + SETTLE.total_seconds() <= self.now and end >= self.now - LOOKBACK.total_seconds()

    def coach_left(self, coach_id, lo, hi):
        """Office hours end when the coach leaves: (end, still_on), see voice.host_end."""
        return voice.host_end(self.rows, [coach_id], lo, hi, self.now, gap=SETTLE.total_seconds(),
                              cap=OVERRUN_CAP.total_seconds())

    def team(self, slug, coach_id):
        role = config.team_role(slug)
        return [r for r in self.rows if r["team_role"] == role and r["user_id"] != coach_id
                and not self.roster.is_staff(r["user_id"])]

    def cam_secs(self, uid, windows):
        """Seconds uid had their camera on during these [(channel_id, start, end)] windows."""
        sec = 0.0
        for r in self.cams:
            if r["user_id"] != uid:
                continue
            a0, b0 = ts(r["on_at"]), ts(r["off_at"]) if r["off_at"] else self.now
            sec += sum(max(0.0, min(b0, b) - max(a0, a)) for ch, a, b in windows if ch == r["channel_id"])
        return sec

    def lines(self, items, windows, lo, camera=True):
        """Attendee rows for [(uid, label or None, seconds on the call)].
        From Nov 12 (camera logging) the rows go in one ```ansi block so the camera fraction can be coloured: green over 75% of their time on the call, yellow 50–75%, red under 50%.
        Desktop Discord shows the colours; the mobile app shows the same text without colour."""
        # no camera column when the call was in a stage
        if lo < CAMERA_SINCE or not camera or mostly_stage(windows):
            return [f"**{self.name(u)}**" + (f" · {lab}" if lab else "") + f" · {mins(s)}" for u, lab, s in items]
        rows = []
        for u, lab, s in items:
            on = min(self.cam_secs(u, windows), s)
            colour = cam_colour(on, s)
            who = self.name(u) + (f" · {lab}" if lab else "")
            pct = round(100 * on / s) if s else 0
            rows.append((who, f"\u001b[1;{colour}mcamera {round(on / 60)}/{max(1, round(s / 60))} min ({pct}%)\u001b[0m"))
        w = max(len(who) for who, _ in rows)
        return ["```ansi"] + [f"{who.ljust(w)}  {cam}" for who, cam in rows] + ["```"]

    def per_user(self, rows, lo, hi):
        out = {}
        for r in rows:
            out[r["user_id"]] = out.get(r["user_id"], 0) + overlap(r, lo, hi, self.now)
        return out

    def office_hours(self, coach, coach_id, d, slots, tz):
        out = []
        for slot in slots:
            lo = at(d, slot["start"], tz)
            hi = at(d, slot["end"], tz) if slot.get("end") else lo + 3600
            hi, still_on = self.coach_left(coach_id, lo, hi)
            if still_on or not self.due(hi):
                continue
            key = f"oh:{coach['slug']}:{d.isoformat()}:{slot['start']}"
            # only time in the same channel as the coach, while the coach was there (voice.py)
            spans = voice.coach_spans(self.rows, coach_id, lo, hi, self.now)
            coach_sec = sum(b - a for _, _, a, b in spans)
            where = ", ".join(voice.shown_channels(spans))
            creators = voice.per_user_with_coach(self.team(coach["slug"], coach_id), spans, self.now)
            win = [(ch, a, b) for ch, _, a, b in spans]
            came = sorted(((u, s) for u, s in creators.items() if s >= MIN), key=lambda x: -x[1])
            short = sorted(((u, s) for u, s in creators.items() if 0 < s < MIN), key=lambda x: -x[1])
            head = (f"## 🎙️ Office hours recap · {day_label(lo)}\n-# {clock(lo)}–{clock(hi)} ET"
                    + (f" · {where}" if where else ""))
            blocks = [head]
            if coach_sec <= 0:
                blocks.append("You weren't in a voice channel during office hours, so no creators could be counted.")
            else:
                # "on from X to Y": the coach's actual stretch in the office-hours channel(s), not
                # clipped to the slot, so early starts and overruns show
                shown = set(voice.shown_channels(spans)) or {n for _, n, _, _ in spans}
                mine = [r for r in self.rows if r["user_id"] == coach_id and r["channel_name"] in shown
                        and overlap(r, lo, hi, self.now) > 0]
                on_from = min(ts(r["joined_at"]) for r in mine)
                on_to = max(ts(r["left_at"]) if r["left_at"] else self.now for r in mine)
                on = (f"You were on from **{clock(on_from)}** to **{clock(on_to)}** "
                      f"({round((on_to - on_from) / 60)} min)")      # call length
                if came:
                    n = f"{len(came)} creator{'s' if len(came) != 1 else ''}"
                    blocks.append("\n".join([f"{on} and you had **{n}** join for 10+ min:"]
                                             + self.lines([(u, None, s) for u, s in came], win, lo,
                                                          camera=not mostly_stage(win))))
                else:
                    blocks.append(f"{on} and none of your creators joined for 10+ min.")
            if coach_sec > 0:
                blocks += short_line(self.name, short)
                blocks += no_shows(self.roster, coach["slug"], [u for u, _ in came], [u for u, _ in short])
            # Other teams + staff, now in the same card as the recap: creators from other teams (other coaches, trial, no team) with the coach 10+ min.
            if coach_sec > 0:
                own = config.team_role(coach)
                others = voice.per_user_with_coach(
                    [r for r in self.rows if r["user_id"] != coach_id and r["team_role"] != own
                     and not self.roster.is_staff(r["user_id"])], spans, self.now)
                team_of = {r["user_id"]: r["team_role"] for r in self.rows}
                # grouped by team, then most minutes first
                extra = sorted(((u, s) for u, s in others.items() if s >= MIN),
                               key=lambda x: (team_order(team_label(team_of.get(x[0]))), -x[1]))
                # Staff section: admins, QCLs, CS and other coaches with the coach 1+ min
                staff = voice.per_user_with_coach(
                    [r for r in self.rows if r["user_id"] != coach_id and self.roster.is_staff(r["user_id"])
                     and self.roster.staff_label(r["user_id"])], spans, self.now)
                staff = sorted(((u, s) for u, s in staff.items() if s >= 60),
                               key=lambda x: (STAFF_ORDER.get(self.roster.staff_label(x[0]), 9), -x[1]))
                sections = []
                if extra:
                    n = f"{len(extra)} creator{'s' if len(extra) != 1 else ''}"
                    sections.append("\n".join([f"### 🔀 Other teams ({len(extra)})", "-# creators from other teams who joined you for 10+ min"]
                                    + self.lines([(u, team_label(team_of.get(u)), s) for u, s in extra], win, lo)))
                if staff:
                    sections.append("\n".join([f"### 🛡️ Staff on the call ({len(staff)})"]
                                    + self.lines([(u, self.roster.staff_label(u), s) for u, s in staff], win, lo)))
                blocks += sections
            out.append((key, "oh", hi, "\n\n".join(blocks)))
        return out

    def group_call(self, coach, coach_id, d):
        if d.weekday() not in config.GROUP_CALL_DAYS:
            return []
        lo, hi = at(d, config.GROUP_CALL_START, config.ET), at(d, config.GROUP_CALL_END, config.ET)
        # ends when the host (call_hosts) leaves the group call channels
        chans = {r["channel_id"] for r in self.rows if is_group_chan(r["channel_name"] or "")}
        hi, still_on = voice.host_end(self.rows, config.CALL_HOSTS, lo, hi, self.now, chans,
                                      SETTLE.total_seconds(), OVERRUN_CAP.total_seconds())
        if still_on or not self.due(hi):
            return []
        key = f"group:{coach['slug']}:{d.isoformat()}"
        creators = self.per_user([r for r in self.team(coach["slug"], coach_id) if is_group_chan(r["channel_name"])],
                                 lo, hi)
        came = sorted(((u, s) for u, s in creators.items() if s >= MIN), key=lambda x: -x[1])
        short = sorted(((u, s) for u, s in creators.items() if 0 < s < MIN), key=lambda x: -x[1])
        win = [(ch, lo, hi) for ch in {r["channel_id"] for r in self.rows if is_group_chan(r["channel_name"] or "")}]
        blocks = [f"## 📣 Group call recap · {day_label(lo)}\n-# {clock(lo)}–{clock(hi)} ET · Weekly Group Call"]
        if came:
            n = f"{len(came)} creator{'s' if len(came) != 1 else ''}"
            # no camera column: creators are audience on the stage and can't turn their camera on
            blocks.append("\n".join([f"You had **{n}** attend for 10+ min:"] +
                                    self.lines([(u, None, s) for u, s in came], win, lo, camera=False)))
        else:
            blocks.append("None of your creators attended for 10+ min.")
        blocks += short_line(self.name, short)
        blocks += no_shows(self.roster, coach["slug"], [u for u, _ in came], [u for u, _ in short])
        return [(key, "group", hi, "\n\n".join(blocks))]

    def one_on_ones(self, coach, coach_id, d, slots, tz):
        """A 1:1 = coach + 1–4 of their creators in the same voice channel during a 1:1 slot, at least one creator
        with 10+ min alongside the coach. Creators whose time with the coach overlaps belong to the same call; a new
        call starts when a different group joins after the previous one left."""
        out = []
        for slot in slots:
            lo = at(d, slot["start"], tz)
            hi = at(d, slot["end"], tz) if slot.get("end") else lo + 3600
            mine = [r for r in self.rows if r["user_id"] == coach_id and overlap(r, lo, hi, self.now) > 0]
            for c in mine:
                c_lo, c_hi = max(ts(c["joined_at"]), lo), (ts(c["left_at"]) if c["left_at"] else self.now)
                # creator stretches alongside the coach in this channel, starting during the slot
                segs = []
                for r in self.team(coach["slug"], coach_id):
                    if r["channel_id"] != c["channel_id"]:
                        continue
                    a, b = max(ts(r["joined_at"]), c_lo), min(ts(r["left_at"]) if r["left_at"] else self.now, c_hi)
                    if b > a and a < hi:
                        segs.append((a, b, r["user_id"], r["left_at"] is None and c["left_at"] is None))
                segs.sort()
                calls, cur = [], None
                for a, b, uid, open_ in segs:
                    if cur and a <= cur["end"]:
                        cur["end"] = max(cur["end"], b)
                        cur["open"] = cur["open"] or open_
                        cur["who"][uid] = cur["who"].get(uid, 0) + (b - a)
                    else:
                        cur = {"start": a, "end": b, "open": open_, "who": {uid: b - a}}
                        calls.append(cur)
                for call in calls:
                    if call["open"] or not self.due(call["end"]):
                        continue
                    who = sorted(call["who"].items(), key=lambda x: -x[1])
                    if not (1 <= len(who) <= 4) or who[0][1] < MIN:
                        continue
                    started = datetime.fromtimestamp(call["start"], timezone.utc).isoformat(timespec="seconds")
                    key = f"1on1:{coach['slug']}:{c['channel_id']}:{started}"
                    out.append((key, "one_on_one", call["end"], who, c["channel_name"], call["start"]))
        return out

    def one_on_one_text(self, who, channel, start, end, done_this_week):
        names = [self.name(u) for u, _ in who]
        n = done_this_week + 1
        blocks = [f"**1:1 recap: {day_label(start)}, {clock(start)}–{clock(end)} ET** ({channel})",
                 "With: " + ", ".join(f"{self.name(u)} ({mins(s)})" for u, s in who),
                 f"This counts as 1 of your 9 calls this week (3 h target). That's {n} so far."]
        chans = " and ".join(f"{x}'s" for x in names) if len(names) <= 2 else \
            ", ".join(f"{x}'s" for x in names[:-1]) + f" and {names[-1]}'s"
        blocks.append(f"**Next step:** post your Granola notes link in {chans} channel{'s' if len(names) > 1 else ''}.")
        return "\n\n".join(blocks)


def build(roster, now):
    """Every recap that is due now and not yet recorded: [(key, slug, kind, ended_ts, text)]."""
    coaches = [(c, roster.coach_id(c)) for c in config.COACHES]
    since = datetime.fromtimestamp(now - 36 * 3600, timezone.utc).isoformat()
    until = datetime.fromtimestamp(now, timezone.utc).isoformat()
    rec = Recaps(db.voice_rows(since, until), now, roster, db.camera_rows(since, until))
    today = et(now).date()
    out = []
    for coach, coach_id in coaches:
        if not coach_id:
            continue
        slug = coach["slug"]
        for d in (today - timedelta(days=1), today):
            day, tz = schedule_day(slug, d)
            items = rec.group_call(coach, coach_id, d) if "group" in RECAP_KINDS else []
            if day and "oh" in RECAP_KINDS:
                items += rec.office_hours(coach, coach_id, d, day.get("office_hours") or [], tz)
            for key, kind, end, text in items:
                if not notice_exists(key):
                    out.append((key, slug, kind, end, text))
            if day and "one_on_one" in RECAP_KINDS:
                for key, kind, end, who, chan, start in rec.one_on_ones(coach, coach_id, d, day.get("one_on_ones") or [], tz):
                    if not notice_exists(key):
                        text = rec.one_on_one_text(who, chan, start, end, one_on_ones_this_week(slug, now))
                        out.append((key, slug, kind, end, text))
    return out
