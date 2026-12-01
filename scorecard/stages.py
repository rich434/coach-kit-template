"""Stage channels.

all_stage(channel ids) is True when every channel a call used is a Discord stage channel (type 13). Recaps then leave
the camera column out. Channel types are read once per process (read-only GET /channels/{id}) and cached; if a lookup
fails the channel is treated as a normal voice channel, so the camera column stays as before.
"""
from .discord_api import Discord

STAGE = 13
_types = {}
_d = None


def channel_type(cid):
    global _d
    cid = str(cid)
    if cid not in _types:
        try:
            _d = _d or Discord()
            st, ch = _d.get(f"/channels/{cid}")
            _types[cid] = (ch or {}).get("type") if st == 200 else None
        except Exception:
            return None                  # not cached: try again next time
    return _types[cid]


def all_stage(channel_ids):
    ids = [c for c in channel_ids if c]
    return bool(ids) and all(channel_type(c) == STAGE for c in ids)


def mostly_stage(windows):
    """True when at least half the call time in [(channel_id, start, end)] was in stage channels."""
    stage = total = 0.0
    for cid, a, b in windows:
        if not cid:
            continue
        sec = max(0.0, b - a)
        total += sec
        if channel_type(cid) == STAGE:
            stage += sec
    return total > 0 and stage >= total / 2
