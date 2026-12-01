"""Shared voice-log math for office hours.

A creator counts toward a coach's office hours only for the time they were in the *same channel at the same time* as
the coach. Time in a channel after the coach left (or before they arrived) doesn't count. The channels shown for a
slot are the ones the coach spent at least a minute in, so passing through a channel on the way in isn't listed.
"""
from datetime import datetime

SHOWN_MIN_SECONDS = 60      # a channel the coach was in for less than this isn't listed


def secs(r, lo, hi, now):
    """Seconds of voice row r inside [lo, hi] (row still open → counted up to now)."""
    a = max(datetime.fromisoformat(r["joined_at"]).timestamp(), lo)
    b = min(datetime.fromisoformat(r["left_at"]).timestamp() if r["left_at"] else now, hi)
    return max(0.0, b - a)


def coach_spans(rows, coach_id, lo, hi, now):
    """The coach's stretches in voice during [lo, hi]: [(channel_id, channel_name, start, end)]."""
    out = []
    for r in rows:
        if r["user_id"] != coach_id:
            continue
        a = max(datetime.fromisoformat(r["joined_at"]).timestamp(), lo)
        b = min(datetime.fromisoformat(r["left_at"]).timestamp() if r["left_at"] else now, hi)
        if b > a:
            out.append((r["channel_id"], r["channel_name"], a, b))
    return out


def with_coach(r, spans, now):
    """Seconds of row r spent in the same channel as the coach while the coach was there."""
    ra = datetime.fromisoformat(r["joined_at"]).timestamp()
    rb = datetime.fromisoformat(r["left_at"]).timestamp() if r["left_at"] else now
    return sum(max(0.0, min(rb, b) - max(ra, a)) for ch, _, a, b in spans if ch == r["channel_id"])


def per_user_with_coach(rows, spans, now):
    """{user_id: seconds with the coach} for the given (non-coach) rows."""
    out = {}
    for r in rows:
        s = with_coach(r, spans, now)
        if s > 0:
            out[r["user_id"]] = out.get(r["user_id"], 0) + s
    return out


def shown_channels(spans):
    """Channel names the coach spent at least a minute in, most time first."""
    tot = {}
    for _, name, a, b in spans:
        tot[name] = tot.get(name, 0) + (b - a)
    return [n for n, s in sorted(tot.items(), key=lambda x: -x[1]) if s >= SHOWN_MIN_SECONDS]


def host_end(rows, hosts, lo, hi, now, channels=None, gap=180, cap=3600):
    """When the call ended = when the last host left.
    Returns (end ts, host still on). hi is the scheduled end. The hosts' voice time from the call (in `channels` if
    given), chained through channel moves and rejoins within `gap` seconds; a stretch that only starts after hi is a
    different call. Never before hi (attendance only counts while the host is there, and a quick rejoin isn't cut
    off), never more than `cap` seconds after it (a host left idle in voice). No host on the call: hi, as before."""
    hosts = {str(h) for h in hosts}
    chans = {str(c) for c in channels} if channels is not None else None
    ts = lambda s: datetime.fromisoformat(s).timestamp() if isinstance(s, str) else s.timestamp()
    mine = [r for r in rows if str(r["user_id"]) in hosts and (chans is None or str(r["channel_id"]) in chans)]
    end, still = None, False
    for r in sorted(mine, key=lambda r: ts(r["joined_at"])):
        a, b = ts(r["joined_at"]), ts(r["left_at"]) if r["left_at"] else now
        if b <= lo:
            continue
        if a < hi or (end is not None and a <= end + gap):
            end = b if end is None else max(end, b)
            still = still or r["left_at"] is None
        elif a > hi:
            break
    if end is None:
        return hi, False
    if end >= hi + cap:
        return hi + cap, False
    return max(hi, end), still
