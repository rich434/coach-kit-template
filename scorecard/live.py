"""Live Discord capture: save messages, edits, deletes and reactions the moment they happen, so
the scans don't have to re-read Discord and nothing is lost between scans.

Read-only: this never posts, edits or deletes anything on Discord. It runs as a second gateway connection inside the
always-on listener (voice_logger.py), in its own thread, so a failure here can't touch call tracking.

  message posted    → saved in discord_msgs exactly as Discord sent it (same shape the scans read)
  message edited    → the saved copy is updated; the version before the edit is kept in discord_msg_log
  message deleted   → the saved copy is kept and flagged "_deleted" (scans leave it out, like Discord does);
                      its full text is kept in discord_msg_log
  reaction added / removed → discord_reacts (who, which emoji, bot or not)

Only the servers the scorecard reads (creator server and staff server), and only messages in channels and threads the scans already
read and save (discord_chan): nothing else in those servers is stored. A brand-new thread is picked up by the next scan
(which reads it in full) and captured live from then on. Reactions are saved for every channel in those servers (ids
and emoji only), because the channels they're counted in are read fresh by the scans. Events arrive one at a time through a queue, so an edit can
never be saved before the message it edits. If the connection drops and Discord can't replay what was missed, nothing
breaks: each scan compares every channel's newest message with what is saved and fetches the difference
(discord_api.messages_since), and compares each reaction count with the saved list (reactions.py).
"""
import asyncio
import json
import threading
import time

import discord

from . import config, db

HEARTBEAT_SECONDS = 30
STATS = {"msgs": 0, "edits": 0, "deletes": 0, "reacts": 0, "errors": 0}


def emoji_key(e):
    return e.get("name") or "" if not e.get("id") else f"{e.get('name')}:{e['id']}"


KNOWN = {"at": 0.0, "ids": set()}      # channels / threads the scans save, refreshed every few minutes
KNOWN_SECONDS = 300


def known(channel_id):
    if time.time() - KNOWN["at"] > KNOWN_SECONDS:
        from sqlalchemy import select
        with db.engine().connect() as c:
            KNOWN["ids"] = {r[0] for r in c.execute(select(db.discord_chan.c.channel_id))}
        KNOWN["at"] = time.time()
    return channel_id in KNOWN["ids"]


def handle(t, d, guilds):
    """Apply one gateway event to the database. guilds: ids of the servers to keep (empty = keep all)."""
    if guilds and d.get("guild_id") not in guilds:
        return
    if t.startswith("MESSAGE_") and "REACTION" not in t and not known(d.get("channel_id")):
        return
    if t == "MESSAGE_CREATE":
        d.pop("member", None)                      # the author's server profile: not needed, and it's large
        db.live_msg_put(d["channel_id"], d)
        STATS["msgs"] += 1
    elif t == "MESSAGE_UPDATE":
        old = db.live_msg_get(d["channel_id"], d["id"])
        d.pop("member", None)
        if old is None:
            if d.get("author"):                    # a full message we never saved (posted while capture was down)
                db.live_msg_put(d["channel_id"], d)
            return
        new = {**old, **d}
        changed = "content" in d and d.get("content") != old.get("content")
        db.live_msg_put(d["channel_id"], new, "edit" if changed else None, old)
        STATS["edits"] += int(changed)
    elif t in ("MESSAGE_DELETE", "MESSAGE_DELETE_BULK"):
        for mid in ([d["id"]] if t == "MESSAGE_DELETE" else d.get("ids", [])):
            old = db.live_msg_get(d["channel_id"], mid)
            if old is not None and not old.get("_deleted"):
                db.live_msg_put(d["channel_id"], {**old, "_deleted": time.time()}, "delete", old)
                STATS["deletes"] += 1
    elif t == "MESSAGE_REACTION_ADD":
        bot = ((d.get("member") or {}).get("user") or {}).get("bot", False)
        db.react_add(d["channel_id"], d["message_id"], emoji_key(d["emoji"]), d["user_id"], bot, d.get("burst"))
        STATS["reacts"] += 1
    elif t == "MESSAGE_REACTION_REMOVE":
        db.react_remove(d["message_id"], emoji_key(d["emoji"]), d["user_id"])
    elif t == "MESSAGE_REACTION_REMOVE_ALL":
        db.react_remove(d["message_id"])
    elif t == "MESSAGE_REACTION_REMOVE_EMOJI":
        db.react_remove(d["message_id"], emoji_key(d["emoji"]))


