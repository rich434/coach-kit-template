"""Turn collected Discord data into the agreed metrics, one (date, coach, metric) row at a time.

Metric keys (dashboard labels live in dashboard.py):
  checkins            3 check-ins at the coach's scheduled times (−30/+60 min)          pass/fail
  reply_15h           creator messages answered within 15 h                               pass/fail
  reply_by_coach      share of those answers written by the coach (vs other staff)        info
  morning_checkin     open creator spaces messaged in the morning check-in window          pass/fail
  announcement_posts  posts in the coach's announcements channel                           info
  win_shoutouts       25k+ videos uploaded that day that got a coach shout-out in 🏆 wins       pass
  wins_posted         wins the coach posted in 🏆 wins channels (not replies)                info
  top_phrases         the coach's 10 most-repeated phrases, last 7 days (detail "count|phrase") info
  wins_replies        coach replies to posts in 🏆 wins channels                              info
  wins_tagged         times someone else @'d the coach in 🏆 wins channels                    info
  reply_quality       creator questions given a substantive answer (Claude)                ranked
  weekly_schedule     this week's schedule posted (Sun before → Sat)                        pass/fail
  oh_morning_reminder office-hours reminder sent that morning                              pass/fail
  oh_last_reminder    office-hours reminder 0–20 min before start                          pass/fail
  attendance          creators at office hours / group call (Mon+Thu 9–9:30 PM ET), voice   info
  coach_oh_hosted     coach in voice 10+ min during each office-hours slot (voice)         colored, not in overall
  oh_minutes          how long hosted office hours ran (coach voice time, 15 min before to 60 min after)   info
  oh_creator_minutes  creators at office hours × how long each stayed with the coach, added up (voice)   info
  new_creators        new creator channels/threads                                         info
  first_contact       new creators messaged by the coach within 24 h                       pass/fail
  follow_ups          creators quiet 24 h (no message, no LP post) followed up within 24 h  pass/fail (hidden Nov 14)
  reengaged           creators quiet 24 h who posted a new video within the next 48 h       pass/fail
  escalate_72h        creators with no message AND no post for 72 h raised with management by 96 h pass/fail
  posts / viral_10k / viral_1m   LaunchPoint, videos uploaded that day                     ranked
"""
import re
import statistics
from datetime import datetime, time as Time, timedelta, timezone
from zoneinfo import ZoneInfo

from .phrases import top_phrases
from . import ai, config, db, voice
from . import clock as sclock      # the scan's clock (not the clock() time formatter below)
from .collect import norm

H = 3600
OH_RE = re.compile(r"office\s*hours?|\boh\b|o\.h\.", re.I)
ACK_RE = re.compile(r"^(thanks?( you)?|ty|tysm|ok(ay)?|k|bet|got it|gotcha|sounds good|no worries|appreciate (it|you)|will do|for sure|lol|lmao|haha|yes|yep|👍|🙏|🔥|❤️|💯|[\W_])+[\s!.]*$", re.I)
BOOKING_RE = re.compile(r"calendly\.com|cal\.com|calendar\.app\.google|calendar\.google|booking", re.I)
DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]


def day_bounds(d, tz=config.ET):
    start = datetime.combine(d, Time(0), tz)
    return start.timestamp(), (start + timedelta(days=1)).timestamp()


def schedule_cutoff(d, tz=config.ET):
    """Schedules posted before this timestamp can apply to day d: the Sunday 12:00 AM ET that ends d's Mon–Sat.
    A schedule covers its whole week, Monday included; one posted on a Sunday (they're due Sunday 11:59 pm ET) is for
    the week that starts the next day."""
    return datetime.combine(d + timedelta(days=6 - d.weekday()), Time(0), tz).timestamp()


def manual_schedules(slug):
    """config.MANUAL_SCHEDULES for one coach, with `ts` (epoch seconds) from posted_at."""
    return [dict(x, ts=datetime.fromisoformat(x["posted_at"]).timestamp())
            for x in config.MANUAL_SCHEDULES if x["coach"] == slug]


class _ManualPost:
    """Stands in for the Discord message of a manual schedule (only id, ts and author are used)."""
    def __init__(self, id, ts, author):
        self.id, self.ts, self.author = id, ts, author


def at(d, hhmm, tz):
    h, m = (int(x) for x in hhmm.split(":")[:2])
    return datetime.combine(d, Time(h % 24, m), tz).timestamp()


def clock(ts, tz=config.ET):
    return datetime.fromtimestamp(ts, tz).strftime("%-I:%M %p")


def short(text, n=80):
    text = re.sub(r"\s+", " ", text or "").strip()
    return text if len(text) <= n else text[: n - 1] + "…"


