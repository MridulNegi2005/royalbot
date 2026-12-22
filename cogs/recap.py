"""Server recaps: weekly (voice and games), monthly and yearly (voice, games and chat),
plus a daily card when someone sets a new server record. Admins pick the channel with
/recap here. Chat is counted only in servers with a recap channel, and only counts are
stored, never message text."""
import asyncio
from collections import Counter, defaultdict
import datetime
import io
import logging
import re

import discord
from discord.ext import commands, tasks

import stats
from ui import card, icon, rank_badge

NO_PINGS = discord.AllowedMentions.none()
# Recaps are the one place people should be notified.
PINGS = discord.AllowedMentions(everyone=False, roles=False, users=True, replied_user=False)
CHAT_GAP = 15 * 60
REPLY_WINDOW = 120
MIN_CHAT_SESSION = (10, 2)
logger = logging.getLogger(__name__)

CHAT_COLUMNS = ("messages", "words", "attachments", "images", "videos", "gifs", "stickers", "links",
                "emojis", "mentions", "mentioned", "voice_notes", "replies", "edits")
EMOJI = re.compile(r"<a?:\w+:\d+>|[\U0001F300-\U0001F3FA\U0001F400-\U0001FAFF☀-➿]")
LINK = re.compile(r"https?://\S+")
GIF_SITES = ("tenor.com", "giphy.com")
AWARDS = [
    ("images", "i_camera", "Photographer", "photos"),
    ("gifs", "i_image", "GIF master", "GIFs"),
    ("videos", "i_camera", "Video maker", "videos"),
    ("stickers", "i_tag", "Sticker fan", "stickers"),
    ("voice_notes", "vc_mic", "Voice-note fan", "voice notes"),
    ("links", "i_link", "Link sharer", "links"),
    ("emojis", "i_party", "Emoji lover", "emojis"),
    ("mentioned", "i_bell", "Most mentioned", "mentions"),
    ("mentions", "i_megaphone", "Pinger", "mentions sent"),
    ("replies", "i_chat", "Best replier", "replies"),
    ("edits", "i_eraser", "Typo fixer", "edits"),
]
AWARD_COLUMNS = [column for column, *_ in AWARDS] + ["words", "messages"]


def media_counts(message):
    counts = Counter(messages=1, words=len(message.content.split()))
    voice = getattr(message.flags, "is_voice_message", False)
    for attachment in message.attachments:
        kind = (attachment.content_type or "").split(";")[0]
        counts["attachments"] += 1
        if voice:
            counts["voice_notes"] += 1
        elif kind == "image/gif" or attachment.filename.lower().endswith(".gif"):
            counts["gifs"] += 1
        elif kind.startswith("image/"):
            counts["images"] += 1
        elif kind.startswith("video/"):
            counts["videos"] += 1
    counts["stickers"] = len(message.stickers)
    for link in LINK.findall(message.content):
        counts["gifs" if any(site in link for site in GIF_SITES) else "links"] += 1
    counts["emojis"] = len(EMOJI.findall(message.content))
    counts["mentions"] = len({m.id for m in message.mentions if not m.bot and m.id != message.author.id})
    return counts

RECORDS = {
    "game_day": ("i_activity", "Most gaming in one day"),
    "game_one": ("i_trophy", "Most time on one game in a day"),
    "vc_day": ("vc_time", "Most voice in one day"),
    "vc_session": ("vc_sessions", "Longest voice session"),
    "chat_day": ("i_chat", "Most messages in one day"),
    "chat_session": ("i_megaphone", "Longest chat session"),
}


def mention(uid):
    return f"<@{uid}>"


def span(first, last):
    if first == last:
        return stats.date_label(first)
    if first.year == last.year:
        return f"{first.day} {first:%b} – {stats.date_label(last)}"
    return f"{stats.date_label(first)} – {stats.date_label(last)}"


def ranked(rows, value):
    return "\n".join(f"{rank_badge(rank)} {mention(uid)} · {value(amount)}"
                     for rank, (uid, amount) in enumerate(rows, 1))


class RecapCard(discord.ui.DesignerView):
    def __init__(self, title, subtitle, sections, chart=None):
        super().__init__(timeout=None)
        container = card()
        container.add_text(f"## {title}\n-# {subtitle}")
        if chart:
            container.add_item(discord.ui.MediaGallery(discord.MediaGalleryItem(f"attachment://{chart}")))
        for heading, body in sections:
            if body:
                container.add_separator(divider=True)
                container.add_text((f"### {heading}\n{body}" if heading else body)[:4000])
        self.add_item(container)


