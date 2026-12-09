import asyncio
from collections import defaultdict
from dataclasses import dataclass
import datetime
import io
import logging
import re
from time import monotonic, time

import discord
from discord.ext import commands, tasks

import stats
from ui import Pager, card, compact, icon, owner_only, rank_badge, stat_row

PAGE_SIZE = 10
# Each aligned row is 3 components and a card may hold 40, so the /game stats list shows 8.
CARD_PAGE_SIZE = 8
MAX_RESUME_GAP = 5 * 60
SESSION_GAP = 5 * 60
MIN_SESSION = 60
OLD_TABLE, TABLE = "game_playtime_dec2026", "game_playtime"
NO_PINGS = discord.AllowedMentions.none()
logger = logging.getLogger(__name__)

# Discord sends one game under several application IDs, and clip tools rename it
# ("VALORANT with Medal"), so games are matched by a cleaned-up name instead.
# Overlay apps rename the game they run on ("VALORANT with Medal"), consoles add the
# platform ("Roblox - Xbox") and stores add the edition. All of them are the same game.
OVERLAY = re.compile(r"\s+with\s+(medal|hone|outplayed|overwolf|insights)\s*$", re.IGNORECASE)
PLATFORM = re.compile(r"\s+[-–]\s+(xbox|xbox one|xbox series x\|s|playstation|ps4|ps5|nintendo switch|switch|"
                      r"android|ios|mobile|pc)\s*$", re.IGNORECASE)
EDITION = re.compile(r"\s+[-–]\s+[^-–]*\bedition\s*$", re.IGNORECASE)
MARKS = re.compile(r"[™®©]")
LAUNCHERS = {"tlauncher", "lunarclient", "sklauncher", "featherclient", "badlionclient",
             "prismlauncher", "minecraftlauncher", "modrinth", "modrinthapp", "essentialmod",
             "minecraftjavaedition", "minecraftbedrockedition"}
FIXED_TITLES = {"minecraft": "Minecraft"}
PAGES = {
    "overview": ("Overview", "i_activity"),
    "games": ("Top games", "i_queue"),
    "records": ("Records", "i_trophy"),
    "week": ("This week", "i_calendar"),
}


def clean_title(name):
    for pattern in (OVERLAY, PLATFORM, EDITION):
        name = pattern.sub("", name)
    return " ".join(MARKS.sub("", name).split())[:128]


def game_key(title):
    key = "".join(ch for ch in title.casefold() if ch.isalnum()) or title.casefold()
    return "minecraft" if key in LAUNCHERS or key.startswith("hypixel") else key


@dataclass(frozen=True)
class PlayingGame:
    name: str
    created_at: float | None = None


def playing(member):
    if member.bot or member.status in (discord.Status.offline, discord.Status.invisible):
        return {}
    games = {}
    for activity in member.activities:
        if activity.type != discord.ActivityType.playing or not activity.name:
            continue
        title = clean_title(activity.name)
        if not title:
            continue
        key = game_key(title)
        created_at = activity.created_at
        games.setdefault(key, PlayingGame(FIXED_TITLES.get(key, title),
                                          created_at.timestamp() if created_at else None))
    return games


def table():
    return TABLE if stats.season_live() else OLD_TABLE


# ─── CARDS ──────────────────────────────────────────────────

def header(member, subtitle):
    name = discord.utils.escape_markdown(member.display_name)
    return discord.ui.Section(
        discord.ui.TextDisplay(f"# {name}\n-# {icon('i_activity')} Game stats · {subtitle}"),
        accessory=discord.ui.Thumbnail(member.display_avatar.url))


def not_started(container, what):
    container.add_text(f"{icon('i_hourglass')} {what} start on **{stats.START_LABEL}**.\n"
                       "-# Daily game time is tracked from the new year.")