class Scorer:
    def __init__(self, world, now_ts, use_ai=True, log=print):
        self.w = world
        self.now = now_ts
        self.use_ai = use_ai
        self.log = log
        # LaunchPoint uploads per Discord user id ({uid: [upload ts]}) and the set of Discord ids linked on LaunchPoint.
        # None = LaunchPoint wasn't read, so ghosting falls back to Discord silence only.
        self.uploads = None
        self.lp_linked = set()

    # --- shared helpers --------------------------------------------------
    def coach_msgs(self, t, include_units=True):
        out = [m for m in t.team_msgs if m.author == t.coach_id]
        if include_units:
            for u in t.units:
                out += [m for m in u.msgs if m.author == t.coach_id]
        return sorted(out, key=lambda m: m.ts)

    def is_creator_msg(self, m):
        return not m.bot and not self.w.is_staff(m.author)

    def schedule_for(self, t, d):
        """The coach's most recent schedule that applies to d's week (see schedule_cutoff): a schedule posted Sunday
        through Saturday covers the Mon–Sun week it belongs to, Monday included. Older ones still apply when
        nothing newer exists: many coaches post once and say "same schedule going forward". Looks in the schedule
        channel, in the announcements channel for posts that mention a schedule, and in config.MANUAL_SCHEDULES."""
        end = schedule_cutoff(d)
        cands = list(t.schedule_msgs) + [m for m in t.team_msgs if m.channel == t.announcements
                                          and re.search(r"schedule", m.content, re.I)]
        manual = {x["id"]: x for x in manual_schedules(t.coach["slug"])}
        last_unread = None
        items = list({m.id: m for m in cands}.values()) + list(manual.values())
        for m in sorted(items, key=lambda m: -(m["ts"] if isinstance(m, dict) else m.ts)):
            if isinstance(m, dict):
                if m["ts"] < end and m["data"].get("is_schedule"):
                    return m["data"], _ManualPost(m["id"], m["ts"], t.coach_id)
                continue
            if m.ts >= end or m.author != t.coach_id:
                continue
            imgs = [a for a in m.attachments if a["type"].startswith("image") or
                    a["name"].lower().endswith((".png", ".jpg", ".jpeg", ".webp"))]
            if not imgs:
                continue
            data = db.get_schedule(m.id)
            if data is None:
                if not self.use_ai:
                    last_unread = last_unread or m
                    continue
                try:
                    data = ai.read_schedule(imgs[0]["url"], m.id)
                except Exception as e:
                    self.log(f"  ! couldn't read {t.coach['first']}'s schedule image: {e}")
                    continue
                db.save_schedule(m.id, t.coach["slug"], datetime.fromtimestamp(m.ts, config.ET).isoformat(), data)
            if data.get("is_schedule"):
                return data, m
        return None, last_unread

    def sched_day(self, sched, d):
        tz = ZoneInfo(sched.get("timezone") or "America/New_York")
        name = DAYS[d.weekday()]
        day = next((x for x in sched.get("days", []) if x["day"] == name), None)
        return day, tz

    # --- per-coach scoring -------------------------------------------------
    def score(self, t, d, lp=None):
        slug = t.coach["slug"]
        rows = []

        def save(metric, value, total=None, passed=None, detail=None):
            rows.append(metric)
            db.save_metric(d.isoformat(), slug, metric, value, total, passed, detail)

        if not t.coach_id:
            self.log(f"  ! no Discord user found for coach {t.coach['name']}")
        start, end = day_bounds(d)
        sched, sched_msg = self.schedule_for(t, d)
        sop_note = []
        if sched:
            day, tz = self.sched_day(sched, d)
        else:
            # no schedule posted: judge check-ins on the SOP standard; office hours have no SOP times, so not scored
            day = {"checkins": list(config.SOP_CHECKINS), "office_hours": [], "one_on_ones": []}
            tz = ZoneInfo(config.SOP_TIMEZONE)
            sop_note = ["No schedule posted: judged on the SOP standard (12 PM, 5 PM, 9 PM ET)"]
        cmsgs = self.coach_msgs(t)
        team_ids = {t.announcements, t.general}
        broadcast = [m for m in cmsgs if m.channel in team_ids]

        # 1. check-ins at scheduled times
        if day and day.get("checkins"):
            missed, hits = [], 0
            for hhmm in day["checkins"]:
                ts = at(d, hhmm, tz)
                lo, hi = ts - config.CHECKIN_BEFORE_MIN * 60, ts + config.CHECKIN_AFTER_MIN * 60
                if hi > self.now:
                    continue
                if any(lo <= m.ts <= hi for m in cmsgs):
                    hits += 1
                else:
                    missed.append(f"Missed {clock(ts, tz)} check-in (no message {clock(lo, tz)}–{clock(hi, tz)})")
            due = hits + len(missed)
            age = (end - sched_msg.ts) / 86400 if (sched and sched_msg) else 0
            if age > 8:
                missed.insert(0, f"Using schedule posted {datetime.fromtimestamp(sched_msg.ts, config.ET):%b %-d} "
                                 f"({age:.0f} days old)")
            if due:
                save("checkins", hits, due, not [x for x in missed if x.startswith("Missed")], sop_note + missed)
        else:
            save("checkins", None, None, None,
                 ["Schedule image found but not read (AI checks off)" if (not sched and sched_msg) else
                  "No schedule image found in the schedule channel" if not sched else "No check-ins on the schedule today"])

        # 2. replies within 15 h. A "run" is a creator's message(s) until the next staff reply.
        runs = []
        for u in t.units:
            pending, run_text, last_run = None, [], None
            for m in u.msgs:
                if self.is_creator_msg(m):
                    last_run = None
                    if pending is None:
                        pending, run_text = m, []
                    run_text.append(m)
                elif self.w.is_staff(m.author) and not m.bot:
                    if pending is not None:
                        last_run = None
                        if start - 2 * 86400 <= pending.ts < end:   # clock is checked against day d below
                            last_run = {"unit": u, "start": pending, "msgs": run_text, "reply": m, "burst": [m]}
                            runs.append(last_run)
                        pending = None
                    elif last_run is not None and len(last_run["burst"]) < 4 and m.ts - last_run["reply"].ts < 1800:
                        last_run["burst"].append(m)            # the rest of the coach's answer
            if pending is not None and start - 2 * 86400 <= pending.ts < end:
                runs.append({"unit": u, "start": pending, "msgs": run_text, "reply": None})
        for r in runs:
            r["text"] = " / ".join(m.text or "[attachment]" for m in r["msgs"])
        pairs = [{"id": r["start"].id,
                  "creator": [f"{i}: {short(m.text or '[attachment]', 200)}" for i, m in enumerate(r["msgs"][:12])],
                  "reply": short(" / ".join(m.text or "[attachment]" for m in r.get("burst", [])), 600)} for r in runs]
        verdicts = {}
        if self.use_ai and pairs:
            try:
                verdicts = ai.judge_replies(pairs)
            except Exception as e:
                self.log(f"  ! reply check failed for {t.coach['first']}: {e}")
        for r in runs:   # the clock starts at the first creator message that needs a reply
            v = verdicts.get(r["start"].id)
            if v is not None:
                i = v.get("first_needing_reply", 0)
                r["clock"] = r["msgs"][i] if 0 <= i < len(r["msgs"]) else None
            else:
                r["clock"] = next((m for m in r["msgs"] if not ACK_RE.match((m.text or "[attachment]").strip())), None)
        on_time, late, by_coach, answered, late_detail, waits = 0, 0, 0, 0, [], []
        for r in runs:
            st = r["clock"]
            if st is None or not (start <= st.ts < end):
                continue
            if r["reply"] is None and self.now <= st.ts + config.REPLY_HOURS * H:
                continue                       # not due yet; settled on a later run
            u = r["unit"]
            if r["reply"]:
                wait = (r["reply"].ts - st.ts) / H
                waits.append(wait)
                answered += 1
                by_coach += r["reply"].author == t.coach_id
                if wait <= config.REPLY_HOURS:
                    on_time += 1
                    continue
                late_detail.append(f"#{u.name}: waited {wait:.1f} h ({clock(st.ts)}) — “{short(r['text'], 200)}”")
            else:
                late_detail.append(f"#{u.name}: unanswered {(self.now - st.ts) / H:.0f} h ({clock(st.ts)}) — “{short(r['text'], 200)}”")
            late += 1
        if on_time + late:
            save("reply_15h", on_time, on_time + late, late == 0, late_detail)
        if answered:
            save("reply_by_coach", by_coach, answered)
        if waits:     # every answered reply's wait, so the dashboard can take a weekly median
            save("reply_hours", round(statistics.median(waits), 2), len(waits), None, [",".join(f"{x:.2f}" for x in waits)])

        # 3. morning check-in reaches every open creator space
        if day and day.get("checkins"):
            times = sorted(at(d, x, tz) for x in day["checkins"])
            w_lo = times[0] - config.CHECKIN_BEFORE_MIN * 60
            w_hi = times[1] if len(times) > 1 else times[0] + 5 * H
        else:
            w_lo, w_hi = at(d, "06:00", config.ET), at(d, "14:00", config.ET)
        if w_hi <= self.now:
            open_units = [u for u in t.units if u.open and u.created < w_lo]
            reached = [u for u in open_units if any(w_lo <= m.ts <= w_hi and m.author == t.coach_id for m in u.msgs)]
            missed = sorted(f"#{u.name}" for u in open_units if u not in reached)
            note = sop_note
            if open_units:
                save("morning_checkin", len(reached), len(open_units), not missed,
                     note + ([f"Not messaged {clock(w_lo, tz)}–{clock(w_hi, tz)}: " + ", ".join(missed)] if missed else []))

        # 4. content-strategy relays: removed

        # 5. announcement posts (info)
        save("announcement_posts", sum(1 for m in cmsgs if m.channel == t.announcements and start <= m.ts < end))

        # 5b. wins channels: wins the coach posts, creator wins they reply to, times they're @'d
        wins = [m for ch in config.WINS_CHANNELS for m in self.w.community.get(ch, []) if start <= m.ts < end and not m.bot]
        mine = [m for m in wins if m.author == t.coach_id]
        is_reply = lambda m: bool(m.ref_channel) and not m.forwarded
        posted = [m for m in mine if not is_reply(m)]
        replied = [m for m in mine if is_reply(m)]
        tagged = [m for m in wins if m.author != t.coach_id
                  and (f"<@{t.coach_id}>" in m.content or f"<@!{t.coach_id}>" in m.content)]
        fmt = lambda m: f"{datetime.fromtimestamp(m.ts, config.ET):%a %-I:%M %p} #{m.channel}: {short(m.text or '[attachment]', 80)}"
        save("wins_posted", len(posted), None, None, [fmt(m) for m in posted][:20])
        save("wins_replies", len(replied), None, None, [fmt(m) for m in replied][:20])
        save("wins_tagged", len(tagged), None, None, [fmt(m) for m in tagged][:20])

        # 5c. most-repeated phrases, last 7 days ending d: detail lines are "count|phrase"
        wk = [m.text or m.content for m in cmsgs if end - 7 * 86400 <= m.ts < end]
        save("top_phrases", len(wk), None, None, [f"{c}|{p}" for p, c in top_phrases(wk, n=10)])   # top 10

        # 6. reply quality (Claude): of the creator questions asked on day d, how many got a substantive answer
        qs = []
        for r in runs:
            v = verdicts.get(r["start"].id) or {}
            st = r["clock"]
            if not v.get("is_question") or st is None or not (start <= st.ts < end):
                continue
            if r["reply"] is None and self.now <= st.ts + config.REPLY_HOURS * H:
                continue
            qs.append((r, v["verdict"]))
        if qs:
            # graded against the SOP rubric (ai.ANSWER_PROMPT). Unanswered questions are "not an answer" without a call.
            items = [{"id": r["start"].id, "creator": short(r["text"], 600),
                      "reply": short(" / ".join(m.text or "[attachment]" for m in r["burst"]), 1500),
                      "rest_of_conversation": self.followup(r, t)}
                     for r, _ in qs if r["reply"]]
            grades = {}
            try:
                grades = ai.grade_answers(items) if items else {}
            except Exception as e:
                self.log(f"  ! answer grading failed for {t.coach['first']}: {e}")
            if items and not grades:      # grading failed: fall back to the simple answered / not answered check
                good = sum(1 for _, verdict in qs if verdict == "substantive")
                detail = ["Rubric grading failed this run: simple answered / not answered check used"]
            else:
                counts = {"strong": 0, "substantive": 0, "weak": 0, "not_an_answer": 0}
                detail = []
                for r, _ in qs:
                    g = grades.get(r["start"].id) if r["reply"] else \
                        {"verdict": "not_an_answer", "missed": ["G1"], "note": "No reply", "points": "0"}
                    if not g:
                        continue
                    counts[g["verdict"]] += 1
                    if g["verdict"] in ("weak", "not_an_answer"):
                        # full texts, as graded
                        reply = short(" / ".join(m.text or "[attachment]" for m in r["burst"]), 1500) if r["reply"] else "no reply"
                        detail.append(f"{g['verdict'].replace('_', ' ').capitalize()} in #{r['unit'].name}: "
                                      f"“{short(r['text'], 600)}” → “{reply}”. Missed: "
                                      f"{'; '.join(ai.RUBRIC[x] for x in g['missed'] if x in ai.RUBRIC)}. {g.get('note', '')}")
                good = counts["strong"] + counts["substantive"]
                detail.insert(0, f"{counts['strong']} strong · {counts['substantive']} substantive · "
                                 f"{counts['weak']} weak · {counts['not_an_answer']} not an answer")
                qs = [q for q in qs if not q[0]["reply"] or q[0]["start"].id in grades]
            save("reply_quality", good, len(qs), None, detail[:25])

        # 7. over-escalation: removed

        # 8. this week's schedule. Same week rule as check-ins (config, Nov 10): posted Mon–Sat →
        # that week, posted Sunday → the next week. So the window for a week is its Sunday-before through its Saturday.
        # Image posts in the schedule channel plus config.MANUAL_SCHEDULES. Saved once: on the Monday if posted the
        # Sunday before, else on the day it was posted. Nothing by the end of Saturday → a miss, saved on the Sunday.
        mon = d - timedelta(days=d.weekday())
        wk_lo = day_bounds(mon - timedelta(days=1))[0]                  # Sunday before
        wk_hi = day_bounds(mon + timedelta(days=5))[1]                  # end of Saturday
        cands = [(m.ts, m.content or "") for m in t.schedule_msgs if m.author == t.coach_id and m.attachments]
        cands += [(x["ts"], "") for x in manual_schedules(t.coach["slug"])]
        cands = sorted(c for c in cands if wk_lo <= c[0] < wk_hi)
        if cands:
            first_ts, content = cands[0]
            posted_on = datetime.fromtimestamp(first_ts, config.ET).date()
            if max(posted_on, mon) == d:
                link = "with" if BOOKING_RE.search(content) else "without"
                save("weekly_schedule", 1, 1, True,
                     [f"Posted {datetime.fromtimestamp(first_ts, config.ET):%a %b %-d, %-I:%M %p} ET, {link} 1:1 booking link"])
        elif d.weekday() == 6 and day_bounds(d - timedelta(days=1))[1] <= self.now:
            save("weekly_schedule", 0, 1, False, ["No schedule posted for this week"])

        # 9–10. office-hours reminders, 11. attendance
        ohs = (day or {}).get("office_hours") or []
        if ohs:
            morning_hits, last_hits, m_detail, l_detail, due_m, due_l = 0, 0, [], [], 0, 0
            mid = sorted(at(d, x, tz) for x in day.get("checkins") or ["12:00"])
            morning_end = mid[1] if len(mid) > 1 else at(d, "14:00", tz)
            oh_msgs = [m for m in cmsgs if OH_RE.search(m.text)]
            for slot in ohs:
                s_ts = at(d, slot["start"], tz)
                if s_ts > self.now:
                    continue
                due_m += 1
                due_l += 1
                local_start = day_bounds(d, tz)[0]
                if any(local_start <= m.ts <= min(morning_end, s_ts) for m in oh_msgs):
                    morning_hits += 1
                else:
                    m_detail.append(f"No morning reminder for {clock(s_ts, tz)} office hours")
                hit = next((m for m in oh_msgs if s_ts - config.OH_LAST_REMINDER_MIN * 60 <= m.ts <= s_ts), None)
                if hit:
                    last_hits += 1
                else:
                    l_detail.append(f"No reminder 0–{config.OH_LAST_REMINDER_MIN} min before {clock(s_ts, tz)} office hours")
            if due_m:
                save("oh_morning_reminder", morning_hits, due_m, not m_detail, m_detail)
                save("oh_last_reminder", last_hits, due_l, not l_detail, l_detail)
        self.attendance(t, d, ohs, tz, save)

        # 12–13. new creators and first contact
        new_units = [u for u in t.units if start <= u.created < end]
        save("new_creators", len(new_units), None, None, [f"#{u.name}" for u in new_units])
        fc_ok, fc_due, fc_detail, fc_hours = 0, 0, [], []
        for u in new_units:
            first = next((m for m in u.msgs if m.author == t.coach_id and m.ts >= u.created), None)
            if first:
                hrs = (first.ts - u.created) / H
                fc_hours.append(hrs)
                fc_due += 1
                if hrs <= config.FIRST_CONTACT_HOURS:
                    fc_ok += 1
                else:
                    fc_detail.append(f"#{u.name}: first message after {hrs:.1f} h")
            elif self.now > u.created + config.FIRST_CONTACT_HOURS * H:
                fc_due += 1
                fc_detail.append(f"#{u.name}: no coach message yet ({(self.now - u.created) / H:.0f} h)")
        if fc_due:
            if fc_hours:
                fc_detail.insert(0, f"Median {statistics.median(fc_hours):.1f} h to first message")
            save("first_contact", fc_ok, fc_due, fc_ok == fc_due, fc_detail)
        if fc_hours:  # weekly median on the dashboard
            save("first_contact_hours", round(statistics.median(fc_hours), 2), len(fc_hours), None,
                 [",".join(f"{x:.2f}" for x in fc_hours)])

        # 14–15. follow-ups after 24 h quiet, escalation after 72 h silent
        fu_ok, fu_due, fu_detail, fu_counts = 0, 0, [], []
        re_ok, re_due, re_detail = 0, 0, []
        esc_due = []
        for u in t.units:
            if not u.open:
                continue
            marks = [u.created] if self.w.since <= u.created else []
            marks += [m.ts for m in u.msgs if self.is_creator_msg(m)]
            marks = sorted(set(marks))
            # quiet = no message AND no LaunchPoint post: a creator still posting isn't quiet
            q_marks = sorted(set(marks + ([ts for c in u.creator_ids for ts in self.uploads.get(c, [])
                                            if self.w.since <= ts <= self.now] if self.uploads is not None else [])))
            ups = sorted(ts for c in u.creator_ids for ts in (self.uploads or {}).get(c, []))
            for i, last in enumerate(q_marks):
                nxt = q_marks[i + 1] if i + 1 < len(q_marks) else float("inf")
                # quiet 24 h crossing on day d
                q = last + config.QUIET_HOURS * H
                # brought back: a new LaunchPoint video within REENGAGE_HOURS of going quiet; a message
                # alone doesn't count ("require a video"). Needs LaunchPoint uploads.
                if self.uploads is not None and start <= q < end and nxt > q:
                    back = next((ts for ts in ups if q < ts <= q + config.REENGAGE_HOURS * H), None)
                    if back is not None or q + config.REENGAGE_HOURS * H <= self.now:
                        re_due += 1
                        if back is not None:
                            re_ok += 1
                        else:
                            n_c = sum(1 for m in u.msgs if m.author == t.coach_id and last < m.ts <= q + config.REENGAGE_HOURS * H)
                            re_detail.append(f"#{u.name}: quiet since {datetime.fromtimestamp(last, config.ET):%a %-I:%M %p}, "
                                             f"no new video in the {config.QUIET_HOURS + config.REENGAGE_HOURS} h after; "
                                             + (f"you messaged them {n_c} time{'s' if n_c != 1 else ''}" if n_c else "no message from you"))
                if start <= q < end and nxt > q and q + config.FOLLOWUP_HOURS * H <= self.now:
                    fu_due += 1
                    hi = min(q + config.FOLLOWUP_HOURS * H, nxt)
                    n = sum(1 for m in u.msgs if m.author == t.coach_id and q <= m.ts <= hi)
                    after = sum(1 for m in u.msgs if m.author == t.coach_id and last < m.ts < min(nxt, self.now))
                    fu_counts.append(after)
                    if n:
                        fu_ok += 1
                    else:
                        fu_detail.append(f"#{u.name}: quiet since {datetime.fromtimestamp(last, config.ET):%a %-I:%M %p}, "
                                         f"no message or post, no follow-up in the next 24 h")
            # ghosting: no Discord message AND no LaunchPoint post for 72 h. Activity = both.
            acts = [(ts, "message") for ts in marks]
            if self.uploads is not None:
                acts += [(ts, "post") for c in u.creator_ids for ts in self.uploads.get(c, [])
                         if self.w.since <= ts <= self.now]
            acts.sort()
            for i, (last, kind) in enumerate(acts):
                nxt = acts[i + 1][0] if i + 1 < len(acts) else float("inf")
                s72 = last + config.ESCALATE_HOURS * H
                if start <= s72 < end and nxt > s72 and last + config.ESCALATE_DEADLINE_HOURS * H <= self.now:
                    esc_due.append((u, last))
        if fu_due:
            fu_detail.insert(0, f"Average {statistics.mean(fu_counts):.1f} coach messages while quiet")
            save("follow_ups", fu_ok, fu_due, fu_ok == fu_due, fu_detail)
        if re_due:
            save("reengaged", re_ok, re_due, re_ok == re_due, re_detail)
        if esc_due and t.bts:      # only when the campaign has a staff server with a channel for this coach
            self.escalate_72h(t, d, esc_due, save)

        # 16–18. LaunchPoint: videos uploaded on day d, views as of this run
        if lp is not None:
            rows += self.save_launchpoint(slug, d, lp.get(slug))
        return rows

    def save_launchpoint(self, slug, d, stats):
        if not stats:
            return []
        age = (sclock.today() - d).days
        settle = [f"Views as of {sclock.now_et():%b %-d}; re-checked daily until "
                  f"{d + timedelta(days=config.LP_RECHECK_DAYS):%b %-d}"] if age <= config.LP_RECHECK_DAYS else []
        db.save_metric(d.isoformat(), slug, "posts", stats["videos"], stats["active_creators"], None,
                       [f"{stats['videos']} unique videos from {stats['posting_creators']} creators "
                        f"({stats['active_creators']} active creators mapped to this coach)"])
        db.save_metric(d.isoformat(), slug, "viral_10k", stats["v10k"], stats["videos"], None, settle + stats["top"])
        db.save_metric(d.isoformat(), slug, "viral_1m", stats["v1m"], stats["videos"], None, settle)
        hit, due, detail = stats.get("shout") or (0, 0, [])
        if due:
            db.save_metric(d.isoformat(), slug, "win_shoutouts", hit, due, hit == due, settle + detail[:30])
        mtd = stats.get("mtd")
        if mtd:
            span = f"Uploads {d.replace(day=1):%b %-d}–{d:%b %-d}, views as of {sclock.now_et():%b %-d}"
            db.save_metric(d.isoformat(), slug, "views_mtd", mtd["views"], stats["active_creators"], None, [span])
            db.save_metric(d.isoformat(), slug, "videos_mtd", mtd["videos"], stats["active_creators"], None,
                           [span + "; unique videos, cross-posts once"])
            if mtd.get("creators"):
                db.save_metric(d.isoformat(), slug, "active_ratio_mtd", round(mtd["ratio_sum"], 4), mtd["creators"], None,
                               [f"Uploads {d.replace(day=1):%b %-d}–{d:%b %-d} ({d.day} days): each creator scores "
                                f"min(1, unique videos ÷ {d.day}), summed over {mtd['creators']} active creators; "
                                f"{mtd['full']} at 1 video/day or more"])
        w = stats.get("w7")
        if not w:
            return ["posts", "viral_10k", "viral_1m"]
        span = f"Uploads {d - timedelta(days=6):%b %-d}–{d:%b %-d}, views as of {sclock.now_et():%b %-d}"
        db.save_metric(d.isoformat(), slug, "views_7d", w["views"], None, None, [span])
        db.save_metric(d.isoformat(), slug, "videos_7d", w["videos"], None, None, [span + "; every platform post counts"])
        db.save_metric(d.isoformat(), slug, "cpm_7d", w["earned"], w["views"], None,
                       [span + f"; ${w['earned']:,.2f} earned on {w['views']:,} views"])
        for key in ("missed_day", "daily_3x", "daily_5x"):
            db.save_metric(d.isoformat(), slug, key + "_7d", w[key], w["creators"], None,
                           [span + f"; {w['creators']} active creators mapped to this coach"]
                           + ([f"{n}: missed {', '.join(ds)}" for n, ds in w.get("missed_list", [])] if key == "missed_day" else []))
        return ["posts", "viral_10k", "viral_1m", "views_7d", "videos_7d", "cpm_7d",
                "missed_day_7d", "daily_3x_7d", "daily_5x_7d"]

    # --- pieces ---------------------------------------------------------------

    def followup(self, r, t):
        """The conversation after the coach's first reply (up to 6 h / 10 messages), so the grader can see whether a
        clarifying question led to an answer."""
        last = r["burst"][-1].ts
        out = []
        for m in r["unit"].msgs:
            if m.ts <= last or m.bot:
                continue
            if m.ts > last + 6 * H or len(out) >= 10:
                break
            who = "Coach" if m.author == t.coach_id else "Staff" if self.w.is_staff(m.author) else "Creator"
            out.append(f"{who}: {short(m.text or '[attachment]', 250)}")
        return out

    def ghost_note(self, u):
        if self.uploads is None:
            return " (LaunchPoint not read: Discord only)"
        if u.creator_ids and not (u.creator_ids & self.lp_linked):
            return " (no Discord handle on LaunchPoint: posts not checked)"
        return ""

    def escalate_72h(self, t, d, due, save):
        bts = [m for m in t.bts_msgs if m.author == t.coach_id and m.text]
        ok, missed, need_ai = 0, [], []
        for u, last in due:
            lo, hi = last + config.ESCALATE_EARLIEST_HOURS * H, last + config.ESCALATE_DEADLINE_HOURS * H
            window = [m for m in bts if lo <= m.ts <= hi]
            names = {u.name.replace("-", " ")} | {self.w.display(c) for c in u.creator_ids} | \
                    {self.w.members.get(c, {}).get("username", "") for c in u.creator_ids}
            names = {n for n in names if n and len(n) >= 3}
            keys = {norm(n) for n in names}
            hit = next((m for m in window if f"<#{u.id}>" in m.content
                        or any(f"<@{c}>" in m.content for c in u.creator_ids)
                        or any(k and k in norm(m.content) for k in keys)), None)
            if hit:
                ok += 1
            elif window:
                need_ai.append((u, last, names, window))
            else:
                missed.append(f"#{u.name}: no message or post since {datetime.fromtimestamp(last, config.ET):%a %b %-d}, "
                              f"not raised with management{self.ghost_note(u)}")
        if need_ai and self.use_ai:
            creators = [{"creator_key": u.id, "names": sorted(n)} for u, _, n, _ in need_ai]
            msgs = {m.id: m for _, _, _, w in need_ai for m in w}
            try:
                matches = ai.match_escalations(creators, [{"id": i, "text": short(m.text, 400)} for i, m in msgs.items()])
            except Exception as e:
                self.log(f"  ! escalation matching failed: {e}")
                matches = {}
            for u, last, _, _ in need_ai:
                if matches.get(u.id):
                    ok += 1
                else:
                    missed.append(f"#{u.name}: no message or post since {datetime.fromtimestamp(last, config.ET):%a %b %-d}, "
                                  f"not raised with management{self.ghost_note(u)}")
        else:
            for u, last, _, _ in need_ai:
                missed.append(f"#{u.name}: no message or post since {datetime.fromtimestamp(last, config.ET):%a %b %-d}, "
                              f"not raised with management (name check only){self.ghost_note(u)}")
        save("escalate_72h", ok, len(due), not missed, missed)

    def attendance(self, t, d, ohs, tz, save):
        start, end = day_bounds(d)
        rows = db.voice_rows(datetime.fromtimestamp(start, timezone.utc).isoformat(), datetime.fromtimestamp(end, timezone.utc).isoformat())
        if not rows:
            save("attendance", None, None, None, ["Not measured yet: the voice listener isn't running"])
            return
        role = config.team_role(t.coach['slug'])

        def secs(r, lo, hi):
            a = max(datetime.fromisoformat(r["joined_at"]).timestamp(), lo)
            b = min(datetime.fromisoformat(r["left_at"]).timestamp() if r["left_at"] else self.now, hi)
            return max(0, b - a)

        def coach_secs(lo, hi, chans=None):
            return sum(secs(r, lo, hi) for r in rows if r["user_id"] == t.coach_id
                       and (chans is None or chans(r["channel_name"] or "")))

        def is_group_chan(name):
            return "stage" in name or "weekly-meeting" in name

        def where(lo, hi):
            return ", ".join(voice.shown_channels(voice.coach_spans(rows, t.coach_id, lo, hi, self.now))) \
                or "not in voice"

        detail, total, calls = [], 0, 0
        oh_hits, oh_due, oh_detail = 0, 0, []
        oh_len, oh_len_detail = [], []
        for slot in ohs:
            lo = at(d, slot["start"], tz)
            hi = at(d, slot["end"], tz) if slot.get("end") else lo + H
            # creators count only for time in the coach's channel while the coach was there (voice.py)
            spans = voice.coach_spans(rows, t.coach_id, lo, hi, self.now)
            # any creator counts for the host, not just the coach's own team;
            # staff, admins and other coaches don't
            together = voice.per_user_with_coach(
                [r for r in rows if r["user_id"] != t.coach_id and not self.w.is_staff(r["user_id"])], spans, self.now)
            people = {u for u, s in together.items() if s >= config.CALL_MIN_SECONDS}
            team_of = {r["user_id"]: r["team_role"] for r in rows}
            guests = sum(1 for u in people if team_of.get(u) != role)
            total += len(people)
            calls += 1
            detail.append(f"{clock(lo, tz)} office hours: {len(people)} creators"
                          + (f" ({guests} from other teams)" if guests else ""))
            if hi <= self.now:                      # judge a slot only once it is over
                oh_due += 1
                mins = coach_secs(lo, hi) / 60
                if mins * 60 >= config.CALL_MIN_SECONDS:
                    oh_hits += 1
                    # how long office hours actually ran: the coach's voice time from 15 min
                    # before the slot to 60 min after it ends, so early starts and overruns count
                    ran = coach_secs(lo - 15 * 60, hi + 60 * 60) / 60
                    oh_len.append(ran)
                    oh_len_detail.append(f"{clock(lo, tz)} office hours ran {ran:.0f} min")
                    oh_detail.append(f"{clock(lo, tz)} office hours: hosted, {mins:.0f} min in {where(lo, hi)}, "
                                     f"{len(people)} creators")
                else:
                    oh_detail.append(f"{clock(lo, tz)} office hours: coach in voice {mins:.0f} min ({where(lo, hi)})")
        if oh_due:
            save("coach_oh_hosted", oh_hits, oh_due, oh_hits == oh_due, oh_detail)
        if oh_len:
            save("oh_minutes", round(sum(oh_len), 1), len(oh_len), None, oh_len_detail)

        # Creator-minutes: each creator's minutes in the coach's channel while the coach was there, added up. Same rules as
        # the two numbers it combines: 10+ min to count, any team's creators, 15 min before the slot to 60 min after.
        # Slots whose windows touch are merged so no minute counts twice. Every voice channel counts, 🏟️ stages
        # included, except 🎤-weekly-meeting; before this, stages were dropped too and a coach who hosts only in stages showed 0.
        wins = []
        for lo, hi in sorted((at(d, s["start"], tz) - 15 * 60,
                              (at(d, s["end"], tz) if s.get("end") else at(d, s["start"], tz) + H) + 60 * 60)
                             for s in ohs):
            if wins and lo <= wins[-1][1]:
                wins[-1][1] = max(wins[-1][1], hi)
            else:
                wins.append([lo, hi])
        cm, cm_detail = 0, []
        for lo, hi in wins:
            spans = [s for s in voice.coach_spans(rows, t.coach_id, lo, hi, self.now) if "weekly-meeting" not in (s[1] or "")]
            stayed = voice.per_user_with_coach(
                [r for r in rows if r["user_id"] != t.coach_id and not self.w.is_staff(r["user_id"])], spans, self.now)
            stayed = [s / 60 for s in stayed.values() if s >= config.CALL_MIN_SECONDS]
            cm += sum(stayed)
            cm_detail.append(f"{clock(lo + 15 * 60, tz)} office hours: {len(stayed)} creators"
                             + (f", {sum(stayed) / len(stayed):.0f} min each on average = {sum(stayed):.0f} creator-minutes"
                                if stayed else " = 0 creator-minutes"))
        if wins:
            save("oh_creator_minutes", round(cm), None, None, cm_detail)

        group = set()
        if d.weekday() in config.GROUP_CALL_DAYS:
            lo, hi = at(d, config.GROUP_CALL_START, config.ET), at(d, config.GROUP_CALL_END, config.ET)
            group = {r["user_id"] for r in rows if r["team_role"] == role and r["user_id"] != t.coach_id
                     and is_group_chan(r["channel_name"] or "")
                     and secs(r, lo, hi) >= config.CALL_MIN_SECONDS}
            calls += 1
            detail.append(f"{clock(lo)} group call: {len(group)} creators")
        # creators per call = creators ÷ calls; coach group-call attendance isn't tracked
        save("attendance", total + len(group), calls or None, None, detail)


