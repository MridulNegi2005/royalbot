import discord
from discord.commands import slash_command, Option
from discord.ext import commands, tasks
from discord.ext.commands.cog import Cog
import asyncio
import math
import datetime
import itertools
from collections import defaultdict
import time
import io
import aiopg
from PIL import Image, ImageFont, ImageDraw
from easy_pil import Editor, Canvas, load_image_async

import stats
from ui import Pager, QuietView, icon as ui_icon, owner_only, rank_badge, stat_row


# ─── DATABASE CONFIG ─────────────────────────────────────────
import os
DSN = f"dbname={os.getenv('POSTGRES_DB')} user={os.getenv('POSTGRES_USER')} password={os.getenv('POSTGRES_PASSWORD')} host={os.getenv('POSTGRES_HOST')} port={os.getenv('POSTGRES_PORT', 5432)} sslmode=require"


# ─── XP RATES ───────────────────────────────────────────────
BASE_XP_PER_MIN = 2        # Just sitting in VC (muted)
MIC_XP_PER_MIN = 5         # Mic unmuted (replaces base)
STREAM_BONUS_PER_MIN = 3   # Bonus on top for streaming

PAGE_SIZE = 10

# Sound-wave progress bar, 12 segments left to right: swN is segment N lit, sxN the same
# segment greyed out, so the wave keeps its shape. Images are in cogs/assests/vcbar;
# upload them as the bot's emojis under exactly these names.
WAVE_SEGMENTS = 12
WAVE_EMOJI = [f"{kind}{i}" for kind in ("sw", "sx") for i in range(1, WAVE_SEGMENTS + 1)]

# Custom stat icons (cogs/assests/vcicons), found by name like the wave. Each one falls back
# to the standard emoji on its own until it is uploaded.
STAT_ICONS = {"vc_time": "⏱️", "vc_mic": "🎤", "vc_stream": "📺", "vc_sessions": "📊", "vc_streak": "🔥"}
CUSTOM_EMOJI = WAVE_EMOJI + list(STAT_ICONS)


def vc_level_from_xp(xp):
    """Same formula as chat levelling: level = int(0.2 * sqrt(xp))"""
    return int(0.2 * math.sqrt(xp))


def xp_for_level(level):
    """Inverse: XP needed to reach a given level."""
    return int((level / 0.2) ** 2)


def level_progress(xp):
    level = vc_level_from_xp(xp)
    floor, ceiling = xp_for_level(level), xp_for_level(level + 1)
    ratio = (xp - floor) / (ceiling - floor) if ceiling > floor else 0.0
    return level, floor, ceiling, max(0.0, min(ratio, 1.0))


def progress_bar(ratio, emojis=None):
    # Full only at 100%, so 96% does not look like a finished level.
    lit = min(round(ratio * WAVE_SEGMENTS), WAVE_SEGMENTS if ratio >= 1 else WAVE_SEGMENTS - 1)
    if emojis and all(name in emojis for name in WAVE_EMOJI):
        return "".join(emojis[f"sw{i}" if i <= lit else f"sx{i}"] for i in range(1, WAVE_SEGMENTS + 1))
    width = 16
    pos = min(width - 1, round(ratio * (width - 1)))
    return "━" * pos + "●" + "─" * (width - 1 - pos)


def human_format(num):
    num = float('{:.4g}'.format(num))
    magnitude = 0
    while abs(num) >= 1000:
        magnitude += 1
        num /= 1000.0
    return '{}{}'.format('{:f}'.format(num).rstrip('0').rstrip('.'), ['', ' K', ' M', ' B', ' T'][magnitude])


def compact(num):
    if abs(num) < 1000:
        return str(int(num))
    for suffix in ("K", "M", "B"):
        num /= 1000
        # Round before deciding, or 999,999 prints as 1000K instead of 1M.
        if abs(round(num, 1)) < 1000 or suffix == "B":
            return f"{num:.1f}".rstrip("0").rstrip(".") + suffix


def format_duration(seconds):
    """Convert seconds to a human-readable duration string."""
    if seconds < 60:
        return f"{seconds}s"
    minutes = seconds // 60
    hours = minutes // 60
    mins = minutes % 60
    if hours > 0:
        days = hours // 24
        hrs = hours % 24
        if days > 0:
            return f"{days}d {hrs}h {mins}m"
        return f"{hrs}h {mins}m"
    return f"{mins}m"


def plural(n, word):
    return f"{n} {word}{'' if n == 1 else 's'}"


# ─── COMPONENTS V2 CARDS ────────────────────────────────────
# No colour on the containers: an accent bar is what made the old embeds look like embeds.

VC_PAGES = {
    "overview": ("Overview", "i_voice"),
    "records": ("Records", "i_trophy"),
    "activity": ("Activity", "i_calendar"),
    "buddies": ("VC buddies", "i_members"),
}
NO_PINGS = discord.AllowedMentions.none()
UTC = datetime.timezone.utc
# Buddy time grows with the square of the people in a call, so big rooms are skipped.
PAIR_CAP = 25


