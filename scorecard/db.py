"""Storage: SQLite locally, Postgres on Railway (DATABASE_URL). One row per (date, coach, metric)."""
import json
import re
from datetime import datetime, timezone

from sqlalchemy import (Column, Float, Integer, LargeBinary, MetaData, String, Table, Text, create_engine, select)
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from . import config

meta = MetaData()

metric_daily = Table(
    "metric_daily", meta,
    Column("date", String(10), primary_key=True),      # YYYY-MM-DD, Eastern
    Column("coach", String(40), primary_key=True),
    Column("metric", String(40), primary_key=True),
    Column("value", Float),       # e.g. hits, answered on time, posts
    Column("total", Float),       # e.g. scheduled, due; NULL for plain counts
    Column("passed", Integer),    # 1/0 for pass/fail metrics, NULL for ranked/info metrics
    Column("detail", Text),       # JSON list of short evidence strings
    Column("updated_at", String(32)),
)

ai_cache = Table(
    "ai_cache", meta,
    Column("key", String(200), primary_key=True),
    Column("result", Text),
    Column("created_at", String(32)),
)

schedules = Table(
    "schedules", meta,
    Column("message_id", String(32), primary_key=True),
    Column("coach", String(40)),
    Column("posted_at", String(32)),
    Column("data", Text),          # JSON from the schedule image
)

runs = Table(
    "runs", meta,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("run_at", String(32)),
    Column("dates", String(200)),
    Column("status", String(20)),
    Column("notes", Text),
)

# Filled by the voice listener (voice_logger.py, always on); the scorecard reads it.
# One row per stretch a member spent in one voice/stage channel. left_at is NULL while they are still in it.
voice_sessions = Table(
    "voice_sessions", meta,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("user_id", String(32)),
    Column("channel_id", String(32)),
    Column("channel_name", String(100)),
    Column("team_role", String(60)),
    Column("joined_at", String(32)),
    Column("left_at", String(32)),
)

# Camera-on stretches on the creator server. One row per stretch with the camera on in one channel; off_at is NULL while it's still on.
voice_camera = Table(
    "voice_camera", meta,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("user_id", String(32)),
    Column("channel_id", String(32)),
    Column("on_at", String(32)),
    Column("off_at", String(32)),
)

# The voice listener writes "now" here every minute. After a crash or redeploy, sessions still open are closed at the
# last heartbeat (the last moment the listener knew they were there) instead of being stretched over the downtime.
voice_heartbeat = Table(
    "voice_heartbeat", meta,
    Column("key", String(20), primary_key=True),
    Column("at", String(32)),
)

# Per-creator rolling 7 days for the coach pages: one snapshot per run day ("asof" = last day of the
# window, Eastern). A run replaces that day's snapshot.
creator_week = Table(
    "creator_week", meta,
    Column("asof", String(10), primary_key=True),
    Column("creator_id", String(200), primary_key=True),    # LaunchPoint creator id (~90 chars: crt_…)
    Column("coach", String(40)),
    Column("name", String(120)),
    Column("discord", String(80)),
    Column("videos", Integer),        # unique videos (cross-posts once)
    Column("posts", Integer),         # every platform post
    Column("views", Float),
    Column("earned", Float),          # $
    Column("days_posted", Integer),   # of 7
    Column("v10k", Integer),
    Column("v1m", Integer),
    Column("last_msg", String(32)),   # ISO, last Discord message in the window read (None = none seen)
    Column("last_post", String(32)),  # ISO, last LaunchPoint upload in the posts read
    # added Nov 10: creator follow-through and buy-in
    Column("per_day", Text),          # JSON [7 ints]: unique videos per day, oldest first
    Column("resp_hit", Integer),      # coach questions / action steps the creator answered within 24 h
    Column("resp_due", Integer),
    Column("oh_hit", Integer),        # office-hours slots the coach hosted that the creator attended 10+ min
    Column("oh_due", Integer),
    Column("gc_hit", Integer),        # Mon/Thu group calls attended 10+ min
    Column("gc_due", Integer),
    Column("sentiment", Float),       # 0–100
    Column("sent_detail", Text),      # JSON: parts of the sentiment score
    Column("goals", Text),            # JSON list from the Claude review
    Column("commitments", Text),      # JSON list from the Claude review
    Column("kept", Integer),          # commitments kept / (kept + broken)
    Column("kept_due", Integer),
    Column("detail", Text),           # JSON evidence lines (missed replies etc.)
    Column("mtd_views", Float),       # month to date (1st of asof's month → asof), for the creators league table
    Column("mtd_videos", Integer),
    Column("mtd_earned", Float),
    Column("mtd_v10k", Integer),
    Column("mtd_v1m", Integer),
    # added Nov 11: medians over the last 7 days' platform posts with views
    Column("med_likes", Float),
    Column("med_shares", Float),      # YouTube posts left out (it never reports shares)
    Column("med_eng", Float),         # (likes + comments + shares) ÷ views
    Column("plat_avg", Text),         # JSON {platform: [median views, posts]}, last 7 days (was avg before Nov 12)
    Column("updated_at", String(32)),
)