def launchpoint_uploads(world, lp_client, since_ts, creators=None, posts=None):
    """({discord uid: [upload ts]}, {discord uids linked on LaunchPoint}) for the campaign's LaunchPoint posts since since_ts.
    Used for ghosting: a creator who posted isn't ghosting even if they're quiet on Discord."""
    from .launchpoint import discord_handles
    creators = creators if creators is not None else lp_client.creators()
    by_username = {m["username"].lower(): uid for uid, m in world.members.items() if m.get("username")}
    uid_of = {}
    for c in creators:
        for h in discord_handles(c):
            if h in by_username:
                uid_of[c["id"]] = by_username[h]
                break
    if posts is None:
        frm = datetime.fromtimestamp(since_ts, config.ET).date() - timedelta(days=1)
        to = sclock.today() + timedelta(days=1)
        posts = lp_client.posts(frm.isoformat(), to.isoformat())
    uploads = {}
    for p in posts:
        uid = uid_of.get(p.get("creatorId"))
        up = (p.get("uploadedAt") or 0) / 1000
        if uid and up:
            uploads.setdefault(uid, []).append(up)
    return {k: sorted(v) for k, v in uploads.items()}, set(uid_of.values())


def launchpoint_stats(world, lp_client, days, log=print, creators=None, posts=None):
    """{day: {coach: stats}}: unique videos and virals for videos uploaded on each day (ET), views as of now.
    Each video is credited to its upload date only, and re-checked on every run for
    LP_RECHECK_DAYS days so views that build slowly are still counted."""
    from .launchpoint import active_on_program, discord_handles
    creators = creators if creators is not None else lp_client.creators()
    by_username = {m["username"].lower(): uid for uid, m in world.members.items() if m.get("username")}
    coach_of, active, unmapped, uid_of = {}, {}, 0, {}
    for c in creators:
        if not active_on_program(c):
            continue
        slug = None
        for h in discord_handles(c):
            uid = by_username.get(h)
            if uid:
                uid_of[c["id"]] = uid
                slug = world.team_of(uid)
                if slug:
                    break
        if slug:
            coach_of[c["id"]] = slug
            active[slug] = active.get(slug, 0) + 1
        else:
            unmapped += 1
    if posts is None:
        posts = lp_client.posts((min(days) - timedelta(days=1)).isoformat(), (max(days) + timedelta(days=1)).isoformat())
    by_day = {}
    for d in days:
        by_day[d] = _day_stats(d, posts, coach_of, active)
        for slug, w in _window_stats(d, posts, coach_of, {c["id"]: c.get("name") for c in creators}).items():
            by_day[d][slug]["w7"] = w
        for slug, w in _mtd_stats(d, posts, coach_of).items():
            by_day[d][slug]["mtd"] = w
        for slug, w in _shoutout_stats(d, posts, coach_of, uid_of, world).items():
            by_day[d][slug]["shout"] = w
    n = sum(s["videos"] for st in by_day.values() for s in st.values())
    log(f"  LaunchPoint: {len(posts)} posts fetched, {n} unique videos uploaded {min(days)}–{max(days)} mapped to "
        f"coaches; {unmapped} active creators couldn't be matched to a coach (no Discord handle or team role)")
    return by_day


