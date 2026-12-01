#!/usr/bin/env python3
"""Daily coach scorecard job (one campaign: CAMPAIGN=<name>). Read-only on Discord and LaunchPoint; writes only to the scorecard database.

Each run:
  - re-scores the Discord metrics for the last RESCORE_DAYS days (late replies and 96 h windows settle over time)
  - re-checks LaunchPoint views for videos uploaded in the last 7 days, each credited to its upload date

Usage:
  python run_daily.py                      # normal daily run (yesterday + re-score)
  python run_daily.py --date 2026-11-08    # score one day (plus LaunchPoint for that day)
  python run_daily.py --days 7             # re-score the last 7 days
  python run_daily.py --no-ai              # skip the Claude checks (schedules already read are reused)
  python run_daily.py --coach alex         # one coach only
"""
import argparse
import os
import sys
import time
import traceback
from datetime import date, datetime, timedelta

from scorecard import config, db
from scorecard.collect import World
from scorecard import creators as creator_pages
from scorecard.metrics import Scorer, day_bounds, launchpoint_stats, launchpoint_uploads


AI_CHECKS = {"AnswerGrades": "substantive answers", "CreatorReview": "creator reviews", "ReplyVerdicts": "reply checks",
             "EscalationMatches": "ghosting escalations matched", "Schedule": "coach schedule images"}
RESUME_MINUTES = 90        # a run that stopped less than this long ago is resumed from its saved pulls
STORE_DAYS = 21            # saved Discord messages kept this long
SCORE_WORKERS = 10         # coaches scored at once; more mostly trades for Claude rate-limit retries


def log(msg):
    from scorecard.discord_api import redact
    print(redact(msg), flush=True)


RUN_LOCK_KEY = 72614001     # Postgres advisory lock id for "a daily run is in progress"
MAX_RUN_HOURS = 2


class RunTimeout(BaseException):
    """Not an Exception, so the per-creator/per-step `except Exception` blocks can't swallow it."""


def run_lock():
    """One daily run at a time: a Postgres session lock held until this process exits, so a second
    run (Run now near a scheduled run, or a run whose status got stuck) stops at once instead of doubling the Discord load.
    Returns the connection holding the lock, None on SQLite (local runs), or False if another run holds it."""
    from sqlalchemy import text
    eng = db.engine()
    if eng.dialect.name != "postgresql":
        return None
    conn = eng.connect()
    got = conn.execute(text("select pg_try_advisory_lock(:k)"), {"k": RUN_LOCK_KEY}).scalar()
    conn.commit()            # the session lock outlives the transaction; don't sit idle in one
    if not got:
        conn.close()
        return False
    return conn


