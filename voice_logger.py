"""Voice listener: logs who is in which voice/stage channel on the campaign's creator server, 24/7, and posts
post-call recaps to each coach's automations channel in the staff server (scorecard/notify.py).

It never joins a call and never changes anything on Discord. The recaps are the only thing it sends; each @-mentions
that coach only. NOTIFY_MODE=dry (default) logs what it would send; live posts; off disables.
With LIVE_CAPTURE on (default) a second read-only connection saves messages and reactions as they happen.

Run:  python voice_logger.py            (always-on service)
      python voice_logger.py --status   (who is in voice now according to the database)
"""
import asyncio
import os
import sys
import time
from datetime import datetime, timedelta, timezone

import discord

from scorecard import config, db, embed_cards, embeds, notify
from scorecard.discord_api import Discord, redact

HEARTBEAT_SECONDS = 60
NOTIFY_SECONDS = 120
ROSTER_REFRESH = timedelta(hours=1)
NOTIFY_MODE = os.environ.get("NOTIFY_MODE", "dry").lower()     # dry | live | off
LIVE_CAPTURE = os.environ.get("LIVE_CAPTURE", "on").lower() != "off"    # save messages / reactions as they happen
# A heartbeat older than this means the listener was down; sessions left open are closed at that heartbeat.
STALE_AFTER = timedelta(seconds=3 * HEARTBEAT_SECONDS)
COACH_ROLES = [config.team_role(c) for c in config.COACHES]
automations_name = config.automations_name


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def log(msg):
    print(f"{datetime.now(config.ET):%Y-%m-%d %H:%M:%S} ET  {redact(msg)}", flush=True)


def team_role(member):
    """The member's coach-team role, else the trial role, else None."""
    names = [r.name.lower() for r in member.roles]
    for want in COACH_ROLES:
        if want in names:
            return want
    trial = config.TRIAL_ROLE.lower()
    return trial if trial and trial in names else None


def is_target(guild):
    if config.CREATOR_GUILD:
        return str(guild.id) == config.CREATOR_GUILD
    return guild.name == config.CREATOR_GUILD_NAME


def is_stage(ch):
    """Camera is tracked in voice channels only, never on a stage."""
    return isinstance(ch, discord.StageChannel)


