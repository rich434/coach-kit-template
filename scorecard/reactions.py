"""Read-only-channel reactions for creator buy-in. Read-only: who reacted to each message posted in the window in every
Creator-server text channel that creators can see but can't post in (announcements, schedules, resources…). "Creators" =
the trial role, the shared creator role and each coach team role, each with @everyone; a channel counts when at least one of
them can see it and none of those that can see it can send. A member counts once per message, however many emoji they
used. Bots are left out.
"""
from urllib.parse import quote

from . import config
from .discord_api import snowflake_ts

_cache = {}
VIEW, SEND, ADMIN = 1 << 10, 1 << 11, 1 << 3
TRIAL_ROLE = config.TRIAL_ROLE.lower()


def _perms(base, everyone_id, role_ids, overwrites):
    """Discord's channel permission calculation for a member with these roles (no member overwrites)."""
    if base & ADMIN:
        return -1
    p = base
    ow = {o["id"]: o for o in overwrites or []}
    if everyone_id in ow:
        p = (p & ~int(ow[everyone_id]["deny"])) | int(ow[everyone_id]["allow"])
    deny = allow = 0
    for r in role_ids:
        if r in ow and r != everyone_id:
            deny |= int(ow[r]["deny"]); allow |= int(ow[r]["allow"])
    return (p & ~deny) | allow


def read_only_channels(d, guild):
    """[(channel id, name)] of text channels creators can see but not post in."""
    roles = d.roles(guild)
    by_name = {r["name"].lower(): r for r in roles}
    everyone = next(r for r in roles if r["id"] == str(guild))
    groups = [[by_name[n]] for n in [TRIAL_ROLE, config.SHARED_CREATOR_ROLE.lower()] + [config.team_role(c) for c in config.COACHES]
              if n and n in by_name]
    out = []
    for c in d.channels(guild):
        if c.get("type") not in (0, 5):
            continue
        seen = sent = False
        for g in groups:
            base = int(everyone["permissions"]) | sum(int(r["permissions"]) for r in g)
            p = _perms(base, everyone["id"], [r["id"] for r in g], c.get("permission_overwrites"))
            if p == -1 or (p & VIEW):
                seen = True
                sent |= p == -1 or bool(p & SEND)
        if seen and not sent:
            out.append((c["id"], c.get("name", "")))
    return out


STATS = {"saved": 0, "asked": 0}      # reaction lists taken from the live record / fetched from Discord


def emoji_key(emoji):
    return emoji["name"] if not emoji.get("id") else f"{emoji['name']}:{emoji['id']}"


def _fetch_users(d, cid, mid, key):
    """{user id: is a bot} of everyone who reacted with this emoji (normal reactions), or None if unreadable."""
    out, after = {}, None
    while True:
        st, page = d.get(f"/channels/{cid}/messages/{mid}/reactions/{quote(key)}?limit=100"
                         + (f"&after={after}" if after else ""))
        if st != 200:
            return None if after is None else out      # unreadable: don't save an empty list
        if not page:
            return out
        out.update({u["id"]: bool(u.get("bot")) for u in page})
        if len(page) < 100:
            return out
        after = page[-1]["id"]


def _scan(d, chans, lo, hi):
    """[(message ts, {reactor ids})] for messages posted in [lo, hi) with reactions.

    Who reacted comes from the live record. It's
    checked against Discord's own count for each emoji: when they agree nothing is fetched; when they don't (reactions
    from before live capture, or missed while it was down) the list is fetched once and the record corrected."""
    from . import db
    out = []
    for cid, _ in chans:
        msgs = [m for m in d.messages_since(cid, lo, fresh=True) or []      # fresh: reaction counts change
                if lo <= snowflake_ts(m["id"]) < hi and m.get("reactions")]
        try:
            saved = db.reacts_for([m["id"] for m in msgs]) if msgs else {}
        except Exception:
            saved = {}
        for m in msgs:
            who = set()
            for r in m["reactions"]:
                key = emoji_key(r["emoji"])
                normal = (r.get("count_details") or {}).get("normal", r.get("count"))
                rows = [(u, bot) for u, bot, burst in saved.get((m["id"], key), []) if not burst]
                if normal is not None and len(rows) == normal:
                    STATS["saved"] += 1
                else:
                    STATS["asked"] += 1
                    got = _fetch_users(d, cid, m["id"], key)
                    if got is not None:
                        rows = list(got.items())
                        try:
                            db.reacts_replace(cid, m["id"], key, rows)
                        except Exception:
                            pass
                who |= {u for u, bot in rows if not bot}
            out.append((snowflake_ts(m["id"]), who))
    return out


def announcement_reacts(d, guild, lo, hi, log=print):
    """{user id: messages posted in [lo, hi) in read-only channels that they reacted to}. lo/hi are epoch seconds.

    The scan is kept per server and reused by later calls in the same run (the coach pages and the QCL tracker ask for
    windows a day apart; scanning twice took 2 × 10 min, Nov 12). Only messages past the cached end are fetched again."""
    c = _cache.get(guild)
    if c and c["lo"] <= lo:
        if hi > c["hi"]:
            c["msgs"] += _scan(d, c["chans"], c["hi"], hi)
            c["hi"] = hi
        chans, msgs = c["chans"], [x for x in c["msgs"] if lo <= x[0] < hi]
    else:
        chans = read_only_channels(d, guild)
        msgs = _scan(d, chans, lo, hi)
        _cache[guild] = {"lo": lo, "hi": hi, "chans": chans, "msgs": list(msgs)}
    out = {}
    for _, who in msgs:
        for u in who:
            out[u] = out.get(u, 0) + 1
    log(f"  read-only channel reactions: {len(chans)} channels, {len(msgs)} messages with reactions, {len(out)} members reacted "
        f"({STATS['saved']} reaction lists from the live record, {STATS['asked']} fetched)")
    return out
