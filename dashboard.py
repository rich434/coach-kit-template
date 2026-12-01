"""Coach scorecard dashboard (Streamlit). Reads the scorecard database; never writes.

Coach pages only: ?key=<coach key> opens that coach's own page (their numbers, their creators, the month-to-date
league). There is no admin or all-coaches view. Keys are derived from COACH_LINK_SECRET; print them with
`python coach_links.py`. Changing the secret revokes every link.

Run locally:  COACH_LINK_SECRET=... streamlit run dashboard.py
"""
import hashlib
import hmac
import json
import os
import re
from urllib.parse import urlparse
import statistics
import time
from html import escape
from datetime import date, datetime, timedelta

import pandas as pd
import streamlit as st
from sqlalchemy import text

from scorecard import config, db

st.set_page_config(page_title="Coach Scorecard", page_icon="📊", layout="wide")

from scorecard.links import coach_key  # noqa: E402

given = st.query_params.get("key") or ""
# A coach running the kit for themselves on their own Mac: LOCAL_NO_KEY=1 with exactly one coach configured opens
# their page without a key. Only for `streamlit run ... --server.address 127.0.0.1`; never set it on a hosted copy.
if (os.environ.get("LOCAL_NO_KEY") == "1" and len(config.COACHES) == 1 and not os.environ.get("COACH_LINK_SECRET")
        and st.get_option("server.address") in ("127.0.0.1", "localhost")):
    ME = config.COACHES[0]["slug"]
else:
    ME = next((c["slug"] for c in config.COACHES if given and hmac.compare_digest(given, coach_key(c["slug"]))), None)
if not ME:
    st.error("This page needs your coach link, including its key.")
    st.stop()
AS_COACH = None
# Upload-date banner at the very top of every page. Checked: every view number filters on
# LaunchPoint's uploadedAt; the only exception is Stuck 10k+ (unpaid videos of any upload date).
st.markdown(
    '<div style="background:#C8FB32;color:#111;border-radius:12px;padding:14px 18px;margin:0 0 14px;'
    'display:flex;gap:14px;align-items:center;box-shadow:0 0 0 3px rgba(200,251,50,.25)">'
    '<span style="font-size:1.7rem;line-height:1">📅</span><div>'
    '<div style="font-size:1.08rem;font-weight:900;letter-spacing:.01em">ALL VIEWS ARE MEASURED BY UPLOAD DATE</div>'
    '<div style="font-size:.86rem;font-weight:600;opacity:.85;margin-top:2px">A video\'s views count toward the day it was '
    'uploaded, as of the latest update, not the day the views came in. "Last 7 days" = videos uploaded in the last 7 days. '
    'Only exception: Stuck 10k+ counts unpaid videos from any upload date.</div></div></div>', unsafe_allow_html=True)
SERIES_BLUE = "#C8FB32"     # single-series line color: lime on the dark surface
GOOD_AT = 0.9               # 90–100 % green ✅
WARN_AT = 0.7               # 70–90 % yellow ⚠️, under 70 % red ❌

# label, kind ("pass" = pass/fail rate, "rank" = ranked rate, "count" = summed count), higher_is_better
METRICS = {
    "checkins": ("Check-ins on time", "pass", True),
    "reply_15h": ("Replies < 15 h", "pass", True),
    "morning_checkin": ("Morning check-in reach", "pass", True),
    "reply_quality": ("Substantive answers", "rank", True),
    "answered": ("Questions answered", "rank", True),
    "weekly_schedule": ("Submitted weekly schedule", "pass", True),
    "oh_morning_reminder": ("OH morning reminder", "pass", True),
    "oh_last_reminder": ("OH before meeting reminder", "pass", True),
    "first_contact": ("First contact < 24 h", "pass", True),
    "follow_ups": ("Follow-up with unresponsive creators", "pass", True),
    "reengaged": ("Quiet creators brought back", "pass", True),
    "escalate_72h": ("Escalated ghosting creators to management", "pass", True),
    "new_creators": ("New creators", "count", True),
    "announcement_posts": ("Announcement posts", "count", True),
    "win_shoutouts": ("Wins shouted out (25k+ videos)", "pass", True),
    "wins_posted": ("Wins posted", "count", True),
    "wins_replies": ("Replies to wins", "count", True),
    "wins_tagged": ("@'d in wins", "count", True),
    "posts": ("Unique videos", "count", True),
    "viral_10k": ("10k+ videos", "count", True),
    "viral_1m": ("1M+ videos", "count", True),
    "attendance": ("Creators per call", "avg", True),
    "oh_minutes": ("Average office-hours length", "avg", True),
    # creators × minutes each stayed, summed over the week; no target, not in the overall score
    "oh_creator_minutes": ("Office-hours creator-minutes", "count", True),
    # voice listener; pass/fail and part of the overall score
    "coach_oh_hosted": ("Coach hosted office hours", "pass", True),
    # rolling 7 days ending on the last day of the selected week ("snap" = latest snapshot, not summed)
    "views_7d": ("Total views", "snap", True),
    # month to date, latest day: sum over creators of min(1, unique videos ÷ days so far)
    "active_ratio_mtd": ("Active creator ratio", "snap", True),
    "videos_7d": ("Total videos", "snap", True),
    "cpm_7d": ("CPM", "snap", False),
    "missed_day_7d": ("Creators who missed a day", "snap", False),
    "daily_3x_7d": ("Creators posting 3+ every day", "snap", True),
    "daily_5x_7d": ("Creators posting 5+ every day", "snap", True),
    "reply_by_coach": ("Replies by coach (vs staff)", "rank", True),
    # LaunchPoint onboarding queue, snapshot as of the run
    "onboard_queue": ("Creators still onboarding", "snap", False),
    "onboard_viral": ("10k+ videos stuck in onboarding", "snap", False),
}
LEAGUE_CSS = """
.league {position: relative; overflow: hidden; border-radius: 22px; padding: 22px 22px 16px; margin: 6px 0 22px;
  background: linear-gradient(135deg, #E4FF7A 0%, #C8FB32 42%, #A6DA14 100%);
  box-shadow: 0 0 0 1px rgba(200,251,50,.35), 0 18px 50px -12px rgba(200,251,50,.35);}
.league::before {content: ""; position: absolute; inset: 0; pointer-events: none;
  background: repeating-linear-gradient(-45deg, rgba(0,0,0,.035) 0 2px, transparent 2px 14px);}
.league::after {content: ""; position: absolute; width: 340px; height: 340px; right: -120px; top: -170px;
  border-radius: 50%; background: radial-gradient(circle, rgba(255,255,255,.45), transparent 65%); pointer-events: none;}
.league > * {position: relative; z-index: 1;}
.lg-top {display: flex; align-items: center; gap: 14px; padding: 0 2px 16px;}
.lg-badge {width: 52px; height: 52px; border-radius: 14px; background: #111; display: grid; place-items: center;
  font-size: 1.7rem; box-shadow: 0 6px 16px rgba(0,0,0,.25); flex: none;}
.lg-title {color: #111; line-height: 1.05; flex: 1; min-width: 0;}
.lg-title .kicker {font-size: .78rem; font-weight: 800; letter-spacing: .16em; text-transform: uppercase; opacity: .65;}
.lg-title .main {font-size: 1.75rem; font-weight: 900; letter-spacing: -0.02em; margin-top: 3px;}
.lg-pill {background: rgba(17,17,17,.88); color: #C8FB32; border-radius: 999px; padding: 7px 14px; font-size: .78rem;
  font-weight: 700; letter-spacing: .04em; white-space: nowrap;}
.league .table {background: #121212; border-radius: 16px; padding: 10px 18px 12px;
  box-shadow: inset 0 0 0 1px rgba(255,255,255,.06), 0 10px 30px -10px rgba(0,0,0,.6);}
.lg-row {display: grid; grid-template-columns: 2.1rem 2.3rem minmax(6rem, 1fr) minmax(max-content, 7rem) minmax(max-content, 5rem) minmax(max-content, 5rem) minmax(max-content, 9rem); align-items: center;
  gap: 10px; padding: 8px 6px; font-size: 1rem; border-radius: 10px; border-top: 1px solid rgba(255,255,255,.05);}
.lg-row:not(.lg-head):hover {background: rgba(255,255,255,.10); box-shadow: inset 0 0 0 1px rgba(255,255,255,.18);}  /* neutral: unlike the lime/red zones */
.lg-head + .lg-row, .lg-line + .lg-row {border-top: none;}
.lg-row .rk span {display: inline-grid; place-items: center; width: 1.7rem; height: 1.7rem; border-radius: 50%;
  font-size: .85rem; font-weight: 700;}
.lg-row.top3 .rk, .lg-row.danger .rk {opacity: 1;}
.lg-row.z1 .rk span {background: #C8FB32; color: #111; box-shadow: 0 0 12px rgba(200,251,50,.55);}
.lg-row.z2 .rk span {background: rgba(200,251,50,.68); color: #111;}
.lg-row.z3 .rk span {background: rgba(200,251,50,.38); color: #EDEDED;}
.lg-row.z1 {background: rgba(200,251,50,.10);} .lg-row.z2 {background: rgba(200,251,50,.06);}
.lg-row.z3 {background: rgba(200,251,50,.03);}
.lg-row.d1 .rk span {background: rgba(224,82,82,.25); color: #ff9a9a;}
.lg-row.d2 .rk span {background: rgba(224,82,82,.55); color: #fff;}
.lg-row.d3 .rk span {background: #e05252; color: #fff; box-shadow: 0 0 12px rgba(224,82,82,.55);}
.lg-row.d1 {background: rgba(224,82,82,.03);} .lg-row.d2 {background: rgba(224,82,82,.06);}
.lg-row.d3 {background: rgba(224,82,82,.10);}
/* name color grows stronger toward 1st and toward last */
.lg-row.z1 .nm {color: #C8FB32; text-shadow: 0 0 10px rgba(200,251,50,.45);}
.lg-row.z2 .nm {color: #D3F865;}
.lg-row.z3 .nm {color: #DFF29A;}
.lg-row.d1 .nm {color: #F7B0B0;}
.lg-row.d2 .nm {color: #FF8080;}
.lg-row.d3 .nm {color: #FF5C5C; text-shadow: 0 0 10px rgba(224,82,82,.45);}
.lg-row .rk {text-align: right; opacity: .75; font-variant-numeric: tabular-nums;}
.lg-row .logo {font-size: 1.35rem; text-align: center;}
.lg-row .nm {font-weight: 700; color: #EDEDED; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;}
.lg-row .num {text-align: right; font-variant-numeric: tabular-nums; opacity: .9; white-space: nowrap;}
.lg-row .pts {text-align: right; font-weight: 800; color: #C8FB32; font-variant-numeric: tabular-nums;}
.lg-head {border-top: none; line-height: 1.2; white-space: nowrap; font-size: .72rem; letter-spacing: .06em; text-transform: uppercase; opacity: .55; padding-bottom: 2px;}
.lg-head .num, .lg-head .pts {color: inherit; font-weight: 600;}
.lg-row .num.on {color: #C8FB32; font-weight: 700; opacity: 1;}
.lg-head .num.on {color: #C8FB32; opacity: 1;}
.lg-sort {cursor: pointer; user-select: none;}
.lg-sort:hover {color: #C8FB32;}
.lg-sort.on {color: #C8FB32;}
.lg-head .rk {opacity: 1; text-align: right;}
.lg-line {display: flex; align-items: center; gap: 10px; margin: 6px 0; font-size: .7rem; letter-spacing: .08em;
  text-transform: uppercase; font-weight: 700;}
.lg-line::before, .lg-line::after {content: ""; flex: 1; border-top: 2px dotted currentColor; opacity: .7;}
.lg-line.top {color: #C8FB32;} .lg-line.bottom {color: #e05252;}
@media (max-width: 700px) {
  .league {padding: 14px 12px 12px;}
  .lg-title .main {font-size: 1.25rem;} .lg-badge {width: 42px; height: 42px; font-size: 1.35rem;}
  .lg-pill {display: none;} .league .table {padding: 6px 8px;}
  .lg-row {grid-template-columns: 1.5rem 1.4rem minmax(4rem, 1fr) repeat(4, max-content); font-size: .78rem; gap: 6px; padding: 7px 2px;}
  .lg-head {font-size: .6rem; letter-spacing: .02em;}
  .lg-head .lg-sort .long {display: none;} .lg-head .lg-sort .short {display: inline;}}
.lg-head .short {display: none;}
"""
NAMES = {c["slug"]: f'{c.get("emoji", "")} {c["name"]}'.strip() for c in config.COACHES}


@st.cache_data(ttl=300)
def load():
    with db.engine().connect() as c:
        df = pd.read_sql(text("select * from metric_daily"), c)
        runs = pd.read_sql(text("select * from runs order by id desc limit 5"), c)
    df["date"] = pd.to_datetime(df["date"]).dt.date
    return pd.concat([df, answered_rows(df)], ignore_index=True), runs


_TALLY = re.compile(r"^(\d+) strong · (\d+) substantive · (\d+) weak · (\d+) not an answer")


def answered_rows(df):
    """"Questions answered": from each
    reply_quality row, questions that got a real answer (anything but "not an answer": no reply, "ok", an emoji, or a
    waved-through hard line / excuse) out of all questions. Detail = only the not-answered ones."""
    out = []
    for _, r in df[df["metric"] == "reply_quality"].iterrows():
        lines = json.loads(r["detail"] or "[]")
        m = _TALLY.match(lines[0]) if lines else None
        if r["total"] is None or pd.isna(r["total"]) or not m:
            continue      # grading failed that run: no tally to read
        na = int(m.group(4))
        row = r.to_dict()
        row.update(metric="answered", value=float(r["total"]) - na, passed=None,
                   detail=json.dumps([x for x in lines if x.startswith("Not an answer")]))
        out.append(row)
    return pd.DataFrame(out, columns=df.columns)


df, runs = load()
st.markdown("""<style>
/* hero matches the league card: gradient, stripes, glow, dark badge */
/* hero is the quiet dark card; the league card below is the one lime moment */
.sc-hero {position: relative; overflow: hidden; color: #EDEDED; border-radius: 20px; padding: 20px 24px; margin: 0 0 14px;
  background: radial-gradient(120% 140% at 100% 0%, rgba(200,251,50,.16), transparent 55%), #151515;
  box-shadow: inset 0 0 0 1px rgba(200,251,50,.18), 0 18px 40px -20px rgba(0,0,0,.8);
  display: flex; align-items: center; gap: 16px; flex-wrap: wrap;}
.sc-hero::before {content: ""; position: absolute; inset: 0; pointer-events: none;
  background: repeating-linear-gradient(-45deg, rgba(200,251,50,.025) 0 2px, transparent 2px 14px);}
.sc-hero > * {position: relative; z-index: 1;}
.sc-hero .badge {width: 56px; height: 56px; border-radius: 16px; background: #C8FB32; display: grid; place-items: center;
  font-size: 1.9rem; box-shadow: 0 0 24px rgba(200,251,50,.3); flex: none;}
.sc-hero .txt {flex: 1 1 180px; min-width: 0; line-height: 1.05;}   /* basis lets the chip wrap below on phones */
.sc-hero .kicker {font-size: .74rem; font-weight: 800; letter-spacing: .16em; text-transform: uppercase; color: #C8FB32;}
.sc-hero .brand {font-size: 2rem; font-weight: 900; letter-spacing: -0.025em; margin-top: 5px; color: #F5F5F5;}
.upd {display: inline-flex; align-items: center; gap: 8px; background: rgba(255,255,255,.05); color: rgba(237,237,237,.75);
  border: 1px solid rgba(255,255,255,.08); border-radius: 999px; padding: 6px 13px; font-size: .76rem; font-weight: 600; white-space: nowrap;}
.upd i {width: 7px; height: 7px; border-radius: 50%; background: #C8FB32; box-shadow: 0 0 0 0 rgba(200,251,50,.7);
  animation: sc-pulse 2s infinite;}
.upd.stale {background: rgba(224,82,82,.1); border-color: rgba(224,82,82,.35); color: #ff8a8a;}
.upd.stale i {background: #e05252; animation: none;}
@keyframes sc-pulse {70% {box-shadow: 0 0 0 7px rgba(200,251,50,0);} 100% {box-shadow: 0 0 0 0 rgba(200,251,50,0);}}
/* week picker and the range sit on one line; fine print under it */
.sec-head {display: flex; align-items: center; gap: 14px; flex-wrap: wrap; margin: 0;}
.sec-head h3 {margin: 0; padding: 0; font-size: 1.6rem; font-weight: 800; letter-spacing: -.01em; color: #F5F5F5;}
.sec-head .sc-range {min-height: 0;}
.sc-range {display: flex; align-items: center; gap: 10px; flex-wrap: wrap; min-height: 40px;}
.sc-range .big {font-size: 1.15rem; font-weight: 700;}
.sc-range .warn {font-size: .78rem; font-weight: 600; color: #ff8a8a; background: rgba(224,82,82,.1);
  border: 1px solid rgba(224,82,82,.35); border-radius: 999px; padding: 3px 10px;}
/* the data chip is the hero's Updated chip, same element and CSS */
.upd.final i {background: rgba(237,237,237,.45); box-shadow: none; animation: none;}
.sc-fine {font-size: .78rem; color: rgba(237,237,237,.45); margin: 2px 0 22px; line-height: 1.4;}
.sc-win {display: flex; justify-content: flex-end; align-items: center; gap: 8px; font-size: .8rem; color: rgba(237,237,237,.5);}
.sc-win b {color: #C8FB32; font-weight: 700;}
.sc-win span {opacity: .4;}
.sc-notes {display: grid; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); gap: 10px; margin: 4px 0 24px;}
.sc-note {display: flex; gap: 10px; align-items: flex-start; padding: 10px 14px; border-radius: 10px;
  background: rgba(255,255,255,.025); border: 1px solid rgba(255,255,255,.07);}
.sc-note .ic {font-size: 1rem; line-height: 1.3;}
.sc-note b {display: block; font-size: .8rem; font-weight: 700; color: #EDEDED; margin-bottom: 1px;}
.sc-note span:not(.ic) {font-size: .76rem; color: rgba(237,237,237,.5); line-height: 1.4;}
.sc-legend {display: flex; gap: 14px; font-size: .8rem; color: rgba(237,237,237,.6); margin: -4px 0 6px;}
.sc-legend span {display: inline-flex; align-items: center; gap: 6px;}
.sc-legend .d, .kpi .d {width: 8px; height: 8px; border-radius: 50%; display: inline-block;}
.d.good {background: #3cc23c;} .d.warn {background: #fab219;} .d.bad {background: #ff5c5c;}
/* glossary: intro tips, grouped rows, target pills */
.gl {font-size: .88rem; line-height: 1.5;}
.gl-intro {display: grid; grid-template-columns: repeat(3, 1fr); gap: 10px; margin: 2px 0 8px;}
.gl-tip {background: #1c1c1c; border: 1px solid #2a2a2a; border-radius: 12px; padding: 12px 14px; display: flex; flex-direction: column; gap: 6px;
  align-items: center; justify-content: center; text-align: center;}   /* centered */
.gl-tip b {font-size: .7rem; letter-spacing: .12em; text-transform: uppercase; color: #C8FB32;}
.gl-tip > span {color: rgba(237,237,237,.75); font-size: .84rem;}
.gl-tip code {background: rgba(200,251,50,.1); color: #C8FB32; border-radius: 6px; padding: 1px 6px; font-size: .8rem;}
.gl-tip .sc-legend {margin: 0; flex-wrap: wrap; gap: 10px; justify-content: center;}
.gl-group {font-size: .72rem; font-weight: 800; letter-spacing: .14em; text-transform: uppercase; color: #C8FB32;
  margin: 22px 0 4px; display: flex; align-items: center; gap: 10px;}
.gl-group::after {content: ""; flex: 1; height: 1px; background: linear-gradient(90deg, rgba(200,251,50,.35), transparent);}
.gl-row {display: grid; grid-template-columns: minmax(180px, 30%) 1fr; gap: 18px; padding: 11px 6px; border-bottom: 1px solid #242424; border-radius: 8px;}
.gl-row:hover {background: rgba(255,255,255,.025);}
.gl-name {font-weight: 700; color: #F0F0F0; display: flex; flex-direction: column; align-items: flex-start; gap: 6px;}
.gl-pill {font-size: .7rem; font-weight: 700; color: rgba(237,237,237,.7); background: rgba(255,255,255,.06);
  border: 1px solid rgba(255,255,255,.1); border-radius: 999px; padding: 1px 9px; white-space: nowrap;}
.gl-text {color: rgba(237,237,237,.72);}
@media (max-width: 700px) {.gl-intro {grid-template-columns: 1fr;} .gl-row {grid-template-columns: 1fr; gap: 6px;}}
</style>""", unsafe_allow_html=True)
_CO_BY = {c["slug"]: c for c in config.COACHES}
_co = _CO_BY.get(ME, {}) if ME else {}
_badge = _co.get("emoji") or "📊"
_main = escape(_co.get("name", ME))
_kick = f"{escape(config.CAMPAIGN_NAME)} · Your scorecard"
_runs0 = load()[1]
# the update time shows only when something is wrong: last run failed, or no run in 28 h (cron is daily)
_upd = ""
_imported = ""  # time of the last successful import, shown in the status chip
if not _runs0.empty:
    _ok = _runs0[_runs0["status"] == "ok"]
    if not _ok.empty:
        _ia = pd.to_datetime(_ok.iloc[0]["run_at"])
        _ia = _ia.tz_localize("UTC") if _ia.tzinfo is None else _ia
        _imported = f"{_ia.tz_convert('America/New_York'):%a %b %-d, %-I:%M %p} ET"
    _r = _runs0.iloc[0]
    _at = pd.to_datetime(_r["run_at"])
    _at = _at.tz_localize("UTC") if _at.tzinfo is None else _at
    _when = f"{_at.tz_convert('America/New_York'):%a %b %-d, %-I:%M %p} ET"
    if _r["status"] != "ok":
        _upd = f"Last update {_when} failed. Numbers may be out of date"
    elif pd.Timestamp.now(tz="UTC") - _at > pd.Timedelta(hours=28):
        _upd = f"No update since {_when}. The daily job may not have run"
