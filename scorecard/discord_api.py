"""Read-only Discord REST client for RichBot. Never posts, edits or deletes anything."""
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

API = "https://discord.com/api/v10"
# Saved messages: when on, messages_since serves what's saved in the database and asks Discord only for
# messages after the newest saved one. Only the daily job turns it on (run_daily.py). Edits and deletions after a message
# was saved aren't picked up; reaction counts aren't either, so reactions.py reads its channels fresh.
STORE = False
STORE_STATS = {"saved": 0, "fetched": 0, "skipped": 0, "checked": 0}
_STATE = None        # {channel_id: [covered_from, last_id, newest saved ts, last asked Discord]}, loaded once per run
_LIVE_SINCE = 0      # when live capture's current unbroken stretch began (None = live capture has never run)

# Saved responses. REUSE_FROM = a time: any
# GET saved at or after it is served from the database instead of asking Discord. None = always ask. Every answer of
# a daily run is saved as it arrives (SAVE_PULLS). OFFLINE = re-score: channels already saved aren't checked at all.
REUSE_FROM = None
SAVE_PULLS = False
OFFLINE = False
PULL_STATS = {"reused": 0, "asked": 0}


def _state():
    global _STATE, _LIVE_SINCE
    if _STATE is None:
        from . import db
        _STATE = db.dstore_state()
        _LIVE_SINCE = (db.kv_get("live_since") or {}).get("at")
    return _STATE
DISCORD_EPOCH_MS = 1420070400000


class DiscordError(RuntimeError):
    pass


def snowflake_ts(sf):
    """Unix seconds encoded in a Discord id."""
    return ((int(sf) >> 22) + DISCORD_EPOCH_MS) / 1000


def ts_snowflake(ts):
    # times before 2015 (e.g. 0 = "from the start") map to 0: a negative id is rejected by Discord with HTTP 400
    return str(max(0, int(ts * 1000 - DISCORD_EPOCH_MS)) << 22)