def _shoutout_stats(d, posts, coach_of, uid_of, world):
    """Win shout-outs: each unique video uploaded on day d that reached SHOUTOUT_VIEWS on any
    platform should get a coach shout-out in a 🏆 wins channel after it was uploaded: a coach message there with a
    screenshot that @'s the creator or replies to the creator's own message. One shout-out covers all of that
    creator's 25k+ videos uploaded before it. Views as of this run, so the count settles over LP_RECHECK_DAYS."""
    start, end = day_bounds(d)
    vids = {}
    for p in posts:
        up = (p.get("uploadedAt") or 0) / 1000
        slug = coach_of.get(p.get("creatorId"))
        if not slug or not (start <= up < end):
            continue
        g = vids.setdefault(p.get("crossPostGroupId") or p["id"], {"slug": slug, "creator": p["creatorId"], "up": up,
                            "views": 0, "urls": set(), "who": p.get("contractorName") or "", "title": p.get("title") or ""})
        g["views"] = max(g["views"], p.get("views") or 0)
        if p.get("url"):
            g["urls"].add(p["url"].split("?")[0].rstrip("/"))
    wins = [m for ch in config.WINS_CHANNELS for m in world.community.get(ch, []) if not m.bot]
    by_id = {m.id: m for m in wins}
    out = {}
    for c in config.COACHES:
        t = world.teams.get(c["slug"])
        coach_id = t.coach_id if t else ""
        mine = [m for m in wins if coach_id and m.author == coach_id]
        hit, due, detail = 0, 0, []
        for g in sorted((g for g in vids.values() if g["slug"] == c["slug"] and g["views"] >= config.SHOUTOUT_VIEWS),
                        key=lambda g: -g["views"]):
            due += 1
            uid = uid_of.get(g["creator"])

            def covers(m):
                # a screenshot (image) is required; the @ or the reply ties it to the creator
                if m.ts < g["up"] or not uid or not any(a.get("type", "").startswith("image") for a in m.attachments):
                    return False
                if f"<@{uid}>" in m.content or f"<@!{uid}>" in m.content:
                    return True
                ref = by_id.get(m.ref_id) if m.ref_id else None
                return bool(ref and ref.author == uid)
            m = next((m for m in mine if covers(m)), None)
            label = f"{g['views']:,} views — {short(g['who'], 30)}: {short(g['title'], 50)}"
            if m:
                hit += 1
                detail.append(f"Shouted out {datetime.fromtimestamp(m.ts, config.ET):%a %-I:%M %p} — {label}")
            else:
                detail.append(f"No shout-out — {label}")
        out[c["slug"]] = (hit, due, detail)
    return out