# Each coach's creator spaces as of the last full scan (Nov 30): feeds the live inbox, welcomes, posting checks and
# creator flags on the coach page. Replaced in full by every full scan.
creator_spaces = Table(
    "creator_spaces", meta,
    Column("unit_id", String(32), primary_key=True),   # channel or thread id
    Column("coach", String(40), index=True),
    Column("kind", String(10)),                        # channel | thread
    Column("name", String(120)),
    Column("creator_ids", Text),                       # JSON list of Discord user ids
    Column("creator_name", String(120)),
    Column("creator_users", Text),                     # JSON list of their Discord usernames (lower case)
    Column("created", Float),                          # channel/thread created (epoch)
    Column("joined", Float),                           # earliest server join of its creators (epoch), if known
    Column("first_post", Float),                       # first LaunchPoint upload on/after the space was created
    Column("last_post", Float),                        # latest LaunchPoint upload
    Column("posts_today", Integer),                    # unique uploads today / yesterday (ET), as of the scan
    Column("posts_yesterday", Integer),
    Column("warm_said", Float),                        # last creator message about warming up their account
    Column("lp_linked", Integer),                      # 1 = their Discord handle is on LaunchPoint
    Column("scanned_at", Float),
)

# Inbox items a coach marked read: hidden until the creator sends something newer than last_id.
inbox_read = Table(
    "inbox_read", meta,
    Column("unit_id", String(32), primary_key=True),
    Column("last_id", String(32)),
    Column("at", String(32)),
)

# Saved Discord messages. The daily
# job runs 6 times a day; each run fetches only messages after the newest one saved for that channel/thread.
# discord_chan.covered_from = the oldest time this channel is saved from (everything after it is in discord_msgs).
discord_msgs = Table(
    "discord_msgs", meta,
    Column("channel_id", String(32), primary_key=True),
    Column("id", String(32), primary_key=True),
    Column("ts", Float, index=True),
    Column("data", Text),            # the message as Discord returned it (JSON)
)
discord_chan = Table(
    "discord_chan", meta,
    Column("channel_id", String(32), primary_key=True),
    Column("covered_from", Float),
    Column("last_id", String(32)),
    Column("updated_at", String(32)),
)

