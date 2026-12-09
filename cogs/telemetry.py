"""Raw event log for Wrapped. Only servers with a recap channel are logged, and only from
stats.START. Message text is never stored: a message becomes counts, emoji, link domains
and mention ids. Events are queued in memory and written in batches."""
import asyncio
from collections import defaultdict
import datetime
import logging
import re
from urllib.parse import urlsplit

import discord
from discord.ext import commands, tasks

import stats

logger = logging.getLogger(__name__)
EMOJI = re.compile(r"<a?:\w+:\d+>|[\U0001F300-\U0001F3FA\U0001F400-\U0001FAFF☀-➿]")
LINK = re.compile(r"https?://\S+")
GIF_SITES = ("tenor.com", "giphy.com")
MAX_QUEUE = 50_000
UTC = datetime.timezone.utc

INSERTS = {
    "log_messages": ("message_id, guild_id, channel_id, parent_id, author_id, at, chars, words, images, videos, "
                     "gifs, files, stickers, voice_note, link_domains, emojis, mentions, reply_to, has_poll, embeds",
                     "ON CONFLICT (message_id) DO NOTHING"),
    "log_reactions": ("guild_id, channel_id, message_id, user_id, author_id, emoji, at, removed", ""),
    "log_voice": ("guild_id, user_id, channel_id, kind, at", ""),
    "log_presence": ("user_id, status, platforms, at", ""),
    "log_activity": ("user_id, kind, name, details, state, started, ended, seconds", ""),
    "log_spotify": ("user_id, track_id, title, artists, album, track_seconds, started, listened", ""),
    "log_music": ("guild_id, requester_id, title, author, source, track_seconds, listeners, started, ended, end_reason",
                  ""),
    "log_events": ("guild_id, user_id, kind, at, channel_id, target_id, detail, value", ""),
}


def now():
    return datetime.datetime.now(UTC)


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
        self.lock = asyncio.Lock()
        self.writer.start()

    def cog_unload(self):
        self.writer.cancel()
        self.bot.loop.create_task(self.flush(final=True))

    def tracked(self, guild_id):
        recap = self.bot.get_cog("Recap")
        return bool(recap and recap.is_tracked(guild_id))

    def tracked_member(self, user_id):
        recap = self.bot.get_cog("Recap")
        if not recap or not stats.live():
            return False
        return any(recap.is_tracked(g.id) and g.get_member(user_id) for g in self.bot.guilds)

    def add(self, table, row):
        queue = self.queues[table]
        if len(queue) < MAX_QUEUE:
            queue.append(row)

    def event(self, kind, guild_id=None, user_id=None, channel_id=None, target_id=None, detail=None, value=None,
              at=None):
        self.add("log_events", (guild_id, user_id, kind, at or now(), channel_id, target_id,
                                detail[:200] if detail else detail, value))

    # ─── MESSAGES ───────────────────────────────────────────

    @commands.Cog.listener()
    async def on_message(self, message):
        if message.guild is None or message.author.bot or not self.tracked(message.guild.id):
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
            self.edits.append(payload.message_id)

    @commands.Cog.listener()
    async def on_raw_message_delete(self, payload):
        if payload.guild_id and self.tracked(payload.guild_id):
            self.deletes.append((payload.message_id, now()))

    @commands.Cog.listener()
    async def on_raw_bulk_message_delete(self, payload):
        if payload.guild_id and self.tracked(payload.guild_id):
            at = now()
            self.deletes.extend((message_id, at) for message_id in payload.message_ids)

    @commands.Cog.listener()
    async def on_raw_typing(self, payload):
        if payload.guild_id and self.tracked(payload.guild_id):
            at = stats.now()
            self.typing[payload.guild_id, payload.user_id, at.date(), at.hour] += 1

    async def reaction(self, payload, removed):
        if not payload.guild_id or not self.tracked(payload.guild_id):
            return
        member = payload.member or self.bot.get_guild(payload.guild_id).get_member(payload.user_id)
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
        seconds = (at - since).total_seconds()
        if seconds > 0:
            self.presence[user, stats.day_of(at), status, devices] += seconds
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

    def end_music(self, guild_id, reason):
        current = self.open_music.pop(guild_id, None)
        if current:
            self.add("log_music", (*current, now(), reason[:30]))

    # ─── WRITER ─────────────────────────────────────────────

    async def flush(self, final=False):
        async with self.lock:
            if final:
                at = now()
                for key in list(self.open_activity):
                    self.close_activity(key, at)
                for user in list(self.open_spotify):
                    self.close_spotify(user, at)
            for table, rows in list(self.queues.items()):
                if not rows:
                    continue
                self.queues[table] = []
                columns, suffix = INSERTS[table]
                try:
                    await stats.insert_many(f"INSERT INTO {table} ({columns})", rows, suffix)
                except Exception:
                    logger.exception("Could not write %s", table)
                    self.queues[table] = (rows + self.queues[table])[:MAX_QUEUE]
            batches = []
            at = now()
            for user in list(self.status):
                self.credit_status(user, at)
            if self.presence:
                rows = [(*key, value) for key, value in self.presence.items()]
                self.presence.clear()
                batches.append(("""INSERT INTO presence_daily (user_id, day, status, platforms, seconds)
                    SELECT * FROM unnest(%s::bigint[], %s::date[], %s::text[], %s::text[], %s::float8[])
                    ON CONFLICT (user_id, day, status, platforms) DO UPDATE SET
                    seconds = presence_daily.seconds + EXCLUDED.seconds""",
                                [list(column) for column in zip(*rows)]))
            if self.typing:
                rows = [(*key, value) for key, value in self.typing.items()]
                self.typing.clear()
                batches.append(("""INSERT INTO log_typing (guild_id, user_id, day, hour, count)
                    SELECT * FROM unnest(%s::bigint[], %s::bigint[], %s::date[], %s::smallint[], %s::int[])
                    ON CONFLICT (guild_id, user_id, day, hour) DO UPDATE SET count = log_typing.count + EXCLUDED.count""",
                                [list(column) for column in zip(*rows)]))
            if self.edits:
                ids, self.edits = self.edits, []
                batches.append(("""UPDATE log_messages m SET edits = m.edits + e.n
                    FROM (SELECT id, COUNT(*) n FROM unnest(%s::bigint[]) id GROUP BY id) e
                    WHERE m.message_id = e.id""", [ids]))
            if self.deletes:
                rows, self.deletes = self.deletes, []
                batches.append(("""UPDATE log_messages m SET deleted_at = d.at
                    FROM unnest(%s::bigint[], %s::timestamptz[]) d(id, at) WHERE m.message_id = d.id""",
                                [list(column) for column in zip(*rows)]))
            for sql, params in batches:
                try:
                    await stats.execute(sql, params)
                except Exception:
                    logger.exception("Could not write telemetry update")

    @tasks.loop(seconds=30)
    async def writer(self):
        await self.flush()

    @writer.before_loop
    async def before_writer(self):
        await self.bot.wait_until_ready()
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