def _mtd_stats(d, posts, coach_of):
    """Month to date up to day d: views on every platform post and unique videos (cross-posts once),
    uploaded from the 1st of d's month through d, views as of this run.
    Active creator ratio: each active creator scores min(1, unique videos ÷ days so far this month);
    the coach's ratio is the sum over all their active creators (creators with no videos add 0)."""
    lo, hi = day_bounds(d.replace(day=1))[0], day_bounds(d)[1]
    out = {c["slug"]: {"views": 0, "groups": set(), "per_creator": {}} for c in config.COACHES}
    for p in posts:
        up = (p.get("uploadedAt") or 0) / 1000
        slug = coach_of.get(p.get("creatorId"))
        if slug in out and lo <= up < hi:
            out[slug]["views"] += p.get("views") or 0
            gid = p.get("crossPostGroupId") or p["id"]
            out[slug]["groups"].add(gid)
            out[slug]["per_creator"].setdefault(p["creatorId"], set()).add(gid)
    res = {}
    for k, v in out.items():
        creators = [c for c, s in coach_of.items() if s == k]
        ratio_sum = sum(min(1.0, len(v["per_creator"].get(c, ())) / d.day) for c in creators)
        res[k] = {"views": v["views"], "videos": len(v["groups"]), "ratio_sum": ratio_sum, "creators": len(creators),
                  "full": sum(1 for c in creators if len(v["per_creator"].get(c, ())) >= d.day)}
    return res