def add_overview(container, data, emojis):
    level, floor, ceiling, ratio = level_progress(data["vc_xp"])
    total = data["total_vc_time"]

    def share(part):
        return f" · {part / total * 100:.0f}%" if total else ""

    def icon(name):
        return (emojis or {}).get(name, STAT_ICONS[name])

    container.add_text(
        f"**Progress to level {level + 1}**\n"
        f"{progress_bar(ratio, emojis)} {ratio * 100:.0f}%\n"
        f"-# {compact(data['vc_xp'] - floor)} / {compact(ceiling - floor)} XP · "
        f"{compact(data['vc_xp'])} XP total")
    # One TextDisplay per stat: inside a single block the emoji are as tall as the
    # line, so the rows touched. Separate blocks get the container's own spacing.
    container.add_separator(divider=True)
    container.add_text(f"{icon('vc_time')} **Time in voice** · {format_duration(total)}")
    container.add_text(f"{icon('vc_mic')} **Mic on** · "
                       f"{format_duration(data['total_mic_time'])}{share(data['total_mic_time'])}")
    container.add_text(f"{icon('vc_stream')} **Streaming** · "
                       f"{format_duration(data['total_stream_time'])}{share(data['total_stream_time'])}")
    container.add_text(f"{icon('vc_sessions')} **Sessions** · {data['total_sessions']}")
    container.add_separator(divider=True)
    container.add_text(
        f"{icon('vc_streak')} **Streak** · {plural(data['current_streak'], 'day')}"
        f" · best {plural(data['longest_streak'], 'day')}")


def not_started(container, what):
    container.add_text(f"{ui_icon('i_hourglass')} {what} start on **{stats.START_LABEL}**.\n"
                       "-# Daily voice time is tracked from the new year.")


class VcStatsView(QuietView):
    def __init__(self, owner_id):
        super().__init__(timeout=300, disable_on_timeout=True)
        self.owner_id = owner_id
        self.file = None

    @classmethod
    async def build(cls, cog, owner_id, user, data, rank, page="overview"):
        page = page if page in VC_PAGES else "overview"
        self = cls(owner_id)
        self.cog, self.user, self.data, self.rank, self.page = cog, user, data, rank, page
        level = vc_level_from_xp(data["vc_xp"])
        container = discord.ui.Container()
        container.add_item(discord.ui.Section(
            discord.ui.TextDisplay(
                f"# {discord.utils.escape_markdown(user.display_name)}\n"
                f"-# Voice level {level} · #{rank} across every server"),
            accessory=discord.ui.Thumbnail(user.display_avatar.url)))
        container.add_separator(divider=True)
        if page == "overview":
            add_overview(container, data, await cog._custom_emojis())
        else:
            await getattr(self, f"_{page}")(container)
        select = discord.ui.Select(options=[
            discord.SelectOption(label=label, value=value, emoji=ui_icon(emoji), default=value == page)
            for value, (label, emoji) in VC_PAGES.items()])

        @owner_only(owner_id, "Run /vcstats to open your own card.")
        async def pick(interaction):
            view = await VcStatsView.build(cog, owner_id, user, data, rank, select.values[0])
            await interaction.response.edit_message(
                view=view, files=[view.file] if view.file else [], attachments=[], allowed_mentions=NO_PINGS)
            self.stop()

        select.callback = pick
        row = discord.ui.ActionRow()
        row.add_item(select)
        container.add_item(row)
        self.add_item(container)
        return self

    async def _records(self, container):
        if not stats.live():
            not_started(container, "Records")
            return
        session, day, stream_day = await self.cog._vc_records(self.user.id)
        rows = [
            ("vc_sessions", "Longest session", session and
             f"{stats.duration(session[0])} · {stats.date_label(stats.day_of(session[1]))}"),
            ("vc_time", "Most voice in one day", day and
             f"{stats.duration(day[1])} · {stats.date_label(day[0])}"),
            ("vc_stream", "Most streaming in one day", stream_day and stream_day[1] and
             f"{stats.duration(stream_day[1])} · {stats.date_label(stream_day[0])}"),
        ]
        current = self.cog.active_sessions.get(self.user.id)
        if current:
            running = (datetime.datetime.utcnow() - current["joined_at"]).total_seconds()
            rows.append(("i_sparkles", "Current session", stats.duration(running)))
        for emoji, label, value in rows:
            container.add_text(f"{ui_icon(emoji)} **{label}**\n{value or '-# Nothing yet'}")

    async def _activity(self, container):
        if not stats.live():
            not_started(container, "Activity charts")
            return
        days = stats.week_days()
        per_day = await self.cog._vc_week(self.user.id, days[0])
        values = [per_day.get(day, (0, 0))[0] for day in days]
        mic = sum(per_day.get(day, (0, 0))[1] for day in days)
        total = sum(values)
        png = await stats.render_bar_chart([f"{day:%a}" for day in days], values,
                                           value_text=stats.short_duration, highlight=len(days) - 1)
        self.file = discord.File(io.BytesIO(png), filename="voice_week.png")
        container.add_item(discord.ui.MediaGallery(discord.MediaGalleryItem("attachment://voice_week.png")))
        lines = [f"{ui_icon('vc_time')} **This week** · {stats.duration(total)}"]
        if total:
            best = max(range(len(days)), key=lambda i: values[i])
            lines.append(f"{ui_icon('vc_mic')} **Mic on** · {mic / total * 100:.0f}%")
            lines.append(f"{ui_icon('i_trophy')} **Best day** · {days[best]:%A} · {stats.duration(values[best])}")
        lines.append(f"{ui_icon('vc_streak')} **Streak** · {plural(self.data['current_streak'], 'day')}")
        container.add_text("\n".join(lines) + "\n-# Last 7 days, midnight to midnight IST")

    async def _buddies(self, container):
        if not stats.live():
            not_started(container, "VC buddies")
            return
        rows = await self.cog._vc_buddies(self.user.id, self.user.guild.id)
        if not rows:
            container.add_text("No time in voice with other people yet.")
            return
        container.add_text("**Who you spend the most voice time with**")
        for rank, (uid, seconds) in enumerate(rows[:8], 1):
            container.add_item(stat_row(f"{rank_badge(rank)} **{self.cog._name(uid, self.user.guild)}**",
                                        stats.duration(seconds)))
        container.add_text("-# Time in the same call, both not deafened")