# last-updated chip in the hero, red when the last run failed or is over 28 h old
_chip = (f'<span class="upd{" stale" if _upd else ""}" title="{escape(_upd)}"><i></i>Updated {escape(_imported)}</span>'
         if _imported else "")
st.markdown(f"""<div class="sc-hero"><div class="badge">{_badge}</div>
<div class="txt"><div class="kicker">{_kick}</div><div class="brand">{_main}</div></div>{_chip}</div>""", unsafe_allow_html=True)

# Glossary written for a coach seeing the dashboard for the first time.
# (group, [(metric name, target pill or "", plain explanation), ...])
GUIDE_GROUPS = [
    ('Results', [
        ('Total views / Total videos', '', 'Every post on every platform (each cross-post counts) and all of their views.'),
        ('CPM', 'lower is better', 'Cost per 1,000 views: what your creators earned ÷ views × 1,000. Top creators are under $4; $10+ is bad.'),
        ('Active creator ratio', 'higher is better', 'How many of your creators are really active this month. Each creator adds (videos this month ÷ days so far), capped at 1, so a creator posting every day adds 1 and one posting every other day adds 0.5. Your ratio is the total across all your active creators.'),
        ('Unique videos', '', 'Videos your creators uploaded, counted on the day they were posted. The same video on several platforms counts once.'),
        ('10k+ / 1M+ videos', '', 'Videos that passed 10,000 / 1,000,000 views. Views are re-checked every morning for 7 days, so recent days can still go up.'),
        ('Creators who missed a day', 'lower is better', 'Creators with at least one day in the last 7 without a video (creators who joined mid-week count too).'),
        ('Creators posting 3+ / 5+ every day', '', 'Creators who posted at least 3 (or 5) videos on every one of the last 7 days.'),
        ('Month to date', '', 'The league at the top: views and videos since the 1st of the month. Click any column to sort by it.'),
        ('Last 7 days', '', 'The 7 days ending on the latest day with data (Mon–Sun for a finished week).'),
    ]),
    ('Coaching', [
        ('Morning check-in reach', 'every creator', "Send one message in every creator's channel (or trial thread) each day, from 30 min before your first scheduled check-in until your second one. Each miss shows the exact window."),
        ('Replies < 15 h', 'within 15 h', "When a creator messages you, reply within 15 hours. The clock starts at their first message that needs an answer (“thanks”, “ok” or an emoji don't) and stops at the first reply from you or other staff."),
        ('Questions answered', 'higher is better', 'Share of creator questions that got a real answer from you.\nMissed if you:\n• never replied\n• only said "ok", an emoji, or "will check" with nothing after\n• approved a rule break or let an excuse slide\nClick a miss on your page to see the exchange.'),
        ('Quiet creators brought back', 'higher is better', 'When a creator goes 24 hours without a message or a post, did they post a new video within the next 48 hours? A message alone doesn\'t count. Your follow-up is how you bring them back; this counts whether it worked.'),
        ('First contact < 24 h', 'within 24 h', 'When a new creator joins (a new channel or thread), send them your first message within 24 hours.'),
        ('Escalated ghosting creators to management', 'by 96 h', "A creator is ghosting when they've gone 72 hours with no Discord message and no LaunchPoint post. Name them in your channel with management before they hit 96 hours."),
        ('Wins shouted out (25k+ videos)', 'every one', "Shout out every video that hits 25k views in 🏆 wins: post a screenshot and @ the creator. One shout-out covers all their 25k+ videos before it."),
    ]),
    ('Office hours', [
        ('Submitted weekly schedule', 'once a week', "Post this week's schedule image in your 📆 schedule channel. Anything from the Sunday before through Saturday counts, and it turns green the morning after you post it."),
        ('Coach hosted office hours', '10+ min', 'Be in a voice channel for at least 10 minutes of each office-hours slot on your schedule. The voice bot tracks this and it counts toward your overall score.'),
        ('OH morning reminder', 'each OH day', 'On each office-hours day, remind your creators about it before your midday check-in.'),
        ('OH before meeting reminder', '0–20 min before', 'Remind them again in the 20 minutes before each session starts.'),
        ('Creators per call', 'no target', 'How many of your creators join your office hours and the Mon/Thu 9:00 PM ET group call (10+ min counts).'),
        ('Average office-hours length', 'no target', "How long you're in voice for office hours on average, from 15 min before the slot to 60 min after it ends."),
        ('Office-hours creator-minutes', 'higher is better', "How many creators came to your office hours and how long they stayed, in one number: every creator's minutes in your voice channel while you were there, added up for the week. 8 creators who each stay 45 minutes = 360. A creator counts from 10 minutes."),
    ]),
    ('When you click a creator', [
        ('Creators table', '', 'Each of your active creators over the last 7 days: videos, days posted, views, earnings and CPM. Pick one to see their posts per day, goals and promises.'),
        ('Median views by platform', 'under 200 = flagged', "Median views per post on each of the creator's accounts (Instagram, TikTok, YouTube Shorts, Facebook Reels), posts uploaded in the last 7 days. The median is the middle post, so one viral video doesn't hide an account that's otherwise dead. An account with a median under 200 views and 3+ posts turns red and shows up in What to fix. A platform with no posts this week shows 0 in red: check for a shadowban, unfinished warmup or the wrong format."),
        ('Median likes / shares / engagement', '', "Typical numbers per post over the last 7 days, using the middle post so one viral video doesn't skew it. Engagement = (likes + comments + shares) ÷ views. YouTube is left out of shares because it doesn't report them."),
        ('Replies < 24 h', '', 'When you ask a creator a question or give them a task, did they answer within 24 hours?'),
        ('Office hours / Group calls', '', 'Which of your office hours and Mon/Thu group calls they joined for 10+ min (tracked since Nov 10).'),
        ('Goals', '', 'Goals they set themselves in their channel, checked against their posting: met, on track, behind or missed.'),
        ('Follow-through', '', "Posting and call promises only (“I'll post 3 tomorrow”, “I'll join OH”), checked against what happened. Kept ÷ (kept + broken), last 14 days."),
    ]),
]


# Glossary box removed; GUIDE_GROUPS still feeds the column-header hovers
if df.empty:
    st.info("No data yet. The daily job hasn't run.")
    st.stop()

last = runs.iloc[0] if not runs.empty else None

# --- filters (one row) --------------------------------------------------------
latest = max(df["date"])
mondays = sorted({d - timedelta(days=d.weekday()) for d in df["date"]}, reverse=True)
# The week picker is drawn under the month-to-date league table, where the weekly numbers start. Its value is read here first, from the session, so everything above it
# on the page can still be worked out for the chosen week.
if st.session_state.get("week") not in mondays:
    st.session_state["week"] = mondays[0]
week = st.session_state["week"]
coach_opts = [c["slug"] for c in config.COACHES if c["slug"] in set(df["coach"])]


# removed: no longer scored; old rows hidden. "checkins": "this doesn't matter for coaching metric"
# (still computed, since its schedule read tells why office-hours reminders have no data)
# reply_quality / follow_ups: replaced by answered / reengaged
RETIRED = {"update_push", "escalations", "checkins", "reply_quality", "follow_ups"}
CHK = df[df["metric"] == "checkins"]
df = df[~df["metric"].isin(RETIRED)]


def week_rows(start):
    return df[(df["date"] >= start) & (df["date"] <= start + timedelta(days=6))]


week_df = week_rows(week)
prev_df = week_rows(week - timedelta(days=7))

# what days this page covers
week_end = week + timedelta(days=6)
scored = sorted(set(week_df["date"]))
through = scored[-1] if scored else None
partial = through is not None and through < week_end
# one status line. Hover explains upload-date
# counting and why open days can change. The stale-data warning is admin-only: coaches can't fix it.
def _span(a, b):
    return f"{a:%a %b %-d}" if a == b else f"{a:%a %b %-d} – {b:%a %b %-d}"


_wk_last = min(week_end, latest)
_open = week_end >= latest - timedelta(days=3)
_open_span = _span(max(week, latest - timedelta(days=3)), _wk_last)     # only this week's unsettled days
# one fact: how far the data goes; the open days and the why are in the hover
_status = (f"Data through {through:%a %b %-d}" + (" · may still change" if _open else " · final")) if through else ""
_tip = ("Videos count on the day they were uploaded. " + (f"{_open_span} can still change: coaches still have time to "
        "reply and follow up." if _open else "Every day in this week has settled."))
chip = f'<span class="upd{"" if _open else " final"}" title="{escape(_tip)}"><i></i>{escape(_status)}</span>' if _status else ""
range_html = f'<div class="sc-range">{chip}{f"<span class=warn>⚠ {escape(_upd)}</span>" if _upd and not ME else ""}</div>'

# one-line hover help per column
HELP = {
    "checkins": "Coach message within −30/+60 min of each scheduled check-in",
    "reply_15h": "Creator messages that needed a reply and got one within 15 h",
    "morning_checkin": "Creators messaged each day, from 30 min before the first check-in until the second",
    "follow_ups": "Creator silent 24 h → coach messaged them within the next 24 h",
    "first_contact": "New creators messaged by the coach within 24 h",
    "win_shoutouts": "25k+ videos from your creators that you shouted out in 🏆 wins (screenshot + @ the creator), last 7 days",
    "weekly_schedule": "This week's schedule image posted in the coach's 📆 schedule channel",
    "oh_morning_reminder": "Office-hours reminder sent that morning",
    "oh_last_reminder": "Office-hours reminder 0–20 min before the start",
    "reply_quality": "Creator questions given a real answer",
    "answered": "Creator questions that got a real answer (not ignored, not just “ok” or an emoji)",
    "reengaged": f"Creator quiet {config.QUIET_HOURS} h (no message, no post) → posted a new video within the next {config.REENGAGE_HOURS} h",
    "escalate_72h": "Creators with no message or post for 72 h raised with management by 96 h",
    "posts": "Unique videos uploaded (cross-posts once)",
    "viral_10k": "Videos with 10,000+ views",
    "viral_1m": "Videos with 1,000,000+ views",
    "new_creators": "New creator channels/threads",
    "coach_oh_hosted": "Coach in voice 10+ min during each scheduled office-hours slot",
    "attendance": "Average of the coach's creators per office hours / group call, 10+ min each",
    "oh_minutes": "How long the coach's office hours ran (time in voice, 15 min before to 60 min after the slot)",
    "oh_creator_minutes": "Each creator's minutes at the coach's office hours (10+ min, with the coach in the channel), added up",
    "views_7d": "Views on every platform post by the coach's creators uploaded in the last 7 days (cross-posts each count)",
    "videos_7d": "Every platform post by the coach's creators uploaded in the last 7 days (cross-posts each count)",
    "cpm_7d": "LaunchPoint earned $ ÷ views × 1,000 on the last 7 days' posts. Lower is better (top creators under $4)",
    "missed_day_7d": "Share of the coach's active creators with at least one day without a video, in the 7 days up to the day before the latest run (the newest day is still filling in on LaunchPoint)",
    "onboard_queue": "Your creators still in LaunchPoint's onboarding queue, as of the last run",
    "onboard_viral": "Their 10k+ videos that have earned $0 so far: stuck until onboarding is done",
    "daily_3x_7d": "Active creators with 3+ unique videos on every one of the last 7 days",
    "daily_5x_7d": "Active creators with 5+ unique videos on every one of the last 7 days",
    "active_ratio_mtd": "Sum over the coach's active creators of min(1, unique videos this month ÷ days so far this month). A creator posting daily adds 1",
    "reply_by_coach": "Share of answered creator messages where the first reply came from the coach, not other staff",
}


QM_SVG = '<svg viewBox="0 0 16 16" width="100%" height="100%" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" aria-hidden="true"><circle cx="8" cy="8" r="7.2"/><path d="M6.1 6.2a1.95 1.95 0 1 1 2.7 1.8c-.5.25-.8.6-.8 1.2v.4"/><circle cx="8" cy="11.6" r=".45" fill="currentColor"/></svg>'   # drawn, so it's centered in any font


def qm(m):
    """A small ? icon; hovering it shows the metric's definition."""
    t = HELP.get(m, "")
    return f'<span class="qm" tabindex="0">{QM_SVG}<span class="tip">{escape(t)}</span></span>' if t else ""
# Three tabs a coach can hold in their head: what their creators produced, how they coach,
# and their office-hours week. Same groups on the coach page, Results first.
GROUPS = {
    # grouped: views → videos → posting consistency → new creators
    "Results": ["cpm_7d",                                   # CPM first
                "views_7d", "viral_10k", "viral_1m",
                "videos_7d", "posts",
                "active_ratio_mtd", "daily_3x_7d", "daily_5x_7d", "missed_day_7d",
                "new_creators"],
    "Coaching": ["morning_checkin", "reply_15h", "answered", "first_contact",
                 "escalate_72h", "win_shoutouts",
                 # back in Coaching
                 "reengaged", "onboard_queue", "onboard_viral"],
    "Office hours": ["weekly_schedule", "coach_oh_hosted", "oh_morning_reminder", "oh_last_reminder",
                     "oh_creator_minutes", "attendance", "oh_minutes"],
}
NEON = set(GROUPS["Results"])
PASS_METRICS = [m for m, (_, k, _) in METRICS.items() if k == "pass"]
# Colored with the same 90/70 scale: every pass/fail metric plus the ranked coaching ones.
# The ranked ones stay out of the overall score.
GRADED = set(PASS_METRICS) | {"answered", "escalate_72h"}


def agg(rows, kind):
    if kind == "snap":                      # a rolling 7-day snapshot: use the latest day in the frame
        r = rows.dropna(subset=["value"])
        if not len(r):
            return None, None
        last = r.sort_values("date").iloc[-1]
        return last["value"], (None if pd.isna(last["total"]) else last["total"])
    if kind == "count":
        v = rows["value"].dropna()
        return (v.sum(), None) if len(v) else (None, None)
    r = rows.dropna(subset=["value", "total"])
    r = r[r["total"] > 0]
    return (r["value"].sum(), r["total"].sum()) if len(r) else (None, None)


def settled(rows):
    """Missed a day skips the newest snapshot: its last day is still missing videos
    LaunchPoint hasn't picked up yet (74 creators "missed" Wed Nov 18 vs 45–61 on other days). The run before it has
    been recomputed with complete data. Only one day in the frame: that one."""
    dates = sorted(rows["date"].dropna().unique())
    return rows[rows["date"] != dates[-1]] if len(dates) > 1 else rows


def rate(frame, slug, m):
    rows = frame[(frame["coach"] == slug) & (frame["metric"] == m)]
    v, t = agg(settled(rows) if m == "missed_day_7d" else rows, METRICS[m][1])
    if METRICS[m][1] == "count":
        return v, v, None
    if METRICS[m][1] == "snap":
        return snap_number(m, v, t), v, t
    return (v / t if t else None), v, t


def avg_text(m, v, t):
    """Display for an average metric: value ÷ total."""
    a = v / t if t else 0
    return f"{a:,.0f} min" if m == "oh_minutes" else f"{a:,.1f}"


def snap_number(m, v, t):
    """The number a 7-day snapshot is ranked and charted on."""
    if v is None:
        return None
    if m == "cpm_7d":
        return v / t * 1000 if t else None
    if m == "missed_day_7d":    # share of the team, not a count
        return v / t if t else None
    return v


def snap_text(m, v, t):
    """(value, sub-line) for a 7-day snapshot card."""
    if m == "cpm_7d":
        return (f"${v / t * 1000:,.2f}" if t else "—"), f"${v:,.0f} earned · {t or 0:,.0f} views"
    if m in ("views_7d", "videos_7d"):
        return f"{v:,.0f}", "last 7 days"
    if m == "active_ratio_mtd":
        return f"{v:,.1f}", f"of {t or 0:,.0f} active creators · month to date"
    if m == "onboard_queue":
        return f"{v:,.0f}", f"{t or 0:,.0f} waiting for review · {v - (t or 0):,.0f} getting ready"
    if m == "onboard_viral":
        return f"{v:,.0f}", "10k+ videos, $0 earned so far"
    if m == "missed_day_7d":
        return (f"{v / t:.0%}" if t else "—"), f"{v:,.0f} of {t or 0:,.0f} creators"
    return f"{v:,.0f}", f"of {t:,.0f} creators" if t else "creators"


def status(p, higher_is_better=True):
    """(css class, icon) for a rate; ranked metrics get no pass/fail colour."""
    if p is None:
        return "na", ""
    p = round(p, 2)                      # judge the number people see: 79.6 % shows as 80 %, so color it as 80 %
    if not higher_is_better:
        p = 1 - p
    if p >= GOOD_AT:
        return "good", "✅"
    return ("warn", "⚠️") if p >= WARN_AT else ("bad", "❌")


def overall(frame, slug):
    """Equal-weight average of the pass/fail metrics that had anything due this week."""
    rates = {m: rate(frame, slug, m)[0] for m in PASS_METRICS}
    rates = {m: r for m, r in rates.items() if r is not None}
    return (sum(rates.values()) / len(rates) if rates else None), rates