def _window_stats(d, posts, coach_of, names=None):
    """Rolling 7 days ending on day d: total views and videos (every platform post), earned $ for
    CPM, and creators' daily posting (unique videos per day, cross-posts once) against 1/3/5 a day, every day."""
    days = [d - timedelta(days=i) for i in range(6, -1, -1)]
    lo, hi = day_bounds(days[0])[0], day_bounds(d)[1]
    bounds = [day_bounds(x) for x in days]
    out = {c["slug"]: {"views": 0, "videos": 0, "earned": 0.0, "per_day": {}} for c in config.COACHES}
    seen = set()
    for p in posts:
        up = (p.get("uploadedAt") or 0) / 1000
        slug = coach_of.get(p.get("creatorId"))
        if not slug or not (lo <= up < hi) or slug not in out:
            continue
        w = out[slug]
        w["views"] += p.get("views") or 0
        w["videos"] += 1
        w["earned"] += ((p.get("payment") or {}).get("earnedCents") or 0) / 100
        gid = p.get("crossPostGroupId") or p["id"]
        if gid in seen:
            continue
        seen.add(gid)
        i = next(i for i, (a, b) in enumerate(bounds) if a <= up < b)
        w["per_day"].setdefault(p["creatorId"], [0] * 7)[i] += 1
    for slug, w in out.items():
        creators = [c for c, s in coach_of.items() if s == slug]
        counts = {c: w["per_day"].get(c, [0] * 7) for c in creators}
        w["creators"] = len(creators)
        w["missed_day"] = sum(1 for v in counts.values() if min(v) == 0)
        # who and which days
        w["missed_list"] = sorted(
            (((names or {}).get(c) or "unknown creator", [f"{days[i]:%a %b %-d}" for i, n in enumerate(v) if n == 0])
             for c, v in counts.items() if min(v) == 0), key=lambda x: (-len(x[1]), x[0].lower()))
        w["daily_3x"] = sum(1 for v in counts.values() if min(v) >= 3)
        w["daily_5x"] = sum(1 for v in counts.values() if min(v) >= 5)
        del w["per_day"]
    return out