def main():
    lock = run_lock()
    if lock is False:
        log("Another daily run is still in progress; this one stops here.")
        return 0
    # Hard time limit: Railway has none for cron runs, and a hung run would block every later one.
    # A normal run takes 20–30 min. The alarm raises inside whatever call is stuck; the run is logged as failed.
    import signal

    def _timeout(*_):
        raise RunTimeout(f"daily run passed its {MAX_RUN_HOURS} h limit")
    if hasattr(signal, "SIGALRM"):
        signal.signal(signal.SIGALRM, _timeout)
        signal.alarm(MAX_RUN_HOURS * 3600)
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", help="YYYY-MM-DD (Eastern). Default: yesterday")
    ap.add_argument("--days", type=int, default=config.RESCORE_DAYS)
    ap.add_argument("--no-ai", action="store_true")
    ap.add_argument("--no-launchpoint", action="store_true")
    ap.add_argument("--coach")
    ap.add_argument("--no-store", action="store_true", help="read every message from Discord, ignore saved ones")
    ap.add_argument("--rescore", action="store_true",
                    help="score again from the last finished pull's saved data: no Discord or LaunchPoint reads")
    a = ap.parse_args()
    # a coach's own setup may have no Claude or LaunchPoint key: skip those parts instead of failing
    if not os.environ.get("ANTHROPIC_API_KEY") and not a.no_ai:
        a.no_ai = True
        log("No ANTHROPIC_API_KEY: running without the Claude checks")
    if not os.environ.get("LAUNCHPOINT_API_KEY") and not a.no_launchpoint:
        a.no_launchpoint = True
        log("No LAUNCHPOINT_API_KEY: running on Discord only (no views, posts or posting checks)")
    # saved Discord messages: fetch only what's new since the last run
    from scorecard import discord_api
    discord_api.STORE = not a.no_store
    if discord_api.STORE:
        try:
            gone = db.dstore_prune(time.time() - STORE_DAYS * 86400)
            if gone:
                log(f"Saved Discord messages: dropped {gone} older than {STORE_DAYS} days")
        except Exception as e:
            log(f"  ! saved-message cleanup: {e}")

    # Saved pulls. Every Discord / LaunchPoint answer is saved as it arrives.
    #   resume:   the run before this one never finished (stopped by a redeploy, crashed) and started under
    #             RESUME_MINUTES ago → its saved answers are reused, so only what it hadn't pulled yet is fetched
    #   rescore:  --rescore → everything comes from the last finished pull; the clock is set to that pull's time
    from scorecard import clock
    wall = started = time.time()
    mode = "fresh"
    try:
        db.pull_prune(started - 2 * 86400)
        open_run = db.kv_get("run_open")
        if a.rescore:
            last = db.kv_get("last_pull")
            if not last:
                log("No finished pull is saved yet; run without --rescore first.")
                return 1
            discord_api.REUSE_FROM, discord_api.OFFLINE = last["at"], True
            clock.set_fixed(last["at"])
            mode = "rescore"
            log(f"Re-scoring from the data pulled {datetime.fromtimestamp(last['at'], config.ET):%a %b %-d %-I:%M %p} ET")
        else:
            discord_api.SAVE_PULLS = not a.date and not a.coach
            if open_run and started - open_run["at"] < RESUME_MINUTES * 60 and not a.date and not a.coach:
                discord_api.REUSE_FROM = open_run["at"]
                started = open_run["at"]
                mode = "resume"
                log(f"The last run stopped before finishing ({datetime.fromtimestamp(started, config.ET):%-I:%M %p} ET); "
                    "picking up from what it already pulled")
            if discord_api.SAVE_PULLS:
                db.kv_put("run_open", {"at": started})
    except Exception as e:
        log(f"  ! saved-pull setup: {e}")

    # Stopped from outside (Railway redeploy sends SIGTERM, then kills within seconds): note it in the run log right
    # away so the listener can alert, and leave run_open in place so the next run resumes.
    def _stopped(*_):
        try:
            db.log_run([], "interrupted", f"stopped from outside after {(time.time() - wall) / 60:.0f} min ({mode})")
        finally:
            os._exit(143)
    signal.signal(signal.SIGTERM, _stopped)

    now = clock.now()
    today = clock.today()
    target = date.fromisoformat(a.date) if a.date else today - timedelta(days=1)
    dates = [target] if a.date else [target - timedelta(days=i) for i in range(a.days)]
    # read back far enough for the earliest day's 72–96 h silence windows
    since = day_bounds(min(dates))[0] - (config.ESCALATE_DEADLINE_HOURS + 24) * 3600

    log(f"Scoring {', '.join(d.isoformat() for d in sorted(dates))}  (database: {db.engine().dialect.name})")
    notes = []
    try:
        log("Reading Discord…")
        world = World(since, log=log, only=a.coach)
        if world.unreadable:
            notes.append("unreadable: " + ", ".join(world.unreadable[:20]))
            log("  ! RichBot can't read: " + ", ".join(world.unreadable[:20]))
        lp = None
        uploads, linked = None, set()
        if not a.no_launchpoint:
            try:
                from scorecard.launchpoint import LaunchPoint
                log("Reading LaunchPoint…")
                client = LaunchPoint()
                lp_creators = client.creators()
                # one fetch covers the ghosting window and the last LP_RECHECK_DAYS upload days
                lp_days = [target] if a.date else [target - timedelta(days=i) for i in range(config.LP_RECHECK_DAYS)]
                # the rolling 7-day window for the oldest day reaches 6 days further back
                frm = min(datetime.fromtimestamp(since, config.ET).date(), min(lp_days) - timedelta(days=6),
                          min(lp_days).replace(day=1)) - timedelta(days=1)   # month to date too
                lp_posts = client.posts(frm.isoformat(), (today + timedelta(days=1)).isoformat())
                lp = launchpoint_stats(world, client, lp_days, log=log, creators=lp_creators, posts=lp_posts)
                uploads, linked = launchpoint_uploads(world, client, since, creators=lp_creators, posts=lp_posts)
                log(f"  {sum(map(len, uploads.values()))} uploads by {len(uploads)} linked creators since the window start")
            except Exception as e:
                notes.append(f"launchpoint failed: {e}")
                log(f"  ! LaunchPoint failed: {e}")
        scorer = Scorer(world, now, use_ai=not a.no_ai, log=log)
        if uploads is not None:
            scorer.uploads, scorer.lp_linked = uploads, linked
        if lp is not None and not a.coach:
            # per-creator table for the coach pages, saved before the slow scoring: first the plain numbers,
            # then again with the Claude review (goals, commitments, tone, which coach messages need a reply)
            try:
                rows = creator_pages.build(world, scorer, lp_creators, lp_posts, target, now, use_ai=False, log=log)
                db.save_creator_week(target.isoformat(), rows)
                log(f"  {len(rows)} creators saved for the coach pages")
                if not a.no_ai:
                    rows = creator_pages.build(world, scorer, lp_creators, lp_posts, target, now, use_ai=True, log=log)
                    db.save_creator_week(target.isoformat(), rows)
            except Exception as e:
                notes.append(f"creator pages failed: {e}")
                log(f"  ! creator pages failed: {e}")
        if lp is not None and not a.coach:
            # onboarding queue per coach: creators still onboarding + their stuck 10k+ videos
            try:
                from scorecard import onboarding_queue
                onboarding_queue.save(world, client, lp_creators, target, log=log)
            except Exception as e:
                notes.append(f"onboarding queue failed: {e}")
                log(f"  ! onboarding queue failed: {e}")
        if not a.coach:
            try:
                from scorecard import spaces
                spaces.save(world, uploads, linked, log=log)
            except Exception as e:
                notes.append(f"creator spaces failed: {e}")
                log(f"  ! creator spaces failed: {e}")
        def score_coach(slug, team):
            for d in sorted(dates):
                scorer.score(team, d, (lp or {}).get(d, {}) if lp is not None else None)
            for d in sorted(set(lp or {}) - set(dates)):     # older upload days: views only
                scorer.save_launchpoint(slug, d, lp[d].get(slug))
            log(f"  {team.coach['name']}: {len(team.units)} creator spaces scored")
        # coaches in parallel. One at a time took ~45 of the 82 minutes, almost all of it
        # waiting on Claude. Scoring only reads the shared Discord/LaunchPoint data; each coach writes its own rows.
        from concurrent.futures import ThreadPoolExecutor
        todo = [(s, t) for s, t in world.teams.items() if not a.coach or s == a.coach]
        with ThreadPoolExecutor(max_workers=SCORE_WORKERS) as ex:
            for f in [ex.submit(score_coach, s, t) for s, t in todo]:
                f.result()           # re-raises a coach's error, as before
        log(f"Done. {world.d.calls} Discord requests.")
        if discord_api.STORE:
            st = discord_api.STORE_STATS
            log(f"Discord messages: {st['saved']} from the saved copy, {st['fetched']} fetched new")
        # what Claude cost this scan, per check. Kept per day in kv "ai_cost:<date>".
        try:
            from scorecard import ai
            rows, total = ai.usage_report()
            if rows:
                log(f"Claude cost this scan: ${total:.2f}")
                for r in rows:
                    log(f"  ${r['cost']:.3f}  {AI_CHECKS.get(r['check'], r['check'])} ({r['model'].replace('claude-', '')}): "
                        f"{r['calls']} calls, {r['input'] + r['cache_write'] + r['cache_read']:,} tokens in "
                        f"({r['cache_read']:,} from cache), {r['output']:,} out")
                day = f"ai_cost:{datetime.now(config.ET):%Y-%m-%d}"
                db.kv_put(day, (db.kv_get(day) or []) + [{"at": time.time(), "mode": mode, "total": total, "checks": rows}])
                notes.append(f"Claude ${total:.2f}")
        except Exception as e:
            log(f"  ! cost summary: {e}")
        ps = discord_api.PULL_STATS
        if mode != "fresh":
            log(f"Saved pulls: {ps['reused']} answers reused, {ps['asked']} asked again ({mode})")
        if mode != "rescore" and discord_api.SAVE_PULLS:
            db.kv_put("last_pull", {"at": started, "took_min": round((time.time() - wall) / 60, 1)})
            db.kv_del("run_open")
        notes.insert(0, f"{mode}, {(time.time() - wall) / 60:.0f} min")
        db.log_run([d.isoformat() for d in dates], "ok", "; ".join(notes))
    except (Exception, RunTimeout) as e:
        db.log_run([d.isoformat() for d in dates], "failed", f"{e}\n{traceback.format_exc()[-1500:]}")
        raise


if __name__ == "__main__":
    sys.exit(main())