class VcBoard:
    def __init__(self, rows, owner_id, resolve):
        self.rows = rows
        self.owner_id = owner_id
        self.resolve = resolve
        self.owner_rank = next((i + 1 for i, (uid, _) in enumerate(rows) if uid == owner_id), 0)
        self.pages = max(1, math.ceil(len(rows) / PAGE_SIZE))

    def rows_for(self, page):
        start = page * PAGE_SIZE
        for rank, (uid, xp) in enumerate(self.rows[start:start + PAGE_SIZE], start=start + 1):
            you = " · you" if uid == self.owner_id else ""
            yield stat_row(f"{rank_badge(rank)} **{self.resolve(uid)}**{you}\n"
                           f"-# Level {vc_level_from_xp(xp)}", f"{compact(xp)} XP")


class VcBoardView(QuietView):
    def __init__(self, board, page=0):
        super().__init__(timeout=300)
        page = max(0, min(page, board.pages - 1))
        container = discord.ui.Container()
        container.add_text(f"## {ui_icon('i_voice')} Voice Leaderboard\n-# Time in voice counts from every server the bot is in")
        container.add_separator(divider=True)
        for row in board.rows_for(page):
            container.add_item(row)
        footer = f"-# Page {page + 1} of {board.pages}"
        if board.owner_rank:
            footer += f" · your rank #{board.owner_rank}"
        container.add_text(footer)
        if board.pages > 1:
            async def turn(interaction, target):
                await interaction.response.edit_message(view=VcBoardView(board, target), allowed_mentions=NO_PINGS)
                self.stop()
            container.add_item(Pager(page, board.pages, board.owner_id, turn,
                                     "Run /vcleaderboard yourself to page through it."))
        self.add_item(container)


