"""Raw event log for Wrapped. Message text is never stored; events are batched."""
import asyncio
from collections import defaultdict
from itertools import islice
import datetime
import json
import logging
import os
import re
import uuid
from urllib.parse import urlsplit

import discord
from discord.ext import commands, tasks

import stats

logger = logging.getLogger(__name__)
EMOJI = re.compile(r"<a?:\w+:\d+>|[\U0001F300-\U0001F3FA\U0001F400-\U0001FAFF☀-➿]")
LINK = re.compile(r"https?://\S+")
GIF_SITES = ("tenor.com", "giphy.com")
MAX_QUEUE = 200_000
FLUSH_AT = 1_000
RESUME_GAP = 10 * 60
STATE_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "telemetry_state.json")
UTC = datetime.timezone.utc

INSERTS = {
    "log_messages": ("message_id, guild_id, channel_id, parent_id, author_id, at, chars, words, images, videos, "
                     "gifs, files, stickers, voice_note, link_domains, emojis, mentions, reply_to, has_poll, embeds",
                     "ON CONFLICT (message_id) DO NOTHING"),
    "log_reactions": ("event_id, guild_id, channel_id, message_id, user_id, author_id, emoji, at, removed", "ON CONFLICT (event_id) DO NOTHING"),
    "log_voice": ("event_id, guild_id, user_id, channel_id, kind, at", "ON CONFLICT (event_id) DO NOTHING"),
    "log_activity": ("event_id, user_id, kind, name, details, state, started, ended, seconds", "ON CONFLICT (event_id) DO NOTHING"),
    "log_spotify": ("event_id, user_id, track_id, title, artists, album, track_seconds, started, listened", "ON CONFLICT (event_id) DO NOTHING"),
    "log_music": ("event_id, guild_id, requester_id, title, author, source, track_seconds, listeners, started, ended, end_reason",
                  "ON CONFLICT (event_id) DO NOTHING"),
    "log_events": ("event_id, guild_id, user_id, kind, at, channel_id, target_id, detail, value", "ON CONFLICT (event_id) DO NOTHING"),
}


def now():
    return datetime.datetime.now(UTC)


def encode(value):
    if isinstance(value, uuid.UUID):
        return {"u": value.hex}
    if isinstance(value, datetime.datetime):
        return {"t": value.isoformat()}
    if isinstance(value, datetime.date):
        return {"d": value.isoformat()}
    if isinstance(value, (list, tuple)):
        return [encode(item) for item in value]
    if isinstance(value, dict):
        return {key: encode(item) for key, item in value.items()}
    return value


def decode(value):
    if isinstance(value, list):
        return [decode(item) for item in value]
    if isinstance(value, dict):
        if set(value) == {"u"}:
            return uuid.UUID(hex=value["u"])
        if set(value) == {"t"}:
            return datetime.datetime.fromisoformat(value["t"])
        if set(value) == {"d"}:
            return datetime.date.fromisoformat(value["d"])
        return {key: decode(item) for key, item in value.items()}
    return value


def domain(link):
    try:
        host = urlsplit(link).hostname or ""
    except ValueError:
        return ""
    return host.removeprefix("www.")[:100]


def platforms(member):
    found = [name for name in ("desktop", "mobile", "web")
             if getattr(member, f"{name}_status", discord.Status.offline) != discord.Status.offline]
    return "+".join(found) or "none"