# Live capture: the always-on listener saves messages, edits, deletes and reactions as they happen.
# discord_msg_log keeps the earlier version of an edited message and the full text of a deleted one.
discord_msg_log = Table(
    "discord_msg_log", meta,
    Column("channel_id", String(32), primary_key=True),
    Column("id", String(32), primary_key=True),
    Column("at", Float, primary_key=True),
    Column("kind", String(10)),      # edit / delete
    Column("data", Text),            # the message before the change (JSON)
)
discord_reacts = Table(
    "discord_reacts", meta,
    Column("message_id", String(32), primary_key=True),
    Column("emoji", String(120), primary_key=True),      # name, or name:id for a custom emoji
    Column("user_id", String(32), primary_key=True),
    Column("channel_id", String(32)),
    Column("bot", Integer),
    Column("burst", Integer),        # super reaction (Discord counts those separately)
)
# small key → value notes: live-capture heartbeat, the run in progress, alerts already sent
kv = Table(
    "kv", meta,
    Column("key", String(80), primary_key=True),
    Column("value", Text),
    Column("updated_at", String(32)),
)
# every Discord / LaunchPoint response of the current pull, saved as it arrives (gzipped JSON), so a stopped run can
# pick up where it was and a re-score can run from saved data. Rows older than 2 days are dropped.
pull_cache = Table(
    "pull_cache", meta,
    Column("key", String(64), primary_key=True),         # sha of source + URL
    Column("at", Float, index=True),
    Column("data", LargeBinary),
)

_engine = None


def engine():
    global _engine
    if _engine is None:
        url = config.DATABASE_URL
        if url.startswith("postgres://"):
            url = "postgresql+psycopg://" + url[len("postgres://"):]
        elif url.startswith("postgresql://"):
            url = "postgresql+psycopg://" + url[len("postgresql://"):]
        _engine = create_engine(url, future=True)
        meta.create_all(_engine)
        _add_missing_columns(_engine)
    return _engine


def _add_missing_columns(eng):
    """create_all doesn't add columns to an existing table; add any new nullable ones."""
    from sqlalchemy import inspect
    insp = inspect(eng)
    for table in (creator_week,):
        have = {c["name"] for c in insp.get_columns(table.name)}
        for col in table.columns:
            if col.name not in have:
                with eng.begin() as c:
                    c.exec_driver_sql(f'ALTER TABLE {table.name} ADD COLUMN {col.name} '
                                      f'{col.type.compile(dialect=eng.dialect)}')


def _upsert(table, row, keys):
    eng = engine()
    ins = pg_insert if eng.dialect.name == "postgresql" else sqlite_insert
    stmt = ins(table).values(**row)
    stmt = stmt.on_conflict_do_update(index_elements=keys, set_={k: v for k, v in row.items() if k not in keys})
    with eng.begin() as c:
        c.execute(stmt)


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def save_metric(date, coach, metric, value, total=None, passed=None, detail=None):
    _upsert(metric_daily, {
        "date": date, "coach": coach, "metric": metric,
        "value": None if value is None else float(value),
        "total": None if total is None else float(total),
        "passed": None if passed is None else int(bool(passed)),
        "detail": json.dumps(detail or [], ensure_ascii=False),
        "updated_at": now_iso(),
    }, ["date", "coach", "metric"])



def cache_get(key):
    with engine().connect() as c:
        r = c.execute(select(ai_cache.c.result).where(ai_cache.c.key == key)).first()
    return json.loads(r[0]) if r else None


def cache_put(key, result):
    _upsert(ai_cache, {"key": key, "result": json.dumps(result, ensure_ascii=False), "created_at": now_iso()}, ["key"])


_HHMM = re.compile(r"^\s*\d{1,2}:\d{2}")


def clean_schedule(data):
    """A schedule read from an image with every time that isn't a clock time ("TBD", "flexible", "") left out, so one
    unclear cell can't crash the scan."""
    if not isinstance(data, dict):
        return data
    ok = lambda t: isinstance(t, str) and bool(_HHMM.match(t))
    days = []
    for day in data.get("days") or []:
        day = dict(day)
        day["checkins"] = [t for t in day.get("checkins") or [] if ok(t)]
        for k in ("office_hours", "one_on_ones"):
            day[k] = [dict(s, end=s.get("end") if ok(s.get("end")) else None)
                      for s in day.get(k) or [] if isinstance(s, dict) and ok(s.get("start"))]
        days.append(day)
    return dict(data, days=days)


def save_schedule(message_id, coach, posted_at, data):
    _upsert(schedules, {"message_id": message_id, "coach": coach, "posted_at": posted_at,
                        "data": json.dumps(clean_schedule(data))}, ["message_id"])