class GameStatsView(discord.ui.DesignerView):
    """One card with a page picker. build() fetches the data, so the view is made with
    `await GameStatsView.build(...)`."""

    def __init__(self, owner_id):
        super().__init__(timeout=300, disable_on_timeout=True)
        self.owner_id = owner_id
        self.file = None

    @classmethod
    async def build(cls, cog, owner_id, member, page="overview", index=0):
        self = cls(owner_id)
        self.cog, self.member, self.page, self.index = cog, member, page, index
        container = card()
        container.add_item(header(member, PAGES[page][0]))
        container.add_separator(divider=True)
        await getattr(self, f"_{page}")(container)
        container.add_item(self._picker())
        self.add_item(container)
        return self

    def _picker(self):
        select = discord.ui.Select(options=[
            discord.SelectOption(label=label, value=value, emoji=icon(emoji), default=value == self.page)
            for value, (label, emoji) in PAGES.items()])

        @owner_only(self.owner_id, "Run /game stats to open your own card.")
        async def pick(interaction):
            await self.show(interaction, select.values[0], 0)

        select.callback = pick
        row = discord.ui.ActionRow()
        row.add_item(select)
        return row

    async def show(self, interaction, page, index):
        view = await GameStatsView.build(self.cog, self.owner_id, self.member, page, index)
        await interaction.response.edit_message(
            view=view, files=[view.file] if view.file else [], attachments=[], allowed_mentions=NO_PINGS)
        self.stop()

    def _season_note(self):
        if stats.season_live():
            return "-# Since 1 January 2027 · Based on visible Discord activity"
        return (f"-# Counting since December 2026 · Totals reset on {stats.SEASON_LABEL}"
                " · Based on visible Discord activity")

    async def _overview(self, container):
        games = await self.cog.totals(self.member.id)
        total = sum(seconds for _, seconds in games)
        container.add_text(f"{icon('vc_time')} **Total game time** · {stats.duration(total)}")
        container.add_text(f"{icon('i_activity')} **Games played** · {len(games)}")
        now_playing = self.cog.now_playing(self.member.id)
        if now_playing:
            container.add_separator(divider=True)
            container.add_text("**Playing now**")
            for title, seconds in now_playing[:3]:
                container.add_item(stat_row(f"{icon('i_sparkles')} {discord.utils.escape_markdown(title)}",
                                            f"for {stats.duration(seconds)}"))
        container.add_separator(divider=True)
        if games:
            container.add_text("**Top games**")
            for rank, (title, seconds) in enumerate(games[:3], 1):
                container.add_item(stat_row(f"{rank_badge(rank)} **{discord.utils.escape_markdown(title)}**",
                                            stats.duration(seconds)))
        else:
            container.add_text("No game time tracked yet.")
        container.add_text(self._season_note())

    async def _games(self, container):
        games = await self.cog.totals(self.member.id)
        pages = max(1, -(-len(games) // CARD_PAGE_SIZE))
        index = max(0, min(self.index, pages - 1))
        if not games:
            container.add_text("No game time tracked yet.")
        else:
            start = index * CARD_PAGE_SIZE
            for rank, (title, seconds) in enumerate(games[start:start + CARD_PAGE_SIZE], start + 1):
                container.add_item(stat_row(f"{rank_badge(rank)} **{discord.utils.escape_markdown(title)}**",
                                            stats.duration(seconds)))
        container.add_separator(divider=True)
        container.add_text(f"-# Page {index + 1} of {pages} · {len(games)} games\n{self._season_note()}")
        if pages > 1:
            container.add_item(Pager(index, pages, self.owner_id,
                                     lambda interaction, page: self.show(interaction, "games", page),
                                     "Run /game stats to open your own card."))

    async def _records(self, container):
        if not stats.live():
            not_started(container, "Records")
            return
        best_day, best_game_day, most_games, longest = await self.cog.records(self.member.id)
        rows = [
            ("vc_time", "Most gaming in one day", best_day and
             f"{stats.duration(best_day[1])} · {stats.date_label(best_day[0])}"),
            ("i_activity", "Most time on one game in a day", best_game_day and
             f"{stats.duration(best_game_day[2])} · {discord.utils.escape_markdown(best_game_day[1])}"
             f" · {stats.date_label(best_game_day[0])}"),
            ("i_abacus", "Most games in one day", most_games and
             f"{most_games[1]} games · {stats.date_label(most_games[0])}"),
            ("i_trophy", "Longest session", longest and
             f"{stats.duration(longest[1])} · {discord.utils.escape_markdown(longest[0])}"
             f" · {stats.date_label(stats.day_of(longest[2]))}"),
        ]
        for emoji, label, value in rows:
            container.add_text(f"{icon(emoji)} **{label}**\n{value or '-# Nothing yet'}")

    async def _week(self, container):
        if not stats.live():
            not_started(container, "Weekly charts")
            return
        days = stats.week_days()
        per_day = await self.cog.week(self.member.id, days)
        values = [per_day.get(day, 0) for day in days]
        total = sum(values)
        png = await stats.render_bar_chart([f"{day:%a}" for day in days], values,
                                           value_text=stats.short_duration, highlight=len(days) - 1)
        self.file = discord.File(io.BytesIO(png), filename="week.png")
        container.add_item(discord.ui.MediaGallery(discord.MediaGalleryItem("attachment://week.png")))
        best = max(range(len(days)), key=lambda i: values[i])
        summary = f"{icon('vc_time')} **This week** · {stats.duration(total)}"
        if total:
            summary += f"\n{icon('i_trophy')} **Best day** · {days[best]:%A} · {stats.duration(values[best])}"
        container.add_text(summary + "\n-# Last 7 days, midnight to midnight IST")


class TopBoard(discord.ui.DesignerView):
    """A ranked list. rows are (id, seconds); resolve turns an id into the label shown."""

    def __init__(self, owner_id, title, subtitle, rows, resolve, hint, empty="Nobody has played this yet.", page=0):
        super().__init__(timeout=300, disable_on_timeout=True)
        pages = max(1, -(-len(rows) // PAGE_SIZE))
        page = max(0, min(page, pages - 1))
        container = card()
        container.add_text(f"## {icon('i_trophy')} {title}\n-# {subtitle}")
        container.add_separator(divider=True)
        start = page * PAGE_SIZE
        for rank, (uid, seconds) in enumerate(rows[start:start + PAGE_SIZE], start + 1):
            you = " · you" if uid == owner_id else ""
            label = resolve(uid)
            name, sub = label if isinstance(label, tuple) else (label, None)
            text = f"{rank_badge(rank)} **{name}**{you}" + (f"\n-# {sub}" if sub else "")
            container.add_item(stat_row(text, stats.duration(seconds)))
        if not rows:
            container.add_text(empty)
        own = next((i + 1 for i, (uid, _) in enumerate(rows) if uid == owner_id), 0)
        container.add_text(f"-# Page {page + 1} of {pages}" + (f" · your rank #{own}" if own else ""))
        if pages > 1:
            async def turn(interaction, target):
                await interaction.response.edit_message(
                    view=TopBoard(owner_id, title, subtitle, rows, resolve, hint, empty, target),
                    allowed_mentions=NO_PINGS)
                self.stop()
            container.add_item(Pager(page, pages, owner_id, turn, hint))
        self.add_item(container)


# ─── TRACKER ────────────────────────────────────────────────

class GameStats(commands.Cog):
    game = discord.SlashCommandGroup("game", "Game activity commands", guild_only=True)

    def __init__(self, bot):
        self.bot = bot
        self.sources = defaultdict(dict)
        # {user_id: {key: (PlayingGame, monotonic start of the unsaved stretch, session start)}}
        self.active = {}
        self.pending = {}
        self.pending_daily = {}
        self.recent = {}
        self.finished = []
        self.connected = False
        self.lock = asyncio.Lock()

    def cog_unload(self):
        self.checkpoint.cancel()
        self.bot.loop.create_task(self.flush(final=True))

    def credit(self, user_id, key, name, seconds):
        if seconds <= 0:
            return
        _, previous = self.pending.get((user_id, key), (name, 0))
        self.pending[user_id, key] = (name, previous + seconds)
        if stats.live():
            day_key = (user_id, stats.today(), key)
            _, previous = self.pending_daily.get(day_key, (name, 0))
            self.pending_daily[day_key] = (name, previous + seconds)

    def session_start(self, user_id, key, game):
        # A game that drops out of presence for a moment continues the same session.
        now = stats.now()
        recent = self.recent.pop((user_id, key), None)
        if recent and (now - recent[2]).total_seconds() <= SESSION_GAP:
            return recent[1]
        if game.created_at:
            started = datetime.datetime.fromtimestamp(game.created_at, stats.IST)
            if datetime.timedelta(0) <= now - started <= datetime.timedelta(hours=24):
                return started
        return now

    def update(self, user_id, guild_id, games, now):
        sources = self.sources[user_id]
        if games:
            sources[guild_id] = games
        else:
            sources.pop(guild_id, None)
        combined = {}
        for guild_games in sources.values():
            for key, game in guild_games.items():
                combined.setdefault(key, game)
        active = self.active.get(user_id, {})
        for key, (game, start, started) in active.items():
            if key not in combined:
                self.credit(user_id, key, game.name, now - start)
                self.recent[user_id, key] = (game.name, started, stats.now())
        if combined:
            self.active[user_id] = {
                key: (game, active[key][1], active[key][2]) if key in active
                else (game, now, self.session_start(user_id, key, game))
                for key, game in combined.items()}
        else:
            self.active.pop(user_id, None)
        if not sources:
            self.sources.pop(user_id, None)

    def now_playing(self, user_id):
        now = stats.now()
        return sorted(((game.name, (now - started).total_seconds())
                       for game, _, started in self.active.get(user_id, {}).values()),
                      key=lambda item: -item[1])

    def collect_sessions(self, final):
        now = stats.now()
        for (user_id, key), (title, started, ended) in list(self.recent.items()):
            if final or (now - ended).total_seconds() > SESSION_GAP:
                del self.recent[user_id, key]
                started = max(started, stats.START)
                seconds = int((ended - started).total_seconds())
                if stats.live(ended) and seconds >= MIN_SESSION:
                    self.finished.append((user_id, key, title, started, ended, seconds))

    async def save(self, final=False):
        now = monotonic()
        recorded_at = time()
        snapshots = []
        for user_id, games in self.active.items():
            for key, (game, start, started) in games.items():
                self.credit(user_id, key, game.name, now - start)
                games[key] = (game, now, started)
                if game.created_at is not None:
                    snapshots.append((user_id, key, game.created_at, recorded_at))
        self.collect_sessions(final)

        pending, self.pending = self.pending, {}
        daily, self.pending_daily = self.pending_daily, {}
        finished, self.finished = self.finished, []
        try:
            if pending:
                name = table()
                rows = [(uid, key, title, seconds) for (uid, key), (title, seconds) in pending.items()]
                await stats.execute(f"""
                    INSERT INTO {name} (member_id, game_key, title, seconds)
                    SELECT * FROM unnest(%s::bigint[], %s::text[], %s::text[], %s::float8[])
                    ON CONFLICT (member_id, game_key) DO UPDATE SET seconds = {name}.seconds + EXCLUDED.seconds
                """, [list(column) for column in zip(*rows)])
                pending = {}
            if daily:
                rows = [(uid, day, key, title, seconds) for (uid, day, key), (title, seconds) in daily.items()]
                await stats.execute("""
                    INSERT INTO game_daily (member_id, day, game_key, title, seconds)
                    SELECT * FROM unnest(%s::bigint[], %s::date[], %s::text[], %s::text[], %s::float8[])
                    ON CONFLICT (member_id, day, game_key) DO UPDATE SET seconds = game_daily.seconds + EXCLUDED.seconds
                """, [list(column) for column in zip(*rows)])
                daily = {}
            if finished:
                await stats.execute("""
                    INSERT INTO game_sessions (member_id, game_key, title, started, ended, seconds)
                    SELECT * FROM unnest(%s::bigint[], %s::text[], %s::text[], %s::timestamptz[],
                                         %s::timestamptz[], %s::int[])
                """, [list(column) for column in zip(*finished)])
                finished = []
            await stats.execute("DELETE FROM game_checkpoint")
            if snapshots:
                await stats.execute("""
                    INSERT INTO game_checkpoint SELECT * FROM unnest(%s::bigint[], %s::text[], %s::float8[], %s::float8[])
                    ON CONFLICT DO NOTHING
                """, [list(column) for column in zip(*snapshots)])
        finally:
            # Anything not written goes back in the queue for the next minute.
            for k, (title, seconds) in pending.items():
                self.credit_back(self.pending, k, title, seconds)
            for k, (title, seconds) in daily.items():
                self.credit_back(self.pending_daily, k, title, seconds)
            self.finished.extend(finished)

    @staticmethod
    def credit_back(store, k, title, seconds):
        _, previous = store.get(k, (title, 0))
        store[k] = (title, previous + seconds)

    async def resume_sessions(self, recorded_at):
        # Only bridge a short gap for the same Discord activity instance.
        for user_id, key, created_at, previous in await stats.fetchall(
                "SELECT member_id, game_key, created_at, recorded_at FROM game_checkpoint"):
            active = self.active.get(user_id, {}).get(key)
            elapsed = recorded_at - previous
            if active and active[0].created_at == created_at and 0 < elapsed <= MAX_RESUME_GAP:
                self.credit(user_id, key, active[0].name, elapsed)

    async def flush(self, final=False):
        if not self.connected:
            return
        async with self.lock:
            try:
                await self.save(final)
            except Exception:
                logger.exception("Could not save game playtime")

    @tasks.loop(minutes=1)
    async def checkpoint(self):
        await self.flush()

    def seed_guild(self, guild, now):
        if guild.unavailable:
            return
        for member in guild.members:
            if games := playing(member):
                self.update(member.id, guild.id, games, now)

    async def start(self):
        if not self.connected:
            self.connected = True
            now = monotonic()
            for guild in self.bot.guilds:
                self.seed_guild(guild, now)
            try:
                await self.resume_sessions(time())
            except Exception:
                logger.exception("Could not read game checkpoints")
            await self.flush()
        if not self.checkpoint.is_running():
            self.checkpoint.start()

    @commands.Cog.listener()
    async def on_ready(self):
        await self.start()

    @commands.Cog.listener()
    async def on_resumed(self):
        await self.start()

    @commands.Cog.listener()
    async def on_disconnect(self):
        if self.connected:
            await self.flush(final=True)
            self.connected = False
            self.active.clear()
            self.sources.clear()

    @commands.Cog.listener()
    async def on_presence_update(self, before, after):
        if not self.connected:
            return
        games = playing(after)
        if games or after.id in self.sources:
            self.update(after.id, after.guild.id, games, monotonic())

    @commands.Cog.listener()
    async def on_member_remove(self, member):
        if member.id in self.sources:
            self.update(member.id, member.guild.id, {}, monotonic())

    @commands.Cog.listener()
    async def on_guild_available(self, guild):
        if self.connected:
            self.seed_guild(guild, monotonic())

    def forget_guild(self, guild):
        now = monotonic()
        for user_id, sources in list(self.sources.items()):
            if guild.id in sources:
                self.update(user_id, guild.id, {}, now)

    @commands.Cog.listener()
    async def on_guild_unavailable(self, guild):
        self.forget_guild(guild)

    @commands.Cog.listener()
    async def on_guild_remove(self, guild):
        self.forget_guild(guild)

    # ─── QUERIES ────────────────────────────────────────────

    async def totals(self, user_id):
        totals = {key: (title, seconds) for key, title, seconds in await stats.fetchall(
            f"SELECT game_key, title, seconds FROM {table()} WHERE member_id = %s", (user_id,))}
        for (member_id, key), (title, seconds) in self.pending.items():
            if member_id == user_id:
                self.credit_back(totals, key, title, seconds)
        now = monotonic()
        for key, (game, start, _) in self.active.get(user_id, {}).items():
            self.credit_back(totals, key, game.name, now - start)
        return sorted(totals.values(), key=lambda game: (-game[1], game[0].casefold()))

    async def records(self, user_id):
        return await asyncio.gather(
            stats.fetchone("SELECT day, SUM(seconds) s FROM game_daily WHERE member_id = %s "
                           "GROUP BY day ORDER BY s DESC LIMIT 1", (user_id,)),
            stats.fetchone("SELECT day, title, seconds FROM game_daily WHERE member_id = %s "
                           "ORDER BY seconds DESC LIMIT 1", (user_id,)),
            stats.fetchone("SELECT day, COUNT(*) c FROM game_daily WHERE member_id = %s AND seconds >= 60 "
                           "GROUP BY day ORDER BY c DESC, day DESC LIMIT 1", (user_id,)),
            stats.fetchone("SELECT title, seconds, started FROM game_sessions WHERE member_id = %s "
                           "ORDER BY seconds DESC LIMIT 1", (user_id,)))

    async def week(self, user_id, days):
        per_day = defaultdict(float)
        for day, seconds in await stats.fetchall(
                "SELECT day, SUM(seconds) FROM game_daily WHERE member_id = %s AND day >= %s GROUP BY day",
                (user_id, days[0])):
            per_day[day] += seconds
        today = stats.today()
        for (member_id, day, _), (_, seconds) in self.pending_daily.items():
            if member_id == user_id:
                per_day[day] += seconds
        now = monotonic()
        for _, start, _ in self.active.get(user_id, {}).values():
            per_day[today] += now - start
        return per_day

    # ─── COMMANDS ───────────────────────────────────────────

    @game.command(description="See your tracked game time or another member’s")
    async def stats(self, ctx, member: discord.Option(discord.Member, "Member to look up. Defaults to you.",
                                                      required=False) = None):
        await ctx.defer()
        member = member or ctx.author
        view = await GameStatsView.build(self, ctx.author.id, member)
        await ctx.followup.send(view=view, allowed_mentions=NO_PINGS)

    async def game_choices(self, ctx: discord.AutocompleteContext):
        typed = clean_title(ctx.value or "")
        rows = await stats.fetchall(f"""
            SELECT game_key, mode() WITHIN GROUP (ORDER BY title), SUM(seconds) s FROM {table()}
            WHERE title ILIKE %s GROUP BY game_key ORDER BY s DESC LIMIT 25
        """, (f"%{typed}%",))
        return [discord.OptionChoice(name=title[:100], value=key[:100]) for key, title, _ in rows]

    @staticmethod
    def scope_filter(ctx, scope):
        """Game time is passive: it counts members who never talk here. So boards show this
        server's members unless global is asked for."""
        if scope == "global":
            return "", (), "Every server the bot is in"
        members = [m.id for m in ctx.guild.members if not m.bot]
        return "AND member_id = ANY(%s)", (members,), f"Members of {discord.utils.escape_markdown(ctx.guild.name)}"

    @game.command(description="Leaderboard of game time in this server, overall or for one game")
    async def top(self, ctx,
                  game: discord.Option(str, "Start typing a game name", required=False, autocomplete=game_choices) = None,
                  scope: discord.Option(str, "This server (default) or every server", required=False,
                                        choices=["server", "global"]) = "server"):
        await ctx.defer()
        name = table()
        where, args, subtitle = self.scope_filter(ctx, scope)
        if game:
            key = game_key(clean_title(game))
            title = await stats.fetchone(
                f"SELECT mode() WITHIN GROUP (ORDER BY title) FROM {name} WHERE game_key = %s", (key,))
            if not title or not title[0]:
                await ctx.followup.send(view=GameNotice(f"Nobody has played **{discord.utils.escape_markdown(game)}** yet."),
                                        ephemeral=True)
                return
            heading = f"Top {discord.utils.escape_markdown(title[0])} players"
            rows = await stats.fetchall(
                f"SELECT member_id, seconds FROM {name} WHERE game_key = %s {where} ORDER BY seconds DESC LIMIT 100",
                (key, *args))
        else:
            heading = "Top gamers"
            rows = await stats.fetchall(
                f"SELECT member_id, SUM(seconds) s FROM {name} WHERE TRUE {where} "
                "GROUP BY member_id ORDER BY s DESC LIMIT 100", args)
        guild = ctx.guild

        def resolve(uid):
            person = (guild.get_member(uid) if guild else None) or self.bot.get_user(uid)
            return discord.utils.escape_markdown(person.display_name) if person else "Unknown user"

        await ctx.followup.send(view=TopBoard(ctx.author.id, heading, subtitle, rows, resolve,
                                              "Run /game top to page through it yourself."),
                                allowed_mentions=NO_PINGS)

    @game.command(description="Most played games in this server")
    async def popular(self, ctx, scope: discord.Option(str, "This server (default) or every server", required=False,
                                                       choices=["server", "global"]) = "server"):
        await ctx.defer()
        where, args, subtitle = self.scope_filter(ctx, scope)
        rows = await stats.fetchall(f"""
            SELECT game_key, mode() WITHIN GROUP (ORDER BY title), SUM(seconds) s, COUNT(DISTINCT member_id)
            FROM {table()} WHERE TRUE {where} GROUP BY game_key ORDER BY s DESC LIMIT 100""", args)
        labels = {key: (discord.utils.escape_markdown(title), f"{players} {'player' if players == 1 else 'players'}")
                  for key, title, _, players in rows}
        await ctx.followup.send(view=TopBoard(
            ctx.author.id, "Most played games", subtitle, [(key, seconds) for key, _, seconds, _ in rows],
            labels.get, "Run /game popular to page through it yourself.", "No game time tracked yet."),
            allowed_mentions=NO_PINGS)


class GameNotice(discord.ui.DesignerView):
    def __init__(self, text):
        super().__init__(timeout=None)
        container = card()
        container.add_text(text)
        self.add_item(container)


def setup(bot):
    cog = GameStats(bot)
    bot.add_cog(cog)
    if bot.is_ready():
        bot.loop.create_task(cog.start())