def iso_ts(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


def redact(text):
    """Hide the bot token in anything that gets logged (error messages can echo request headers)."""
    tok = (os.environ.get("DISCORD_TOKEN") or "").strip()
    text = str(text)
    return text.replace(tok, "[token hidden]") if len(tok) > 20 else text


class Discord:
    def __init__(self, token=None):
        # .strip(): a pasted token often ends in a newline, which makes every request fail (Nov 10, 2026)
        self.token = (token or os.environ["DISCORD_TOKEN"]).strip()
        self.calls = 0
        self.last_ids = {}       # channel / thread id → its newest message id, from the channel and thread lists

    def get(self, path, allow=(200,)):
        """GET with rate-limit handling. Returns (status, json). Only GET exists on purpose. With SAVE_PULLS the answer
        is saved; with REUSE_FROM a saved answer newer than that is returned without asking Discord."""
        if not (SAVE_PULLS or REUSE_FROM is not None):
            return self._get(path)
        import hashlib
        from . import db
        key = hashlib.sha256(("discord " + path).encode()).hexdigest()
        if REUSE_FROM is not None:
            try:
                hit = db.pull_get(key, REUSE_FROM)
            except Exception:
                hit = None
            if hit is not None:
                PULL_STATS["reused"] += 1
                return hit[0], hit[1]
        out = self._get(path)
        PULL_STATS["asked"] += 1
        if SAVE_PULLS:
            try:
                db.pull_put(key, [out[0], out[1]])
            except Exception:
                pass
        return out

    def _get(self, path):
        for attempt in range(8):
            req = urllib.request.Request(API + path, headers={
                "Authorization": f"Bot {self.token}",
                "User-Agent": "DiscordBot (coach-scorecard, 1.0)",
            })
            self.calls += 1
            try:
                with urllib.request.urlopen(req, timeout=30) as r:
                    remaining = r.headers.get("X-RateLimit-Remaining")
                    reset_after = r.headers.get("X-RateLimit-Reset-After")
                    body = json.load(r)
                    if remaining == "0" and reset_after:
                        time.sleep(float(reset_after))
                    return r.status, body
            except urllib.error.HTTPError as e:
                if e.code == 429:
                    try:
                        wait = float(json.load(e).get("retry_after", 1))
                    except Exception:
                        wait = 2
                    time.sleep(wait + 0.2)
                    continue
                if e.code in (500, 502, 503, 504):
                    time.sleep(2 * (attempt + 1))
                    continue
                if e.code in (403, 404):
                    return e.code, None
                raise DiscordError(f"GET {path}: HTTP {e.code}")
            except (urllib.error.URLError, TimeoutError):
                time.sleep(2 * (attempt + 1))
        raise DiscordError(f"GET {path}: gave up after retries")

    # --- helpers -------------------------------------------------------
    def guild_by_name(self, name):
        _, guilds = self.get("/users/@me/guilds")
        for g in guilds or []:
            if g["name"] == name:
                return g["id"]
        raise DiscordError(f"RichBot is not in a server named {name!r}")

    def _note(self, items):
        for c in items:
            if c.get("last_message_id"):
                self.last_ids[c["id"]] = c["last_message_id"]
        return items

    def channels(self, guild):
        return self._note(self.get(f"/guilds/{guild}/channels")[1] or [])

    def roles(self, guild):
        return self.get(f"/guilds/{guild}/roles")[1] or []

    def members(self, guild):
        out, after = [], "0"
        while True:
            _, page = self.get(f"/guilds/{guild}/members?limit=1000&after={after}")
            page = page or []
            out += page
            if len(page) < 1000:
                return out
            after = page[-1]["user"]["id"]

    def active_threads(self, guild):
        return self._note((self.get(f"/guilds/{guild}/threads/active")[1] or {}).get("threads", []))

    def archived_threads(self, channel_id, since_ts):
        """Public archived threads of a channel, newest first, until archived before since_ts."""
        out, before = [], None
        while True:
            q = f"/channels/{channel_id}/threads/archived/public?limit=100" + (f"&before={urllib.parse.quote(before)}" if before else "")
            status, body = self.get(q)
            if status != 200 or not body:
                return out
            threads = self._note(body.get("threads", []))
            for t in threads:
                at = iso_ts(t["thread_metadata"]["archive_timestamp"])
                if at >= since_ts:
                    out.append(t)
            if not body.get("has_more") or not threads:
                return out
            last = threads[-1]["thread_metadata"]["archive_timestamp"]
            if iso_ts(last) < since_ts:
                return out
            before = last

    def messages_since(self, channel_id, since_ts, fresh=False):
        """All messages in a channel/thread at or after since_ts, oldest first. None if unreadable.
        With STORE on (and not fresh): saved messages plus only the new ones from Discord."""
        if not STORE or fresh:
            return self._fetch_since(channel_id, since_ts)
        from . import db
        st = _state().get(channel_id)
        if st and st[0] is not None and st[0] <= since_ts:
            covered, last, newest, asked = st
            # Nothing to fetch when the channel's newest message (from the channel / thread list) is already saved:
            # live capture saved it, or nothing was posted since the last scan. Not trusted if live capture restarted
            # since Discord was last asked about this channel: messages posted while it was down could be missing
            # in the middle, so everything after the last full check is fetched once.
            hint = self.last_ids.get(channel_id)
            unbroken = _LIVE_SINCE is None or asked >= _LIVE_SINCE - 60
            if OFFLINE or (hint and unbroken and snowflake_ts(hint) <= newest + 0.001):
                new = []
                STORE_STATS["skipped"] += 1
            else:
                STORE_STATS["checked"] += 1
                new = self._fetch_after(channel_id, last) if last else self._fetch_since(channel_id, covered)
                if new is None:
                    return None
                db.dstore_put(channel_id, new, covered, new[-1]["id"] if new else last)     # also notes "asked now"
                st[3] = time.time()
                if new:
                    st[1], st[2] = new[-1]["id"], max(newest, snowflake_ts(new[-1]["id"]))
            old = db.dstore_msgs(channel_id, since_ts)
            ids = {m["id"] for m in old}
            extra = [m for m in new if m["id"] not in ids and snowflake_ts(m["id"]) >= since_ts]
            STORE_STATS["saved"] += len(old)
            STORE_STATS["fetched"] += len(extra)
            return old + extra
        out = self._fetch_since(channel_id, since_ts)
        if out is not None:
            STORE_STATS["fetched"] += len(out)
            last = out[-1]["id"] if out else (st[1] if st else None)
            db.dstore_put(channel_id, out, since_ts, last, replace=True)
            _state()[channel_id] = [since_ts, last, snowflake_ts(last) if last else 0.0, time.time()]
        return out

    def _fetch_after(self, channel_id, after_id):
        """Messages after a message id, oldest first. None if unreadable."""
        return self._fetch_since(channel_id, None, after_id)

    def _fetch_since(self, channel_id, since_ts, after_id=None):
        out, after = [], after_id or ts_snowflake(since_ts)
        while True:
            status, page = self.get(f"/channels/{channel_id}/messages?limit=100&after={after}")
            if status != 200:
                return None if not out else out
            page = page or []
            if not page:
                break
            page.sort(key=lambda m: int(m["id"]))
            out += page
            after = page[-1]["id"]
            if len(page) < 100:
                break
        return out

    def last_messages(self, channel_id, limit=50):
        status, page = self.get(f"/channels/{channel_id}/messages?limit={limit}")
        return sorted(page or [], key=lambda m: int(m["id"])) if status == 200 else None