st.markdown("""<style>
.sc-table {border-collapse: collapse; width: 100%; font-size: 0.95rem;}
.sc-table th {text-align: left; font-weight: 600; padding: 8px 10px; border-bottom: 1px solid rgba(128,128,128,.35);
  cursor: help; white-space: normal; vertical-align: bottom;}
.sc-table td {padding: 8px 10px; border-bottom: 1px solid rgba(128,128,128,.15); white-space: nowrap;}
.sc-table td.num {font-variant-numeric: tabular-nums;}
.sc-table td.good {background: rgba(12,163,12,.16);}
.sc-table td.warn {background: rgba(250,178,25,.20);}
.sc-table td.bad  {background: rgba(208,59,59,.20);}
.sc-table td.na {color: rgba(128,128,128,.9);}
.sc-table tr:hover td {filter: brightness(1.08);}
.sc-card {background: #1f1f1f; border: 1px solid #2e2e2e; border-radius: 12px; padding: 14px 16px 10px; margin-bottom: 16px;}
.sc-card h4 {margin: 0 0 2px; font-size: 1rem; font-weight: 650;}
[data-testid="stHeaderActionElements"] {display: none;}  /* no heading link icons anywhere */
.sc-card .sub {font-size: .8rem; opacity: .7; margin-bottom: 10px;}
.sc-row {display: grid; grid-template-columns: 1.4rem minmax(7rem, 1fr) 1.6fr minmax(4.2rem, max-content); align-items: center;
  gap: 8px; padding: 4px 0; font-size: .92rem;}
.sc-row .rk {opacity: .55; font-variant-numeric: tabular-nums;}
.sc-row .val {text-align: right; font-variant-numeric: tabular-nums; font-weight: 600; white-space: nowrap;}
.sc-row .val .cnt {font-weight: 400; font-size: .78rem; opacity: .55; margin-left: 7px;}
.sc-bar {height: 8px; border-radius: 4px; background: rgba(128,128,128,.18); overflow: hidden;}
.sc-bar span {display: block; height: 100%; border-radius: 4px;}
.sc-bar .good {background: #0ca30c;} .sc-bar .warn {background: #fab219;} .sc-bar .bad {background: #d03b3b;}
.sc-bar .rank {background: #cfcfcf;} .sc-bar .na {background: transparent;}
.sc-issue {display: grid; grid-template-columns: 3.2rem 1fr; gap: 10px; padding: 7px 0;
  border-top: 1px solid rgba(128,128,128,.15); font-size: .92rem; line-height: 1.35;}
.sc-issue:first-of-type {border-top: none;}
.sc-issue .day {opacity: .65; font-variant-numeric: tabular-nums;}
.sc-issue .who {font-weight: 600;}
.sc-issue .what {opacity: .85;}
.sc-more {font-size: .8rem; opacity: .65; padding-top: 6px;}
.lb-row {display: grid; grid-template-columns: 1.6rem minmax(8rem, 1.1fr) 1.6fr 4.6rem minmax(12rem, 2fr);
  align-items: center; gap: 12px; padding: 7px 0; border-top: 1px solid rgba(128,128,128,.15); font-size: .95rem;}
.lb.with-delta .lb-row {grid-template-columns: 1.6rem minmax(8rem, 1.1fr) 1.6fr 4.6rem 6rem minmax(12rem, 2fr);}
.lb-row:nth-child(2) {border-top: none;}
.lb-head {font-size: .8rem; opacity: .6; border-top: none; padding-top: 0;}
.lb-row .rk {opacity: .55; font-variant-numeric: tabular-nums;}
.lb-row .nm {font-weight: 600;}
.lb-row .val {text-align: right; font-weight: 700; font-variant-numeric: tabular-nums;}
.lb-row .gap {font-size: .88rem; opacity: .8;}
.lb-delta.up {color: #3cc23c;} .lb-delta.down {color: #e06060;}
.kpi-group {font-weight: 650; font-size: .95rem; margin: 18px 0 8px; opacity: .9;}
.kpi-grid {display: grid; grid-template-columns: repeat(auto-fill, minmax(190px, 1fr)); gap: 12px; margin-bottom: 6px;}
.kpi {background: #1f1f1f; border: 1px solid #2e2e2e; border-top: 4px solid #555; border-radius: 12px; padding: 12px 14px;}
.kpi.good {border-top-color: #0ca30c;} .kpi.warn {border-top-color: #fab219;} .kpi.bad {border-top-color: #d03b3b;}
.kpi.rank {border-top-color: #cfcfcf;} .kpi.neon {border-top-color: #C8FB32;}
.sc-card.neon h4 {color: #C8FB32;}
.sc-card.issue {background: rgba(208,59,59,.08); border: 1px solid rgba(208,59,59,.45); border-top: 4px solid #d03b3b;}
.sc-card.issue h4 {color: #ff6b6b;}
.sc-card.issue .sub {color: #ff9b9b; opacity: .85;}
.sc-card.issue .sc-issue {border-top-color: rgba(208,59,59,.25);}
.sc-card.issue .who {color: #ffd0d0;} .kpi.na {border-top-color: #444;}
.nd {display: block; font-size: .75rem; opacity: .6; font-weight: 400;}
.nd-val {opacity: .45;}
.kpi-label {font-size: .85rem; color: rgba(250,250,250,.8); min-height: 2.3em; line-height: 1.25;}
.qm {position: relative; display: inline-block; width: 15px; height: 15px; margin-left: 6px; color: rgba(237,237,237,.6);
  cursor: help; vertical-align: -2px; line-height: 0;}
.qm > svg {display: block;}
.qm:hover, .qm:focus {color: #C8FB32; outline: none;}
.qm .tip {display: none; position: absolute; top: 21px; left: -10px; z-index: 1000; width: max-content; max-width: 260px;
  background: #111; color: #EDEDED; border: 1px solid #C8FB32; border-radius: 8px; padding: 8px 10px;
  font-size: .8rem; font-weight: 400; line-height: 1.35; letter-spacing: 0; text-transform: none; white-space: normal;
  text-align: left; box-shadow: 0 8px 24px rgba(0,0,0,.5);}
.qm:hover .tip, .qm:focus .tip {display: block;}
.kpi {position: relative;} .kpi:hover {z-index: 5;}
/* ? sits in the card's top-right corner; tooltip opens leftward so it stays on screen */
.sc-card, .kpi {position: relative;}
.sc-card .qm, .kpi .qm {position: absolute; top: 12px; right: 12px; margin: 0;}
.kpi .qm {top: 14px;}
.sc-card .qm .tip, .kpi .qm .tip {left: auto; right: -4px; max-width: 220px;}
.sc-card h4 {padding-right: 24px;} .kpi-label {padding-right: 20px;}
.kpi-value {font-size: 1.9rem; font-weight: 700; line-height: 1.15; font-variant-numeric: tabular-nums; white-space: nowrap; overflow: hidden; text-overflow: ellipsis;}
.kpi-value .ico {font-size: 1.2rem; margin-right: 6px; vertical-align: 4px;}
.kpi-sub {font-size: .8rem; opacity: .65; margin-top: 2px;}
.kpi-delta {font-size: .8rem; margin-top: 4px; opacity: .8;}
.kpi-delta.up {color: #3cc23c;} .kpi-delta.down {color: #e06060;}
/* KPI polish: color carries status, no emoji; bar shows met/due; delta as a pill */
.kpi-group {font-size: .72rem; font-weight: 700; text-transform: uppercase; letter-spacing: .08em; opacity: .5; margin: 22px 0 10px;}
.kpi-grid {grid-template-columns: repeat(auto-fill, minmax(200px, 1fr));}
.kpi {background: #1a1a1a; border: 1px solid #2a2a2a; border-top-width: 3px; padding: 14px 16px 14px;
  display: flex; flex-direction: column; transition: border-color .15s, background .15s, transform .15s, box-shadow .15s;}
/* hover makes a card stand out more, never less: the colored top bar stays */
.kpi:hover {border-left-color: #4a4a4a; border-right-color: #4a4a4a; border-bottom-color: #4a4a4a; background: #202020;
  transform: translateY(-2px); box-shadow: 0 10px 24px rgba(0,0,0,.45);}
.kpi-label {color: rgba(237,237,237,.7); font-size: .82rem;}
.kpi-value {font-size: 2rem; letter-spacing: -.02em; margin-top: 4px;}
.kpi.good .kpi-value {color: #3cc23c;} .kpi.warn .kpi-value {color: #fab219;} .kpi.bad .kpi-value {color: #ff5c5c;}
.kpi.bad {border-top-color: #ff5c5c;} .kpi.good {border-top-color: #3cc23c;}
.kpi.rank {border-top-color: #3a3a3a;}
.kpi-bar {height: 4px; background: #2a2a2a; border-radius: 2px; margin: 8px 0 6px; overflow: hidden;}
.kpi-bar i {display: block; height: 100%; border-radius: 2px; background: #8a8a8a;}
.kpi.good .kpi-bar i {background: #3cc23c;} .kpi.warn .kpi-bar i {background: #fab219;} .kpi.bad .kpi-bar i {background: #ff5c5c;}
.kpi.neon .kpi-bar i {background: #C8FB32;}
.kpi-sub {opacity: 1; color: rgba(237,237,237,.55);}
.kpi-foot {margin-top: auto; padding-top: 14px; display: flex; align-items: center; justify-content: space-between;
 gap: 8px; flex-wrap: wrap;}
.kpi-foot .kpi-delta {margin: 0; padding: 0;}
.kpi-rank {display: inline-flex; align-items: baseline; gap: 1px; padding: 3px 9px; border-radius: 999px;
 font-size: .8rem; font-weight: 800; font-variant-numeric: tabular-nums; background: rgba(255,255,255,.06);}
.kpi-rank em {font-style: normal; font-weight: 600; font-size: .7rem; opacity: .7;}
.kpi-rank.good {color: #3cc23c; background: rgba(60,194,60,.12);}
.kpi-rank.warn {color: #fab219; background: rgba(250,178,25,.12);}
.kpi-rank.bad {color: #ff5c5c; background: rgba(255,92,92,.12);}
.kpi-delta {margin-top: auto; padding-top: 10px; opacity: 1; color: rgba(237,237,237,.45); font-size: .76rem; font-weight: 600;}
.kpi-delta.up {color: #3cc23c;} .kpi-delta.down {color: #ff5c5c;}
.kpi.na {border-top-color: #2a2a2a;} .kpi.na .kpi-value {color: rgba(237,237,237,.3);}
</style>""", unsafe_allow_html=True)


NO_DATA = {
    "checkins": "no check-ins due",
    "oh_morning_reminder": "no office hours on their schedule",
    "oh_last_reminder": "no office hours on their schedule",
    "reply_15h": "no creator messages needed a reply",
    "morning_checkin": "no creator spaces to check",
    "follow_ups": "no creators went quiet 24 h",
    "first_contact": "no new creators this week",
    "escalate_72h": "no creators ghosted (72 h with no message or post)",
    "weekly_schedule": "no schedule posted yet this week",
    "active_ratio_mtd": "shows after the next daily run",
    "reply_quality": "no creator questions",
    "answered": "no creator questions",
    "reengaged": "no creators went quiet 24 h",
    "posts": "no LaunchPoint data",
    "viral_10k": "no LaunchPoint data",
    "viral_1m": "no LaunchPoint data",
    "new_creators": "no data",
    "coach_oh_hosted": "no office-hours slots ended (or no voice data yet)",
    "attendance": "no voice data yet",
    "oh_minutes": "no office hours hosted yet (or no voice data yet)",
    "oh_creator_minutes": "no office hours on their schedule (or no voice data yet)",
}


def no_data_reason(frame, slug, m):
    """Why a coach has nothing to score on a metric this week (shown next to their 0%)."""
    rows = frame[(frame["coach"] == slug) & (frame["metric"] == m)]
    for d in rows["detail"].dropna():
        for line in json.loads(d or "[]"):
            if line.startswith(("No schedule", "Schedule image found but not read")):
                return "no schedule posted to check against"
            if line.startswith("No check-ins on the schedule"):
                return "no check-ins on their schedule"
    if m in ("oh_morning_reminder", "oh_last_reminder"):
        chk = CHK[(CHK["coach"] == slug) & CHK["date"].isin(set(frame["date"]))]
        if any("No schedule" in (d or "") for d in chk["detail"]):
            return "no schedule posted, so no office-hours times to check"
    return NO_DATA.get(m, "no data to check")



def league_html(kicker, main, span, entity, data, cols, defs, top_line, lower=(), limit=None, danger=True, qualify=None,
                badge="📊", logos=True, qms=True):
    """League-table card: sorts in the browser, highest first (lowest for `lower`), ▲ on the sorted
    column. data rows: {emoji, name, sub?, me?, <col keys>}; cols: [[key, long label, short label]]."""
    qualify = qualify or {}
    return f"""<!doctype html><html><head><meta charset="utf-8">
<link href="https://fonts.googleapis.com/css2?family=Source+Sans+3:wght@400;600;700;800;900&display=swap" rel="stylesheet">
<style>html, body {{margin: 0; background: transparent; color: #EDEDED; font-family: "Source Sans 3", "Source Sans Pro", sans-serif;}}
{LEAGUE_CSS}
.league {{margin: 4px 2px 6px; box-shadow: 0 0 0 1px rgba(200,251,50,.35), 0 6px 18px -10px rgba(200,251,50,.35);}}
.qm {{position: relative; display: inline-block; width: 13px; height: 13px; margin-left: 5px; cursor: help;
  vertical-align: -2px; line-height: 0;}}
.qm > svg {{display: block;}}
.qm:hover, .qm:focus {{color: #C8FB32; outline: none;}}
.qm .tip {{display: none; position: absolute; top: 18px; right: -6px; z-index: 50; width: max-content; max-width: 220px;
  background: #111; color: #EDEDED; border: 1px solid #C8FB32; border-radius: 8px; padding: 7px 9px; font-size: .78rem;
  font-weight: 400; line-height: 1.35; text-transform: none; letter-spacing: 0; white-space: normal; text-align: left;
  box-shadow: 0 8px 24px rgba(0,0,0,.5);}}
.qm:hover .tip, .qm:focus .tip {{display: block;}}
.lg-head {{opacity: 1; color: rgba(237,237,237,.55);}} .lg-head .num.on, .lg-head .lg-sort.on {{color: #C8FB32;}}
.lg-head, .lg-head .num {{overflow: visible; position: relative; z-index: 20;}}
.five .lg-row {{grid-template-columns: 2.1rem 2.3rem minmax(10rem, 1fr) repeat(5, minmax(max-content, 5.4rem));}}
.five.nologo .lg-row {{grid-template-columns: 2.1rem minmax(10rem, 1fr) repeat(5, minmax(max-content, 5.4rem));}}
@media (max-width: 700px) {{ .five.nologo .lg-row {{grid-template-columns: 1.5rem minmax(4rem, 1fr) repeat(5, max-content);}} }}
.five .lg-row .nm {{white-space: normal; overflow: visible; line-height: 1.15;}}
.lg-row .nsub {{display: block; font-size: .72rem; font-weight: 500; opacity: .55;}}
@media (max-width: 700px) {{ .five .lg-row {{grid-template-columns: 1.5rem 1.4rem minmax(4rem, 1fr) repeat(5, max-content);}} }}
.lg-row.me {{box-shadow: inset 0 0 0 2px #C8FB32;}} .lg-row.me .nm::after {{content: "{"" if AS_COACH else "  (you)"}"; font-weight: 400; opacity: .7;}}</style></head><body>
<div class="league{' five' if len(cols) == 5 else ''}{'' if logos else ' nologo'}"><div class="lg-top"><div class="lg-badge">{badge}</div>
<div class="lg-title"><div class="kicker">{escape(kicker)}</div><div class="main">{escape(main)}</div></div>
<div class="lg-pill" id="pill"></div></div><div class="table" id="tbl"></div></div>
<script>
const DATA = {json.dumps(data, ensure_ascii=False).replace("</", "<\\/")};
const COLS = {json.dumps(cols, ensure_ascii=False)};
const LOGOS = {json.dumps(logos)}, QMS = {json.dumps(qms)};
const LOW = {json.dumps(list(lower))}, LIMIT = {json.dumps(limit)}, DANGER = {json.dumps(danger)};
const QUAL = {json.dumps(qualify)};
const SPAN = {json.dumps(span)};
const QM = {json.dumps(QM_SVG)};
const DEFS = {json.dumps(defs, ensure_ascii=False)};
let key = "views";   // default sort; no "overall" option
const fmt = (v, k) => v == null ? "—" : k === "cpm" ? "$" + v.toFixed(2) : Math.round(v).toLocaleString("en-US");
const sv = (r, k) => QUAL[k] && !r[QUAL[k]] ? null : r[k] == null ? null : (LOW.includes(k) ? -r[k] : r[k]);
const esc = t => String(t).replace(/[&<>"]/g, c => ({{"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"}}[c]));
function render() {{
  let rows = DATA.slice().filter(r => sv(r, key) != null || !QUAL[key])
    .sort((a, b) => ((sv(b, key) ?? -1e18) - (sv(a, key) ?? -1e18)) || ((b.views ?? -1) - (a.views ?? -1)));
  if (LIMIT) rows = rows.slice(0, LIMIT);
  const n = rows.length;
  let h = '<div class="lg-row lg-head"><span class="rk">#</span>' + (LOGOS ? '<span></span>' : '') + '<span>{escape(entity)}</span>';
  for (const [k, label, short] of COLS)
    h += '<span class="num' + (key === k ? ' on' : '') + '"><span class="lg-sort' + (key === k ? ' on' : '') +
         '" data-k="' + k + '"><span class="long">' + label + '</span><span class="short">' + short + '</span>' +
         (key === k ? ' ▲' : '') + '</span>' + (QMS ? '<span class="qm" tabindex="0">' + QM + '<span class="tip">' + esc(DEFS[k]) + '</span></span>' : '') + '</span>';
  h += '</div>';
  rows.forEach((r, j) => {{
    const i = j + 1;
    const zone = i <= 3 ? " top3 z" + i : (DANGER && n > 6 && i > n - 3 ? " danger d" + (i - (n - 3)) : "");
    h += '<div class="lg-row' + zone + (r.me ? ' me' : '') + '"><span class="rk"><span>' + i + '</span></span>' + (LOGOS ? '<span class="logo">' + r.emoji + '</span>' : '') +
         '<span class="nm">' + esc(r.name) + (r.sub ? '<span class="nsub">' + esc(r.sub) + '</span>' : '') + '</span>';
    for (const [k] of COLS) h += '<span class="num' + (key === k ? ' on' : '') + '">' + fmt(r[k], k) + '</span>';
    h += '</div>';
    if (i === 3 && n > 3) h += '<div class="lg-line top">▲ ' + {json.dumps(top_line)} + ' ▲</div>';
    if (DANGER && i === n - 3 && n > 6) h += '<div class="lg-line bottom">▼ Relegation Danger ▼</div>';
  }});
  document.getElementById("tbl").innerHTML = h;
  document.getElementById("pill").textContent = SPAN;   // dates only
  document.querySelectorAll(".lg-sort").forEach(el => el.onclick = () => {{ key = el.dataset.k; render(); }});
}}
render();
</script></body></html>"""


# --- 0. act now (Nov 30, 2026): today so far, waiting on you, new creators to welcome, posting checks -------------
from scorecard import coach_live  # noqa: E402