def get_schedule(message_id):
    with engine().connect() as c:
        r = c.execute(select(schedules.c.data).where(schedules.c.message_id == message_id)).first()
    return clean_schedule(json.loads(r[0])) if r else None


def log_run(dates, status, notes):
    with engine().begin() as c:
        c.execute(runs.insert().values(run_at=now_iso(), dates=",".join(dates), status=status, notes=notes))


def voice_rows(start_iso, end_iso):
    with engine().connect() as c:
        return [dict(r._mapping) for r in c.execute(
            select(voice_sessions).where(voice_sessions.c.joined_at < end_iso,
                                         (voice_sessions.c.left_at.is_(None)) | (voice_sessions.c.left_at > start_iso)))]


# --- voice listener writes ---------------------------------------------------------------------------------------
def voice_open(user_id, channel_id, channel_name, team_role, at):
    with engine().begin() as c:
        c.execute(voice_sessions.insert().values(user_id=user_id, channel_id=channel_id, channel_name=channel_name,
                                                 team_role=team_role, joined_at=at, left_at=None))


def voice_close(user_id, at):
    """Close every open session of this member (normally one)."""
    with engine().begin() as c:
        c.execute(voice_sessions.update().where(voice_sessions.c.user_id == user_id,
                                                voice_sessions.c.left_at.is_(None)).values(left_at=at))


def camera_rows(start_iso, end_iso):
    with engine().connect() as c:
        return [dict(r._mapping) for r in c.execute(
            select(voice_camera).where(voice_camera.c.on_at < end_iso,
                                       (voice_camera.c.off_at.is_(None)) | (voice_camera.c.off_at > start_iso)))]


def camera_open(user_id, channel_id, at):
    with engine().begin() as c:
        c.execute(voice_camera.insert().values(user_id=user_id, channel_id=channel_id, on_at=at, off_at=None))


def camera_close(user_id, at, channel_id=None):
    """Close the user's open camera stretch (only the one in channel_id, if given)."""
    cond = [voice_camera.c.user_id == user_id, voice_camera.c.off_at.is_(None)]
    if channel_id is not None:
        cond.append(voice_camera.c.channel_id == channel_id)
    with engine().begin() as c:
        c.execute(voice_camera.update().where(*cond).values(off_at=at))


def camera_close_all(at):
    with engine().begin() as c:
        c.execute(voice_camera.update().where(voice_camera.c.off_at.is_(None)).values(off_at=at))


def voice_open_rows():
    with engine().connect() as c:
        return [dict(r._mapping) for r in c.execute(select(voice_sessions).where(voice_sessions.c.left_at.is_(None)))]


def voice_close_row(row_id, at):
    with engine().begin() as c:
        c.execute(voice_sessions.update().where(voice_sessions.c.id == row_id).values(left_at=at))


def heartbeat_get():
    with engine().connect() as c:
        r = c.execute(select(voice_heartbeat.c.at).where(voice_heartbeat.c.key == "voice")).first()
    return r[0] if r else None


def heartbeat_put(at):
    _upsert(voice_heartbeat, {"key": "voice", "at": at}, ["key"])


def save_creator_week(asof, rows):
    """Replace the per-creator snapshot for one day."""
    t = now_iso()
    with engine().begin() as c:
        c.execute(creator_week.delete().where(creator_week.c.asof == asof))
        if rows:
            c.execute(creator_week.insert(), [{**r, "asof": asof, "updated_at": t} for r in rows])


def creator_prev(before):
    """Latest per-creator snapshot before a day: {creator_id: {"goals": [...], "commitments": [...]}}."""
    with engine().connect() as c:
        last = c.execute(select(creator_week.c.asof).where(creator_week.c.asof < before)
                         .order_by(creator_week.c.asof.desc()).limit(1)).scalar()
        if not last:
            return {}
        rows = c.execute(select(creator_week.c.creator_id, creator_week.c.goals, creator_week.c.commitments)
                         .where(creator_week.c.asof == last))
        return {r.creator_id: {"goals": json.loads(r.goals or "[]"), "commitments": json.loads(r.commitments or "[]")}
                for r in rows}


