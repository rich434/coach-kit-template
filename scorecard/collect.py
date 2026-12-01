"""Pull everything the scorecard needs from Discord (creator server + optional staff server) into plain Python objects. Read-only."""
import re
import sys
from collections import defaultdict
from dataclasses import dataclass, field

from . import config
from .discord_api import Discord, iso_ts, snowflake_ts

TEXT, ANNOUNCEMENT, PUBLIC_THREAD, PRIVATE_THREAD, CATEGORY = 0, 5, 11, 12, 4
TEAM_CHANNEL_PREFIXES = config.TEAM_CHANNEL_PREFIXES


def norm(s):
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


@dataclass
class Msg:
    id: str
    ts: float
    author: str
    bot: bool
    content: str
    channel: str
    forwarded: str = ""            # text of a forwarded message, if any
    ref_channel: str = ""          # channel id of a forwarded/replied message
    ref_id: str = ""               # message id of a forwarded/replied message
    attachments: list = field(default_factory=list)

    @classmethod
    def from_api(cls, m, channel):
        snap = " ".join((s.get("message") or {}).get("content", "") for s in m.get("message_snapshots") or [])
        ref = m.get("message_reference") or {}
        return cls(id=m["id"], ts=snowflake_ts(m["id"]), author=m["author"]["id"], bot=bool(m["author"].get("bot")),
                   content=m.get("content") or "", channel=channel, forwarded=snap,
                   ref_channel=ref.get("channel_id", ""),
                   ref_id=ref.get("message_id", ""),
                   attachments=[{"url": a["url"], "type": a.get("content_type", ""), "name": a.get("filename", "")}
                                for a in m.get("attachments") or []])

    @property
    def text(self):
        return (self.content + (" [forwarded] " + self.forwarded if self.forwarded else "")).strip()


@dataclass
class Unit:
    """One creator's space: a private channel (post-trial) or a thread in #new-creators (trial)."""
    id: str
    kind: str                      # "channel" | "thread"
    name: str
    created: float
    open: bool                     # still a live creator space (creator still in server / thread not archived)
    creator_ids: set = field(default_factory=set)
    msgs: list = field(default_factory=list)


@dataclass
class Team:
    coach: dict
    coach_id: str = ""
    units: list = field(default_factory=list)
    announcements: str = ""        # channel id
    general: str = ""
    schedule: str = ""
    bts: str = ""
    team_msgs: list = field(default_factory=list)       # announcements + general + schedule channel messages
    schedule_msgs: list = field(default_factory=list)
    bts_msgs: list = field(default_factory=list)