class Recap(commands.Cog):
    recap = discord.SlashCommandGroup(
        "recap", "Server recaps", guild_only=True,
        default_member_permissions=discord.Permissions(administrator=True))

    def __init__(self, bot):
        self.bot = bot
        self.channels = {}
        # Stats are collected in every server except these. A recap channel only decides
        # where cards post.
        self.untracked = set()
        self.chat = defaultdict(Counter)
        self.emojis = defaultdict(int)
        self.channel_counts = defaultdict(int)
        self.hours = defaultdict(int)
        self.pairs = defaultdict(int)
        self.reactions = defaultdict(lambda: [0, 0])
        self.last_message = {}
        self.chat_sessions = {}
        self.finished_sessions = []
        self.lock = asyncio.Lock()
        self.ticker.start()
        self.flusher.start()

    def cog_unload(self):
        self.ticker.cancel()
        self.flusher.cancel()
        self.bot.loop.create_task(self.flush(final=True))

    def tracking(self, guild):
        return guild is not None and self.is_tracked(guild.id)

    def is_tracked(self, guild_id):
        return guild_id not in self.untracked and stats.live()

    # ─── CHAT COUNTS ────────────────────────────────────────

    @commands.Cog.listener()
    async def on_message(self, message):
        if message.author.bot or not self.tracking(message.guild):
            return
        if message.type not in (discord.MessageType.default, discord.MessageType.reply):
            return
        # Recaps are public, so private channels are left out.
        if not message.channel.permissions_for(message.guild.default_role).read_messages:
            return
        guild, author, channel = message.guild.id, message.author.id, message.channel.id
        at = message.created_at.astimezone(stats.IST)
        day, month = at.date(), stats.month_of(at.date())
        counts = self.chat[guild, author, day]
        counts.update(media_counts(message))
        for person in {m.id for m in message.mentions if not m.bot and m.id != author}:
            self.chat[guild, person, day]["mentioned"] += 1
        for emoji in EMOJI.findall(message.content):
            self.emojis[guild, month, emoji] += 1
        self.channel_counts[guild, channel, day] += 1
        self.hours[guild, author, month, at.hour] += 1

        partner = None
        reference = message.reference.resolved if message.reference else None
        if isinstance(reference, discord.Message) and not reference.author.bot:
            counts["replies"] += 1
            partner = reference.author.id
        else:
            previous = self.last_message.get(channel)
            if previous and (at - previous[1]).total_seconds() <= REPLY_WINDOW:
                partner = previous[0]
        if partner and partner != author:
            a, b = sorted((author, partner))
            self.pairs[guild, a, b, month] += 1
        self.last_message[channel] = (author, at)

        session = self.chat_sessions.get(channel)
        if session and (at - session["ended"]).total_seconds() <= CHAT_GAP:
            session["ended"] = at
            session["messages"] += 1
            session["people"].add(author)
        else:
            if session:
                self.finish_chat(channel, session)
            self.chat_sessions[channel] = {"guild": guild, "started": at, "ended": at,
                                           "messages": 1, "people": {author}}

    def finish_chat(self, channel, session):
        if session["messages"] >= MIN_CHAT_SESSION[0] and len(session["people"]) >= MIN_CHAT_SESSION[1]:
            self.finished_sessions.append((session["guild"], channel, session["started"], session["ended"],
                                           session["messages"], len(session["people"])))

    @commands.Cog.listener()
    async def on_message_edit(self, before, after):
        if after.author.bot or before.content == after.content or not self.tracking(after.guild):
            return
        if not after.channel.permissions_for(after.guild.default_role).read_messages:
            return
        self.chat[after.guild.id, after.author.id, stats.today()]["edits"] += 1

    @commands.Cog.listener()
    async def on_reaction_add(self, reaction, user):
        message = reaction.message
        if user.bot or not self.tracking(message.guild):
            return
        month = stats.month_of(stats.today())
        self.reactions[message.guild.id, user.id, month][0] += 1
        if not message.author.bot and message.author.id != user.id:
            self.reactions[message.guild.id, message.author.id, month][1] += 1

    async def flush(self, final=False):
        async with self.lock:
            now = stats.now()
            for channel, session in list(self.chat_sessions.items()):
                if final or (now - session["ended"]).total_seconds() > CHAT_GAP:
                    del self.chat_sessions[channel]
                    self.finish_chat(channel, session)
            batches = [
                (f"""INSERT INTO chat_daily (guild_id, user_id, day, {', '.join(CHAT_COLUMNS)})
                    SELECT * FROM unnest(%s::bigint[], %s::bigint[], %s::date[]{', %s::int[]' * len(CHAT_COLUMNS)})
                    ON CONFLICT (guild_id, user_id, day) DO UPDATE SET
                    {', '.join(f'{c} = chat_daily.{c} + EXCLUDED.{c}' for c in CHAT_COLUMNS)}""",
                 [(*key, *(value[c] for c in CHAT_COLUMNS)) for key, value in self.chat.items()]),
                ("""INSERT INTO chat_emojis (guild_id, month, emoji, count)
                    SELECT * FROM unnest(%s::bigint[], %s::date[], %s::text[], %s::int[])
                    ON CONFLICT (guild_id, month, emoji) DO UPDATE SET count = chat_emojis.count + EXCLUDED.count""",
                 [(*key, value) for key, value in self.emojis.items()]),
                ("""INSERT INTO chat_channels (guild_id, channel_id, day, messages)
                    SELECT * FROM unnest(%s::bigint[], %s::bigint[], %s::date[], %s::int[])
                    ON CONFLICT (guild_id, channel_id, day) DO UPDATE SET messages = chat_channels.messages + EXCLUDED.messages""",
                 [(*key, value) for key, value in self.channel_counts.items()]),
                ("""INSERT INTO chat_hours (guild_id, user_id, month, hour, messages)
                    SELECT * FROM unnest(%s::bigint[], %s::bigint[], %s::date[], %s::smallint[], %s::int[])
                    ON CONFLICT (guild_id, user_id, month, hour) DO UPDATE SET messages = chat_hours.messages + EXCLUDED.messages""",
                 [(*key, value) for key, value in self.hours.items()]),
                ("""INSERT INTO chat_pairs (guild_id, user_a, user_b, month, count)
                    SELECT * FROM unnest(%s::bigint[], %s::bigint[], %s::bigint[], %s::date[], %s::int[])
                    ON CONFLICT (guild_id, user_a, user_b, month) DO UPDATE SET count = chat_pairs.count + EXCLUDED.count""",
                 [(*key, value) for key, value in self.pairs.items()]),
                ("""INSERT INTO chat_reactions (guild_id, user_id, month, given, received)
                    SELECT * FROM unnest(%s::bigint[], %s::bigint[], %s::date[], %s::int[], %s::int[])
                    ON CONFLICT (guild_id, user_id, month) DO UPDATE SET
                    given = chat_reactions.given + EXCLUDED.given, received = chat_reactions.received + EXCLUDED.received""",
                 [(*key, *value) for key, value in self.reactions.items()]),
                ("""INSERT INTO chat_sessions (guild_id, channel_id, started, ended, messages, people)
                    SELECT * FROM unnest(%s::bigint[], %s::bigint[], %s::timestamptz[], %s::timestamptz[], %s::int[], %s::int[])""",
                 list(self.finished_sessions)),
            ]
            for store in (self.chat, self.emojis, self.channel_counts, self.hours, self.pairs, self.reactions,
                          self.finished_sessions):
                store.clear()
            for sql, rows in batches:
                if not rows:
                    continue
                try:
                    await stats.execute(sql, [list(column) for column in zip(*rows)])
                except Exception:
                    logger.exception("Could not save chat counts")

    @tasks.loop(minutes=1)
    async def flusher(self):
        await self.flush()

    @flusher.before_loop
    async def before_flusher(self):
        await self.bot.wait_until_ready()
        while True:
            try:
                self.channels = dict(await stats.fetchall("SELECT guild_id, channel_id FROM recap_config"))
                self.untracked = {row[0] for row in await stats.fetchall("SELECT guild_id FROM untracked_guilds")}
                return
            except Exception:
                logger.exception("Could not load recap channels; retrying")
                await asyncio.sleep(60)

    @flusher.error
    async def flusher_error(self, error):
        logger.error("Chat flush loop crashed: %r", error)
        self.flusher.restart()

    # ─── QUERIES ────────────────────────────────────────────

    async def voice_section(self, guild, first, last, limit, with_pairs):
        g, days = guild.id, (first, last)
        top, total, longest, busiest = await asyncio.gather(
            stats.fetchall("SELECT user_id, SUM(seconds) s FROM vc_daily WHERE guild_id = %s AND day BETWEEN %s AND %s "
                           "GROUP BY user_id ORDER BY s DESC LIMIT %s", (g, *days, limit)),
            stats.fetchone("SELECT SUM(seconds) FROM vc_daily WHERE guild_id = %s AND day BETWEEN %s AND %s", (g, *days)),
            stats.fetchone("SELECT user_id, seconds, started FROM vc_sessions WHERE guild_id = %s "
                           "AND (started AT TIME ZONE 'Asia/Kolkata')::date BETWEEN %s AND %s "
                           "ORDER BY seconds DESC LIMIT 1", (g, *days)),
            stats.fetchone("SELECT day, SUM(seconds) s FROM vc_daily WHERE guild_id = %s AND day BETWEEN %s AND %s "
                           "GROUP BY day ORDER BY s DESC LIMIT 1", (g, *days)))
        if not top:
            return None
        lines = [ranked(top, stats.duration), ""]
        lines.append(f"{icon('vc_time')} **Server total** · {stats.duration(total[0] or 0)}")
        if longest:
            lines.append(f"{icon('vc_sessions')} **Longest session** · {mention(longest[0])} · "
                         f"{stats.duration(longest[1])} on {stats.date_label(stats.day_of(longest[2]))}")
        if busiest and first != last:
            lines.append(f"{icon('i_calendar')} **Busiest day** · {stats.date_label(busiest[0])} · "
                         f"{stats.duration(busiest[1])}")
        if with_pairs:
            duo, owl = await asyncio.gather(
                stats.fetchone("SELECT user_a, user_b, SUM(seconds) s FROM vc_pairs WHERE guild_id = %s "
                               "AND month BETWEEN %s AND %s GROUP BY user_a, user_b ORDER BY s DESC LIMIT 1",
                               (g, stats.month_of(first), stats.month_of(last))),
                stats.fetchone("SELECT user_id, SUM(seconds) s FROM vc_hours WHERE guild_id = %s "
                               "AND month BETWEEN %s AND %s AND hour < 5 GROUP BY user_id ORDER BY s DESC LIMIT 1",
                               (g, stats.month_of(first), stats.month_of(last))))
            if duo:
                lines.append(f"{icon('i_members')} **VC duo** · {mention(duo[0])} & {mention(duo[1])} · "
                             f"{stats.duration(duo[2])} together")
            if owl and owl[1] >= 1800:
                lines.append(f"{icon('i_weather')} **Night owl** · {mention(owl[0])} · "
                             f"{stats.duration(owl[1])} in voice between midnight and 5 am")
        return "\n".join(lines)

    async def game_section(self, guild, first, last, limit, yearly=False):
        members = [m.id for m in guild.members if not m.bot]
        days = (first, last)
        gamers, games, longest = await asyncio.gather(
            stats.fetchall("SELECT member_id, SUM(seconds) s FROM game_daily WHERE member_id = ANY(%s) "
                           "AND day BETWEEN %s AND %s GROUP BY member_id ORDER BY s DESC LIMIT %s",
                           (members, *days, limit)),
            stats.fetchall("SELECT mode() WITHIN GROUP (ORDER BY title), SUM(seconds) s, COUNT(DISTINCT member_id) "
                           "FROM game_daily WHERE member_id = ANY(%s) AND day BETWEEN %s AND %s "
                           "GROUP BY game_key ORDER BY s DESC LIMIT %s", (members, *days, min(limit, 5))),
            stats.fetchone("SELECT member_id, title, seconds FROM game_sessions WHERE member_id = ANY(%s) "
                           "AND (started AT TIME ZONE 'Asia/Kolkata')::date BETWEEN %s AND %s "
                           "ORDER BY seconds DESC LIMIT 1", (members, *days)))
        if not gamers:
            return None
        lines = [ranked(gamers, stats.duration), "", "**Most played**"]
        lines += [f"{rank_badge(rank)} **{discord.utils.escape_markdown(title)}** · {stats.duration(seconds)}"
                  f" · {players} {'player' if players == 1 else 'players'}"
                  for rank, (title, seconds, players) in enumerate(games, 1)]
        if longest:
            lines.append(f"\n{icon('i_trophy')} **Longest session** · {mention(longest[0])} · "
                         f"{discord.utils.escape_markdown(longest[1])} for {stats.duration(longest[2])}")
        if yearly:
            explorer = await stats.fetchone(
                "SELECT member_id, COUNT(DISTINCT game_key) c FROM game_daily WHERE member_id = ANY(%s) "
                "AND day BETWEEN %s AND %s GROUP BY member_id ORDER BY c DESC LIMIT 1", (members, *days))
            if explorer:
                lines.append(f"{icon('i_sparkles')} **Most games tried** · {mention(explorer[0])} · {explorer[1]} games")
        return "\n".join(lines)

    async def chat_section(self, guild, first, last, limit):
        g, days, months = guild.id, (first, last), (stats.month_of(first), stats.month_of(last))
        top, total, channel, hour, session, duo, liked, poster = await asyncio.gather(
            stats.fetchall("SELECT user_id, SUM(messages) s FROM chat_daily WHERE guild_id = %s AND day BETWEEN %s AND %s "
                           "GROUP BY user_id ORDER BY s DESC LIMIT %s", (g, *days, limit)),
            stats.fetchone("SELECT SUM(messages), SUM(words) FROM chat_daily WHERE guild_id = %s AND day BETWEEN %s AND %s",
                           (g, *days)),
            stats.fetchone("SELECT channel_id, SUM(messages) s FROM chat_channels WHERE guild_id = %s "
                           "AND day BETWEEN %s AND %s GROUP BY channel_id ORDER BY s DESC LIMIT 1", (g, *days)),
            stats.fetchone("SELECT hour, SUM(messages) s FROM chat_hours WHERE guild_id = %s "
                           "AND month BETWEEN %s AND %s GROUP BY hour ORDER BY s DESC LIMIT 1", (g, *months)),
            stats.fetchone("SELECT channel_id, started, ended, messages, people FROM chat_sessions WHERE guild_id = %s "
                           "AND (started AT TIME ZONE 'Asia/Kolkata')::date BETWEEN %s AND %s "
                           "ORDER BY ended - started DESC LIMIT 1", (g, *days)),
            stats.fetchone("SELECT user_a, user_b, SUM(count) s FROM chat_pairs WHERE guild_id = %s "
                           "AND month BETWEEN %s AND %s GROUP BY user_a, user_b ORDER BY s DESC LIMIT 1", (g, *months)),
            stats.fetchone("SELECT user_id, SUM(received) s FROM chat_reactions WHERE guild_id = %s "
                           "AND month BETWEEN %s AND %s GROUP BY user_id ORDER BY s DESC LIMIT 1", (g, *months)),
            stats.fetchone("SELECT user_id, SUM(attachments) s FROM chat_daily WHERE guild_id = %s "
                           "AND day BETWEEN %s AND %s GROUP BY user_id ORDER BY s DESC LIMIT 1", (g, *days)))
        if not top:
            return None
        lines = [ranked(top, lambda n: f"{n:,} messages"), ""]
        lines.append(f"{icon('i_chat')} **Messages sent** · {total[0]:,} · {total[1]:,} words")
        if channel:
            lines.append(f"{icon('i_channel')} **Busiest channel** · <#{channel[0]}> · {channel[1]:,} messages")
        if hour:
            lines.append(f"{icon('i_hourglass')} **Busiest hour** · {hour[0]:02d}:00 to {(hour[0] + 1) % 24:02d}:00 IST")
        if session:
            length = (session[2] - session[1]).total_seconds()
            lines.append(f"{icon('i_megaphone')} **Longest chat** · <#{session[0]}> · {stats.duration(length)} · "
                         f"{session[3]:,} messages from {session[4]} people on "
                         f"{stats.date_label(stats.day_of(session[1]))}")
        if duo:
            lines.append(f"{icon('i_members')} **Chat duo** · {mention(duo[0])} & {mention(duo[1])} · "
                         f"{duo[2]:,} back-and-forths")
        if liked and liked[1]:
            lines.append(f"{icon('i_star')} **Most reactions** · {mention(liked[0])} · {liked[1]:,}")
        if poster and poster[1]:
            lines.append(f"{icon('i_inbox')} **Most files shared** · {mention(poster[0])} · {poster[1]:,}")
        return "\n".join(lines)

    async def chat_awards(self, guild, first, last, yearly=False):
        g, days, months = guild.id, (first, last), (stats.month_of(first), stats.month_of(last))
        totals, emojis, owl, bird = await asyncio.gather(
            stats.fetchall(f"SELECT user_id, {', '.join(f'SUM({c})' for c in AWARD_COLUMNS)} FROM chat_daily "
                           "WHERE guild_id = %s AND day BETWEEN %s AND %s GROUP BY user_id", (g, *days)),
            stats.fetchall("SELECT emoji, SUM(count) s FROM chat_emojis WHERE guild_id = %s AND month BETWEEN %s AND %s "
                           "GROUP BY emoji ORDER BY s DESC LIMIT 5", (g, *months)),
            stats.fetchone("SELECT user_id, SUM(messages) s FROM chat_hours WHERE guild_id = %s AND month BETWEEN %s AND %s "
                           "AND hour < 5 GROUP BY user_id ORDER BY s DESC LIMIT 1", (g, *months)),
            stats.fetchone("SELECT user_id, SUM(messages) s FROM chat_hours WHERE guild_id = %s AND month BETWEEN %s AND %s "
                           "AND hour BETWEEN 5 AND 8 GROUP BY user_id ORDER BY s DESC LIMIT 1", (g, *months)))
        if not totals:
            return None
        lines = []
        for index, (column, emoji, label, unit) in enumerate(AWARDS):
            uid, amount = max(((row[0], row[index + 1]) for row in totals), key=lambda item: item[1])
            if amount:
                lines.append(f"{icon(emoji)} **{label}** · {mention(uid)} · {amount:,} {unit}")
        messages_at = AWARD_COLUMNS.index("messages") + 1
        writers = [(row[0], row[AWARD_COLUMNS.index("words") + 1] / row[messages_at])
                   for row in totals if row[messages_at] >= 50]
        if writers:
            uid, average = max(writers, key=lambda item: item[1])
            lines.append(f"{icon('i_pencil')} **Essay writer** · {mention(uid)} · {average:.0f} words a message")
        if owl and owl[1] >= 20:
            lines.append(f"{icon('i_weather')} **Chat night owl** · {mention(owl[0])} · {owl[1]:,} messages after midnight")
        if bird and bird[1] >= 20:
            lines.append(f"{icon('i_sparkles')} **Early bird** · {mention(bird[0])} · {bird[1]:,} messages before 9 am")
        if yearly:
            streak = await stats.fetchone("""
                SELECT user_id, COUNT(*) c FROM (
                    SELECT user_id, day - (ROW_NUMBER() OVER (PARTITION BY user_id ORDER BY day))::int AS run
                    FROM chat_daily WHERE guild_id = %s AND day BETWEEN %s AND %s AND messages > 0) d
                GROUP BY user_id, run ORDER BY c DESC LIMIT 1""", (g, *days))
            if streak and streak[1] >= 3:
                lines.append(f"{icon('vc_streak')} **Longest chat streak** · {mention(streak[0])} · {streak[1]} days in a row")
        if emojis:
            lines.append(f"\n**Top emojis** · " + " ".join(f"{emoji} {count:,}" for emoji, count in emojis))
        return "\n".join(lines)

    async def voice_chart(self, guild, labels, ranges):
        values = []
        for first, last in ranges:
            row = await stats.fetchone("SELECT SUM(seconds) FROM vc_daily WHERE guild_id = %s AND day BETWEEN %s AND %s",
                                       (guild.id, first, last))
            values.append(row[0] or 0)
        if not any(values):
            return None
        return await stats.render_bar_chart(labels, values, value_text=stats.short_duration)

    async def build(self, guild, kind, first, last):
        if kind == "weekly":
            days = [first + datetime.timedelta(days=i) for i in range((last - first).days + 1)]
            title, limit = f"{icon('i_calendar')} Weekly recap", 3
            sections = [("Voice", await self.voice_section(guild, first, last, limit, False)),
                        ("Games", await self.game_section(guild, first, last, limit))]
            chart = await self.voice_chart(guild, [f"{d:%a}" for d in days], [(d, d) for d in days])
        else:
            yearly = kind == "yearly"
            title = f"{icon('i_party')} {first.year} Wrapped" if yearly else f"{icon('i_star')} {first:%B} recap"
            limit = 10 if yearly else 5
            sections = [("Voice", await self.voice_section(guild, first, last, limit, True)),
                        ("Games", await self.game_section(guild, first, last, limit, yearly)),
                        ("Chat", await self.chat_section(guild, first, last, limit)),
                        ("Chat awards", await self.chat_awards(guild, first, last, yearly))]
            if yearly:
                months = [datetime.date(first.year, m, 1) for m in range(1, 13)]
                ends = [(m.replace(month=m.month + 1) if m.month < 12 else m.replace(year=m.year + 1, month=1))
                        - datetime.timedelta(days=1) for m in months]
                chart = await self.voice_chart(guild, [f"{m:%b}" for m in months], list(zip(months, ends)))
            else:
                chart = None
        if not any(body for _, body in sections):
            return None, None
        file = discord.File(io.BytesIO(chart), filename="recap.png") if chart else None
        subtitle = f"{span(first, last)} · {discord.utils.escape_markdown(guild.name)}"
        return RecapCard(title, subtitle, sections, "recap.png" if chart else None), file

    # ─── RECORDS ────────────────────────────────────────────

    async def yesterday_bests(self, guild, day):
        members = [m.id for m in guild.members if not m.bot]
        g = guild.id
        game_day, game_one, vc_day, vc_session, chat_day, chat_session = await asyncio.gather(
            stats.fetchone("SELECT member_id, SUM(seconds) s FROM game_daily WHERE member_id = ANY(%s) AND day = %s "
                           "GROUP BY member_id ORDER BY s DESC LIMIT 1", (members, day)),
            stats.fetchone("SELECT member_id, seconds, title FROM game_daily WHERE member_id = ANY(%s) AND day = %s "
                           "ORDER BY seconds DESC LIMIT 1", (members, day)),
            stats.fetchone("SELECT user_id, SUM(seconds) s FROM vc_daily WHERE guild_id = %s AND day = %s "
                           "GROUP BY user_id ORDER BY s DESC LIMIT 1", (g, day)),
            stats.fetchone("SELECT user_id, seconds FROM vc_sessions WHERE guild_id = %s "
                           "AND (ended AT TIME ZONE 'Asia/Kolkata')::date = %s ORDER BY seconds DESC LIMIT 1", (g, day)),
            stats.fetchone("SELECT user_id, messages FROM chat_daily WHERE guild_id = %s AND day = %s "
                           "ORDER BY messages DESC LIMIT 1", (g, day)),
            stats.fetchone("SELECT NULL, EXTRACT(EPOCH FROM ended - started), channel_id FROM chat_sessions "
                           "WHERE guild_id = %s AND (ended AT TIME ZONE 'Asia/Kolkata')::date = %s "
                           "ORDER BY ended - started DESC LIMIT 1", (g, day)))
        return {"game_day": game_day and (game_day[0], game_day[1], None),
                "game_one": game_one and (game_one[0], game_one[1], game_one[2]),
                "vc_day": vc_day and (vc_day[0], vc_day[1], None),
                "vc_session": vc_session and (vc_session[0], vc_session[1], None),
                "chat_day": chat_day and (chat_day[0], chat_day[1], None),
                "chat_session": chat_session and (None, float(chat_session[1]), str(chat_session[2]))}

    async def check_records(self, guild, channel, day):
        bests = await self.yesterday_bests(guild, day)
        held = {record: (user, value) for record, user, value in await stats.fetchall(
            "SELECT record, user_id, value FROM stat_records WHERE guild_id = %s", (guild.id,))}
        broken = []
        for record, best in bests.items():
            if not best or not best[1]:
                continue
            user, value, detail = best
            previous = held.get(record)
            if previous and value <= previous[1]:
                continue
            await stats.execute("""
                INSERT INTO stat_records (guild_id, record, user_id, value, day, detail) VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT (guild_id, record) DO UPDATE SET user_id = EXCLUDED.user_id, value = EXCLUDED.value,
                day = EXCLUDED.day, detail = EXCLUDED.detail""", (guild.id, record, user, value, day, detail))
            # The first day only sets the bar; announcing every record at once is noise.
            if previous:
                broken.append((record, user, value, detail, previous))
        if not broken:
            return
        lines = []
        for record, user, value, detail, (old_user, old_value) in broken:
            emoji, label = RECORDS[record]
            amount = f"{int(value):,} messages" if record == "chat_day" else stats.duration(value)
            who = f"<#{detail}>" if record == "chat_session" else mention(user)
            extra = f" · {discord.utils.escape_markdown(detail)}" if record == "game_one" else ""
            was = stats.duration(old_value) if record != "chat_day" else f"{int(old_value):,}"
            lines.append(f"{icon(emoji)} **{label}**\n{who} · {amount}{extra}\n-# Previous best {was}")
        view = RecapCard(f"{icon('i_trophy')} New server record{'s' if len(lines) > 1 else ''}",
                         stats.date_label(day), [("", "\n\n".join(lines))])
        await channel.send(view=view, allowed_mentions=NO_PINGS)

    # ─── SCHEDULE ───────────────────────────────────────────

    def due(self, today):
        """(kind, first day, last day) for each completed period that ends on or after START."""
        start = stats.START.date()
        yesterday = today - datetime.timedelta(days=1)
        this_monday = today - datetime.timedelta(days=today.weekday())
        this_month = today.replace(day=1)
        last_month = (this_month - datetime.timedelta(days=1)).replace(day=1)
        periods = [("records", yesterday, yesterday),
                   ("yearly", datetime.date(today.year - 1, 1, 1), datetime.date(today.year - 1, 12, 31)),
                   ("monthly", last_month, this_month - datetime.timedelta(days=1)),
                   ("weekly", this_monday - datetime.timedelta(days=7), this_monday - datetime.timedelta(days=1))]
        return [(kind, max(first, start), last) for kind, first, last in periods
                if last >= start and (kind != "yearly" or first >= stats.SEASON.date())]

    async def claim(self, guild_id, kind, first):
        row = await stats.fetchone(
            "INSERT INTO recap_log (guild_id, kind, period) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING RETURNING 1",
            (guild_id, kind, first))
        return row is not None

    @tasks.loop(minutes=5)
    async def ticker(self):
        if not stats.live():
            return
        await self.flush()
        today = stats.today()
        for guild_id, channel_id in list(self.channels.items()):
            guild = self.bot.get_guild(guild_id)
            channel = guild and guild.get_channel(channel_id)
            if channel is None:
                continue
            for kind, first, last in self.due(today):
                try:
                    if not await self.claim(guild_id, kind, first):
                        continue
                    if kind == "records":
                        await self.check_records(guild, channel, first)
                        continue
                    view, file = await self.build(guild, kind, first, last)
                    if view:
                        extra = {"file": file} if file else {}
                        await channel.send(view=view, allowed_mentions=PINGS, **extra)
                except Exception:
                    logger.exception("Recap %s for %s failed", kind, guild_id)
                    # Free the slot so the next tick tries again.
                    try:
                        await stats.execute("DELETE FROM recap_log WHERE guild_id = %s AND kind = %s AND period = %s",
                                            (guild_id, kind, first))
                    except Exception:
                        pass

    @ticker.error
    async def ticker_error(self, error):
        logger.error("Recap loop crashed: %r", error)
        self.ticker.restart()

    @ticker.before_loop
    async def before_ticker(self):
        await self.bot.wait_until_ready()

    # ─── COMMANDS ───────────────────────────────────────────

    @staticmethod
    def notice(text):
        container = card()
        container.add_text(text)
        view = discord.ui.DesignerView(timeout=None)
        view.add_item(container)
        return view

    @recap.command(description="Post weekly, monthly and yearly recaps in this channel")
    async def here(self, ctx):
        if not ctx.author.guild_permissions.administrator:
            await ctx.respond(view=self.notice("Only admins can set up recaps."), ephemeral=True)
            return
        if not ctx.channel.permissions_for(ctx.guild.me).send_messages:
            await ctx.respond(view=self.notice("I can't send messages in this channel."), ephemeral=True)
            return
        await stats.execute("""INSERT INTO recap_config (guild_id, channel_id) VALUES (%s, %s)
                               ON CONFLICT (guild_id) DO UPDATE SET channel_id = EXCLUDED.channel_id""",
                            (ctx.guild.id, ctx.channel.id))
        self.channels[ctx.guild.id] = ctx.channel.id
        await ctx.respond(view=self.notice(
            f"## {icon('i_ok')} Recaps will post here\n"
            f"- **Weekly**: every Monday at midnight IST · voice and games\n"
            f"- **Monthly**: on the 1st · voice, games and chat\n"
            f"- **Yearly**: on 1 January · the full year, first one for 2027\n"
            f"- **New records**: each morning, when someone beats a server best\n"
            f"-# Stats are collected from {stats.START_LABEL} in every channel. "
            "Only counts and times are kept, never message text."), ephemeral=True)

    @recap.command(description="Collect stats in this server, with or without a recap channel")
    async def track(self, ctx, state: discord.Option(str, "Turn stat collection on or off", choices=["on", "off"])):
        if not ctx.author.guild_permissions.administrator:
            await ctx.respond(view=self.notice("Only admins can change stat collection."), ephemeral=True)
            return
        if state == "on":
            await stats.execute("DELETE FROM untracked_guilds WHERE guild_id = %s", (ctx.guild.id,))
            self.untracked.discard(ctx.guild.id)
            text = (f"{icon('i_ok')} Stats are collected in this server.\n"
                    "-# Counts and event times only, never message text.")
        else:
            await stats.execute("INSERT INTO untracked_guilds VALUES (%s) ON CONFLICT DO NOTHING", (ctx.guild.id,))
            self.untracked.add(ctx.guild.id)
            text = (f"{icon('i_ok')} Stat collection is off here. The stats collected so far are kept."
                    + ("\n-# Recaps in this server will be empty until it is back on." if ctx.guild.id in self.channels
                       else ""))
        await ctx.respond(view=self.notice(text), ephemeral=True)

    @recap.command(description="Stop posting recaps in this server")
    async def off(self, ctx):
        if not ctx.author.guild_permissions.administrator:
            await ctx.respond(view=self.notice("Only admins can change recaps."), ephemeral=True)
            return
        await stats.execute("DELETE FROM recap_config WHERE guild_id = %s", (ctx.guild.id,))
        self.channels.pop(ctx.guild.id, None)
        await ctx.respond(view=self.notice(f"{icon('i_ok')} Recaps are off. The stats collected so far are kept."),
                          ephemeral=True)

    @recap.command(description="Preview a recap so far, visible only to you")
    async def preview(self, ctx, kind: discord.Option(str, "Which recap", choices=["weekly", "monthly", "yearly"])):
        if not ctx.author.guild_permissions.administrator:
            await ctx.respond(view=self.notice("Only admins can preview recaps."), ephemeral=True)
            return
        await ctx.defer(ephemeral=True)
        await self.flush()
        today = stats.today()
        first = {"weekly": today - datetime.timedelta(days=today.weekday()),
                 "monthly": today.replace(day=1), "yearly": today.replace(month=1, day=1)}[kind]
        view, file = await self.build(ctx.guild, kind, max(first, stats.START.date()), today)
        if view is None:
            await ctx.followup.send(view=self.notice(
                "Nothing to show yet. Stats fill in as people chat, play and join voice."), ephemeral=True)
            return
        if file:
            await ctx.followup.send(view=view, file=file, ephemeral=True, allowed_mentions=NO_PINGS)
        else:
            await ctx.followup.send(view=view, ephemeral=True, allowed_mentions=NO_PINGS)


def setup(bot):
    bot.add_cog(Recap(bot))