_ACT_CSS = """<style>
.act-row {display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 10px; margin: 4px 0 18px;}
.act-tile {background: #1b1b1b; border: 1px solid #2c2c2c; border-radius: 12px; padding: 12px 14px;}
.act-tile .v {font-size: 1.7rem; font-weight: 800; line-height: 1.1; font-variant-numeric: tabular-nums;}
.act-tile .l {font-size: .82rem; opacity: .75; margin-top: 2px;}
.act-tile.bad .v {color: #ff6b6b;} .act-tile.ok .v {color: #C8FB32;}
.wait {font-weight: 800; font-variant-numeric: tabular-nums;} .wait.red {color: #ff6b6b;} .wait.amber {color: #ffb020;}
.ib-quote {border-left: 3px solid #444; padding: 2px 0 2px 10px; margin: 6px 0; white-space: pre-wrap; opacity: .92;}
.ib-coach {font-size: .85rem; opacity: .6;}
@media (max-width: 700px) {.act-row {grid-template-columns: repeat(2, minmax(0, 1fr));}}
</style>"""


def _hrs(h):
    return f"{h * 60:.0f} min" if h < 1 else f"{h:.0f} h" if h < 48 else f"{h / 24:.1f} d"


def _wait_cls(h):
    return "red" if h >= config.REPLY_HOURS else "amber" if h >= config.REPLY_HOURS / 3 else ""


@st.fragment(run_every=120)
def act_now():
    now_ = time.time()
    try:
        td = coach_live.today(ME, now_)
    except Exception as e:      # tables not filled yet (before the first full scan)
        st.caption(f"Today's lists fill in after the next full scan ({e.__class__.__name__})."); print(f"! act_now: {e!r}", flush=True)
        return
    if not td["creators"]:
        st.caption("Today's lists fill in after the next full scan.")
        return
    st.markdown(_ACT_CSS, unsafe_allow_html=True)
    posted = "—" if td["posted"] is None else f'{td["posted"]}/{td["creators"]}'
    tiles = [("bad" if td["asks"] else "ok", f'{td["asks"]} <span style="font-size:.9rem;opacity:.6">+{td["waiting"] - td["asks"]}</span>',
              "asking you something (+ other replies)"),
             ("bad" if td["to_welcome"] else "ok", td["to_welcome"], "new creators to welcome"),
             ("", f'{td["messaged"]}/{td["creators"]}', "creators you messaged today"),
             ("", posted, "creators posted today")]
    st.markdown('<div class="sec-head"><h3>Today</h3><div class="sc-range">'
                + (f'posts as of {datetime.fromtimestamp(td["scanned_at"], config.ET):%-I:%M %p} ET · ' if td["scanned_at"] else "")
                + 'messages live</div></div><div class="act-row">'
                + "".join(f'<div class="act-tile {c_}"><div class="v">{v}</div><div class="l">{escape(l)}</div></div>'
                          for c_, v, l in tiles) + "</div>", unsafe_allow_html=True)

    # waiting on you: things they asked first, then everything else (answers to your check-in questions etc.)
    items = coach_live.inbox(ME, now_)
    names_ = db.kv_get("member_names") or {}
    _, coach_id_, _ = coach_live.context(ME)

    def inbox_item(it):
        s = it["unit"]
        c1_, c2_ = st.columns([5, 1.3], vertical_alignment="top")
        body = "\n".join(coach_live.readable(coach_live._text(m), names_, coach_id_) for m in it["run"][-3:])
        last = it["last_staff"]
        c1_.markdown(
            f'**{escape(s["creator_name"] or s["name"])}** · #{escape(s["name"])} · waiting '
            f'<span class="wait {_wait_cls(it["wait_h"])}">{_hrs(it["wait_h"])}</span>'
            f'<div class="ib-quote">{escape(body[:600])}</div>'
            + (f'<div class="ib-coach">Last staff message ({_hrs((now_ - coach_live._ts(last)) / 3600)} ago): '
               f'{escape(coach_live.readable(coach_live._text(last), names_, coach_id_)[:160])}</div>'
               if last else '<div class="ib-coach">No staff message yet</div>'),
            unsafe_allow_html=True)
        c2_.link_button("Open in Discord", it["link"], use_container_width=True)
        if c2_.button("Mark read", key=f"mr_{s['unit_id']}", use_container_width=True,
                      help="Hide it until they send something new."):
            db.mark_read(s["unit_id"], it["run"][-1]["id"])
            st.rerun(scope="fragment")
        st.divider()

    ask_ = [i for i in items if i["asks"]]
    rest_ = [i for i in items if not i["asks"]]
    with st.expander(f"💬 Asks you something · {len(ask_)}", expanded=bool(ask_)):
        st.caption("A question, an @ of you, a problem, pay or leaving, or a long message. Longest wait first.")
        if not ask_:
            st.caption("Nothing waiting.")
        for it in ask_:
            inbox_item(it)
    with st.expander(f"🗨️ Other replies waiting · {len(rest_)}", expanded=False):
        st.caption("They spoke last but didn't ask anything, e.g. answers to your check-in. "
                   "“ok”, “thanks” and emoji are left out. Reply or react, or Mark read.")
        for it in rest_:
            inbox_item(it)

    # new creators
    todo, done = coach_live.welcomes(ME, now_)
    with st.expander(f"👋 New creators to welcome · {len(todo)}", expanded=bool(todo)):
        if not todo:
            st.caption("Everyone who joined in the last 7 days has heard from staff.")
        for w in todo:
            s = w["unit"]
            late = w["since_h"] >= config.FIRST_CONTACT_HOURS
            c1_, c2_ = st.columns([5, 1.3], vertical_alignment="center")
            c1_.markdown(f'**{escape(s["creator_name"] or s["name"])}** · #{escape(s["name"])} · opened '
                         f'<span class="wait {"red" if late else ""}">{_hrs(w["since_h"])} ago</span>'
                         + (" · past 24 h" if late else ""), unsafe_allow_html=True)
            c2_.link_button("Open in Discord", w["link"], use_container_width=True)
            if config.WELCOME_MESSAGE:
                st.code(config.WELCOME_MESSAGE.replace("{first}", coach_live.first_name(s)), language=None, wrap_lines=True)
        if done:
            st.caption("Welcomed in the last 7 days: " + ", ".join(
                f'{s["unit"]["creator_name"] or s["unit"]["name"]} ({_hrs(s["took_h"])})' for s in done))

    # posting checks
    pc = coach_live.posting(ME, now_)
    n_act = len(pc["idle"]) + len(pc["no_first_post"]) + len(pc["missed_yesterday"])
    with st.expander(f"📉 Posting checks · {n_act} to follow up", expanded=False):
        st.caption("From LaunchPoint as of the last scan, by upload date. Creators without a Discord handle on "
                   "LaunchPoint aren't checked.")
        for key_, title_, what_ in coach_live.GROUPS:
            rows_ = pc[key_]
            if not rows_:
                continue
            st.markdown(f"**{title_} · {len(rows_)}**  \n<span style='opacity:.7'>{escape(what_)}</span>", unsafe_allow_html=True)
            for s in rows_:
                if key_ == "idle":
                    extra = f'{s["idle_d"]:.0f} days since their last video'
                elif "age_d" in s:
                    extra = f'day {s["age_d"]:.0f}' + (" · said they're warming up" if s.get("warm_said") else "")
                else:
                    extra = "no video yesterday"
                st.markdown(f'- [{escape(s["creator_name"] or s["name"])}]'
                            f'({coach_live.link(db.kv_get("creator_guild") or "", s["unit_id"])}) · {extra}')


act_now()

# --- 1. month to date: the coach's own totals (no coach ranking on a coach's page)
mtd = df[(df["coach"] == ME) & df["metric"].isin(["views_mtd", "videos_mtd"])].dropna(subset=["value"])
if not mtd.empty:
    asof = max(mtd["date"])
    x = mtd[mtd["date"] == asof].set_index("metric")
    _v, _n = x["value"].get("views_mtd"), x["value"].get("videos_mtd")
    _cr = x["total"].get("videos_mtd") or x["total"].get("views_mtd")
    st.markdown(f'<div class="sec-head"><h3>This month</h3><div class="sc-range">{asof.replace(day=1):%b %-d} – '
                f'{asof:%b %-d}, by upload date</div></div>', unsafe_allow_html=True)
    _m = st.columns(4)
    _m[0].metric("Views", f"{_v:,.0f}" if _v is not None else "—")
    _m[1].metric("Unique videos", f"{_n:,.0f}" if _n is not None else "—")
    _m[2].metric("Creators", f"{_cr:,.0f}" if _cr is not None and not pd.isna(_cr) else "—")
    _m[3].metric("Views per video", f"{_v / _n:,.0f}" if _v and _n else "—")

# week picker + how far the data goes, right above the weekly numbers
# One header row: section title + how far the data goes on the left, week picker right.
c1, c2 = st.columns([3, 1.1], vertical_alignment="center")
_numbers_title = "Your numbers"
c1.markdown(f'<div class="sec-head"><h3>{_numbers_title}</h3>{range_html}</div>',
            unsafe_allow_html=True)
c2.selectbox("Week", mondays, key="week", format_func=lambda m: f"{m:%a %b %-d} – {m + timedelta(days=6):%a %b %-d}",
             label_visibility="collapsed")




@st.cache_data(ttl=300)
def creator_scores(coach, lo, hi):
    """(median buy-in, average sentiment, creators) from the newest creator_week snapshot in [lo, hi]."""
    try:
        with db.engine().connect() as c:
            cw_ = pd.read_sql(text("select asof, sentiment, sent_detail from creator_week where coach = :c "
                                   "and asof >= :lo and asof <= :hi"), c, params={"c": coach, "lo": lo, "hi": hi})
    except Exception:
        return None, None, 0
    if cw_.empty:
        return None, None, 0
    cw_ = cw_[cw_["asof"] == cw_["asof"].max()]
    buy = []
    for x in cw_["sent_detail"]:
        try:
            b = (json.loads(x) or {}).get("buyin") if isinstance(x, str) and x else None
        except ValueError:
            b = None
        if isinstance(b, dict) and b.get("score") is not None:
            buy.append(float(b["score"]))
    sent = cw_["sentiment"].dropna()
    # medians, not averages: one very active creator doesn't lift the whole cohort
    return (statistics.median(buy) if buy else None), (float(sent.median()) if len(sent) else None), len(cw_)


CMP_MEDIAN = {"reply_median": "reply_hours", "first_contact_median": "first_contact_hours"}   # sort value = -hours



# --- who is stuck in onboarding.
# The daily job already saves both lists as the onboard_queue / onboard_viral details; one card per coach, creators
# with stuck 10k+ videos first (most stuck views first), then waiting for review, then getting ready.
_Q_RE = re.compile(r"^(.*?): (waiting for review|getting ready)(.*)$")
_V_RE = re.compile(r"^(.*?): ([\d,]+) views — (.*?)\s*(https?://\S+)?$")


def stuck_lists(slug):
    """(as-of line, [creator dict]) from the latest onboard_queue / onboard_viral snapshot in the week."""
    def last(m):
        r = week_df[(week_df["coach"] == slug) & (week_df["metric"] == m)].sort_values("date")
        return json.loads(r.iloc[-1]["detail"] or "[]") if not r.empty else []
    q, v = last("onboard_queue"), last("onboard_viral")
    people = {}
    for line in q[1:]:
        mm = _Q_RE.match(line)
        if mm:
            people[mm[1]] = {"name": mm[1], "status": mm[2], "note": mm[3].lstrip(", "), "videos": []}
    for line in v[1:]:
        mm = _V_RE.match(line)
        if mm:
            c = people.setdefault(mm[1], {"name": mm[1], "status": "", "note": "", "videos": []})
            c["videos"].append((int(mm[2].replace(",", "")), mm[3], mm[4] or ""))
    rows = sorted(people.values(), key=lambda c: (-sum(x[0] for x in c["videos"]), c["status"] != "waiting for review", c["name"].lower()))
    return (q[0] if q else ""), rows


def _plat(url):
    h = urlparse(url).netloc.lower()
    return next((n for k, n in (("tiktok", "TikTok"), ("instagram", "Instagram"), ("youtu", "YouTube"), ("facebook", "Facebook"),
                                ("x.com", "X"), ("twitter", "X"), ("snapchat", "Snapchat")) if k in h), h.replace("www.", "") or "link")



def stuck_fix(slug):
    """Stuck in onboarding as a What to fix card: same stripe,
    dot, title, count pill and round chevron as the other rows; red with stuck 10k+ videos, yellow with anyone waiting."""
    asof, rows = stuck_lists(slug)
    nv = sum(len(c["videos"]) for c in rows)
    nq = sum(1 for c in rows if c["status"])
    cls = "bad" if nv or nq else "good"   # red while anyone is waiting
    pill = (f"{nv} stuck 10k+ video{'s' if nv != 1 else ''}" if nv else f"{nq} onboarding" if nq else "All clear")
    sub = f"{nq} creator{'s' if nq != 1 else ''} onboarding · {nv} stuck 10k+ video{'s' if nv != 1 else ''}" + (f" · {asof.split(': ')[0]}" if asof else "")
    items = []
    for c in rows:
        tag = (f'<span class="sk-pill {"w" if c["status"] == "waiting for review" else "g"}">{escape(c["status"])}</span>'
               if c["status"] else "")
        vids = "".join(
            f'<div class="sk-v"><span>{views:,}</span>'
            + (f'<a href="{escape(url)}" target="_blank" rel="noopener">{escape(_plat(url))} · {escape(t or "video")}</a>'
               if url else escape(t or "video"))
            + '</div>' for views, t, url in c["videos"])
        stuck = (f'<span class="sk-n">{len(c["videos"])} stuck 10k+ · {sum(x[0] for x in c["videos"]):,} views</span>'
                 if c["videos"] else "")
        items.append(f'<div class="fx-it sk-it"><div><div class="sk-top"><b>{escape(c["name"])}</b>{tag}{stuck}</div>'
                     + (f'<div class="sk-note">{escape(c["note"])}</div>' if c["note"] else "") + vids + '</div></div>')
    body = "".join(items) or '<div class="fx-hint">Nobody in the onboarding queue.</div>'
    return (f'<details class="fx {cls}"><summary><div class="fx-head"><span class="fx-dot"></span>'
            f'<span class="fx-title">Clear the onboarding queue</span><span class="fx-n">{escape(pill)}</span>'
            f'<span class="fx-chev" aria-hidden="true"></span></div><div class="fx-score">{escape(sub)}</div></summary>'
            + body + '</details>')


STUCK_CSS = ('<style>.sk-g {display: grid; grid-template-columns: repeat(auto-fill, minmax(360px, 1fr)); gap: 10px; margin: 6px 0 24px; align-items: start;}'
             'details.sk {background: #1a1a1a; border: 1px solid #2a2a2a; border-radius: 12px; padding: 12px 14px;}'
             'details.sk > summary {list-style: none; cursor: pointer; display: flex; justify-content: space-between; align-items: baseline; gap: 10px;}'
             'details.sk > summary::-webkit-details-marker {display: none;}'
             'details.sk > summary b {font-size: .92rem; color: #F0F0F0;} details.sk > summary span {font-size: .75rem; color: rgba(237,237,237,.55);}'
             'details.sk > summary::after {content: "▾"; color: rgba(237,237,237,.45); margin-left: 6px;} details.sk[open] > summary::after {content: "▴";}'
             '.sk-asof {font-size: .72rem; color: rgba(237,237,237,.4); margin: 6px 0 2px;}'
             '.sk-r {padding: 8px 0; border-top: 1px solid #242424; font-size: .84rem;}'
             '.sk-top {display: flex; flex-wrap: wrap; gap: 8px; align-items: center;} .sk-top b {color: #F0F0F0;}'
             '.sk-pill {font-size: .68rem; font-weight: 700; padding: 2px 8px; border-radius: 999px;}'
             '.sk-pill.w {background: rgba(245,179,66,.15); color: #F5B342;} .sk-pill.g {background: rgba(237,237,237,.08); color: rgba(237,237,237,.7);}'
             '.sk-n {font-size: .72rem; font-weight: 700; color: #C8FB32; margin-left: auto;}'
             '.sk-note {font-size: .74rem; color: rgba(237,237,237,.5); margin-top: 2px;}'
             '.sk-v {display: grid; grid-template-columns: 5.5rem minmax(0, 1fr); gap: 8px; font-size: .78rem; padding: 3px 0 0 10px;}'
             '.sk-v span {font-variant-numeric: tabular-nums; color: rgba(237,237,237,.8);}'
             '.sk-v a {color: #C8FB32; text-decoration: none; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;}'
             '.sk-none {font-size: .8rem; color: rgba(237,237,237,.4); padding: 8px 0 0;}'
             '.fx-it.sk-it {grid-template-columns: 1fr;} .sk-it .sk-v {padding-left: 0;}</style>')

#

# (the all-coaches Top 10 phrases grid was removed Nov 17: Coach themes below covers it; coach pages keep
# their own Most-used phrases card)


# --- 3. one coach -------------------------------------------------------------------------
slug = ME           # "Your numbers" is the header row with the week picker
mine_all = df[df["coach"] == slug]
mine = week_df[week_df["coach"] == slug]

# cut from coach pages: Total videos (every cross-post; contradicted Unique videos),
# Active creator ratio (unreadable), 3+/5+ every day (the creators table's day grid shows posting), New creators
# (coaches don't own onboarding since Nov 9). Empty cards and 1M+ stay.
# Active creator ratio back on coach pages.
COACH_HIDE = {"videos_7d", "daily_3x_7d", "daily_5x_7d", "new_creators",
              # moved to What to fix: the misses are listed there, the cards only repeated the count
              "onboard_queue", "onboard_viral", "missed_day_7d", "win_shoutouts", "escalate_72h"}
# reply and first-contact cards show the week's median time instead of the share on time; the late
# ones still show in What to fix
MEDIAN_CARD = {"reply_15h": "reply_median", "first_contact": "first_contact_median"}
MEDIAN_SRC = {"reply_median": ("reply_hours", "replies"), "first_contact_median": ("first_contact_hours", "new creators")}
# Results also shows average views per day, and the coach's creators' average buy-in and sentiment.
# Worked out here from views_7d and the creators' weekly scores (creator_week), not saved as metrics.
EXTRA = {"avg_views_day": "Avg views / day", "buyin_avg": "Median creator buy-in",   # sentiment removed
         "reply_median": "Median reply time", "first_contact_median": "Median time to first contact"}
HELP.update({
    "avg_views_day": "Total views (last 7 days) ÷ 7.",
    "reply_median": "Median time from a creator's message needing a reply to your reply, over every reply this week. "
                    f"Lower is better. Replies over {config.REPLY_HOURS} h and unanswered messages are listed in What to fix.",
    "first_contact_median": "Median time from a new creator's channel opening to your first message, this week. Lower is "
                            "better. Anyone not messaged within 24 h is listed in What to fix.",
    "buyin_avg": "Median buy-in (0–100) of your creators, last 7 days: messages in the server, unique videos per day, "
                 "minutes on calls, minutes stayed in office hours + group calls and read-only posts reacted to, each as a percentile vs every creator on the campaign.",
    "sentiment_avg": "Median sentiment (0–100) of your creators, last 7 days: active outside their own channel, posting "
                     "wins, encouraging other creators, and the tone of their messages.",
})


def hrs_text(h):
    """1.6 → "1.6 h", 0.4 → "24 min"."""
    return f"{h * 60:.0f} min" if h < 1 else f"{h:.1f} h"