class World:
    def __init__(self, since_ts, log=print, only=None):
        self.only = only
        self.d = Discord()
        self.since = since_ts
        self.log = log
        self.higgs = config.CREATOR_GUILD or self.d.guild_by_name(config.CREATOR_GUILD_NAME)
        self.bts_guild = config.STAFF_GUILD or (self.d.guild_by_name(config.STAFF_GUILD_NAME) if config.STAFF_GUILD_NAME else None)
        self.unreadable = []
        self._load_members()
        self._load_teams()
        self._load_updates()

    # --- members -------------------------------------------------------
    def _load_members(self):
        role_names = {r["id"]: r["name"] for r in self.d.roles(self.higgs)}
        self.members = {}
        for m in self.d.members(self.higgs):
            u = m["user"]
            self.members[u["id"]] = {
                "username": u.get("username", ""), "global": u.get("global_name") or "", "nick": m.get("nick") or "",
                "joined": iso_ts(m["joined_at"]) if m.get("joined_at") else None,
                "roles": {role_names.get(r, "").lower() for r in m.get("roles", [])}, "bot": bool(u.get("bot")),
            }
        self.log(f"  {len(self.members)} {config.CAMPAIGN_NAME} members")

    def is_staff(self, uid):
        m = self.members.get(uid)
        return bool(m) and (m["bot"] or bool(m["roles"] & config.STAFF_ROLES))

    def display(self, uid):
        m = self.members.get(uid)
        return (m["nick"] or m["global"] or m["username"]) if m else uid

    def team_of(self, uid):
        """Coach slug from the member's team role, if any."""
        m = self.members.get(uid)
        if not m:
            return None
        for c in config.COACHES:
            if config.team_role(c) in m["roles"]:
                return c["slug"]
        return None

    def _coach_user(self, coach):
        want_full, want_first = norm(coach["name"]), norm(coach["first"])
        best = None
        for uid, m in self.members.items():
            if "coach" not in m["roles"]:
                continue
            names = {norm(m["nick"]), norm(m["global"]), norm(m["username"])}
            if want_full in names or any(n.startswith(want_full) for n in names):
                return uid
            if any(n.startswith(want_first) for n in names if n):
                best = best or uid
        return best or ""

    # --- channels ------------------------------------------------------
    def _load_teams(self):
        chans = self.d.channels(self.higgs)
        by_id = {c["id"]: c for c in chans}
        cats = {c["id"]: c["name"] for c in chans if c["type"] == CATEGORY}
        active_threads = self.d.active_threads(self.higgs)
        bts_chans = self.d.channels(self.bts_guild) if self.bts_guild else []
        bts_cat = next((c["id"] for c in bts_chans if c["type"] == CATEGORY and c["name"] == config.STAFF_COACH_CATEGORY), None)
        self.teams = {}
        for coach in config.COACHES:
            if self.only and coach["slug"] != self.only:
                continue
            t = Team(coach=coach, coach_id=self._coach_user(coach))
            team_cats = {cid for cid, n in cats.items() if n in config.team_categories(coach)}
            if not team_cats:
                self.log(f"  ! no Discord category for {coach['name']}")
            slug = coach["slug"]
            for c in chans:
                if c.get("parent_id") not in team_cats or c["type"] not in (TEXT, ANNOUNCEMENT):
                    continue
                n = c["name"]
                if n.startswith("📢"):
                    t.announcements = c["id"]
                elif n.startswith("🗣") or n.startswith("👥"):
                    t.general = c["id"]
                elif n.startswith("📆"):
                    t.schedule = c["id"]
                elif n.startswith(TEAM_CHANNEL_PREFIXES) or config.NEW_CREATOR_PARENT in n:
                    continue
                else:
                    creators = {o["id"] for o in c.get("permission_overwrites", [])
                                if o["type"] == 1 and not self.is_staff(o["id"])}
                    still_here = {u for u in creators if u in self.members}
                    t.units.append(Unit(id=c["id"], kind="channel", name=n, created=snowflake_ts(c["id"]),
                                        open=bool(still_here) or not creators, creator_ids=creators))
            # trial threads: active + recently archived threads under #new-creators of this coach's categories
            parents = {c["id"] for c in chans if c.get("parent_id") in team_cats and config.NEW_CREATOR_PARENT in c["name"]}
            threads = [th for th in active_threads if th.get("parent_id") in parents]
            for p in parents:
                threads += self.d.archived_threads(p, self.since)
            seen = set()
            for th in threads:
                if th["id"] in seen:
                    continue
                seen.add(th["id"])
                meta = th.get("thread_metadata", {})
                created = iso_ts(meta["create_timestamp"]) if meta.get("create_timestamp") else snowflake_ts(th["id"])
                t.units.append(Unit(id=th["id"], kind="thread", name=th["name"], created=created,
                                    open=not meta.get("archived", False)))
            if bts_cat:
                t.bts = next((c["id"] for c in bts_chans if c.get("parent_id") == bts_cat and c["name"] == coach["bts"]), "")
            self.teams[slug] = t
        self._load_messages(by_id)

    def _read(self, channel_id, label, fresh=False):
        # announcement channels are always read in full, not from the saved copy: they get edited
        fresh = fresh or "announcement" in label
        msgs = self.d.messages_since(channel_id, self.since, fresh=fresh)
        if msgs is None:
            self.unreadable.append(label)
            return []
        return [Msg.from_api(m, channel_id) for m in msgs]

    def _load_messages(self, by_id):
        total = sum(len(t.units) for t in self.teams.values())
        done = 0
        for slug, t in self.teams.items():
            for u in t.units:
                done += 1
                print(f"\r  reading creator spaces {done}/{total}", end="", file=sys.stderr, flush=True)
                # skip the fetch when the channel has had no message since the window start
                last = (by_id.get(u.id) or {}).get("last_message_id")
                if u.kind == "channel" and last and snowflake_ts(last) < self.since:
                    continue
                u.msgs = self._read(u.id, f"#{u.name}")
                if u.kind == "thread":
                    u.creator_ids |= {m.author for m in u.msgs if not self.is_staff(m.author) and not m.bot}
            for cid in (t.announcements, t.general, t.schedule):
                if cid:
                    t.team_msgs += self._read(cid, cid, fresh=cid == t.announcements)
            if t.schedule:
                # schedules: the last 40 posts regardless of window, so last week's schedule is always available
                raw = self.d.last_messages(t.schedule, 40) or []
                t.schedule_msgs = [Msg.from_api(m, t.schedule) for m in raw]
            if t.bts:
                t.bts_msgs = self._read(t.bts, f"BTS #{t.coach['bts']}")
        print(file=sys.stderr)

    # --- update channels and campaign announcements --------------------
    def _load_updates(self):
        chans = self.d.channels(self.higgs)
        self.update_channels = {c["id"]: c["name"] for c in chans if c["name"] in config.UPDATE_CHANNELS}
        self.updates = []
        for cid in self.update_channels:
            self.updates += [m for m in self._read(cid, cid, fresh=True) if m.text or m.attachments]   # announcement-like
        # community channels (creators talking to each other): {channel name: [msgs]}
        self.community = {}
        for c in chans:
            if c["name"] in config.COMMUNITY_CHANNELS and c["type"] in (TEXT, ANNOUNCEMENT):
                self.community[c["name"]] = self.community.get(c["name"], []) + self._read(c["id"], c["name"])
        self.campaign_announcements = []
        self.announcement_where = {}     # channel id → "<campaign> server #…" / "staff server #…"
        for c in chans:
            if c["name"] in config.CAMPAIGN_ANNOUNCEMENT_CHANNELS:
                self.campaign_announcements += self._read(c["id"], c["name"])
                self.announcement_where[c["id"]] = f"{config.CAMPAIGN_NAME} server #{c['name']}"
        for c in (self.d.channels(self.bts_guild) if self.bts_guild else []):
            if c["name"] in config.CAMPAIGN_ANNOUNCEMENT_CHANNELS or c["name"] in config.STAFF_ANNOUNCEMENT_CHANNELS:
                self.campaign_announcements += self._read(c["id"], "staff " + c["name"])
                self.announcement_where[c["id"]] = f"staff server #{c['name']}"
        self.campaign_announcements.sort(key=lambda m: m.ts)