class VoiceLogger(discord.Client):
    def __init__(self):
        intents = discord.Intents.none()
        intents.guilds = True          # channel names, the server itself
        intents.voice_states = True    # joins / leaves / switches, plus who is in voice at connect
        super().__init__(intents=intents)
        self.heartbeat_task = None
        self.notify_task = None
        self.startup_beat = None
        self.roster, self.roster_at = None, None
    async def db(self, fn, *args):
        return await asyncio.to_thread(fn, *args)

    async def setup_hook(self):
        # Read the previous run's last heartbeat before this run starts overwriting it.
        self.startup_beat = await self.db(db.heartbeat_get)
        self.heartbeat_task = asyncio.create_task(self.heartbeat())
        if NOTIFY_MODE != "off" and (config.STAFF_GUILD or config.STAFF_GUILD_NAME):   # recaps need a staff server
            self.notify_task = asyncio.create_task(self.notifier())

    async def heartbeat(self):
        while True:
            try:
                await self.db(db.heartbeat_put, now_iso())
            except Exception as e:
                log(f"! heartbeat write failed: {e}")
            await asyncio.sleep(HEARTBEAT_SECONDS)

    # --- post-call recaps ------------------------------------------------------------------------------------------
    def load_roster(self):
        d = Discord()
        gid = config.CREATOR_GUILD or d.guild_by_name(config.CREATOR_GUILD_NAME)
        return notify.Roster(d.members(gid), {r["id"]: r["name"] for r in d.roles(gid)})

    def bts_channel(self, coach):
        g = next((g for g in self.guilds if (str(g.id) == config.STAFF_GUILD if config.STAFF_GUILD
                                             else g.name == config.STAFF_GUILD_NAME)), None)
        if g is None:
            return None
        # exact name or with the coach's emoji in front
        return next((c for c in g.text_channels if c.name in (automations_name(coach),
                                                               f"{coach['emoji']}-{automations_name(coach)}")
                     and (not config.AUTOMATIONS_CATEGORY_ID or str(c.category_id) == config.AUTOMATIONS_CATEGORY_ID)), None)

    async def notifier(self):
        await self.wait_until_ready()
        log(f"Post-call recaps: {NOTIFY_MODE} mode")
        while True:
            try:
                await self.notify_once()
            except Exception as e:
                log(f"! recap check failed: {e}")
            await asyncio.sleep(NOTIFY_SECONDS)

    async def notify_once(self):
        now = datetime.now(timezone.utc)
        if self.roster is None or now - self.roster_at > ROSTER_REFRESH:
            self.roster, self.roster_at = await self.db(self.load_roster), now
        due = await self.db(notify.build, self.roster, now.timestamp())
        coaches = {c["slug"]: c for c in config.COACHES}
        for key, slug, kind, end, text in due:
            ended = datetime.fromtimestamp(end, timezone.utc).isoformat(timespec="seconds")
            ch = self.bts_channel(coaches[slug])
            # Ping the coach first: "<@id>" on its own line, only that user is allowed to be pinged.
            cid = self.roster.coach_id(coaches[slug])
            # the follow-up "other teams" message comes right after the recap, so it doesn't ping again
            parts = notify.split_message(f"<@{cid}>\n{text}" if cid and not key.endswith(":others") else text)
            pings = discord.AllowedMentions(everyone=False, roles=False,
                                            users=[discord.Object(int(cid))] if cid else False)
            if NOTIFY_MODE != "live":
                log(f"[dry run] would post to #{automations_name(coaches[slug])} ({len(parts)} message(s)):\n{text}")
                await self.db(notify.record, key, slug, kind, ended, "dry", text)
                continue
            if ch is None:
                log(f"! no staff channel #{automations_name(coaches[slug])} found; recap not sent ({key})")
                await self.db(notify.record, key, slug, kind, ended, "failed", text)
                continue
            try:
                # Card layout: ping on the message, recap in an embed.
                # Falls back to plain text if the recap is too long for one embed.
                # Other teams + staff are in the same card since Nov 12; a long recap continues in a second card.
                parts = embed_cards.cards(text, color=embeds.color_for(kind, text),
                                          footer=embeds.RECAP_FOOTER if kind == "oh" else None)
                for i, card in enumerate(parts):
                    await ch.send(f"<@{cid}>" if cid and i == 0 else None,
                                  embed=discord.Embed.from_dict(card), allowed_mentions=pings)
                await self.db(notify.record, key, slug, kind, ended, "sent", text)
                log(f"Posted {kind} recap to #{ch.name} ({len(parts)} message(s))")
            except Exception as e:
                log(f"! couldn't post to #{ch.name}: {e}")
                await self.db(notify.record, key, slug, kind, ended, "failed", text)

    async def on_ready(self):
        """Runs at start and after every full reconnect (events may have been missed): sync the DB to who is in voice."""
        guild = next((g for g in self.guilds if is_target(g)), None)
        if guild is None:
            log(f"! The bot is not in {config.CREATOR_GUILD_NAME!r}; nothing to log")
            return
        # First ready: the previous process's last heartbeat. Later readys (reconnects within this process): the
        # heartbeat is live, so sessions that ended during the short gap are closed now.
        last_beat, self.startup_beat = self.startup_beat, None
        now = datetime.now(timezone.utc)
        beat = datetime.fromisoformat(last_beat) if last_beat else None
        # If the listener was down, anyone who left meanwhile is closed at the last heartbeat, not at "now".
        close_at = last_beat if beat and now - beat > STALE_AFTER else now_iso()

        in_voice = {}  # user_id -> (member, channel)
        for ch in guild.voice_channels + guild.stage_channels:
            for m in ch.members:
                if not m.bot:
                    in_voice[str(m.id)] = (m, ch)

        open_rows = await self.db(db.voice_open_rows)
        kept, closed = set(), 0
        for r in open_rows:
            cur = in_voice.get(r["user_id"])
            if cur and str(cur[1].id) == r["channel_id"] and r["user_id"] not in kept:
                kept.add(r["user_id"])          # still in the same channel: the session simply continues
            else:
                await self.db(db.voice_close_row, r["id"], close_at)
                closed += 1
        opened = 0
        for uid, (m, ch) in in_voice.items():
            if uid not in kept:
                await self.db(db.voice_open, uid, str(ch.id), ch.name, team_role(m), now_iso())
                opened += 1
        # cameras: close every open stretch, then reopen for whoever has their camera on right now
        await self.db(db.camera_close_all, close_at)
        for uid, (m, ch) in in_voice.items():
            if m.voice and m.voice.self_video and not is_stage(ch):
                await self.db(db.camera_open, uid, str(ch.id), now_iso())
        await self.db(db.heartbeat_put, now_iso())
        log(f"Ready on {guild.name}: {len(guild.voice_channels)} voice + {len(guild.stage_channels)} stage channels, "
            f"{len(in_voice)} in voice now (continued {len(kept)}, opened {opened}, closed {closed})")

    async def on_voice_state_update(self, member, before, after):
        if member.bot:
            return
        if not is_target(member.guild):
            return
        at = now_iso()
        uid = str(member.id)
        # camera on/off
        was_on = before.channel is not None and before.self_video and not is_stage(before.channel)
        is_on = after.channel is not None and after.self_video and not is_stage(after.channel)
        moved = before.channel != after.channel
        if was_on and (not is_on or moved):
            await self.db(db.camera_close, uid, at, str(before.channel.id))
        if is_on and (not was_on or moved):
            await self.db(db.camera_open, uid, str(after.channel.id), at)
        if not moved:
            return                              # mute / deafen / stream changes: not tracked
        await self.db(db.voice_close, uid, at)
        if after.channel is not None:
            await self.db(db.voice_open, uid, str(after.channel.id), after.channel.name, team_role(member), at)
        log(f"{member.display_name} ({team_role(member) or 'no team'}): "
            f"{before.channel.name if before.channel else '—'} → {after.channel.name if after.channel else 'left'}")