class VCLevelling(commands.Cog):
    """Voice Chat levelling system — tracks VC time, mic usage, streaming, and awards XP.

    XP is per user, not per server: the table is keyed on user_id alone, so time in
    voice anywhere the bot is present adds to the same total."""

    def __init__(self, bot):
        self.bot = bot
        self.pool = None  # aiopg connection pool, created async in before_xp_tick

        # {user_id: session dict from _new_session}. A user is in one voice channel
        # at a time across all of Discord, so one session per user is enough.
        self.active_sessions = {}

        self.custom = {}
        self._custom_checked = 0.0
        self._pair_tick = None

        # Start the XP loop (pool + table creation happens in before_xp_tick)
        self.xp_tick_loop.start()

    async def _custom_emojis(self):
        """Wave and stat emojis by name -> '<:name:id>': the bot's own first, then any server's.

        Discord renders a custom emoji from its id; the name is only how we find it, so a
        re-upload needs no code change. Rechecked at most once a minute until all of them
        exist, so an upload takes effect without a restart."""
        if len(self.custom) == len(CUSTOM_EMOJI):
            return self.custom
        now = time.monotonic()
        if now - self._custom_checked < 60:
            return self.custom
        self._custom_checked = now
        found = {}
        try:
            for emoji in await self.bot.fetch_emojis():
                if emoji.name in CUSTOM_EMOJI:
                    found.setdefault(emoji.name, str(emoji))
        except discord.HTTPException as e:
            print(f"[vc_levelling] could not list the bot's emojis: {e}")
        for emoji in self.bot.emojis:
            if emoji.name in CUSTOM_EMOJI:
                found.setdefault(emoji.name, str(emoji))
        self.custom = found
        print(f"[vc_levelling] custom emojis found: {len(found)} of {len(CUSTOM_EMOJI)}")
        return found

    # ─── DATABASE HELPERS (aiopg) ────────────────────────────

    async def _ensure_pool(self):
        """Create the connection pool if it doesn't exist or is closed."""
        if self.pool is None or self.pool.closed:
            self.pool = await aiopg.create_pool(DSN, minsize=1, maxsize=5)
            print("[vc_levelling] DB connection pool created.")

    async def _db_execute(self, sql, params=None):
        """Execute a query and return nothing."""
        await self._ensure_pool()
        async with self.pool.acquire() as conn:
            async with conn.cursor() as cur:
                await cur.execute(sql, params)

    async def _db_fetchone(self, sql, params=None):
        """Execute a query and return one row."""
        await self._ensure_pool()
        async with self.pool.acquire() as conn:
            async with conn.cursor() as cur:
                await cur.execute(sql, params)
                return await cur.fetchone()

    async def _db_fetchall(self, sql, params=None):
        """Execute a query and return all rows."""
        await self._ensure_pool()
        async with self.pool.acquire() as conn:
            async with conn.cursor() as cur:
                await cur.execute(sql, params)
                return await cur.fetchall()

    async def _ensure_table(self):
        """Create the vc_levelling table if it doesn't exist."""
        await self._db_execute("""
            CREATE TABLE IF NOT EXISTS vc_levelling (
                user_id BIGINT PRIMARY KEY,
                vc_xp INTEGER DEFAULT 0,
                total_vc_time INTEGER DEFAULT 0,
                total_mic_time INTEGER DEFAULT 0,
                total_stream_time INTEGER DEFAULT 0,
                total_sessions INTEGER DEFAULT 0,
                current_streak INTEGER DEFAULT 0,
                longest_streak INTEGER DEFAULT 0,
                last_vc_date DATE
            )
        """)

    def cog_unload(self):
        """Clean up when cog is unloaded."""
        self.xp_tick_loop.cancel()
        if self.pool and not self.pool.closed:
            self.pool.close()
            print("[vc_levelling] DB connection pool closed.")

    def _is_eligible(self, member, voice_state):
        """Check if a member is eligible for XP (not deafened, not alone/only bots)."""
        if voice_state is None or voice_state.channel is None:
            return False
        # Self-deafened = 0 XP
        if voice_state.self_deaf or voice_state.deaf:
            return False
        # Check if alone or only with bots
        human_members = [m for m in voice_state.channel.members if not m.bot]
        if len(human_members) <= 1:
            return False
        return True

    async def _get_user_data(self, user_id):
        """Fetch user data from DB, returns dict or None."""
        row = await self._db_fetchone('SELECT * FROM vc_levelling WHERE user_id = %s', (user_id,))
        if row:
            return {
                "user_id": row[0],
                "vc_xp": row[1],
                "total_vc_time": row[2],
                "total_mic_time": row[3],
                "total_stream_time": row[4],
                "total_sessions": row[5],
                "current_streak": row[6],
                "longest_streak": row[7],
                "last_vc_date": row[8],
            }
        return None

    def _name(self, uid, guild=None):
        person = (guild.get_member(uid) if guild else None) or self.bot.get_user(uid)
        return discord.utils.escape_markdown(person.display_name) if person else "Unknown user"

    async def _vc_records(self, user_id):
        return await asyncio.gather(
            stats.fetchone('SELECT seconds, started FROM vc_sessions WHERE user_id = %s '
                           'ORDER BY seconds DESC LIMIT 1', (user_id,)),
            stats.fetchone('SELECT day, SUM(seconds) s FROM vc_daily WHERE user_id = %s '
                           'GROUP BY day ORDER BY s DESC LIMIT 1', (user_id,)),
            stats.fetchone('SELECT day, SUM(stream) s FROM vc_daily WHERE user_id = %s '
                           'GROUP BY day ORDER BY s DESC LIMIT 1', (user_id,)))

    async def _vc_week(self, user_id, first_day):
        return {day: (seconds, mic) for day, seconds, mic in await stats.fetchall(
            'SELECT day, SUM(seconds), SUM(mic) FROM vc_daily WHERE user_id = %s AND day >= %s GROUP BY day',
            (user_id, first_day))}

    async def _vc_buddies(self, user_id, guild_id):
        return await stats.fetchall("""
            SELECT CASE WHEN user_a = %(u)s THEN user_b ELSE user_a END other, SUM(seconds) s
            FROM vc_pairs WHERE guild_id = %(g)s AND (user_a = %(u)s OR user_b = %(u)s)
            GROUP BY other ORDER BY s DESC LIMIT 10""", {"u": user_id, "g": guild_id})

    async def _rank_of(self, xp):
        row = await self._db_fetchone('SELECT COUNT(*) + 1 FROM vc_levelling WHERE vc_xp > %s', (xp,))
        return row[0] if row else 1

    async def _update_streak(self, user_id):
        """Update the streak for a user based on today's date, in one statement."""
        today = datetime.date.today()
        new_streak = """CASE
                    WHEN last_vc_date = %(today)s THEN current_streak
                    WHEN last_vc_date = %(yesterday)s THEN current_streak + 1
                    ELSE 1 END"""
        await self._db_execute(
            f"""UPDATE vc_levelling SET
                current_streak = {new_streak},
                longest_streak = GREATEST(longest_streak, {new_streak}),
                last_vc_date = %(today)s
            WHERE user_id = %(uid)s""",
            {"today": today, "yesterday": today - datetime.timedelta(days=1), "uid": user_id})

    # ─── SESSIONS ─────────────────────────────────────────────

    @staticmethod
    def _new_session(voice_state, now):
        mic = not (voice_state.self_mute or voice_state.mute)
        return {
            "guild_id": voice_state.channel.guild.id,
            "joined_at": now,
            "last_tick": now,
            "mic_on": mic,
            "mic_on_since": now if mic else None,
            "streaming": bool(voice_state.self_stream),
            "streaming_since": now if voice_state.self_stream else None,
            "xp_carry": 0.0,
        }

    async def _record_session(self, user_id, session, ended):
        started = max(session["joined_at"].replace(tzinfo=UTC), stats.START)
        ended = ended.replace(tzinfo=UTC)
        seconds = int((ended - started).total_seconds())
        if stats.live(ended) and seconds >= 60:
            await self._db_execute(
                'INSERT INTO vc_sessions (guild_id, user_id, started, ended, seconds) VALUES (%s, %s, %s, %s, %s)',
                (session["guild_id"], user_id, started, ended, seconds))

    async def _start_session(self, member, voice_state, now, count_session):
        await self._db_execute(
            'INSERT INTO vc_levelling (user_id, total_sessions) VALUES (%s, %s) '
            'ON CONFLICT (user_id) DO UPDATE SET total_sessions = vc_levelling.total_sessions + EXCLUDED.total_sessions',
            (member.id, 1 if count_session else 0))
        old = self.active_sessions.get(member.id)
        self.active_sessions[member.id] = self._new_session(voice_state, now)
        if old is not None:
            # Joined a call in another server before that server's leave event arrived.
            await self._settle(member.id, old, now)
            await self._record_session(member.id, old, now)
        if count_session:
            await self._update_streak(member.id)

    async def _settle(self, user_id, session, now, member=None, voice_state=None):
        """Credit everything since the last settle in one UPDATE.

        The session clocks move forward before the first await, so a leave event
        landing while the minute tick is mid-write cannot credit the same seconds twice.
        Clocks advance by whole credited seconds rather than jumping to now, and XP
        keeps its fraction, so nothing is lost to rounding: a 59.9 second tick used to
        pay 1 XP instead of 2 at the base rate."""
        elapsed = int((now - session["last_tick"]).total_seconds())
        if elapsed <= 0:
            return
        session["last_tick"] += datetime.timedelta(seconds=elapsed)

        mic_secs = 0
        if session["mic_on"] and session["mic_on_since"]:
            mic_secs = max(0, int((now - session["mic_on_since"]).total_seconds()))
            session["mic_on_since"] += datetime.timedelta(seconds=mic_secs)

        stream_secs = 0
        if session["streaming"] and session["streaming_since"]:
            stream_secs = max(0, int((now - session["streaming_since"]).total_seconds()))
            session["streaming_since"] += datetime.timedelta(seconds=stream_secs)

        xp = 0
        if member is not None and self._is_eligible(member, voice_state):
            rate = MIC_XP_PER_MIN if session["mic_on"] else BASE_XP_PER_MIN
            if session["streaming"]:
                rate += STREAM_BONUS_PER_MIN
            exact = rate * elapsed / 60 + session["xp_carry"]
            xp = int(exact)
            session["xp_carry"] = exact - xp

        sql = ('UPDATE vc_levelling SET total_vc_time = total_vc_time + %(e)s, '
               'total_mic_time = total_mic_time + %(m)s, total_stream_time = total_stream_time + %(s)s, '
               'vc_xp = vc_xp + %(xp)s WHERE user_id = %(uid)s RETURNING vc_xp')
        local = stats.now()
        if stats.live(local):
            sql = f"""WITH totals AS ({sql}),
                daily AS (INSERT INTO vc_daily (guild_id, user_id, day, seconds, mic, stream)
                          VALUES (%(g)s, %(uid)s, %(day)s, %(e)s, %(m)s, %(s)s)
                          ON CONFLICT (guild_id, user_id, day) DO UPDATE SET
                          seconds = vc_daily.seconds + EXCLUDED.seconds, mic = vc_daily.mic + EXCLUDED.mic,
                          stream = vc_daily.stream + EXCLUDED.stream),
                hours AS (INSERT INTO vc_hours (guild_id, user_id, month, hour, seconds)
                          VALUES (%(g)s, %(uid)s, %(month)s, %(hour)s, %(e)s)
                          ON CONFLICT (guild_id, user_id, month, hour) DO UPDATE SET
                          seconds = vc_hours.seconds + EXCLUDED.seconds)
                SELECT vc_xp FROM totals"""
        row = await self._db_fetchone(sql, {
            "e": elapsed, "m": mic_secs, "s": stream_secs, "xp": xp, "uid": user_id,
            "g": session["guild_id"], "day": local.date(), "month": stats.month_of(local.date()),
            "hour": local.hour})

        if row and xp and member is not None:
            level_after = vc_level_from_xp(row[0])
            if level_after > vc_level_from_xp(row[0] - xp):
                await self._announce_level(member, level_after)

    async def _announce_level(self, member, level):
        guild = member.guild
        channel = guild.system_channel
        if channel is None:
            channel = next((ch for ch in guild.text_channels
                            if ch.permissions_for(guild.me).send_messages), None)
        if channel is None:
            return
        try:
            await channel.send(f"Congratulations {member.mention}, you just reached VC level {level}!",
                               delete_after=None if level % 5 == 0 else 60)
        except discord.HTTPException:
            pass

    # ─── VOICE STATE LISTENER ─────────────────────────────────

    @Cog.listener("on_voice_state_update")
    async def on_voice_state_update(self, member, before, after):
        """Track joins, leaves, mute and stream changes in every server the bot is in."""
        if member.bot:
            return

        now = datetime.datetime.utcnow()
        session = self.active_sessions.get(member.id)

        # Left voice. Moving from one server's call to another's fires a leave in the old
        # server and a join in the new one in either order, so a leave only ends the
        # session if it belongs to the server that sent it.
        if after.channel is None:
            if session is not None and session["guild_id"] == member.guild.id:
                del self.active_sessions[member.id]
                await self._settle(member.id, session, now)
                await self._record_session(member.id, session, now)
            return

        # Joined, joined in another server, or a join the bot missed while reconnecting.
        if session is None or session["guild_id"] != member.guild.id:
            await self._start_session(member, after, now, count_session=before.channel is None)
            return

        # Same server: mute, deafen, stream, or a move to another channel.
        mic_now_on = not (after.self_mute or after.mute)
        stream_now_on = after.self_stream

        if session["mic_on"] and not mic_now_on:
            if session["mic_on_since"]:
                mic_secs = int((now - session["mic_on_since"]).total_seconds())
                if mic_secs > 0:
                    await self._db_execute(
                        'UPDATE vc_levelling SET total_mic_time = total_mic_time + %s WHERE user_id = %s',
                        (mic_secs, member.id)
                    )
            session["mic_on_since"] = None
        elif not session["mic_on"] and mic_now_on:
            session["mic_on_since"] = now
        session["mic_on"] = mic_now_on

        if session["streaming"] and not stream_now_on:
            if session["streaming_since"]:
                stream_secs = int((now - session["streaming_since"]).total_seconds())
                if stream_secs > 0:
                    await self._db_execute(
                        'UPDATE vc_levelling SET total_stream_time = total_stream_time + %s WHERE user_id = %s',
                        (stream_secs, member.id)
                    )
            session["streaming_since"] = None
        elif not session["streaming"] and stream_now_on:
            session["streaming_since"] = now
        session["streaming"] = stream_now_on

    # ─── BACKGROUND XP TASK ──────────────────────────────────

    @tasks.loop(seconds=60)
    async def xp_tick_loop(self):
        """Every 60 seconds, award XP to eligible users in VC."""
        now = datetime.datetime.utcnow()
        channels = defaultdict(list)
        for user_id, session in list(self.active_sessions.items()):
            guild = self.bot.get_guild(session["guild_id"])
            member = guild.get_member(user_id) if guild else None
            voice = member.voice if member else None
            if voice is None or voice.channel is None:
                # The leave event never arrived, e.g. across a gateway reconnect. The old
                # loop kept adding voice time for people who were no longer in a call.
                if self.active_sessions.get(user_id) is session:
                    del self.active_sessions[user_id]
                    await self._record_session(user_id, session, session["last_tick"])
                continue
            await self._settle(user_id, session, now, member, voice)
            if not (voice.self_deaf or voice.deaf or isinstance(voice.channel, discord.StageChannel)
                    or voice.channel == guild.afk_channel or len(voice.channel.members) > PAIR_CAP):
                channels[guild.id, voice.channel.id].append(user_id)
        await self._add_pairs(channels, now)

    async def _add_pairs(self, channels, now):
        seconds = min(120, int((now - self._pair_tick).total_seconds())) if self._pair_tick else 60
        self._pair_tick = now
        local = stats.now()
        if not stats.live(local) or seconds <= 0:
            return
        month = stats.month_of(local.date())
        rows = [(guild_id, a, b, month, seconds)
                for (guild_id, _), users in channels.items()
                for a, b in itertools.combinations(sorted(users), 2)]
        if rows:
            await stats.execute("""
                INSERT INTO vc_pairs (guild_id, user_a, user_b, month, seconds)
                SELECT * FROM unnest(%s::bigint[], %s::bigint[], %s::bigint[], %s::date[], %s::int[])
                ON CONFLICT (guild_id, user_a, user_b, month) DO UPDATE SET seconds = vc_pairs.seconds + EXCLUDED.seconds
            """, [list(column) for column in zip(*rows)])

    @xp_tick_loop.error
    async def xp_tick_error(self, error):
        # tasks.loop stops for good on an unhandled exception, so XP would silently
        # stop being awarded until the next restart.
        print(f"[vc_levelling] xp loop crashed: {error!r}")
        self.xp_tick_loop.restart()

    @xp_tick_loop.before_loop
    async def before_xp_tick(self):
        await self.bot.wait_until_ready()
        await self._ensure_pool()
        await self._ensure_table()
        await stats.pool()
        # Pick up everyone already in a call, in every server.
        now = datetime.datetime.utcnow()
        for guild in self.bot.guilds:
            for channel in guild.voice_channels + guild.stage_channels:
                for member in channel.members:
                    voice = member.voice
                    if member.bot or voice is None or voice.channel is None:
                        continue
                    if member.id in self.active_sessions:
                        continue
                    self.active_sessions[member.id] = self._new_session(voice, now)
                    await self._db_execute(
                        'INSERT INTO vc_levelling (user_id) VALUES (%s) ON CONFLICT (user_id) DO NOTHING',
                        (member.id,))

    # ─── RANK CARD GENERATOR ──────────────────────────────────

    async def _get_user_theme(self, user_id):
        """Get the user's theme and overlay preference from the chat levelling table."""
        try:
            row = await self._db_fetchone('SELECT "theme", "overlay" FROM levelling WHERE "user" = %s', (user_id,))
            if row:
                return int(row[0]), str(row[1])
        except Exception:
            pass
        return 1, "True"  # Default theme

    async def _generate_vc_level_card(self, user, xp, level, rank, percentage, interval_2, theme, overlay_option):
        """Generate a rank card image — same visual style as chat levelling."""
        # Theme backgrounds / colors (same as levelling.py)
        backgrounds = {
            1: ("cogs/assests/background1.png", '#17F3F6', "cogs/assests/overlay1.png", '#ffffff'),
            2: ("cogs/assests/background2.png", '#ff1f97', "cogs/assests/overlay1.png", '#11ebf2'),
            3: ("cogs/assests/background3.png", '#ff1f97', "cogs/assests/overlay1.png", '#11ebf2'),
            4: ("cogs/assests/background4.png", '#ff5145', "cogs/assests/overlay1.png", '#11ebf2'),
            5: ("cogs/assests/background5.png", '#ff1f97', "cogs/assests/overlay2.png", '#11ebf2'),
        }
        bg_path, bcolor, overlay_path, name_color = backgrounds.get(theme, backgrounds[1])

        background = Editor(bg_path)
        overlay = Editor(overlay_path)
        avatar = await load_image_async(str(user.display_avatar.url))
        avatar = Editor(avatar).resize((177, 177)).circle_image()
        overlay = Editor(overlay).resize((230, 230))

        square = Canvas((500, 500), "#06FFBF")
        square = Editor(square)
        square.rotate(30, expand=True)

        background.paste(square.image, (600, -250))
        background.paste(avatar.image, (38, 40))
        if overlay_option == "True":
            background.paste(overlay.image, (10, 15))

        background.rectangle((265, 210), width=710, height=30, fill="white", radius=20)
        background.bar(
            (265, 210),
            max_width=710,
            height=30,
            percentage=percentage,
            fill="#FF4242",
            radius=20,
        )
        background.rectangle((240, 20), width=5, height=211, fill=bcolor)

        # Progress bar positions
        bar_offset_x = 265
        bar_offset_y = 210

        background = Image.open(background.image_bytes)
        draw = ImageDraw.Draw(background)

        # Fonts (same as levelling.py)
        big_font = ImageFont.FreeTypeFont("cogs/assests/ABeeZee-Regular.otf", 60)
        xp_font = ImageFont.FreeTypeFont("cogs/assests/LemonMilk.ttf", 25)
        small_font = ImageFont.FreeTypeFont("cogs/assests/ABeeZee-Regular.otf", 30)
        name_font = ImageFont.FreeTypeFont("cogs/assests/seguiemj.ttf", 35)

        # Right upper part — Level
        text_bbox = draw.textbbox((0, 0), str(level), font=big_font)
        text_size = (text_bbox[2] - text_bbox[0], text_bbox[3] - text_bbox[1])
        offset_x = 1000 - 15 - text_size[0]
        offset_y = 10
        draw.text((offset_x, offset_y), str(level), font=big_font, fill="#11ebf2")

        text_bbox = draw.textbbox((0, 0), "LEVEL", font=small_font)
        text_size = (text_bbox[2] - text_bbox[0], text_bbox[3] - text_bbox[1])
        offset_x -= text_size[0] + 5
        draw.text((offset_x, offset_y + 27), "LEVEL", font=small_font, fill="#11ebf2")

        # Rank
        text_bbox = draw.textbbox((0, 0), f"#{rank}", font=big_font)
        text_size = (text_bbox[2] - text_bbox[0], text_bbox[3] - text_bbox[1])
        offset_x -= text_size[0] + 15
        draw.text((offset_x, offset_y), f"#{rank}", font=big_font, fill="#fff")

        text_bbox = draw.textbbox((0, 0), "RANK", font=small_font)
        text_size = (text_bbox[2] - text_bbox[0], text_bbox[3] - text_bbox[1])
        offset_x -= text_size[0] + 5
        draw.text((offset_x, offset_y + 27), "RANK", font=small_font, fill="#fff")

        # XP text
        text_bbox = draw.textbbox((0, 0), f"/ {human_format(interval_2)} XP", font=small_font)
        text_size = (text_bbox[2] - text_bbox[0], text_bbox[3] - text_bbox[1])
        offset_x = 980 - text_size[0]
        offset_y = bar_offset_y - text_size[1] - 10
        draw.text((offset_x, offset_y), f"/ {human_format(interval_2)} XP", font=xp_font, fill="#727175")

        text_bbox = draw.textbbox((0, 0), f"{human_format(xp)}", font=xp_font)
        text_size = (text_bbox[2] - text_bbox[0], text_bbox[3] - text_bbox[1])
        offset_x -= text_size[0] + 8
        draw.text((offset_x, offset_y), f"{human_format(xp)}", font=xp_font, fill="#fff")

        # Name
        text_bbox = draw.textbbox((0, 0), user.name, font=name_font)
        text_size = (text_bbox[2] - text_bbox[0], text_bbox[3] - text_bbox[1])
        offset_x = bar_offset_x
        offset_y = bar_offset_y - text_size[1] - 5
        draw.text((offset_x, offset_y), user.name, font=name_font, fill='#FF4242', stroke_width=1, stroke_fill='#FF4242')

        # Save to buffer
        with io.BytesIO() as image_binary:
            background.save(image_binary, 'PNG')
            image_binary.seek(0)
            return discord.File(fp=image_binary, filename='VC_Level.png')

    # ─── SLASH COMMANDS ───────────────────────────────────────

    @slash_command(description="Check your VC level!")
    async def vclevel(self, ctx, user: Option(discord.Member, "Member whose VC rank you want to see", required=False, default=None)):
        await ctx.defer()
        if user is None:
            user = ctx.author

        data = await self._get_user_data(user.id)
        if data is None:
            await ctx.send_followup(f"{user.mention} hasn't spent any time in VC yet!", allowed_mentions=NO_PINGS)
            return

        xp = data["vc_xp"]
        # The old level 0 branch divided by 75 while the next level sits at 25 XP,
        # so a new user's bar never got past a third.
        level, _, interval_2, ratio = level_progress(xp)
        rank = await self._rank_of(xp)
        theme, overlay_option = await self._get_user_theme(user.id)

        file = await self._generate_vc_level_card(user, xp, level, rank, ratio * 100, interval_2, theme, overlay_option)
        await ctx.send_followup(file=file)

    @slash_command(description="View detailed VC stats!")
    async def vcstats(self, ctx, user: Option(discord.Member, "Member whose VC stats you want to see", required=False, default=None)):
        await ctx.defer()
        if user is None:
            user = ctx.author

        data = await self._get_user_data(user.id)
        if data is None:
            await ctx.send_followup(f"{user.mention} hasn't spent any time in VC yet!", allowed_mentions=NO_PINGS)
            return

        rank = await self._rank_of(data["vc_xp"])
        view = await VcStatsView.build(self, ctx.author.id, user, data, rank)
        await ctx.send_followup(view=view, allowed_mentions=NO_PINGS)

    @slash_command(description="View VC XP leaderboard!")
    async def vcleaderboard(self, ctx):
        await ctx.defer()

        rows = await self._db_fetchall(
            'SELECT user_id, vc_xp FROM vc_levelling WHERE vc_xp > 0 ORDER BY vc_xp DESC, user_id')
        if not rows:
            await ctx.send_followup("No one has earned VC XP yet!")
            return

        guild = ctx.guild

        def resolve(uid):
            # The board spans every server, so most names will not be members here.
            person = (guild.get_member(uid) if guild else None) or self.bot.get_user(uid)
            return discord.utils.escape_markdown(person.display_name) if person else "Unknown user"

        board = VcBoard([(r[0], r[1]) for r in rows], ctx.author.id, resolve)
        await ctx.send_followup(view=VcBoardView(board), allowed_mentions=NO_PINGS)


def setup(bot):
    bot.add_cog(VCLevelling(bot))