EVENTS = {"MESSAGE_CREATE", "MESSAGE_UPDATE", "MESSAGE_DELETE", "MESSAGE_DELETE_BULK", "MESSAGE_REACTION_ADD",
          "MESSAGE_REACTION_REMOVE", "MESSAGE_REACTION_REMOVE_ALL", "MESSAGE_REACTION_REMOVE_EMOJI"}


class LiveCapture(discord.Client):
    def __init__(self, log=print):
        intents = discord.Intents.none()
        intents.guilds = True
        intents.guild_messages = True
        intents.message_content = True
        intents.guild_reactions = True
        # raw gateway events: messages are saved exactly as Discord sends them; no message cache needed
        super().__init__(intents=intents, enable_debug_events=True, max_messages=None)
        self.log = log
        self.queue = None
        self.keep = set()

    async def setup_hook(self):
        self.queue = asyncio.Queue()
        asyncio.create_task(self.worker())
        asyncio.create_task(self.heartbeat())

    async def on_ready(self):
        names = {config.CREATOR_GUILD_NAME, config.STAFF_GUILD_NAME} - {""}
        ids = {config.CREATOR_GUILD, config.STAFF_GUILD} - {"", None}
        self.keep = {str(g.id) for g in self.guilds if str(g.id) in ids or g.name in names}
        # a fresh connection (not a resume): events may have been missed since the last one. The scans use this
        # time to re-check each channel once (discord_api.messages_since).
        await asyncio.to_thread(db.kv_put, "live_since", {"at": time.time()})
        self.log(f"Live capture ready: saving messages, edits, deletes and reactions from {len(self.keep)} server(s)")

    async def on_socket_raw_receive(self, msg):
        # cheap filter before parsing: only the event types we keep
        if '"t":"MESSAGE_' not in msg[:200] and '"t":"MESSAGE_' not in msg[-200:]:
            return
        try:
            p = json.loads(msg)
        except Exception:
            return
        if p.get("op") == 0 and p.get("t") in EVENTS:
            self.queue.put_nowait((p["t"], p["d"]))

    async def worker(self):
        while True:
            t, d = await self.queue.get()
            try:
                await asyncio.to_thread(handle, t, d, self.keep)
            except Exception as e:
                STATS["errors"] += 1
                if STATS["errors"] <= 20 or STATS["errors"] % 100 == 0:
                    self.log(f"! live capture couldn't save a {t}: {e}")

    async def heartbeat(self):
        while True:
            try:
                await asyncio.to_thread(db.kv_put, "live_heartbeat", {"at": time.time(), **STATS})
            except Exception:
                pass
            await asyncio.sleep(HEARTBEAT_SECONDS)


def start_in_thread(token, log=print):
    """Run the capture in its own thread and event loop. It reconnects by itself; if it can't start (for example the
    message-content permission is switched off), it logs why and retries later. Never raises into the caller."""
    def run():
        wait = 60
        while True:
            try:
                asyncio.run(LiveCapture(log).start(token))
            except discord.PrivilegedIntentsRequired:
                log("! live capture is off: the bot's Message Content permission is switched off in the Discord "
                    "developer portal. Scans fall back to reading Discord themselves.")
                wait = 3600
            except Exception as e:
                log(f"! live capture stopped ({type(e).__name__}: {e}); restarting in {wait // 60} min")
            time.sleep(wait)
            wait = min(wait * 2, 3600)
    th = threading.Thread(target=run, name="live-capture", daemon=True)
    th.start()
    return th