def extra_card(m, slug):
    """One of the EXTRA cards: (value, previous week's value, sub line)."""
    if m == "avg_views_day":
        v, pv = rate(week_df, slug, "views_7d")[0], rate(prev_df, slug, "views_7d")[0]
        return (v / 7 if v is not None else None), (pv / 7 if pv is not None else None), "last 7 days"
    if m in MEDIAN_SRC:
        src, what = MEDIAN_SRC[m]
        def hours(frame):
            out = []
            for d_ in frame[(frame["coach"] == slug) & (frame["metric"] == src)]["detail"].dropna():
                for x in ((json.loads(d_) or [""])[0] or "").split(","):
                    try:
                        out.append(float(x))
                    except ValueError:
                        pass
            return out
        now_h, prev_h = hours(week_df), hours(prev_df)
        return ((statistics.median(now_h) if now_h else None), (statistics.median(prev_h) if prev_h else None),
                f"over {len(now_h)} {what} this week")
    i = 0 if m == "buyin_avg" else 1
    now_ = creator_scores(slug, week.isoformat(), week_end.isoformat())
    pw = week - timedelta(days=7)
    prev_ = creator_scores(slug, pw.isoformat(), (pw + timedelta(days=6)).isoformat())
    return now_[i], prev_[i], f"out of 100 · {now_[2]} creators"


NO_RANK = {"weekly_schedule"}    # submitted / missed: a rank says nothing


def _rank(m, slug):
    """(rank, coaches, tied, color class) for one card this week, same better/worse direction
    as the card's week-over-week arrow. Coaches with no number for it are left out; equal numbers share a rank."""
    if m in NO_RANK:
        return None
    hib = (m not in MEDIAN_SRC) if m in EXTRA else METRICS[m][2]
    vals = {}
    for s_ in coach_opts:
        x = extra_card(m, s_)[0] if m in EXTRA else rate(week_df, s_, m)[0]
        if x is not None and not pd.isna(x):
            vals[s_] = float(x)
    if slug not in vals or len(vals) < 2:
        return None
    me_, n = vals[slug], len(vals)
    r = 1 + sum(1 for x in vals.values() if abs(x - me_) > 1e-9 and (x > me_ if hib else x < me_))
    tied = sum(1 for x in vals.values() if abs(x - me_) <= 1e-9) > 1
    # same zones as the coach league table: top 3 green, bottom 3 red ("relegation"), the rest yellow
    return r, n, tied, ("good" if r <= 3 else "bad" if r > n - 3 else "warn")


# Results cards are colored by the coach's rank: top 3 green, middle yellow, bottom 3 red.
# Buy-in keeps its own bands (green 70+, yellow 40+).
RANK_COLORED = "Results"


def rank_color(group, m, slug, cls):
    # also every card with no pass/fail standard
    if (group != RANK_COLORED and cls != "rank") or m == "buyin_avg":
        return cls
    rk = _rank(m, slug)
    return rk[3] if rk else cls


def coach_rank(m, slug):
    rk = _rank(m, slug)
    if not rk:
        return ""
    r, n, tied, cls = rk
    tip = "Rank among all coaches this week" + (" (tied)" if tied else "")
    return f'<span class="kpi-rank {cls}" title="{tip}">#{r}<em> of {n}{" · tied" if tied else ""}</em></span>'


def foot(rank, delta):
    """Card footer (Nov 14 design pass): rank pill on the left, week-over-week change on the right."""
    return f'<div class="kpi-foot">{rank}{delta}</div>' if rank or delta else ""


for name, metrics in GROUPS.items():
    cards = []
    shown = [MEDIAN_CARD.get(x, x) for x in metrics if x not in COACH_HIDE]
    if name == "Results":
        shown.insert(shown.index("views_7d") + 1 if "views_7d" in shown else 0, "avg_views_day")
    if name == "Coaching":
        shown += ["buyin_avg"]          # moved from Results
    for m in shown:
        if m in EXTRA:
            v, pv, sub = extra_card(m, slug)
            if v is None:
                cards.append(f'<div class="kpi na"><div class="kpi-label">{escape(EXTRA[m])}{qm(m)}</div>'
                             f'<div class="kpi-value nd-val">—</div><div class="kpi-sub">Fills in on the next daily run</div></div>')
                continue
            if m == "avg_views_day":
                cls, value = "neon", f"{v:,.0f}"
            elif m in MEDIAN_SRC:     # colored by rank among coaches, lower is better
                rk = _rank(m, slug)
                cls, value = (rk[3] if rk else "rank"), hrs_text(v)
            else:     # same colors as the creators table: green 70+, yellow 40+, red under 40
                cls, value = ("good" if v >= 70 else "warn" if v >= 40 else "bad"), f"{v:.0f}"
            d_html = ""
            if pv is not None and m in MEDIAN_SRC:
                diff = v - pv
                if abs(diff) < 0.05:
                    d_html = '<div class="kpi-delta">No change vs last week</div>'
                else:     # ▼ = faster = better (green)
                    d_html = (f'<div class="kpi-delta {"down" if diff > 0 else "up"}">{"▲" if diff > 0 else "▼"} '
                              f'{hrs_text(abs(diff))} vs last week</div>')
            elif pv is not None:
                diff = v - pv
                if abs(diff) < (0.5 if m != "avg_views_day" else 1):
                    d_html = '<div class="kpi-delta">No change vs last week</div>'
                else:
                    d_html = (f'<div class="kpi-delta {"up" if diff > 0 else "down"}">{"▲" if diff > 0 else "▼"} '
                              f'{abs(diff):,.0f} vs last week</div>')
            cls = rank_color(name, m, slug, cls)
            bar = ""      # buy-in part bars removed
            cards.append(f'<div class="kpi {cls}"><div class="kpi-label">{escape(EXTRA[m])}{qm(m)}</div>'
                         f'<div class="kpi-value">{value}</div><div class="kpi-sub">{bar}<div>{escape(sub)}</div></div>{foot(coach_rank(m, slug), d_html)}</div>')
            continue
        label, kind, hib = METRICS[m]
        p, v, t = rate(week_df, slug, m)
        pp = rate(prev_df, slug, m)[0]
        if v is None:
            why = no_data_reason(week_df, slug, m)
            cards.append(f'<div class="kpi na"><div class="kpi-label">{escape(label)}{qm(m)}</div>'
                         f'<div class="kpi-value nd-val">—</div>'
                         f'<div class="kpi-sub">{escape(why[:1].upper() + why[1:])}</div></div>')
            continue
        if kind == "count":
            cls, value, sub = ("neon" if m in NEON else "rank"), f"{v:,.0f}", "this week"
            delta = None if pp is None else ((v - pp) * (1 if hib else -1), f"{abs(v - pp):,.0f} vs last week", v - pp)
        elif kind == "avg":
            cls, value = "rank", avg_text(m, v, t)
            sub = f"over {t:,.0f} {'sessions' if m == 'oh_minutes' else 'calls'}"
            delta = None
        elif kind == "snap":
            cls = "neon"
            value, sub = snap_text(m, v, t)
            delta = None
            if pp is not None and p is not None:
                diff = p - pp
                txt = (f"${abs(diff):,.2f}" if m == "cpm_7d"
                       else f"{abs(diff):,.1f}" if m == "active_ratio_mtd"
                       else f"{abs(diff) * 100:.0f} pts" if m == "missed_day_7d" else f"{abs(diff):,.0f}")
                delta = (diff * (1 if hib else -1), f"{txt} vs last week", diff)
        else:
            graded = m in GRADED
            cls = status(p, hib)[0] if graded else "rank"
            value = f"{p:.0%}"
            sub = f"{v:,.0f} of {t:,.0f}" + ("" if graded else " · ranked")
            bar = f'<div class="kpi-bar"><i style="width:{max(0, min(p, 1)) * 100:.0f}%"></i></div>'
            if m == "win_shoutouts":
                sub = f"{v:,.0f} of {t:,.0f} 25k+ videos"        # one line
            if m == "weekly_schedule":
                value, bar = ("Submitted" if p >= 1 else "Missed"), ""
                sub = "This week's schedule"
            sub = bar + f'<div>{sub}</div>'
            delta = None if pp is None else ((p - pp) * (1 if hib else -1), f"{abs(p - pp) * 100:.0f} pts vs last week", p - pp)
        d_html = ""
        if delta:      # ▲/▼ = went up/down; green/red = better/worse (Nov 12: "▲ −$0.12" read wrong)
            good, txt, raw = delta
            if abs(raw) < 1e-9:
                dcls, arrow, txt = "", "", "No change vs last week"
            else:
                dcls, arrow = ("up" if good > 0 else "down"), ("▲ " if raw > 0 else "▼ ")
            d_html = f'<div class="kpi-delta {dcls}">{arrow}{escape(txt)}</div>'
        cls = rank_color(name, m, slug, cls)
        cards.append(f'<div class="kpi {cls}"><div class="kpi-label">{escape(label)}{qm(m)}</div>'
                     f'<div class="kpi-value">{value}</div><div class="kpi-sub">{sub}</div>{foot(coach_rank(m, slug), d_html)}</div>')
    st.markdown(f'<div class="kpi-group">{escape(name)}</div><div class="kpi-grid">{"".join(cards)}</div>',
                unsafe_allow_html=True)
    #

# --- creators: per-creator rolling 7 days ------------------------------------------
@st.cache_data(ttl=300)
def load_creators(coach):
    try:
        with db.engine().connect() as c:
            return pd.read_sql(text("select * from creator_week where coach = :c"), c, params={"c": coach})
    except Exception:            # table not created yet (first deploy, before the daily job runs)
        return pd.DataFrame()


def ago(iso, now):
    if not iso:
        return None
    return (now - pd.to_datetime(iso)).total_seconds() / 3600


fix_slot = st.container()     # What to fix renders here, above the creators (Nov 12)
cw = load_creators(slug)
cw_title = "Your creators"
snaps = sorted(d for d in set(cw["asof"]) if week.isoformat() <= d <= week_end.isoformat()) if not cw.empty else []
if not snaps:
    st.markdown(f"#### {cw_title}")
    st.caption("No creator numbers for this week yet: they fill in on the next daily run.")