def voice_first():
    """When the voice listener started logging (earliest join), or None."""
    from sqlalchemy import func
    with engine().connect() as c:
        return c.execute(select(func.min(voice_sessions.c.joined_at))).scalar()



def dstore_msgs(channel_id, since_ts):
    """Saved messages of a channel at or after since_ts, oldest first."""
    with engine().connect() as c:
        rs = c.execute(select(discord_msgs.c.data).where(discord_msgs.c.channel_id == channel_id,
                                                         discord_msgs.c.ts >= since_ts)).all()
    out = [m for m in (json.loads(r[0]) for r in rs) if not m.get("_deleted")]     # deleted: kept, not scored
    out.sort(key=lambda m: int(m["id"]))
    return out


def dstore_put(channel_id, msgs, covered_from, last_id, replace=False):
    """Save fetched messages and the channel's coverage. replace=True drops what was saved for it first."""
    from .discord_api import snowflake_ts
    eng = engine()
    ins = pg_insert if eng.dialect.name == "postgresql" else sqlite_insert
    with eng.begin() as c:
        if replace:
            c.execute(discord_msgs.delete().where(discord_msgs.c.channel_id == channel_id))
        if msgs:
            stmt = ins(discord_msgs).values([{"channel_id": channel_id, "id": m["id"], "ts": snowflake_ts(m["id"]),
                                              "data": json.dumps(m, ensure_ascii=False)} for m in msgs])
            c.execute(stmt.on_conflict_do_update(index_elements=["channel_id", "id"], set_={"data": stmt.excluded.data}))
        stmt = ins(discord_chan).values(channel_id=channel_id, covered_from=covered_from, last_id=last_id,
                                        updated_at=now_iso())
        c.execute(stmt.on_conflict_do_update(index_elements=["channel_id"],
                                             set_={"covered_from": covered_from, "last_id": last_id,
                                                   "updated_at": now_iso()}))


def dstore_prune(before_ts):
    """Drop saved messages older than before_ts and move every channel's coverage up to it."""
    from sqlalchemy import update
    with engine().begin() as c:
        n = c.execute(discord_msgs.delete().where(discord_msgs.c.ts < before_ts)).rowcount
        c.execute(update(discord_chan).where(discord_chan.c.covered_from < before_ts).values(covered_from=before_ts))
    return n


def dstore_state():
    """{channel_id: [covered_from, last_id, newest saved ts, when Discord was last asked]} for every saved channel."""
    from sqlalchemy import func
    out = {}
    with engine().connect() as c:
        for cid, cov, last, upd in c.execute(select(discord_chan.c.channel_id, discord_chan.c.covered_from,
                                                    discord_chan.c.last_id, discord_chan.c.updated_at)):
            try:
                asked = datetime.fromisoformat(upd).timestamp()
            except Exception:
                asked = 0.0
            out[cid] = [cov, last, 0.0, asked]
        for cid, mx in c.execute(select(discord_msgs.c.channel_id, func.max(discord_msgs.c.ts)).group_by(discord_msgs.c.channel_id)):
            if cid in out:
                out[cid][2] = mx or 0.0
    return out


# --- live capture -------------------------------------------------------------------------------------------------
def live_msg_get(channel_id, mid):
    with engine().connect() as c:
        r = c.execute(select(discord_msgs.c.data).where(discord_msgs.c.channel_id == channel_id,
                                                        discord_msgs.c.id == mid)).first()
    return json.loads(r[0]) if r else None


def live_msg_put(channel_id, m, log_kind=None, before=None):
    """Save one message as it is now; log_kind ('edit' / 'delete') also keeps the version before the change."""
    from .discord_api import snowflake_ts
    eng = engine()
    ins = pg_insert if eng.dialect.name == "postgresql" else sqlite_insert
    with eng.begin() as c:
        stmt = ins(discord_msgs).values(channel_id=channel_id, id=m["id"], ts=snowflake_ts(m["id"]),
                                        data=json.dumps(m, ensure_ascii=False))
        c.execute(stmt.on_conflict_do_update(index_elements=["channel_id", "id"], set_={"data": stmt.excluded.data}))
        if log_kind and before is not None:
            c.execute(ins(discord_msg_log).values(channel_id=channel_id, id=m["id"], at=datetime.now(timezone.utc).timestamp(),
                                                  kind=log_kind, data=json.dumps(before, ensure_ascii=False))
                      .on_conflict_do_nothing())