class Telemetry(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.queues = defaultdict(list)
        self.typing = defaultdict(int)
        self.edits = []
        self.deletes = []
        self.status = {}
        self.presence = defaultdict(float)
        self.open_activity = {}
        self.open_spotify = {}
        self.open_music = {}
        self.flush_task = None
        self.pending = {kind: [] for kind in ("presence", "typing", "edits")}
        self.inflight = None
        self.last_batch_cleanup = None
        self.lock = asyncio.Lock()
        self.writer.start()

    def cog_unload(self):
        self.writer.cancel()
        self.bot.loop.create_task(self.flush(final=True))

    def tracked(self, guild_id):
        recap = self.bot.get_cog("Recap")
        return bool(recap and recap.is_tracked(guild_id) and self.bot.get_guild(guild_id) is not None)

    def tracked_member(self, user_id):
        return any(self.tracked(g.id) and g.get_member(user_id) is not None for g in self.bot.guilds)

    def trigger_flush(self, size):
        if size >= FLUSH_AT and not self.lock.locked() and (self.flush_task is None or self.flush_task.done()):
            self.flush_task = self.bot.loop.create_task(self.flush())

    def add(self, table, row):
        queue = self.queues[table]
        if len(queue) < MAX_QUEUE:
            queue.append(row if table == "log_messages" else (uuid.uuid4(), *row))
        self.trigger_flush(len(queue))

    def event(self, kind, guild_id=None, user_id=None, channel_id=None, target_id=None, detail=None, value=None,
              at=None):
        self.add("log_events", (guild_id, user_id, kind, at or now(), channel_id, target_id,
                                detail[:200] if detail else detail, value))

    # ─── MESSAGES ───────────────────────────────────────────

    @commands.Cog.listener()
    async def on_message(self, message):
        if (message.guild is None or message.author.bot or message.webhook_id
                or message.type not in (discord.MessageType.default, discord.MessageType.reply)
                or not self.tracked(message.guild.id)):
            return
        counts = defaultdict(int)
        voice = getattr(message.flags, "is_voice_message", False)
        for attachment in message.attachments:
            kind = (attachment.content_type or "").split(";")[0]
            if voice:
                continue
            if kind == "image/gif" or attachment.filename.lower().endswith(".gif"):
                counts["gifs"] += 1
            elif kind.startswith("image/"):
                counts["images"] += 1
            elif kind.startswith("video/"):
                counts["videos"] += 1
            else:
                counts["files"] += 1
        domains = []
        for link in LINK.findall(message.content):
            host = domain(link)
            if any(site in host for site in GIF_SITES):
                counts["gifs"] += 1
            elif host:
                domains.append(host)
        reference = message.reference.resolved if message.reference else None
        reply_to = reference.author.id if isinstance(reference, discord.Message) else None
        channel = message.channel
        self.add("log_messages", (
            message.id, message.guild.id, channel.id, getattr(channel, "parent_id", None), message.author.id,
            message.created_at, len(message.content), len(message.content.split()), counts["images"],
            counts["videos"], counts["gifs"], counts["files"], len(message.stickers), voice, domains,
            EMOJI.findall(message.content)[:50], [m.id for m in message.mentions][:50], reply_to,
            getattr(message, "poll", None) is not None, len(message.embeds)))

    @commands.Cog.listener()
    async def on_raw_message_edit(self, payload):
        if payload.guild_id and self.tracked(payload.guild_id) and "content" in (payload.data or {}):
            if payload.cached_message is not None and payload.cached_message.content == payload.data.get("content"):
                return
            if len(self.edits) < MAX_QUEUE:
                self.edits.append(payload.message_id)
            self.trigger_flush(len(self.edits))

    @commands.Cog.listener()
    async def on_raw_message_delete(self, payload):
        if payload.guild_id and self.tracked(payload.guild_id):
            if len(self.deletes) < MAX_QUEUE:
                self.deletes.append((payload.message_id, now()))
            self.trigger_flush(len(self.deletes))

    @commands.Cog.listener()
    async def on_raw_bulk_message_delete(self, payload):
        if payload.guild_id and self.tracked(payload.guild_id):
            at = now()
            remaining = MAX_QUEUE - len(self.deletes)
            self.deletes.extend((message_id, at) for message_id in islice(payload.message_ids, remaining))
            self.trigger_flush(len(self.deletes))

    @commands.Cog.listener()
    async def on_raw_typing(self, payload):
        if payload.guild_id and self.tracked(payload.guild_id):
            at = stats.now()
            key = (payload.guild_id, payload.user_id, at.date(), at.hour)
            if key in self.typing or len(self.typing) < MAX_QUEUE:
                self.typing[key] += 1
            self.trigger_flush(len(self.typing))

    async def reaction(self, payload, removed):
        if not payload.guild_id or not self.tracked(payload.guild_id):
            return
        member = getattr(payload, "member", None) or self.bot.get_guild(payload.guild_id).get_member(payload.user_id)
        if member is not None and member.bot:
            return
        cached = self.bot._connection._get_message(payload.message_id)
        author = cached.author.id if cached else None
        self.add("log_reactions", (payload.guild_id, payload.channel_id, payload.message_id, payload.user_id,
                                   author, str(payload.emoji)[:100], now(), removed))

    @commands.Cog.listener()
    async def on_raw_reaction_add(self, payload):
        await self.reaction(payload, False)

    @commands.Cog.listener()
    async def on_raw_reaction_remove(self, payload):
        await self.reaction(payload, True)

    @commands.Cog.listener()
    async def on_raw_poll_vote_add(self, payload):
        if payload.guild_id and self.tracked(payload.guild_id):
            self.event("poll_vote", payload.guild_id, payload.user_id, payload.channel_id, payload.message_id,
                       value=payload.answer_id)

    @commands.Cog.listener()
    async def on_guild_channel_pins_update(self, channel, last_pin):
        if self.tracked(channel.guild.id):
            self.event("pins_update", channel.guild.id, channel_id=channel.id)

    @commands.Cog.listener()
    async def on_thread_create(self, thread):
        if self.tracked(thread.guild.id):
            self.event("thread_create", thread.guild.id, thread.owner_id, thread.parent_id, thread.id)

    # ─── VOICE ──────────────────────────────────────────────

    @commands.Cog.listener()
    async def on_voice_state_update(self, member, before, after):
        if member.bot or not self.tracked(member.guild.id):
            return
        at, guild, user = now(), member.guild.id, member.id
        channel = after.channel or before.channel
        if before.channel != after.channel:
            kind = "join" if before.channel is None else "leave" if after.channel is None else "move"
            self.add("log_voice", (guild, user, channel.id, kind, at))
        for flag, on, off in (("self_mute", "mute", "unmute"), ("self_deaf", "deaf", "undeaf"),
                              ("mute", "server_mute", "server_unmute"), ("deaf", "server_deaf", "server_undeaf"),
                              ("self_stream", "stream_on", "stream_off"), ("self_video", "video_on", "video_off")):
            was, now_on = getattr(before, flag), getattr(after, flag)
            if was != now_on and after.channel is not None and before.channel is not None:
                self.add("log_voice", (guild, user, channel.id, on if now_on else off, at))

    @commands.Cog.listener()
    async def on_voice_channel_effect_send(self, effect):
        guild_id = getattr(effect, "guild_id", None) or getattr(getattr(effect, "guild", None), "id", None)
        if guild_id is None or not self.tracked(guild_id):
            return
        user_id = getattr(effect, "user_id", None) or getattr(getattr(effect, "user", None), "id", None)
        channel_id = getattr(effect, "channel_id", None) or getattr(getattr(effect, "channel", None), "id", None)
        sound = getattr(effect, "sound", None)
        emoji = getattr(effect, "emoji", None)
        detail = getattr(sound, "name", None) or (str(emoji) if emoji else None)
        self.event("soundboard" if sound else "voice_effect", guild_id, user_id, channel_id,
                   getattr(sound, "id", None), detail)

    # ─── PRESENCE, ACTIVITIES AND SPOTIFY ───────────────────

    @commands.Cog.listener()
    async def on_presence_update(self, before, after):
        if after.bot or not self.tracked(after.guild.id):
            return
        # The event arrives once per shared server, so only the first copy of a change counts.
        user, at = after.id, now()
        self.set_status(user, str(after.status), platforms(after), at)

        seen = set()
        for activity in after.activities:
            if isinstance(activity, discord.Spotify):
                self.spotify(user, activity, at)
                seen.add("spotify")
                continue
            if activity.type in (discord.ActivityType.custom, discord.ActivityType.unknown) or not activity.name:
                continue
            key = (user, activity.type.name, activity.name[:128])
            seen.add(key)
            details = getattr(activity, "details", None)
            state = getattr(activity, "state", None)
            current = self.open_activity.get(key)
            if current is None:
                self.open_activity[key] = [at, details, state]
            else:
                current[1:] = details or current[1], state or current[2]
        if "spotify" not in seen:
            self.close_spotify(user, at)
        for key in [k for k in self.open_activity if k[0] == user and k not in seen]:
            self.close_activity(key, at)

    def set_status(self, user, status, devices, at):
        """Status is kept as time per day per state, not one row per change: someone who
        idles and comes back 50 times a day is still a handful of rows."""
        current = self.status.get(user)
        if current and current[:2] == (status, devices):
            return
        self.credit_status(user, at)
        if status == "offline":
            self.status.pop(user, None)
        else:
            self.status[user] = (status, devices, at)

    def credit_status(self, user, at):
        current = self.status.get(user)
        if current is None:
            return
        status, devices, since = current
        while since < at:
            day = stats.day_of(since)
            midnight = datetime.datetime.combine(day + datetime.timedelta(days=1), datetime.time(), stats.IST)
            end = min(at, midnight)
            self.presence[user, day, status, devices] += (end - since).total_seconds()
            since = end
        self.status[user] = (status, devices, at)

    def close_activity(self, key, at):
        started, details, state = self.open_activity.pop(key)
        seconds = int((at - started).total_seconds())
        if seconds >= 30:
            user, kind, name = key
            self.add("log_activity", (user, kind, name, (details or "")[:200] or None,
                                      (state or "")[:200] or None, started, at, seconds))

    def spotify(self, user, activity, at):
        current = self.open_spotify.get(user)
        if current and current["track_id"] == activity.track_id and current["started"] == activity.start:
            return
        self.close_spotify(user, at)
        self.open_spotify[user] = {
            "track_id": activity.track_id, "title": activity.title[:200], "artists": list(activity.artists)[:10],
            "album": (activity.album or "")[:200] or None,
            "track_seconds": int(activity.duration.total_seconds()) if activity.duration else None,
            "started": activity.start or at, "seen": at}

    def close_spotify(self, user, at):
        current = self.open_spotify.pop(user, None)
        if current is None:
            return
        listened = int((at - current["seen"]).total_seconds())
        if current["track_seconds"]:
            listened = min(listened, current["track_seconds"])
        if listened >= 10:
            self.add("log_spotify", (user, current["track_id"], current["title"], current["artists"],
                                     current["album"], current["track_seconds"], current["started"], listened))

    # ─── MEMBERS ────────────────────────────────────────────

    @commands.Cog.listener()
    async def on_member_join(self, member):
        if self.tracked(member.guild.id):
            self.event("member_join", member.guild.id, member.id, value=member.guild.member_count)

    @commands.Cog.listener()
    async def on_raw_member_remove(self, payload):
        if self.tracked(payload.guild_id):
            self.event("member_leave", payload.guild_id, payload.user.id)

    @commands.Cog.listener()
    async def on_member_ban(self, guild, user):
        if self.tracked(guild.id):
            self.event("member_ban", guild.id, user.id)

    @commands.Cog.listener()
    async def on_member_update(self, before, after):
        if after.bot or not self.tracked(after.guild.id):
            return
        guild, user = after.guild.id, after.id
        if before.nick != after.nick:
            self.event("nickname", guild, user)
        for role in set(after.roles) - set(before.roles):
            self.event("role_add", guild, user, target_id=role.id, detail=role.name)
        for role in set(before.roles) - set(after.roles):
            self.event("role_remove", guild, user, target_id=role.id, detail=role.name)
        if before.premium_since is None and after.premium_since is not None:
            self.event("boost", guild, user)
        if before.guild_avatar != after.guild_avatar:
            self.event("server_avatar", guild, user)
        if getattr(before, "communication_disabled_until", None) != getattr(after, "communication_disabled_until", None):
            self.event("timeout", guild, user)

    @commands.Cog.listener()
    async def on_user_update(self, before, after):
        if after.bot or not self.tracked_member(after.id):
            return
        if before.avatar != after.avatar:
            self.event("avatar", user_id=after.id)
        if before.name != after.name or getattr(before, "global_name", None) != getattr(after, "global_name", None):
            self.event("username", user_id=after.id)

    @commands.Cog.listener()
    async def on_invite_create(self, invite):
        if invite.guild and self.tracked(invite.guild.id):
            self.event("invite_create", invite.guild.id, getattr(invite.inviter, "id", None),
                       getattr(invite.channel, "id", None))

    @commands.Cog.listener()
    async def on_scheduled_event_user_add(self, event, member):
        if self.tracked(event.guild.id):
            self.event("event_interested", event.guild.id, member.id, target_id=event.id, detail=event.name)

    # ─── BOT USE ────────────────────────────────────────────

    @commands.Cog.listener()
    async def on_application_command(self, ctx):
        if ctx.guild and self.tracked(ctx.guild.id):
            self.event("command", ctx.guild.id, ctx.author.id, ctx.channel_id if hasattr(ctx, "channel_id") else None,
                       detail=ctx.command.qualified_name)

    @commands.Cog.listener()
    async def on_command(self, ctx):
        if ctx.guild and self.tracked(ctx.guild.id):
            self.event("prefix_command", ctx.guild.id, ctx.author.id, ctx.channel.id,
                       detail=ctx.command.qualified_name)

    @commands.Cog.listener()
    async def on_wavelink_track_start(self, payload):
        player = payload.player
        guild = getattr(player, "guild", None)
        if guild is None or not self.tracked(guild.id):
            return
        self.end_music(guild.id, "replaced")
        song = getattr(player, "current_song", None)
        requester = getattr(getattr(song, "requester", None), "id", None)
        track = payload.track
        listeners = [m.id for m in getattr(player.channel, "members", []) if not m.bot]
        self.open_music[guild.id] = [guild.id, requester, track.title[:200], (track.author or "")[:200],
                                     str(getattr(track, "source", "") or "")[:50],
                                     int((track.length or 0) / 1000), listeners, now()]

    @commands.Cog.listener()
    async def on_wavelink_track_end(self, payload):
        guild = getattr(payload.player, "guild", None)
        if guild is not None:
            self.end_music(guild.id, str(payload.reason).lower())

    def end_music(self, guild_id, reason, at=None):
        current = self.open_music.pop(guild_id, None)
        if current:
            self.add("log_music", (*current, at or now(), reason[:30]))

    async def flush(self, final=False):
        async with self.lock:
            at = now()
            for user in list(self.status):
                self.credit_status(user, at)
            queues, self.queues = self.queues, defaultdict(list)
            groups, self.pending = self.pending, {kind: [] for kind in self.pending}
            for kind in ("presence", "typing", "edits"):
                data = getattr(self, kind)
                if data:
                    rows = list(data) if kind == "edits" else [(*key, value) for key, value in data.items()]
                    groups[kind].append((uuid.uuid4(), rows))
                data.clear()
            deletes, self.deletes = self.deletes, []
            self.inflight = queues, groups, deletes
            try:
                # Persist ids and their snapshot before any database write.
                if self.save_state(at) is False:
                    return
                for table, rows in list(queues.items()):
                    if not rows:
                        del queues[table]
                        continue
                    columns, suffix = INSERTS[table]
                    try:
                        await stats.insert_many(f"INSERT INTO {table} ({columns})", rows, suffix)
                    except Exception:
                        logger.exception("Could not write %s", table)
                    else:
                        del queues[table]
                statements = {
                    "presence": """INSERT INTO presence_daily (user_id, day, status, platforms, seconds)
                        SELECT * FROM unnest(%s::bigint[], %s::date[], %s::text[], %s::text[], %s::float8[])
                        ON CONFLICT (user_id, day, status, platforms) DO UPDATE SET
                        seconds = presence_daily.seconds + EXCLUDED.seconds""",
                    "typing": """INSERT INTO log_typing (guild_id, user_id, day, hour, count)
                        SELECT * FROM unnest(%s::bigint[], %s::bigint[], %s::date[], %s::smallint[], %s::int[])
                        ON CONFLICT (guild_id, user_id, day, hour) DO UPDATE SET count = log_typing.count + EXCLUDED.count""",
                    "edits": """UPDATE log_messages m SET edits = m.edits + e.n
                        FROM (SELECT id, COUNT(*) n FROM unnest(%s::bigint[]) id GROUP BY id) e
                        WHERE m.message_id = e.id""",
                }
                for kind, batches in groups.items():
                    if kind == "edits" and queues.get("log_messages"):
                        continue
                    for batch_id, data in list(batches):
                        params = [data] if kind == "edits" else [list(column) for column in zip(*data)]
                        try:
                            async with stats.transaction() as cur:
                                await cur.execute("INSERT INTO telemetry_batches (batch_id) VALUES (%s) "
                                                  "ON CONFLICT DO NOTHING RETURNING 1", (batch_id,))
                                if await cur.fetchone():
                                    await cur.execute(statements[kind], params)
                        except Exception:
                            # Retain the id even when COMMIT's outcome is uncertain.
                            logger.exception("Could not write telemetry %s", kind)
                        else:
                            batches.remove((batch_id, data))
                if deletes and not queues.get("log_messages"):
                    try:
                        await stats.execute("""UPDATE log_messages m SET deleted_at = d.at
                        FROM (SELECT id, MIN(at) at FROM unnest(%s::bigint[], %s::timestamptz[]) d(id, at)
                              GROUP BY id) d WHERE m.message_id = d.id""",
                                            [list(column) for column in zip(*deletes)])
                    except Exception:
                        logger.exception("Could not write telemetry deletes")
                    else:
                        deletes.clear()
            finally:
                for table, rows in queues.items():
                    self.queues[table] = (rows + self.queues[table])[:MAX_QUEUE]
                for kind, batches in groups.items():
                    self.pending[kind] = batches + self.pending[kind]
                self.deletes = (deletes + self.deletes)[:MAX_QUEUE]
                self.inflight = None
                self.save_state(now())

    def save_state(self, at):
        state = {
            "saved_at": at, "status": list(self.status.items()), "open_music": list(self.open_music.items()),
            "open_activity": list(self.open_activity.items()), "open_spotify": list(self.open_spotify.items()),
            "queues": dict(self.queues), "presence": list(self.presence.items()),
            "typing": list(self.typing.items()), "edits": self.edits, "deletes": self.deletes,
            "pending": self.pending}
        if self.inflight is not None:
            queues, groups, deletes = self.inflight
            state["queues"] = {table: rows + self.queues.get(table, []) for table, rows in queues.items()}
            for table, rows in self.queues.items():
                if table not in queues:
                    state["queues"][table] = rows
            state["pending"] = {kind: groups[kind] + self.pending[kind] for kind in groups}
            state["deletes"] = deletes + self.deletes
        temporary = os.path.splitext(STATE_FILE)[0] + ".tmp"
        try:
            with open(temporary, "w", encoding="utf-8") as stream:
                json.dump(encode(state), stream)
            os.replace(temporary, STATE_FILE)
            return True
        except OSError:
            logger.exception("Could not save telemetry state")
            return False

    def restore_state(self):
        try:
            with open(STATE_FILE, encoding="utf-8") as stream:
                state = decode(json.load(stream))
            saved_at = state["saved_at"]
            fresh = 0 <= (now() - saved_at).total_seconds() <= RESUME_GAP
            status = {int(user): tuple(value) for user, value in state["status"]}
            activities = {tuple(key): value for key, value in state["open_activity"]}
            spotify = {int(user): value for user, value in state["open_spotify"]}
            queues = {table: [tuple(row) for row in rows] for table, rows in state["queues"].items()}
            presence = {tuple(key): value for key, value in state["presence"]}
            typing = {tuple(key): value for key, value in state["typing"]}
            music = {int(guild): value for guild, value in state["open_music"]}
            for value in music.values():
                if len(value) != 8:
                    raise ValueError("Invalid music state")
                (saved_at - value[-1]).total_seconds()
            pending = {kind: [(batch_id, data) for batch_id, data in state.get("pending", {}).get(kind, [])]
                       for kind in self.pending}
            edits = list(state["edits"])
            if (now() - saved_at).total_seconds() > 7 * 24 * 60 * 60:
                logger.warning("Telemetry state is older than 7 days; dropping additive groups")
                presence.clear()
                typing.clear()
                edits.clear()
                pending = {kind: [] for kind in self.pending}
            deletes = [tuple(row) for row in state["deletes"]]
            for user, value in status.items():
                old_status, devices, since = value
                (saved_at - since).total_seconds()
            for key, value in activities.items():
                user, kind, name = key
                started, details, activity_state = value
                (saved_at - started).total_seconds()
            for value in spotify.values():
                for field in ("track_id", "title", "artists", "album", "track_seconds", "started", "seen"):
                    value[field]
                (saved_at - value["seen"]).total_seconds()
            for table, rows in queues.items():
                if table != "log_messages":
                    rows = [row if isinstance(row[0], uuid.UUID) else (uuid.uuid4(), *row) for row in rows]
                self.queues[table] = rows + self.queues[table]
            for kind, batches in pending.items():
                self.pending[kind] = batches + self.pending[kind]
            for key, seconds in presence.items():
                self.presence[key] += seconds
            for key, count in typing.items():
                self.typing[key] += count
            self.edits = edits + self.edits
            self.deletes = deletes + self.deletes

            def members(user):
                return [member for guild in self.bot.guilds if self.tracked(guild.id)
                        for member in [guild.get_member(user)] if member is not None and not member.bot]

            for user, value in status.items():
                if fresh and any((str(m.status), platforms(m)) == value[:2] for m in members(user)):
                    self.status[user] = value
            for key, value in activities.items():
                self.open_activity[key] = value
                if not (fresh and any((key[1], key[2]) == (a.type.name, (a.name or "")[:128])
                                      for m in members(key[0]) for a in m.activities
                                      if not isinstance(a, discord.Spotify))):
                    self.close_activity(key, saved_at)
            for user, value in spotify.items():
                self.open_spotify[user] = value
                if not (fresh and any(isinstance(a, discord.Spotify) and a.track_id == value["track_id"]
                                      and a.start == value["started"] for m in members(user) for a in m.activities)):
                    self.close_spotify(user, saved_at)
            for guild, value in music.items():
                self.open_music[guild] = value
                self.end_music(guild, "restart", saved_at)
            # Persist the consumed snapshot so another restart cannot replay its old sessions.
            self.save_state(now())
        except FileNotFoundError:
            return
        except Exception:
            logger.exception("Could not restore telemetry state")
            return

    @tasks.loop(seconds=30)
    async def writer(self):
        await self.flush()
        at = now()
        if self.last_batch_cleanup is None or (at - self.last_batch_cleanup).total_seconds() >= 3600:
            try:
                await stats.execute("DELETE FROM telemetry_batches WHERE applied_at < now() - INTERVAL '7 days'")
            except Exception:
                logger.exception("Could not prune telemetry batches")
            else:
                self.last_batch_cleanup = at

    @writer.before_loop
    async def before_writer(self):
        await self.bot.wait_until_ready()
        self.restore_state()
        self.seed_status()

    def seed_status(self):
        # People already online at startup send no status event until they change.
        at = now()
        for guild in self.bot.guilds:
            if not self.tracked(guild.id):
                continue
            for member in guild.members:
                if not member.bot and member.id not in self.status and member.status != discord.Status.offline:
                    self.status[member.id] = (str(member.status), platforms(member), at)

    @writer.error
    async def writer_error(self, error):
        logger.error("Telemetry writer crashed: %r", error)
        self.writer.restart()


def setup(bot):
    bot.add_cog(Telemetry(bot))