else:
    asof_c = snaps[-1]
    c = cw[cw["asof"] == asof_c].copy()
    now = pd.Timestamp.now(tz="UTC")
    c["msg_h"] = [ago(x, now) for x in c["last_msg"]]
    c["post_h"] = [ago(x, now) for x in c["last_post"]]
    ghost = [(m is None or pd.isna(m) or m >= 72) and (p is None or pd.isna(p) or p >= 72)
             for m, p in zip(c["msg_h"], c["post_h"])]

    def since(h):
        if h is None or pd.isna(h):
            return "—"
        return "under 1 h ago" if h < 1 else f"{h:.0f} h ago" if h < 48 else f"{h / 24:.0f} d ago"

    def col(name):
        return c[name] if name in c else pd.Series([None] * len(c), index=c.index)

    def pct(hit, due):
        return [h / n if n and not pd.isna(n) and n > 0 else None for h, n in zip(col(hit), col(due))]

    jl = lambda x: json.loads(x) if isinstance(x, str) and x else []
    c["per_day_l"] = [jl(x) for x in col("per_day")]
    c["goals_l"] = [jl(x) for x in col("goals")]
    c["commit_l"] = [jl(x) for x in col("commitments")]
    GOAL_ICON = {"met": "✅", "on_track": "🟢", "behind": "⚠️", "missed": "❌", "unclear": "❔"}
    try:
        _flags = coach_live.flags(ME)
    except Exception:
        _flags = {}
    tbl = pd.DataFrame({
        "Creator": c["name"],
        "Flags": [" · ".join(_flags.get(str(h or "").lstrip("@").lower(), [])) for h in col("discord")],
        "Posts per day": c["per_day_l"],
        "Videos": c["videos"],
        "Days posted": [f"{x}/7" for x in c["days_posted"]],
        "Views": c["views"],
        "Avg views / video": [round(v / n) if n else None for v, n in zip(c["views"], c["videos"])],
        "Earned": c["earned"].round(0),
        "CPM": [e / v * 1000 if v else None for e, v in zip(c["earned"], c["views"])],
        "10k+": c["v10k"],
        "1M+": c["v1m"],
        "Replies < 24 h": pct("resp_hit", "resp_due"),
        "Office hours": pct("oh_hit", "oh_due"),
        "Group calls": pct("gc_hit", "gc_due"),
        "Follow-through": pct("kept", "kept_due"),
        "Goals": [" ".join(GOAL_ICON.get(g.get("status"), "") for g in gl) for gl in c["goals_l"]],
        "Last message": [since(h) for h in c["msg_h"]],
        "Last post": [since(h) for h in c["post_h"]],
        "Ghosting": ["⚠️ 72 h+" if g else "" for g in ghost],
    }, index=c.index).sort_values("Views", ascending=False)
    d_end = date.fromisoformat(asof_c)
    n_g = sum(ghost)
    # date range next to the title; active-ratio chip removed Nov 12 (same as the table column)
    chip = ""
    st.markdown(f"#### {cw_title} <span style='font-weight:500;opacity:.6;font-size:.8em'>· "
                f"{d_end - timedelta(days=6):%a %b %-d} – {d_end:%a %b %-d} (EST)</span>{chip}", unsafe_allow_html=True)

    # share of the cohort's views: creators with 3%+ get their own slice, the rest are "Others".
    # Drawn as an SVG card: lime shades by rank (on brand), total in the middle, ranked list as the legend.
    import math
    RAMP = ["#C8FB32", "#B2E22B", "#9BC824", "#86AE1F", "#73961B", "#617F18", "#526C16", "#455B14"]
    tot = float(c["views"].sum())
    if tot > 0:
        sh = c[["name", "views"]].sort_values("views", ascending=False)
        top_ = [(n, float(v)) for n, v in zip(sh["name"], sh["views"]) if v / tot >= 0.03][:len(RAMP)]
        rest = tot - sum(v for _, v in top_)
        parts = [(n, v, RAMP[k]) for k, (n, v) in enumerate(top_)]
        if rest > 0:
            parts.append((f"Others · {len(sh) - len(top_)} creators", rest, "#3a3a3a"))
        fmt_v = lambda v: f"{v / 1e6:.1f}M" if v >= 1e6 else f"{v / 1e3:.0f}K" if v >= 1e3 else f"{v:.0f}"
        R, r_in, cx = 92, 62, 100
        arcs, a0 = [], -math.pi / 2
        for k, (n, v, col) in enumerate(parts):
            a1 = a0 + 2 * math.pi * v / tot
            large = 1 if a1 - a0 > math.pi else 0
            pt = lambda a, rad: (cx + rad * math.cos(a), cx + rad * math.sin(a))
            (x0, y0), (x1, y1) = pt(a0, R), pt(a1, R)
            (x2, y2), (x3, y3) = pt(a1, r_in), pt(a0, r_in)
            d = (f"M{x0:.2f},{y0:.2f} A{R},{R} 0 {large} 1 {x1:.2f},{y1:.2f} L{x2:.2f},{y2:.2f} "
                 f"A{r_in},{r_in} 0 {large} 0 {x3:.2f},{y3:.2f} Z") if v < tot else \
                f"M{cx},{cx - R} A{R},{R} 0 1 1 {cx - 0.01},{cx - R} L{cx - 0.01},{cx - r_in} A{r_in},{r_in} 0 1 0 {cx},{cx - r_in} Z"
            arcs.append(f'<path class="sl" data-k="{k}" d="{d}" fill="{col}"><title>{escape(n)}: {v:,.0f} views '
                        f'({v / tot:.1%})</title></path>')
            a0 = a1
        rows_h = "".join(
            f'<div class="lr" data-k="{k}"><span class="sw" style="background:{col}"></span>'
            f'<span class="ln">{escape(n)}</span><span class="lp">{v / tot:.0%}</span>'
            f'<span class="lv">{fmt_v(v)}</span></div>' for k, (n, v, col) in enumerate(parts))
        rng = f"{d_end - timedelta(days=6):%b %-d} – {d_end:%b %-d}"
        donut_html = f"""<!doctype html><html><head><meta charset="utf-8">
<link href="https://fonts.googleapis.com/css2?family=Source+Sans+3:wght@400;600;700;800&display=swap" rel="stylesheet">
<style>
html, body {{margin: 0; background: transparent; color: #EDEDED; font-family: "Source Sans 3", "Source Sans Pro", sans-serif;}}
.card {{background: #1f1f1f; border: 1px solid #2e2e2e; border-radius: 14px; padding: 18px 22px; margin: 2px 2px 8px;
  display: grid; grid-template-columns: 220px 1fr; gap: 28px; align-items: center;}}
.hd {{grid-column: 1 / -1; display: flex; justify-content: space-between; align-items: baseline; margin-bottom: -8px;}}
.hd .t {{font-weight: 800; font-size: 1.05rem;}} .hd .s {{font-size: .8rem; opacity: .55;}}
svg {{width: 220px; height: 220px; display: block;}}
.sl {{stroke: #1f1f1f; stroke-width: 2; transition: opacity .15s, transform .15s; transform-origin: 100px 100px; cursor: default;}}
.dim .sl {{opacity: .3;}} .dim .sl.on {{opacity: 1; transform: scale(1.035);}}
.c1 {{font-size: 26px; font-weight: 800; fill: #EDEDED;}} .c2 {{font-size: 11px; fill: rgba(237,237,237,.55); letter-spacing: .04em;}}
.lr {{display: grid; grid-template-columns: 12px minmax(0, 1fr) 3.2rem 4.2rem; gap: 10px; align-items: center;
  padding: 7px 8px; border-radius: 8px; font-size: .9rem; transition: background .15s;}}
.lr + .lr {{border-top: 1px solid #2a2a2a;}}
.lr.on {{background: rgba(255,255,255,.06);}}
.sw {{width: 12px; height: 12px; border-radius: 4px;}}
.ln {{font-weight: 600; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;}}
.lp {{text-align: right; font-weight: 800; font-variant-numeric: tabular-nums;}}
.lv {{text-align: right; opacity: .6; font-variant-numeric: tabular-nums;}}
@media (max-width: 560px) {{ .card {{grid-template-columns: 1fr; justify-items: center;}} .list {{width: 100%;}} }}
</style></head><body>
<div class="card" id="card"><div class="hd"><span class="t">Share of views</span><span class="s">{rng}</span></div>
<svg viewBox="0 0 200 200">{"".join(arcs)}
<text class="c1" x="100" y="100" text-anchor="middle">{fmt_v(tot)}</text>
<text class="c2" x="100" y="120" text-anchor="middle">VIEWS · 7 DAYS</text></svg>
<div class="list">{rows_h}</div></div>
<script>
const card = document.getElementById("card");
const hl = k => {{ card.classList.toggle("dim", k !== null);
  document.querySelectorAll("[data-k]").forEach(e => e.classList.toggle("on", e.dataset.k === k)); }};
document.querySelectorAll("[data-k]").forEach(e => {{ e.onmouseenter = () => hl(e.dataset.k); e.onmouseleave = () => hl(null); }});
</script></body></html>"""
        st.iframe(donut_html, height="content")

    # Top 10 creators of the coach's own cohort: the lime league card of Top Trial Creator Prospects,
    # without buy-in: Views, CPM, 10k+, 1M+ over the same 7 days as this section. Columns sort; views first.
    import league_card
    if (c["views"] > 0).any():
        st.iframe(league_card.league_html(c[["name", "views", "earned", "v10k", "v1m"]].to_dict("records"), d_end,
                                          kicker=f"{config.CAMPAIGN_NAME} · {NAMES.get(slug, slug)}'s cohort",
                                          title="Top 10 Creators"), height="content")

    # LaunchPoint-style creator list: a row per creator with a "Last 7 days" strip of daily
    # video counts, views / avg views / CPM with the change vs the 7 days before, and an expandable detail.
    prev_c = cw[cw["asof"] == (d_end - timedelta(days=7)).isoformat()].set_index("creator_id")
    days7 = [d_end - timedelta(days=6 - i) for i in range(7)]

    def num(x):
        return None if x is None or (isinstance(x, float) and pd.isna(x)) else float(x)

    def chg(now_v, old_v):
        return None if now_v is None or not old_v else (now_v - old_v) / old_v

    # buy-in history per creator: last 14 daily snapshots
    buy_hist = {}
    _h = cw[(cw["asof"] > (d_end - timedelta(days=14)).isoformat()) & (cw["asof"] <= d_end.isoformat())]
    for _cid, _a, _sd in zip(_h["creator_id"], _h["asof"], _h["sent_detail"]):
        try:
            _b = (json.loads(_sd) or {}).get("buyin") if isinstance(_sd, str) and _sd else None
        except ValueError:
            _b = None
        if isinstance(_b, dict) and _b.get("score") is not None:
            buy_hist.setdefault(_cid, []).append([f"{date.fromisoformat(_a):%a %b %-d}", round(_b["score"]), _a])
    for v in buy_hist.values():
        v.sort(key=lambda x: x[2])

    rows_js = []
    for i in tbl.index:
        r = c.loc[i]
        pr = prev_c.loc[r["creator_id"]] if r["creator_id"] in prev_c.index else None
        avg = r["views"] / r["videos"] if r["videos"] else None
        cpm = r["earned"] / r["views"] * 1000 if r["views"] else None
        p_avg = pr["views"] / pr["videos"] if pr is not None and pr["videos"] else None
        p_cpm = pr["earned"] / pr["views"] * 1000 if pr is not None and pr["views"] else None
        sd = json.loads(r["sent_detail"]) if isinstance(r.get("sent_detail"), str) and r["sent_detail"] else {}
        hd = lambda h, n: [num(r.get(h)), num(r.get(n))]
        rows_js.append({
            "name": r["name"], "discord": r.get("discord") or "", "flags": tbl.loc[i, "Flags"],
            "days": r["per_day_l"] or None,
            "views": num(r["views"]), "videos": int(r["videos"] or 0), "views_d": chg(num(r["views"]), num(pr["views"]) if pr is not None else None),
            "avg": avg, "avg_d": chg(avg, p_avg), "cpm": cpm, "cpm_d": chg(cpm, p_cpm), "earned": num(r["earned"]),
            "v10k": int(r["v10k"] or 0), "v1m": int(r["v1m"] or 0),
            "likes": num(r.get("med_likes")), "shares": num(r.get("med_shares")), "eng": num(r.get("med_eng")),
            "plat": json.loads(r["plat_avg"]) if isinstance(r.get("plat_avg"), str) and r["plat_avg"] else {},
            "resp": hd("resp_hit", "resp_due"), "oh": hd("oh_hit", "oh_due"), "gc": hd("gc_hit", "gc_due"),
            "kept": hd("kept", "kept_due"), "sent": num(r.get("sentiment")), "sd": sd,
            "buyin": (sd or {}).get("buyin") if isinstance(sd, dict) else None,     #
            "bh": [x[:2] for x in buy_hist.get(r["creator_id"], [])],
            "goals": r["goals_l"], "commits": sorted(r["commit_l"], key=lambda x: x.get("said_on", ""), reverse=True)[:12],
            "misses": json.loads(r["detail"]) if isinstance(r.get("detail"), str) and r["detail"] else [],
            "last_msg": since(r["msg_h"]), "last_post": since(r["post_h"]),
            "msg_h": num(r["msg_h"]), "post_h": num(r["post_h"]), "ghost": bool(ghost[c.index.get_loc(i)]),
        })
    letters = [f"{x:%a}"[0] for x in days7]
    dates = [f"{x:%a %b %-d}" for x in days7]
    creators_html = f"""<!doctype html><html><head><meta charset="utf-8">
<link href="https://fonts.googleapis.com/css2?family=Source+Sans+3:wght@400;600;700;800&display=swap" rel="stylesheet">
<style>
html, body {{margin: 0; background: transparent; color: #EDEDED; font-family: "Source Sans 3", "Source Sans Pro", sans-serif;}}
.wrap {{border: 1px solid #2e2e2e; border-radius: 12px; overflow-x: auto; background: #1a1a1a;}}
table {{border-collapse: collapse; width: 100%; min-width: 900px; font-size: .9rem;}}
th {{text-align: left; font-weight: 600; font-size: .78rem; color: rgba(237,237,237,.6); padding: 10px 10px 8px;
  border-bottom: 1px solid #2e2e2e; white-space: nowrap; vertical-align: bottom; position: sticky; top: 0; background: #1a1a1a;}}
th.r, td.r {{text-align: right;}} th.c, td.c {{text-align: center;}}
th.s {{cursor: pointer; user-select: none;}} th.s:hover, th.on {{color: #C8FB32;}}
td {{padding: 10px; border-bottom: 1px solid #262626; vertical-align: middle; white-space: nowrap;}}
tr.row {{cursor: pointer;}} tr.row:hover td {{background: rgba(255,255,255,.04);}}
.chev {{color: rgba(237,237,237,.45); width: 14px; display: inline-block; transition: transform .15s;}}
tr.open .chev {{transform: rotate(90deg);}}
.nm {{font-weight: 700;}} .dc {{font-size: .75rem; opacity: .55;}}
.flg {{font-size: .72rem; color: #ffb020; margin-top: 2px; white-space: normal; max-width: 220px;}}
.letters, .pills {{display: grid; grid-template-columns: repeat(7, 30px); gap: 5px; justify-content: start;}}
.letters span {{text-align: center; font-size: .72rem; opacity: .7;}}
.pill {{height: 26px; border-radius: 6px; display: grid; place-items: center; font-weight: 700; font-size: .82rem;
  font-variant-numeric: tabular-nums;}}
.pn {{background: rgba(128,128,128,.12); color: rgba(237,237,237,.4);}}
.p0 {{background: rgba(224,82,82,.14); color: #ff8a8a;}}
.p1 {{background: rgba(200,251,50,.12); color: #C8FB32;}} .p2 {{background: rgba(200,251,50,.24); color: #D8FC6A;}}
.p3 {{background: rgba(200,251,50,.42); color: #111;}} .p4 {{background: #C8FB32; color: #111;}}
.big {{font-weight: 800; font-size: 1rem; font-variant-numeric: tabular-nums;}}
.sub {{font-size: .75rem; opacity: .6; font-variant-numeric: tabular-nums;}}
.up {{color: #3cc23c; opacity: 1;}} .down {{color: #e06060; opacity: 1;}}
.good {{color: #3cc23c;}} .warn {{color: #fab219;}} .bad {{color: #e05252;}} .na {{opacity: .4;}}
.plats {{display: flex; gap: 4px; flex-wrap: nowrap;}}
.pl {{font-size: .74rem; font-weight: 700; padding: 2px 6px; border-radius: 6px; background: rgba(255,255,255,.06); color: rgba(237,237,237,.8); white-space: nowrap;}}
.pl.low {{background: rgba(224,82,82,.18); color: #ff8a8a;}}
.ago {{display: inline-flex; align-items: center; gap: 7px; font-weight: 600;}}
.ago::before {{content: ""; width: 7px; height: 7px; border-radius: 50%; background: currentColor;}}
.bar {{width: 70px; height: 6px; border-radius: 3px; background: rgba(128,128,128,.25); overflow: hidden; display: inline-block;
  vertical-align: middle; margin-right: 6px;}} .bar span {{display: block; height: 100%; background: #C8FB32;}}
.ghost {{color: #ff8a8a; font-weight: 700; font-size: .75rem;}}
tr.det td {{background: #151515; white-space: normal; padding: 14px 18px 16px 34px;}}
.grid {{display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 22px; position: sticky; left: 34px;}}
tr.det td {{padding-left: 0; padding-right: 0;}}
@media (max-width: 640px) {{ .grid {{grid-template-columns: 1fr;}} }}
.grid {{gap: 12px; padding: 0 16px 0 34px; width: calc(100vw - 52px); box-sizing: border-box;}}
.bi {{display: inline-block; min-width: 2.4em; padding: 2px 8px; border-radius: 7px; font-weight: 800; text-align: center;}}
.bi.good {{background: rgba(60,194,60,.16); color: #6fdc6f;}} .bi.warn {{background: rgba(250,178,25,.16); color: #fbc04a;}}
.bi.bad {{background: rgba(224,82,82,.18); color: #ff8a8a;}}
.card {{background: #1d1d1d; border: 1px solid #2a2a2a; border-radius: 12px; padding: 14px 16px;}}
.grid h5 {{margin: 0 0 10px; font-size: .7rem; text-transform: uppercase; letter-spacing: .08em; color: rgba(237,237,237,.5); font-weight: 700;}}
.grid h5.h2 {{margin-top: 16px; padding-top: 14px; border-top: 1px solid #2a2a2a;}}
.score {{display: flex; align-items: center; gap: 8px; margin-bottom: 12px;}}
.sv {{font-size: 2.1rem; font-weight: 800; line-height: 1; font-variant-numeric: tabular-nums;}}
.sv.good {{color: #C8FB32;}} .sm {{font-size: .68rem; line-height: 1.25; opacity: .5; text-transform: uppercase; letter-spacing: .05em;}}
.pt {{display: grid; grid-template-columns: minmax(0, 8.5rem) minmax(40px, 1fr) 8.5rem; white-space: nowrap; align-items: center; gap: 8px; font-size: .8rem; margin-bottom: 7px;}}
.pl2 {{opacity: .75;}} .pv {{font-weight: 700; font-variant-numeric: tabular-nums; text-align: right; overflow: hidden; text-overflow: ellipsis;}}
.pl2 {{overflow: hidden; text-overflow: ellipsis;}}
.pb {{height: 5px; border-radius: 3px; background: rgba(255,255,255,.08); overflow: hidden;}}
.pb i {{display: block; height: 100%; background: #C8FB32; border-radius: 3px;}}
.bt {{margin-top: 16px; padding-top: 14px; border-top: 1px solid #2a2a2a;}}
.bt-h {{display: flex; align-items: center; justify-content: space-between; margin-bottom: 8px;}}
.bt-t {{font-size: .7rem; text-transform: uppercase; letter-spacing: .08em; color: rgba(237,237,237,.5); font-weight: 700;}}
.bt-d {{font-size: .72rem; font-weight: 700; padding: 2px 8px; border-radius: 999px; background: rgba(255,255,255,.06); color: rgba(237,237,237,.7);}}
.bt-d.up {{background: rgba(200,251,50,.12); color: #C8FB32;}} .bt-d.down {{background: rgba(224,82,82,.15); color: #ff8a8a;}}
.bt .letters span {{text-align: center; font-size: .66rem; color: rgba(237,237,237,.4); margin-bottom: 3px;}}
.bt .pill.bg {{background: rgba(200,251,50,.42); color: #111;}} .bt .pill.bw {{background: rgba(250,178,25,.16); color: #fbc04a;}}
.bt .pill.bb {{background: rgba(224,82,82,.14); color: #ff8a8a;}}
.bt-note {{margin-top: 16px; padding-top: 14px; border-top: 1px solid #2a2a2a; font-size: .74rem; opacity: .5;}}
.quote {{margin-top: 10px; padding: 8px 10px; border-left: 2px solid rgba(200,251,50,.5); background: rgba(255,255,255,.03);
  border-radius: 0 8px 8px 0; font-size: .78rem; line-height: 1.45; opacity: .75;}}
.li {{display: flex; gap: 8px; font-size: .84rem; line-height: 1.35; margin-bottom: 10px;}} .ic {{flex: none;}}
.meta {{font-size: .72rem; opacity: .5; margin-top: 2px;}} .ev {{font-size: .76rem; opacity: .7; margin-top: 3px;}}
.empty {{font-size: .8rem; opacity: .45; padding: 10px 12px; border: 1px dashed #333; border-radius: 8px;}}
.tiles {{display: grid; grid-template-columns: 1fr 1fr; gap: 8px;}}
.tile {{background: rgba(255,255,255,.03); border-radius: 10px; padding: 10px 12px;}}
.tl {{font-size: .72rem; opacity: .6;}} .tv {{font-size: 1.35rem; font-weight: 800; margin-top: 2px; font-variant-numeric: tabular-nums;}}
.tv.good {{color: #C8FB32;}} .ts {{font-size: .7rem; opacity: .45;}}
.ok {{font-size: .82rem; font-weight: 600; color: #C8FB32; background: rgba(200,251,50,.08); border-radius: 8px; padding: 8px 10px;}}
.mi {{position: relative; font-size: .8rem; line-height: 1.4; padding: 3px 0 3px 14px; color: rgba(237,237,237,.85);}}
.mi::before {{content: ""; position: absolute; left: 2px; top: 10px; width: 5px; height: 5px; border-radius: 50%; background: #e05252;}}
.cr {{margin-bottom: 12px;}} .cr-h {{display: flex; justify-content: space-between; align-items: baseline; font-size: .82rem; margin-bottom: 6px;}}
.cr-n {{font-weight: 800; font-variant-numeric: tabular-nums;}} .cr-n.good {{color: #C8FB32;}} .cr-n.warn {{color: #fab219;}} .cr-n.bad {{color: #ff8a8a;}}
.cr-e {{font-size: .74rem; opacity: .45;}}
.cr-b {{display: flex; flex-wrap: wrap; gap: 5px;}} .cr-d {{display: grid; gap: 3px; text-align: center;}}
.cr-d span {{font-size: .66rem; color: rgba(237,237,237,.4);}} .cr-d .pill {{width: 34px; font-size: .74rem;}}
.pill.cg {{background: rgba(200,251,50,.42); color: #111;}} .pill.cw {{background: rgba(250,178,25,.16); color: #fbc04a;}}
.pill.cx {{background: rgba(224,82,82,.14); color: #ff8a8a;}}
.pill.co {{box-shadow: inset 0 0 0 1.5px rgba(237,237,237,.55);}}   /* another coach's office hours */
.cr-o {{font-size: .68rem; color: rgba(237,237,237,.45); margin-top: 5px;}}
</style></head><body><div class="wrap"><table><thead id="th"></thead><tbody id="tb"></tbody></table></div>
<script>
const R = {json.dumps(rows_js, ensure_ascii=False).replace("</", "<\\/")};
const L = {json.dumps(letters)}, D = {json.dumps(dates)};
let key = "views", dir = -1, open = new Set();     // dir -1 = high → low; click the same header again to flip (Nov 12)
const esc = t => String(t ?? "").replace(/[&<>"]/g, c => ({{"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"}}[c]));
const big = v => v == null ? "—" : v >= 1e6 ? (v / 1e6).toFixed(1) + "M" : v >= 1e3 ? (v / 1e3).toFixed(1) + "K" : Math.round(v).toString();
const delta = (d, lowerBetter) => d == null ? "" : '<span class="' + ((d >= 0) !== !!lowerBetter ? "up" : "down") + '">' +
  (d >= 0 ? "↑ " : "↓ ") + Math.abs(Math.round(d * 100)) + "%</span>";
const rate = p => p[1] ? p[0] / p[1] : null;
// last message / last post colors: message green < 12 h, yellow 12–24 h, red 24 h+;
// post green < 18 h, yellow 18–24 h, red 24 h+
const LOW = {config.LOW_ACCOUNT_VIEWS}, MINP = {config.LOW_ACCOUNT_MIN_POSTS};
const PL = [["instagram", "IG"], ["tiktok", "TT"], ["youtube", "YT"], ["facebook", "FB"]];
const lowAcct = x => x && x[1] >= MINP && x[0] < LOW;
const platCell = p => '<div class="plats">' + PL.map(([k, a]) => {{ const x = p[k];
  // every platform shows; one with no posts this week reads 0 in red
  return x ? '<span class="pl' + (lowAcct(x) ? " low" : "") + '" title="' + a + ": " + x[0].toLocaleString() + " median views over " + x[1] + ' posts">' + a + " " + big(x[0]) + "</span>"
    : '<span class="pl low" title="' + a + ': no posts in the last 7 days">' + a + " 0</span>"; }}).join("") + "</div>";
const noPlat = r => PL.filter(([k]) => !(r.plat || {{}})[k]).map(([, a]) => a);
const ageCl = (h, g) => h == null ? "bad" : h < g ? "good" : h < 24 ? "warn" : "bad";
const pctCell = p => {{ if (!p[1]) return '<span class="na">—</span>'; const x = p[0] / p[1];
  const cl = x >= .9 ? "good" : x >= .7 ? "warn" : "bad";
  return '<span class="big ' + cl + '">' + Math.round(x * 100) + '%</span><div class="sub">' + p[0] + "/" + p[1] + "</div>"; }};
const lvl = n => n <= 0 ? 0 : n <= 1 ? 1 : n <= 2 ? 2 : n <= 4 ? 3 : 4;
const GI = {{met: "✅", on_track: "🟢", behind: "⚠️", missed: "❌", unclear: "❔"}};
const CI = {{kept: "✅", broken: "❌", pending: "⏳", unclear: "❔"}};
const COLS = [
  ["", "", null], ["Creator", "", null], ["Buy-in", "r", "buyin"], ["Last 7 days", "", "week"], ["CPM", "r", "cpm"],      // CPM first
  ["Views", "r", "views"], ["Avg views", "r", "avg"], ["10k+ videos", "r", "v10k"], ["1M+ videos", "r", "v1m"],
  ["Median views by platform (7d)", "", "plat"],
  ["Median likes", "r", "likes"], ["Median shares", "r", "shares"], ["Engagement", "r", "eng"],
  ["Last message", "", "msg"], ["Last post", "", "post"]];
const TIP = {{
  buyin: "0–100, last 7 days. Average of five percentiles vs every creator on the campaign: messages in the server, unique videos per day, minutes on voice calls, minutes stayed in office hours + group calls, posts reacted to in channels creators can’t post in. Zero on a part scores 0.",
  week: "Unique videos per day, last 7 days", views: "Views on every platform post uploaded in the last 7 days; change vs the 7 days before",
  avg: "Views ÷ unique videos; change vs the 7 days before", cpm: "Earned ÷ views × 1,000 (lower is better); change vs the 7 days before",
  v10k: "Videos with 10,000+ views", v1m: "Videos with 1,000,000+ views",
  plat: "Average views per post on each platform account, last 7 days. Red: under " + LOW + " views with " + MINP + "+ posts",
  likes: "Median likes per platform post, last 7 days (posts with views)",
  shares: "Median shares per platform post, last 7 days (YouTube left out: it doesn't report shares)",
  eng: "Median engagement rate per platform post: (likes + comments + shares) ÷ views, last 7 days", resp: "Coach questions or action steps answered within 24 h",
  oh: "Office hours the coach hosted that the creator joined 10+ min", gc: "Mon/Thu 9 PM ET group calls joined 10+ min",
  sent: "0–100: outside their channel, wins posts, encouraging others, tone (25 each)",
  kept: "Posting and call commitments kept ÷ (kept + broken), last 14 days",
  lie: "Lie rate: posting and call commitments broken ÷ (kept + broken), last 14 days. Lower is better.",
  msg: "Their last Discord message. Green under 12 h, yellow 12–24 h, red 24 h+", post: "Their last LaunchPoint upload. Green under 18 h, yellow 18–24 h, red 24 h+"}};
const val = (r, k) => k === "buyin" ? (r.buyin ? r.buyin.score : null) : k === "plat" ? PL.filter(([x]) => lowAcct(r.plat[x])).length + noPlat(r).length : k === "week" ? (r.days ? r.days.reduce((a, b) => a + b, 0) : null) : ["resp", "oh", "gc", "kept"].includes(k) ? rate(r[k])
  : k === "cpm" ? (r.cpm == null ? null : -r.cpm) : k === "msg" ? (r.msg_h == null ? null : -r.msg_h)
  : k === "post" ? (r.post_h == null ? null : -r.post_h) : r[k];
// buy-in: score 0–100 + the three raw parts underneath
const buyCell = b => {{
  if (!b) return '<div class="big">—</div>';
  const cl = b.score >= 60 ? "good" : b.score >= 30 ? "warn" : "bad";
  return '<span class="bi ' + cl + '">' + Math.round(b.score) + '</span>';      // parts live in the creator panel
}};
// sentiment next to buy-in, same colors as the creator panel: green 70+, yellow 40+
const sentCell = s => {{
  if (s == null) return '<div class="big">—</div>';
  const cl = s >= 70 ? "good" : s >= 40 ? "warn" : "bad";
  return '<span class="bi ' + cl + '">' + Math.round(s) + '</span>';
}};
function head() {{
  let h = "<tr>";
  for (const [label, cls, k] of COLS) {{
    const on = k && k === key;
    const lab = k === "week" ? 'Last 7 days<div class="letters" style="margin-top:4px">' + L.map(x => "<span>" + x + "</span>").join("") + "</div>" : label;
    h += '<th class="' + cls + (k ? " s" : "") + (on ? " on" : "") + '"' + (k ? ' data-k="' + k + '" title="' + esc(TIP[k] || "") + '"' : "") + ">" +
         (on ? (dir < 0 ? "↓ " : "↑ ") : "") + lab + "</th>";
  }}
  return h + "</tr>";
}}
// buy-in by day as boxes, like the posting strip: last 7 daily runs,
// each box = that day's rolling 7-day score, colored by the Buy-in bands (60+ good, 30-59 ok, under 30 low)
function trend(h) {{
  if (!h || !h.length) return '<div class="bt-note">Buy-in by day fills in as daily runs add up</div>';
  const last = h.slice(-7), n = last.length, d = last[n - 1][1] - last[0][1];
  const cls = v => v >= 60 ? "bg" : v >= 30 ? "bw" : "bb";
  const day = s => esc(String(s).slice(0, 3));
  return '<div class="bt"><div class="bt-h"><span class="bt-t">Buy-in by day</span>' + (n > 1 ? '<span class="bt-d ' + (d > 0 ? "up" : d < 0 ? "down" : "") + '">' +
      (d > 0 ? "▲ " + d : d < 0 ? "▼ " + Math.abs(d) : "No change") + " over " + n + " days</span>" : "") + "</div>" +
    '<div class="letters">' + last.map(([s]) => "<span>" + day(s) + "</span>").join("") + "</div>" +
    '<div class="pills">' + last.map(([s, v]) => '<div class="pill ' + cls(v) + '" title="' + esc(s) + ": " + Math.round(v) + '/100">' + Math.round(v) + "</div>").join("") + "</div></div>";
}}
function detail(r) {{
  const sd = r.sd || {{}};
  const tile = (lab, p, tip, emptyTxt) => {{
    const v = p[1] ? p[0] / p[1] : null;
    const cl = v == null ? "na" : v >= .9 ? "good" : v >= .7 ? "warn" : "bad";
    return '<div class="tile" title="' + tip + '"><div class="tl">' + lab + '</div><div class="tv ' + cl + '">' +
      (v == null ? "—" : Math.round(v * 100) + "%") + '</div><div class="ts">' + (p[1] ? p[0] + " of " + p[1] : emptyTxt) + "</div></div>";
  }};
  // office hours / group calls: attended (10+ min) and minutes on each call
  // show rate colors: under 50% red, 50–75% yellow, over 75% green
  const showCls = p => !p[1] ? "" : p[0] / p[1] > .75 ? " good" : p[0] / p[1] >= .5 ? " warn" : " bad";
  // calls as one row of boxes per call type, like the posting strip:
  // weekday on top, minutes inside; green = attended (10+ min), amber = dropped in under 10 min, red ✕ = didn't join
  const callBox = (lab, p, xs, emptyTxt) => {{
    const rate = p[1] ? '<span class="cr-n' + showCls(p) + '">' + p[0] + "/" + p[1] + "</span>" : '<span class="cr-e">' + emptyTxt + "</span>";
    const boxes = xs && xs.length ? '<div class="cr-b">' + xs.map(x => {{
        const m = x[1], c = (m >= 10 ? "cg" : m > 0 ? "cw" : "cx") + (x[2] ? " co" : "");   // x[2]: another coach hosted it
        return '<div class="cr-d" title="' + esc(x[0]) + (x[2] ? " · " + esc(x[2]) + "’s office hours" : "") + ": " + (m ? m + " min" : "didn’t join") +
          '"><span>' + esc(String(x[0]).slice(0, 3)) +
          '</span><div class="pill ' + c + '">' + (m ? m + "m" : "✕") + "</div></div>";
      }}).join("") + "</div>" : "";
    const hosts = [...new Set((xs || []).filter(x => x[2]).map(x => x[2]))];
    const note = hosts.length ? '<div class="cr-o">Outlined: joined ' + hosts.map(esc).join(", ") + "’s office hours</div>" : "";
    return '<div class="cr"><div class="cr-h"><b>' + lab + "</b>" + rate + "</div>" + boxes + note + "</div>";
  }};
  // "Lie rate": broken ÷ (kept + broken), lower is better. Same bands as the
  // other tiles, mirrored: 10% or less green, 30% or less yellow, more red.
  const lieTile = p => {{
    const due = p[1], broken = due ? due - p[0] : null, v = due ? broken / due : null;
    const cl = v == null ? "na" : v <= .1 ? "good" : v <= .3 ? "warn" : "bad";
    return '<div class="tile" title="' + esc(TIP.lie) + '"><div class="tl">Lie rate</div><div class="tv ' + cl + '">' +
      (v == null ? "—" : Math.round(v * 100) + "%") + '</div><div class="ts">' + (due ? broken + " of " + due + " broken" : "made no promises") + "</div></div>";
  }};
  // sentiment: four equal parts, same targets as creators.py (3 days outside, 2 wins, 3 encouraging, tone /100)
  const part = (lab, have, goal, txt) => {{
    const f = Math.max(0, Math.min(1, (have ?? 0) / goal));
    return '<div class="pt"><span class="pl2">' + lab + '</span><span class="pb"><i style="width:' + Math.round(f * 100) + '%"></i></span><span class="pv">' + txt + "</span></div>";
  }};
  const list = (xs, icons, line, emptyTxt) => xs.length ? xs.map(x => '<div class="li"><span class="ic">' + (icons[x.status] || "•") + "</span><div>" + line(x) + "</div></div>").join("")
    : '<div class="empty">' + emptyTxt + "</div>";
  const goals = list(r.goals, GI, x => "<b>" + esc(x.goal) + '</b><div class="meta">Set ' + esc(x.set_on) + " · " + esc((x.status || "").replace("_", " ")) + "</div>" +
    (x.evidence ? '<div class="ev">' + esc(x.evidence) + "</div>" : ""), "No goals set in their channel yet.");
  const commits = list(r.commits, CI, x => esc(x.said) + '<div class="meta">' + esc(x.said_on) + (x.due ? " · due " + esc(x.due) : "") + "</div>" +
    (x.evidence ? '<div class="ev">' + esc(x.evidence) + "</div>" : ""), "No “I’ll…” promises found.");
  // missed post days come from the 7-day strip
  const noPost = r.days ? r.days.map((n, j) => n > 0 ? null : D[j]).filter(Boolean) : [];
  // creator mistakes only: no-post days, silence, dead accounts, plus calls missed and coach messages left unanswered
  const lowA = PL.filter(([x]) => lowAcct((r.plat || {{}})[x])).map(([x, a]) => a + " median " + r.plat[x][0] + " views over " + r.plat[x][1] + " posts");
  const allMiss = (noPost.length ? ["No video posted: " + noPost.join(", ")] : [])
    .concat(sd.silent ? ["Sent no messages this week"] : [])
    .concat(noPlat(r).length ? ["No posts on " + noPlat(r).join(", ")] : [])
    .concat(lowA)
    // call misses already show as ✕ boxes in Calls this week, so they're not repeated here
    .concat(r.misses.filter(x => !/^Missed (office hours|group call)/.test(x)).map(x => x.replace(/^No reply within 24 h/, "Didn’t reply to coach within 24 h")));
  const miss = allMiss.length ? '<div class="misses">' + allMiss.map(x => '<div class="mi">' + esc(x) + "</div>").join("") + "</div>"
    : '<div class="ok">✓ Nothing else this week</div>';
  return '<tr class="det"><td colspan="' + COLS.length + '"><div class="grid">' +
    '<div class="card">' + (r.buyin ? '<h5>Buy-in · ' + Math.round(r.buyin.score) + "/100</h5>" +
      part("Messages", r.buyin.pct.msgs, 100, r.buyin.msgs + " · " + Math.round(r.buyin.pct.msgs) + "th pct") +
      part("Videos / day", r.buyin.pct.ppd, 100, r.buyin.ppd.toFixed(1) + " · " + Math.round(r.buyin.pct.ppd) + "th pct") +
      part("Call minutes", r.buyin.pct.call_min, 100, Math.round(r.buyin.call_min) + " · " + Math.round(r.buyin.pct.call_min) + "th pct") +
      (r.buyin.pct.ohgc_min == null ? "" : part("OH + group call min", r.buyin.pct.ohgc_min, 100, Math.round(r.buyin.ohgc_min) + " · " + Math.round(r.buyin.pct.ohgc_min) + "th pct")) +
      (r.buyin.pct.reacts == null ? "" : part("Read-only posts reacted to", r.buyin.pct.reacts, 100, r.buyin.reacts + " · " + Math.round(r.buyin.pct.reacts) + "th pct")) +
      trend(r.bh) : "") + "</div>" +
    '<div class="card"><h5>Goals</h5>' + goals + '<h5 class="h2">Commitments</h5>' + commits + "</div>" +
    '<div class="card"><h5>This week</h5><div class="tiles">' + tile("Replied < 24 h", r.resp, esc(TIP.resp), "nothing to reply to") + lieTile(r.kept) + "</div>" +
    '<h5 class="h2">Calls this week</h5>' + callBox("Office hours", r.oh, (sd.call_mins || {{}}).oh, "no office hours hosted") +
      callBox("Group calls", r.gc, (sd.call_mins || {{}}).gc, "no group calls yet") +
    '<h5 class="h2">Other issues this week</h5>' + miss + "</div>" +
    "</div></td></tr>";
}}
function render() {{
  document.getElementById("th").innerHTML = head();
  const cmp = (x, y) => x == null && y == null ? 0 : x == null ? 1 : y == null ? -1 : (x - y) * dir;   // blanks always last
  const rows = R.map((r, i) => [r, i]).sort((a, b) => cmp(val(a[0], key), val(b[0], key)) || (b[0].views - a[0].views));
  let h = "";
  for (const [r, i] of rows) {{
    const pills = !r.days ? L.map(() => '<div class="pill pn">–</div>').join("") : r.days.map((n, j) => '<div class="pill p' + lvl(n) + '" title="' + D[j] + ": " + n + ' videos">' + n + "</div>").join("");
    h += '<tr class="row' + (open.has(i) ? " open" : "") + '" data-i="' + i + '"><td><span class="chev">›</span></td>' +
      '<td><div class="nm">' + esc(r.name) + "</div>" + (r.flags ? '<div class="flg">' + esc(r.flags) + "</div>" : "") + "</td>" +
      '<td class="r">' + buyCell(r.buyin) + "</td>" +
      '<td><div class="pills">' + pills + "</div></td>" +
      '<td class="r"><div class="big">' + (r.cpm == null ? "—" : "$" + r.cpm.toFixed(2)) + '</div><div class="sub">' + delta(r.cpm_d, true) + "</div></td>" +
      '<td class="r"><div class="big">' + big(r.views) + '</div><div class="sub">' + r.videos + " videos " + delta(r.views_d) + "</div></td>" +
      '<td class="r"><div class="big">' + big(r.avg) + '</div><div class="sub">' + delta(r.avg_d) + "</div></td>" +
      '<td class="r"><div class="big">' + r.v10k + '</div></td><td class="r"><div class="big">' + r.v1m + "</div></td>" +
      "<td>" + platCell(r.plat) + "</td>" +
      '<td class="r"><div class="big">' + big(r.likes) + '</div></td><td class="r"><div class="big">' + big(r.shares) + "</div></td>" +
      '<td class="r"><div class="big">' + (r.eng == null ? "—" : (r.eng * 100).toFixed(1) + "%") + "</div></td>" +
      
      '<td><span class="ago ' + ageCl(r.msg_h, 12) + '">' + esc(r.last_msg) + "</span></td>" +
      '<td><span class="ago ' + ageCl(r.post_h, 18) + '">' + esc(r.last_post) + "</span>" + (r.ghost ? '<div class="ghost">⚠️ ghosting 72 h+</div>' : "") + "</td></tr>";
    if (open.has(i)) h += detail(r);
  }}
  document.getElementById("tb").innerHTML = h;
  // the detail panel fits the visible width even when the table scrolls sideways
  const w = document.querySelector(".wrap").clientWidth;
  document.querySelectorAll(".det .grid").forEach(g => g.style.width = (w - 52) + "px");
  document.querySelectorAll("th.s").forEach(el => el.onclick = () => {{
    if (key === el.dataset.k) dir = -dir; else {{ key = el.dataset.k; dir = -1; }}
    render(); }});
  document.querySelectorAll("tr.row").forEach(el => el.onclick = () => {{
    const i = +el.dataset.i; const was = open.has(i); open.clear(); if (!was) open.add(i); render(); }});   // one open at a time
  // Streamlit's own sizing takes the max with the iframe's current height, so it grows but never shrinks:
  // closing a creator's details left a big empty gap under the table. Send the table's real height ourselves.
  const hh = Math.ceil(document.querySelector(".wrap").getBoundingClientRect().height);
  window.parent.postMessage({{type: "streamlit:iframe:setSize", width: document.body.scrollWidth, height: hh}}, "*");
}}
render();
</script></body></html>"""
    st.iframe(creators_html, height="content")    # trusted: names from LaunchPoint/Discord are escaped in the JS