def react_add(channel_id, mid, emoji, uid, bot, burst):
    _upsert(discord_reacts, {"message_id": mid, "emoji": emoji, "user_id": uid, "channel_id": channel_id,
                             "bot": int(bool(bot)), "burst": int(bool(burst))}, ["message_id", "emoji", "user_id"])


def react_remove(mid, emoji=None, uid=None):
    """Remove one reaction, every reaction with an emoji (uid None), or every reaction on the message (both None)."""
    q = discord_reacts.delete().where(discord_reacts.c.message_id == mid)
    if emoji is not None:
        q = q.where(discord_reacts.c.emoji == emoji)
    if uid is not None:
        q = q.where(discord_reacts.c.user_id == uid)
    with engine().begin() as c:
        c.execute(q)


def reacts_for(message_ids):
    """{(message_id, emoji): [(user_id, bot, burst)]} for the given messages."""
    out = {}
    ids = list(message_ids)
    with engine().connect() as c:
        for i in range(0, len(ids), 500):
            for r in c.execute(select(discord_reacts.c.message_id, discord_reacts.c.emoji, discord_reacts.c.user_id,
                                      discord_reacts.c.bot, discord_reacts.c.burst)
                               .where(discord_reacts.c.message_id.in_(ids[i:i + 500]))):
                out.setdefault((r[0], r[1]), []).append((r[2], bool(r[3]), bool(r[4])))
    return out


def reacts_replace(channel_id, mid, emoji, users):
    """Set the normal (non-super) reactors of one emoji on one message to users: [(user_id, bot)]."""
    with engine().begin() as c:
        c.execute(discord_reacts.delete().where(discord_reacts.c.message_id == mid, discord_reacts.c.emoji == emoji,
                                                discord_reacts.c.burst == 0))
        if users:
            c.execute(discord_reacts.insert(), [{"message_id": mid, "emoji": emoji, "user_id": u, "channel_id": channel_id,
                                                 "bot": int(bool(b)), "burst": 0} for u, b in dict(users).items()])


def kv_get(key):
    with engine().connect() as c:
        r = c.execute(select(kv.c.value).where(kv.c.key == key)).first()
    return json.loads(r[0]) if r else None


def kv_put(key, value):
    _upsert(kv, {"key": key, "value": json.dumps(value), "updated_at": now_iso()}, ["key"])


def kv_del(key):
    with engine().begin() as c:
        c.execute(kv.delete().where(kv.c.key == key))



# --- saved pull responses -----------------------------------------------------------------------------------------
def pull_get(key, not_before):
    import gzip
    with engine().connect() as c:
        r = c.execute(select(pull_cache.c.data).where(pull_cache.c.key == key, pull_cache.c.at >= not_before)).first()
    return json.loads(gzip.decompress(r[0])) if r else None


def pull_put(key, value):
    import gzip
    _upsert(pull_cache, {"key": key, "at": datetime.now(timezone.utc).timestamp(),
                         "data": gzip.compress(json.dumps(value, ensure_ascii=False).encode(), 5)}, ["key"])


def pull_prune(before_ts):
    with engine().begin() as c:
        c.execute(pull_cache.delete().where(pull_cache.c.at < before_ts))


def save_creator_spaces(rows):
    eng = engine()
    with eng.begin() as c:
        c.execute(creator_spaces.delete())
        if rows:
            c.execute(creator_spaces.insert(), rows)


def mark_read(unit_id, last_id):
    _upsert(inbox_read, {"unit_id": unit_id, "last_id": last_id, "at": now_iso()}, ["unit_id"])