def _day_stats(d, posts, coach_of, active):
    start, end = day_bounds(d)
    groups = {}
    for p in posts:
        up = (p.get("uploadedAt") or 0) / 1000
        if not (start <= up < end):
            continue
        slug = coach_of.get(p.get("creatorId"))
        if not slug:
            continue
        g = groups.setdefault(p.get("crossPostGroupId") or p["id"],
                              {"slug": slug, "creator": p.get("creatorId"), "views": 0, "title": p.get("title") or "",
                               "who": p.get("contractorName") or ""})
        g["views"] = max(g["views"], p.get("views") or 0)
    out = {}
    for c in config.COACHES:
        mine = [g for g in groups.values() if g["slug"] == c["slug"]]
        top = sorted(mine, key=lambda g: -g["views"])[:5]
        out[c["slug"]] = {
            "videos": len(mine), "posting_creators": len({g["creator"] for g in mine}),
            "active_creators": active.get(c["slug"], 0),
            "v10k": sum(g["views"] >= config.VIRAL_VIEWS for g in mine),
            "v1m": sum(g["views"] >= config.MEGA_VIEWS for g in mine),
            "top": [f"{g['views']:,} views — {short(g['who'], 30)}" for g in top if g["views"] >= config.VIRAL_VIEWS],
        }
    return out