# "What to fix": one plain to-do list, worst metric first. Each metric is an action ("Reply to
# creators within 15 h"), each miss a short sentence with the channel and the day.
FIX_TITLE = {
    "win_shoutouts": "Shout out every 25k+ video in 🏆 wins",
    "checkins": "Hit every check-in",   # didn't make sense
    "reply_15h": "Reply to creators within 15 h",
    "morning_checkin": "Message every creator each morning",
    "follow_ups": "Follow up with quiet creators",
    "first_contact": "Message new creators within 24 h",
    "weekly_schedule": "Post your weekly schedule",
    "oh_morning_reminder": "Send the office-hours reminder that morning",
    "oh_last_reminder": "Send a reminder 20 min before office hours",
    "coach_oh_hosted": "Host every office-hours slot",
    "escalate_72h": "Flag ghosting creators to management by 96 h",
    "answered": "Answer every creator question",
    "reengaged": "Bring quiet creators back",
}
SKIP = ("Median", "Average", "Using schedule", "No schedule found", "Needed management", "Posted ", "Pushed after",
        "Shouted out")     # only misses in What to fix
_RE_REPLY = re.compile(r"^#(.+?): (waited|unanswered) ([\d.]+) h \(([^)]+)\) — (.*)$")
_RE_CHECKIN = re.compile(r"^Missed (.+?) check-in \(no message (.+?)–(.+?)\)$")


# channel names can have spaces (“#John Savastano”): take everything up to the first ": “" (Nov 12)
_RE_QUALITY = re.compile(r"^(Weak|Not an answer) in (#.+?): “(.*?)” → “(.*?)”\. Missed: (.*?)\. ?(.*)$", re.S)


def _clean_quote(q):
    """A creator's quoted message without the "[attachment]" placeholders and " / " joins."""
    q = re.sub(r"\[[a-z]*…$", "[attachment]", q.strip().strip("“”\""))     # "[att…" cut off by the 50-char quote
    n_att = q.count("[attachment]")
    parts = [x.strip() for x in q.replace("[attachment]", "").split(" / ")
             if x.strip() and x.strip() not in ("…", "@user")]
    text = " · ".join(parts)
    att = f"{n_att} image{'s' if n_att != 1 else ''}/file{'s' if n_att != 1 else ''}" if n_att else ""
    return (f"“{text}”" + (f" + {att}" if att else "")) if text else (f"sent {att}" if att else "—")


def fix_item(line):
    """An evidence line → (who, what) in plain words."""
    line = re.sub(r"\s*<@[!&]?\d+(>|…|$)", " @user", line).replace("[forwarded] ", "")   # raw Discord mentions read as noise
    m = _RE_REPLY.match(line)
    if m:
        ch, kind, h, at, quote = m.groups()
        # one plain sentence: what the creator sent, when, how long the reply took
        late = (f"answered {float(h):.0f} h later" if kind == "waited" else f"no answer yet after {float(h):.0f} h")
        return f"#{ch}", f"wrote {quote} at {at}, {late}"
    m = _RE_CHECKIN.match(line)
    if m:
        # the day sits in its own column; say what was missed and the window that would have counted
        #
        return f"Missed the {m.group(1)} check-in", f"no message to your creators from {m.group(2)} to {m.group(3)}"
    if line.startswith("Not messaged") and ": #" in line:
        window, _, names = line.partition(": #")
        names = "#" + names
        n = names.count("#") + sum(int(x) for x in re.findall(r"\+(\d+) more", names))
        shown = [x.strip() for x in re.sub(r"\s*\(\+\d+ more\)", "", names).split(",") if x.strip()]
        rest = f" + {n - len(shown)} more" if n > len(shown) else ""     # every name shown
        return (f"{n} creator{'s' if n != 1 else ''} not messaged",
                f"{', '.join(shown)}{rest} (window {window.replace('Not messaged ', '')})")
    if line.startswith("Not pushed — "):
        return "Not shared with creators", line[len("Not pushed — "):]
    if line.startswith("#") and ": " in line:
        who, _, what = line.partition(": ")
        return who, what[:1].upper() + what[1:]
    return "", line


# every graded metric under 100 %, worst first (this list replaced "Everything behind the numbers", Nov 11)
rates = {m: rate(week_df, slug, m)[0] for m in FIX_TITLE}
# most misses first, then the lowest rate
def _misses(m):
    _, v, t = rate(week_df, slug, m)
    return (t or 0) - (v or 0)


# red, then yellow, then green; most misses first within each
_SEV = {"bad": 0, "warn": 1, "good": 2}
SOFT = set()      # metrics that are never red (escalations was the only one; removed Nov 14)


def card_sev(m, p):
    cls = status(p, METRICS[m][2])[0]
    return "warn" if m in SOFT and cls == "bad" else cls


# short names for the rubric's missed points (ai.RUBRIC), as chips
GAP_SHORT = {"Doesn't answer the question": "No real answer", "Misses a hard line": "Let a hard line slide",
             "Not direct or definitive": "Hedged", "Not actionable or specific": "Not specific",
             "Not focused (Rule of Three, one task at a time)": "Too many asks",
             "Didn't hold the standard on an excuse": "Didn't hold the standard",
             "Advised without diagnosing": "Didn't diagnose first", "Video feedback missing the format": "Feedback format",
             "No real voice or value to the creator": "Generic reply"}