def status():
    rows = db.voice_open_rows()
    beat = db.heartbeat_get()
    print(f"Last heartbeat: {beat or 'never'}")
    if not rows:
        print("Nobody in voice (per the database).")
    for r in sorted(rows, key=lambda r: r["channel_name"] or ""):
        print(f"  {r['channel_name']}: user {r['user_id']} ({r['team_role'] or 'no team'}) since {r['joined_at']}")


def main():
    if "--status" in sys.argv:
        status()
        return
    token = (os.environ.get("DISCORD_TOKEN") or "").strip()
    if not token:
        sys.exit("DISCORD_TOKEN is not set")
    db.engine()  # creates voice_sessions / voice_heartbeat if missing
    log("Starting voice listener (read-only)")
    if LIVE_CAPTURE:
        # second connection, own thread: saves messages, edits, deletes and reactions as they happen (scorecard/live.py)
        try:
            from scorecard import live
            live.start_in_thread(token, log)
        except Exception as e:
            log(f"! live capture didn't start: {e}")
    # If Discord/Cloudflare blocks the IP (HTTP 429, error 1015), wait instead of exiting: Railway restarts a crashed
    # process at once, and every restart hits Discord again and keeps the block in place (Nov 11, 2026).
    wait = 15 * 60
    while True:
        try:
            VoiceLogger().run(token)   # discord.py's own warnings/errors go to stderr (Railway logs)
            return
        except discord.HTTPException as e:
            if e.status != 429:
                raise
            log(f"! Discord rate-limited this server's IP (HTTP 429); retrying in {wait // 60} min")
            time.sleep(wait)
            wait = min(wait * 2, 60 * 60)


if __name__ == "__main__":
    main()