def _links(t):
    """Escaped text with each URL shown as a short "🔗 site" link, so pasted links don't flood the card."""
    out, last = [], 0
    for mt in re.finditer(r"https?://\S+", t or ""):
        out.append(escape(t[last:mt.start()]))
        u = mt.group(0).rstrip(".,)")
        host = re.sub(r"^www\.", "", urlparse(u).netloc) or "link"
        out.append(f'<a href="{escape(u)}" target="_blank" rel="noopener">🔗 {escape(host)}</a>')
        last = mt.start() + len(u)
    out.append(escape((t or "")[last:]))
    return "".join(out).replace(" / ", "<br>")


weak = sorted((m for m, r in rates.items() if r is not None and r < 0.999),
              key=lambda m: (_SEV.get(card_sev(m, rates[m]), 3), -_misses(m), rates[m]))
# What to fix sits ABOVE the creators table, rendered into fix_slot
fix_slot.markdown("#### What to fix this week")
fix_slot.caption("Worst first. Click one to see every miss.")
# who's stuck in onboarding comes first in the queue
fix_slot.markdown(STUCK_CSS + stuck_fix(slug), unsafe_allow_html=True)
_nothing_missed = not weak
blocks = []
for m in weak:
    p, v, t = rate(week_df, slug, m)
    lines = []
    for _, r in mine[mine["metric"] == m].sort_values("date").iterrows():
        for line in json.loads(r["detail"] or "[]"):
            if not line.startswith(SKIP) and not re.match(r"^\d+ strong · ", line):   # daily tallies are noise (Nov 14)
                lines.append((r["date"], line))
    n_miss = int(t - v) if t else len(lines)
    cls = card_sev(m, p)
    score = f"{v:,.0f} of {t:,.0f} done"
    # the rule behind the windows, once per card
    rule = " · a check-in counts if you message your creators from 30 min before to 1 h after the time on your schedule" if m == "checkins" else ""
    def fx_row(d, line):
        q = _RE_QUALITY.match(re.sub(r"\s*<@[!&]?\d+(>|…|$)", " @user", line))
        if q:       # one line per weak answer: channel, verdict, the fix; the exchange opens on click
            #
            verdict, ch, ask, said, missed, note = q.groups()
            fix = note.strip() or missed.split(";")[0].strip()
            if fix.lower().rstrip(".") == "no reply":
                fix = "Never replied to this message"
            who_c = ch.lstrip("#").replace("-", " ").title()
            who_k = next((w for w in NAMES.get(slug, "Coach").split() if w[:1].isalpha()), "Coach")   # first name, no emoji
            # one highlight: the violation itself. The other rubric points the grader marked aren't shown.
            if "Misses a hard line" in missed:
                verdict = "Let a hard line slide"
            elif verdict.lower().startswith("weak"):
                verdict = "Weak answer"
            gaps = ""
            return (f'<details class="fx-it qa"><summary><span class="fx-day">{d:%a %b %-d}</span><div class="qa-s">'
                    f'<div class="fx-qh"><b>{escape(ch)}</b><span class="fx-v">{escape(verdict)}</span>{gaps}</div>'
                    f'<div class="qa-fix">{escape(fix)}</div></div></summary>'
                    f'<div class="qa-x"><div class="qa-m"><i>{escape(who_c)}</i><p>{_links(ask)}</p></div>'
                    + (f'<div class="qa-m k none"><i>{escape(who_k)}</i><p>Didn’t reply</p></div></div></details>'
                       if said.strip().lower().rstrip(".") in ("no reply", "") else
                       f'<div class="qa-m k"><i>{escape(who_k)}</i><p>{_links(said)}</p></div></div></details>'))
        rp = _RE_REPLY.match(re.sub(r"\s*<@[!&]?\d+(>|…|$)", " @user", line))
        if rp:      # late replies as Creator / Waited lines
            ch, kind, h, at, quote = rp.groups()
            who_c = ch.lstrip("#").replace("-", " ").title()
            said = _clean_quote(quote)
            hrs = float(h)
            waited = (f"<b>{hrs:.0f} h</b> to get a reply ({hrs - config.REPLY_HOURS:.0f} h over {config.REPLY_HOURS} h)"
                      if kind == "waited" else f"<b>no reply</b> after {hrs:.0f} h")
            return (f'<div class="fx-it"><span class="fx-day">{d:%a %b %-d}</span><div class="fx-q">'
                    f'<div class="fx-qh"><b>{escape(who_c)}</b><span class="fx-t">wrote at {escape(at)}</span></div>'
                    f'<div><i>Message</i>{escape(said)}</div><div><i>Waited</i>{waited}</div></div></div>')
        who, what = fix_item(line)
        return (f'<div class="fx-it"><span class="fx-day">{d:%a %b %-d}</span><span>'
                + (f'<b>{escape(who)}</b> · ' if who else "") + f'{escape(what)}</span></div>')
    top_gaps = ""
    # "Most common" chips removed with the per-row chips
    items = [fx_row(d, line) for d, line in lines[:3]]
    more = (f'<details class="fx-all"><summary><span class="sa">Show {len(lines) - 3} more</span><span class="sl">Show less</span></summary>'
            + "".join(fx_row(d, line) for d, line in lines[3:80]) + "</details>") if len(lines) > 3 else ""
    # every card is one line until opened
    blocks.append(f'<details class="fx {cls}"><summary><div class="fx-head"><span class="fx-dot"></span>'
                  f'<span class="fx-title">{escape(FIX_TITLE.get(m, METRICS[m][0]))}</span>'
                  f'<span class="fx-n">{n_miss} missed</span><span class="fx-chev" aria-hidden="true"></span></div>'
                  f'<div class="fx-score">{escape(METRICS[m][0])} · {score} ({p:.0%}){rule}</div></summary>'
                  f'{top_gaps}{"".join(items)}{more}</details>')
# accounts with a median under LOW_ACCOUNT_VIEWS on a platform, last 7 days; shown first (Nov 12)
PL_NAME = {"instagram": "Instagram", "tiktok": "TikTok", "youtube": "YouTube Shorts", "facebook": "Facebook Reels"}
low_accts = []
if snaps:
    for _, r in cw[cw["asof"] == snaps[-1]].iterrows():
        pa = json.loads(r["plat_avg"]) if isinstance(r.get("plat_avg"), str) and r["plat_avg"] else {}
        for k, (avg_v, n) in pa.items():
            if k in PL_NAME and n >= config.LOW_ACCOUNT_MIN_POSTS and avg_v < config.LOW_ACCOUNT_VIEWS:
                low_accts.append((avg_v, r["name"], k, n))
if low_accts:
    _PL_ORDER = {k: i for i, k in enumerate(PL_NAME)}     # grouped by platform
    low_accts.sort(key=lambda x: (_PL_ORDER.get(x[2], 9), x[0], x[1]))
    n_creators = len({x[1] for x in low_accts})
    def la_row(x):
        avg_v, name, k, n = x
        return (f'<div class="fx-it"><span class="fx-day"><span class="pl pl-{k}">{PL_NAME[k]}</span></span><span><b>{escape(name)}</b> · '
                f'{avg_v:,.0f} median views over {n} posts</span></div>')
    more = (f'<details class="fx-all"><summary><span class="sa">Show {len(low_accts) - 3} more</span><span class="sl">Show less</span></summary>'
            + "".join(la_row(x) for x in low_accts[3:]) + "</details>") if len(low_accts) > 3 else ""
    blocks.insert(0, f'<details class="fx bad"><summary><div class="fx-head"><span class="fx-dot"></span>'     # always the top card
                  f'<span class="fx-title">Fix accounts with a median under {config.LOW_ACCOUNT_VIEWS} views</span>'
                  f'<span class="fx-n">{len(low_accts)} accounts</span><span class="fx-chev" aria-hidden="true"></span></div>'
                  f'<div class="fx-score">{n_creators} creator{"s" if n_creators != 1 else ""} · last 7 days</div></summary>'
                  f'<div class="fx-hint">Check each for a <b>shadowban</b>, <b>unfinished warmup</b> or the '
                  f'<b>wrong format</b>. Only accounts with {config.LOW_ACCOUNT_MIN_POSTS}+ posts are listed.</div>'
                  + "".join(la_row(x) for x in low_accts[:3]) + more + "</details>")
# creators who missed a day, with the days. Latest 7-day snapshot.
_md = settled(week_df[(week_df["coach"] == slug) & (week_df["metric"] == "missed_day_7d")]).sort_values("date")
if not _md.empty and (_md.iloc[-1]["value"] or 0) > 0:
    _md_r = _md.iloc[-1]
    _md_lines = [x for x in json.loads(_md_r["detail"] or "[]")[1:] if ": missed " in x]
    def md_row(x):
        who, days_ = x.split(": missed ", 1)
        n_ = days_.count(",") + 1
        return (f'<div class="fx-it"><span class="fx-day">{n_} day{"s" if n_ != 1 else ""}</span><span><b>{escape(who)}</b> · '
                f'{escape(days_)}</span></div>')
    _n_md = int(_md_r["value"] or 0)
    _body = ("".join(md_row(x) for x in _md_lines[:3])
             + (f'<details class="fx-all"><summary><span class="sa">Show {len(_md_lines) - 3} more</span><span class="sl">Show less</span></summary>'
                + "".join(md_row(x) for x in _md_lines[3:]) + "</details>" if len(_md_lines) > 3 else "")) \
        or '<div class="fx-hint">The list of creators and days fills in on the next daily run.</div>'
    blocks.insert(1 if low_accts else 0,
                  f'<details class="fx bad"><summary><div class="fx-head"><span class="fx-dot"></span>'
                  f'<span class="fx-title">Get every creator posting every day</span>'
                  f'<span class="fx-n">{_n_md} creator{"s" if _n_md != 1 else ""}</span><span class="fx-chev" aria-hidden="true"></span></div>'
                  f'<div class="fx-score">Missed at least one day · 7 days to {_md_r["date"]:%a %b %-d} · '
                  f'{_n_md} of {int(_md_r["total"] or 0)} creators</div></summary>{_body}</details>')
if _nothing_missed and not blocks:
    fix_slot.markdown('<div class="fx-none">✓ Nothing missed this week.</div>', unsafe_allow_html=True)
fix_slot.markdown("""<style>
.fx {background: #1a1a1a; border: 1px solid #2a2a2a; border-left: 3px solid #6b6b6b; border-radius: 12px;
  padding: 14px 18px 10px; margin-bottom: 10px;}
.fx.bad {border-left-color: #e05252;} .fx.warn {border-left-color: #fab219;} .fx.good {border-left-color: #3cc23c;}
.fx-head {display: flex; align-items: center; gap: 10px;}
details.fx > summary {list-style: none; cursor: pointer;}
details.fx > summary::-webkit-details-marker {display: none;}
details.fx:not([open]) {padding-bottom: 8px;}
details.fx:not([open]) .fx-score {margin-bottom: 0;}
/* clearly a dropdown: round chevron button on the right, flips when open; whole row lights on hover */
.fx-chev {width: 28px; height: 28px; flex: none; border-radius: 50%; background: #262626; border: 1px solid #333;
  display: grid; place-items: center; transition: background .15s, transform .2s;}
.fx-chev::before {content: ""; width: 7px; height: 7px; border-right: 2px solid #cfcfcf; border-bottom: 2px solid #cfcfcf;
  transform: translateY(-2px) rotate(45deg);}
details.fx[open] .fx-chev {transform: rotate(180deg);}
details.fx > summary:hover .fx-chev {background: #C8FB32; border-color: #C8FB32;}
details.fx > summary:hover .fx-chev::before {border-color: #111;}
/* 80/20 pass: hover lifts the card only; the title stays white and the colored left stripe stays */
details.fx {transition: background .15s, border-color .15s;}
details.fx:hover {background: #1f1f1f; border-top-color: #383838; border-right-color: #383838; border-bottom-color: #383838;}
.fx-hint {margin: 0 0 8px 18px; font-size: .78rem; color: rgba(237,237,237,.6);}
.fx-hint b {color: #F0F0F0; font-weight: 650;}
.fx-dot {width: 8px; height: 8px; border-radius: 50%; background: #6b6b6b; flex: none;}
.fx.bad .fx-dot {background: #e05252;} .fx.warn .fx-dot {background: #fab219;} .fx.good .fx-dot {background: #3cc23c;}
.fx-title {font-weight: 700; font-size: 1rem; color: #F0F0F0;}
.fx-n {margin-left: auto; font-size: .74rem; font-weight: 700; padding: 2px 10px; border-radius: 999px;
  background: rgba(255,255,255,.06); color: rgba(237,237,237,.75); white-space: nowrap;}
.fx.bad .fx-n {background: rgba(224,82,82,.14); color: #ff8a8a;} .fx.warn .fx-n {background: rgba(250,178,25,.12); color: #fab219;}
.fx-score {font-size: .78rem; color: rgba(237,237,237,.45); margin: 3px 0 6px 18px;}
.fx-it {display: grid; grid-template-columns: 5.6rem 1fr; gap: 10px; padding: 7px 0 7px 18px; border-top: 1px solid #242424;
  font-size: .86rem; line-height: 1.4; color: rgba(237,237,237,.75);}
.fx-it b {color: #F0F0F0; font-weight: 650;}
.fx-day {font-size: .74rem; font-weight: 700; color: rgba(237,237,237,.45); padding-top: 2px; font-variant-numeric: tabular-nums;}
.fx-all > summary {list-style: none; cursor: pointer; font-size: .8rem; font-weight: 600; color: #C8FB32;
  padding: 8px 0 4px 18px; border-top: 1px solid #242424;}
.fx-all > summary::-webkit-details-marker {display: none;}
.fx-all > summary::after {content: " ›"; display: inline-block; transition: transform .15s;}
.fx-all[open] > summary::after {transform: rotate(90deg);}
.fx-all[open] {display: flex; flex-direction: column;}
.fx-all[open] > summary {order: 99;}
.fx-all .sl, .fx-all[open] .sa {display: none;} .fx-all[open] .sl {display: inline;}
.fx-all[open] > summary::after {content: " ‹"; transform: none;}
.fx-q {display: grid; gap: 3px; line-height: 1.4;}
.fx-qh {display: flex; align-items: center; gap: 8px;}
.fx-t {font-size: .74rem; color: rgba(237,237,237,.45);}
.fx-v {font-size: .7rem; font-weight: 700; padding: 1px 7px; border-radius: 6px; background: rgba(224,82,82,.15); color: #ff8a8a;}
.fx-q i {display: inline-block; min-width: 74px; padding-right: 8px; font-style: normal; font-size: .72rem; font-weight: 600; color: rgba(237,237,237,.4);}
.fx-q > div:not(.fx-qh) {padding-left: 0; color: rgba(237,237,237,.8);}
.fx-fix {color: #EDEDED !important;}
.qa-top {display: flex; flex-wrap: wrap; align-items: center; gap: 6px; margin: 2px 0 10px 18px; font-size: .74rem;}
.qa-top > span:first-child {color: rgba(237,237,237,.45); margin-right: 2px;}
.qa-chip {padding: 3px 9px; border-radius: 999px; background: rgba(255,255,255,.05); color: rgba(237,237,237,.8);}
.qa-chip b {color: #ff8a8a; margin-left: 3px;}
details.qa {display: block;}
details.qa > summary {list-style: none; cursor: pointer; display: grid; grid-template-columns: 5.6rem 1fr; gap: 10px;}
details.qa > summary::-webkit-details-marker {display: none;}
.qa-s {display: grid; gap: 3px; min-width: 0;}
.qa-gap {font-size: .68rem; color: rgba(237,237,237,.5); padding: 1px 7px; border-radius: 6px; border: 1px solid #2f2f2f;}
.qa-fix {color: #EDEDED; font-size: .86rem; line-height: 1.4;}
.qa-fix::after {content: "  Show messages ›"; color: #C8FB32; font-size: .74rem; font-weight: 600; white-space: nowrap;}
details.qa[open] .qa-fix::after {content: "  Hide ‹";}
.qa-x {margin: 8px 0 2px calc(5.6rem + 10px); display: grid; gap: 8px;}
.qa-m {background: rgba(255,255,255,.03); border-radius: 10px; padding: 8px 12px; font-size: .8rem; line-height: 1.45; color: rgba(237,237,237,.78);}
.qa-m.k {background: rgba(200,251,50,.04); border-left: 2px solid rgba(200,251,50,.35);}
.qa-m i {display: block; font-style: normal; font-size: .7rem; font-weight: 700; color: rgba(237,237,237,.45); margin-bottom: 2px;}
.qa-m.none p {font-style: italic; color: #ff8a8a;}
.qa-m p {margin: 0;} .qa-m a {color: #C8FB32; text-decoration: none; white-space: nowrap;}
@media (max-width: 700px) {.qa-x {margin-left: 0;} details.qa > summary {grid-template-columns: 1fr; gap: 2px;}}
.fx-fix i {color: #C8FB32 !important;}   /* opened list ends with "Show less" */
.pl {display: inline-block; font-size: .7rem; font-weight: 700; padding: 1px 7px; border-radius: 6px; white-space: nowrap;}
.pl-instagram {background: rgba(225,48,108,.16); color: #ff6fa0;} .pl-tiktok {background: rgba(37,244,238,.12); color: #5ef5f0;}
.pl-youtube {background: rgba(255,0,51,.15); color: #ff6b80;} .pl-facebook {background: rgba(24,119,242,.18); color: #6fa8ff;}
.fx-none {background: rgba(60,194,60,.08); border: 1px solid rgba(60,194,60,.3); color: #7ddc7d; border-radius: 12px; padding: 12px 16px;}
@media (max-width: 700px) {.fx-it {grid-template-columns: 1fr; gap: 2px;}}
</style>""" + "".join(blocks), unsafe_allow_html=True)

# the coach's 5 most-repeated phrases, last 7 days: repeated templates stand out at a glance
_ph = mine[mine["metric"] == "top_phrases"].sort_values("date")
if not _ph.empty:
    _last = _ph.iloc[-1]
    _items = [x.split("|", 1) for x in json.loads(_last["detail"] or "[]") if "|" in x]
    if _items:
        _n = float(_last["value"] or 0)
        _top = max(int(c) for c, _ in _items)
        _rows = "".join(
            f'<div class="ph-r"><span class="ph-t">“{escape(t)}”</span>'
            f'<span class="ph-b"><i style="width:{int(c) / _top * 100:.0f}%"></i></span>'
            f'<span class="ph-c">{int(c):,}×</span></div>' for c, t in _items)
        fix_slot.markdown(
            '<style>.ph {margin: 18px 0 6px; background: #1a1a1a; border: 1px solid #2e2e2e; border-radius: 12px; padding: 14px 16px;}'
            '.ph-h {display: flex; justify-content: space-between; align-items: baseline; margin-bottom: 8px;}'
            '.ph-h b {font-size: .95rem;} .ph-h span {font-size: .75rem; color: rgba(237,237,237,.45);}'
            '.ph-r {display: grid; grid-template-columns: minmax(0, 1fr) 120px 52px; gap: 12px; align-items: center; padding: 6px 0;'
            ' border-top: 1px solid #242424; font-size: .86rem;}'
            '.ph-t {overflow-wrap: anywhere; color: rgba(237,237,237,.85);}'
            '.ph-b {height: 6px; background: #262626; border-radius: 3px; overflow: hidden;}'
            '.ph-b i {display: block; height: 100%; background: #C8FB32; border-radius: 3px;}'
            '.ph-c {text-align: right; font-weight: 700; font-variant-numeric: tabular-nums;}</style>'
            f'<div class="ph"><div class="ph-h"><b>Most-used phrases</b><span>last 7 days · across {_n:,.0f} messages · '
            f'count = messages containing it</span></div>{_rows}</div>', unsafe_allow_html=True)
