"""Shared storage and helpers for game, voice and chat stats.

Days run midnight to midnight IST. Daily rows, sessions, pairs and chat counts are only
written from START. Game totals reset at SEASON, and the yearly recap covers whole
seasons only, so the first one is 2027.
"""
import asyncio
from contextlib import asynccontextmanager
import datetime
import io
import os

import aiopg
from psycopg2.extras import register_uuid

register_uuid()
from PIL import Image, ImageDraw, ImageFont

IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
START = datetime.datetime.fromisoformat(os.getenv("STATS_START", "2026-12-08T00:00:00+05:30"))
START_LABEL = "8 December 2026"
SEASON = datetime.datetime.fromisoformat(os.getenv("STATS_SEASON", "2027-01-01T00:00:00+05:30"))
SEASON_LABEL = "1 January 2027"

DSN = (f"dbname={os.getenv('POSTGRES_DB')} user={os.getenv('POSTGRES_USER')} "
       f"password={os.getenv('POSTGRES_PASSWORD')} host={os.getenv('POSTGRES_HOST')} "
       f"port={os.getenv('POSTGRES_PORT', 5432)} sslmode=require")

SCHEMA = [
    """CREATE TABLE IF NOT EXISTS game_playtime_dec2026 (
        member_id BIGINT NOT NULL, game_key TEXT NOT NULL, title TEXT NOT NULL,
        seconds DOUBLE PRECISION NOT NULL DEFAULT 0, PRIMARY KEY (member_id, game_key))""",
    """CREATE TABLE IF NOT EXISTS game_playtime (
        member_id BIGINT NOT NULL, game_key TEXT NOT NULL, title TEXT NOT NULL,
        seconds DOUBLE PRECISION NOT NULL DEFAULT 0, PRIMARY KEY (member_id, game_key))""",
    """CREATE TABLE IF NOT EXISTS game_checkpoint (
        member_id BIGINT NOT NULL, game_key TEXT NOT NULL, created_at DOUBLE PRECISION NOT NULL,
        recorded_at DOUBLE PRECISION NOT NULL, PRIMARY KEY (member_id, game_key))""",
    """CREATE TABLE IF NOT EXISTS game_daily (
        member_id BIGINT NOT NULL, day DATE NOT NULL, game_key TEXT NOT NULL, title TEXT NOT NULL,
        seconds DOUBLE PRECISION NOT NULL DEFAULT 0, PRIMARY KEY (member_id, day, game_key))""",
    """CREATE TABLE IF NOT EXISTS game_sessions (
        id BIGSERIAL PRIMARY KEY, member_id BIGINT NOT NULL, game_key TEXT NOT NULL,
        title TEXT NOT NULL, started TIMESTAMPTZ NOT NULL, ended TIMESTAMPTZ NOT NULL,
        seconds INTEGER NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS game_sessions_member ON game_sessions (member_id, seconds DESC)",
    """CREATE TABLE IF NOT EXISTS vc_daily (
        guild_id BIGINT NOT NULL, user_id BIGINT NOT NULL, day DATE NOT NULL,
        seconds INTEGER NOT NULL DEFAULT 0, mic INTEGER NOT NULL DEFAULT 0,
        stream INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (guild_id, user_id, day))""",
    "CREATE INDEX IF NOT EXISTS vc_daily_user ON vc_daily (user_id, day)",
    """CREATE TABLE IF NOT EXISTS vc_hours (
        guild_id BIGINT NOT NULL, user_id BIGINT NOT NULL, month DATE NOT NULL,
        hour SMALLINT NOT NULL, seconds INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (guild_id, user_id, month, hour))""",
    """CREATE TABLE IF NOT EXISTS vc_sessions (
        id BIGSERIAL PRIMARY KEY, guild_id BIGINT NOT NULL, user_id BIGINT NOT NULL,
        started TIMESTAMPTZ NOT NULL, ended TIMESTAMPTZ NOT NULL, seconds INTEGER NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS vc_sessions_user ON vc_sessions (user_id, seconds DESC)",
    """CREATE TABLE IF NOT EXISTS vc_pairs (
        guild_id BIGINT NOT NULL, user_a BIGINT NOT NULL, user_b BIGINT NOT NULL,
        month DATE NOT NULL, seconds INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (guild_id, user_a, user_b, month))""",
    """CREATE TABLE IF NOT EXISTS chat_daily (
        guild_id BIGINT NOT NULL, user_id BIGINT NOT NULL, day DATE NOT NULL,
        messages INTEGER NOT NULL DEFAULT 0, words INTEGER NOT NULL DEFAULT 0,
        attachments INTEGER NOT NULL DEFAULT 0, replies INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (guild_id, user_id, day))""",
    *[f"ALTER TABLE chat_daily ADD COLUMN IF NOT EXISTS {column} INTEGER NOT NULL DEFAULT 0"
      for column in ("images", "videos", "gifs", "stickers", "links", "emojis", "mentions", "mentioned",
                     "voice_notes", "edits")],
    """CREATE TABLE IF NOT EXISTS chat_emojis (
        guild_id BIGINT NOT NULL, month DATE NOT NULL, emoji TEXT NOT NULL,
        count INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (guild_id, month, emoji))""",
    """CREATE TABLE IF NOT EXISTS chat_channels (
        guild_id BIGINT NOT NULL, channel_id BIGINT NOT NULL, day DATE NOT NULL,
        messages INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (guild_id, channel_id, day))""",
    """CREATE TABLE IF NOT EXISTS chat_hours (
        guild_id BIGINT NOT NULL, user_id BIGINT NOT NULL, month DATE NOT NULL,
        hour SMALLINT NOT NULL, messages INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (guild_id, user_id, month, hour))""",
    """CREATE TABLE IF NOT EXISTS chat_pairs (
        guild_id BIGINT NOT NULL, user_a BIGINT NOT NULL, user_b BIGINT NOT NULL,
        month DATE NOT NULL, count INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (guild_id, user_a, user_b, month))""",
    """CREATE TABLE IF NOT EXISTS chat_sessions (
        id BIGSERIAL PRIMARY KEY, guild_id BIGINT NOT NULL, channel_id BIGINT NOT NULL,
        started TIMESTAMPTZ NOT NULL, ended TIMESTAMPTZ NOT NULL,
        messages INTEGER NOT NULL, people INTEGER NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS chat_reactions (
        guild_id BIGINT NOT NULL, user_id BIGINT NOT NULL, month DATE NOT NULL,
        given INTEGER NOT NULL DEFAULT 0, received INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (guild_id, user_id, month))""",
    # Raw event logs for Wrapped: one row per event, metadata only, never message text.
    """CREATE TABLE IF NOT EXISTS log_messages (
        message_id BIGINT PRIMARY KEY, guild_id BIGINT NOT NULL, channel_id BIGINT NOT NULL,
        parent_id BIGINT, author_id BIGINT NOT NULL, at TIMESTAMPTZ NOT NULL, chars INTEGER NOT NULL,
        words INTEGER NOT NULL, images SMALLINT NOT NULL, videos SMALLINT NOT NULL, gifs SMALLINT NOT NULL,
        files SMALLINT NOT NULL, stickers SMALLINT NOT NULL, voice_note BOOLEAN NOT NULL,
        link_domains TEXT[] NOT NULL, emojis TEXT[] NOT NULL, mentions BIGINT[] NOT NULL,
        reply_to BIGINT, has_poll BOOLEAN NOT NULL, embeds SMALLINT NOT NULL,
        edits INTEGER NOT NULL DEFAULT 0, deleted_at TIMESTAMPTZ)""",
    "CREATE INDEX IF NOT EXISTS log_messages_guild_at ON log_messages (guild_id, at)",
    "CREATE INDEX IF NOT EXISTS log_messages_author_at ON log_messages (author_id, at)",
    """CREATE TABLE IF NOT EXISTS log_reactions (
        guild_id BIGINT NOT NULL, channel_id BIGINT NOT NULL, message_id BIGINT NOT NULL,
        user_id BIGINT NOT NULL, author_id BIGINT, emoji TEXT NOT NULL, at TIMESTAMPTZ NOT NULL,
        removed BOOLEAN NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS log_reactions_guild_at ON log_reactions (guild_id, at)",
    """CREATE TABLE IF NOT EXISTS log_voice (
        guild_id BIGINT NOT NULL, user_id BIGINT NOT NULL, channel_id BIGINT,
        kind TEXT NOT NULL, at TIMESTAMPTZ NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS log_voice_guild_at ON log_voice (guild_id, at)",
    """CREATE TABLE IF NOT EXISTS log_presence (
        user_id BIGINT NOT NULL, status TEXT NOT NULL, platforms TEXT NOT NULL, at TIMESTAMPTZ NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS log_presence_user_at ON log_presence (user_id, at)",
    """CREATE TABLE IF NOT EXISTS presence_daily (
        user_id BIGINT NOT NULL, day DATE NOT NULL, status TEXT NOT NULL, platforms TEXT NOT NULL,
        seconds DOUBLE PRECISION NOT NULL DEFAULT 0, PRIMARY KEY (user_id, day, status, platforms))""",
    """CREATE TABLE IF NOT EXISTS log_activity (
        user_id BIGINT NOT NULL, kind TEXT NOT NULL, name TEXT NOT NULL, details TEXT, state TEXT,
        started TIMESTAMPTZ NOT NULL, ended TIMESTAMPTZ NOT NULL, seconds INTEGER NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS log_activity_user ON log_activity (user_id, started)",
    """CREATE TABLE IF NOT EXISTS log_spotify (
        user_id BIGINT NOT NULL, track_id TEXT NOT NULL, title TEXT NOT NULL, artists TEXT[] NOT NULL,
        album TEXT, track_seconds INTEGER, started TIMESTAMPTZ NOT NULL, listened INTEGER NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS log_spotify_user ON log_spotify (user_id, started)",
    """CREATE TABLE IF NOT EXISTS log_music (
        guild_id BIGINT NOT NULL, requester_id BIGINT, title TEXT NOT NULL, author TEXT, source TEXT,
        track_seconds INTEGER, listeners BIGINT[] NOT NULL, started TIMESTAMPTZ NOT NULL,
        ended TIMESTAMPTZ, end_reason TEXT)""",
    """CREATE TABLE IF NOT EXISTS log_typing (
        guild_id BIGINT NOT NULL, user_id BIGINT NOT NULL, day DATE NOT NULL, hour SMALLINT NOT NULL,
        count INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (guild_id, user_id, day, hour))""",
    """CREATE TABLE IF NOT EXISTS log_events (
        guild_id BIGINT, user_id BIGINT, kind TEXT NOT NULL, at TIMESTAMPTZ NOT NULL,
        channel_id BIGINT, target_id BIGINT, detail TEXT, value DOUBLE PRECISION)""",
    "CREATE INDEX IF NOT EXISTS log_events_kind_at ON log_events (kind, at)",
    "CREATE TABLE IF NOT EXISTS untracked_guilds (guild_id BIGINT PRIMARY KEY)",
    """CREATE TABLE IF NOT EXISTS infinite_vc (
        guild_id BIGINT PRIMARY KEY, channel_id BIGINT NOT NULL, since TIMESTAMPTZ NOT NULL DEFAULT now())""",
    """CREATE TABLE IF NOT EXISTS recap_config (
        guild_id BIGINT PRIMARY KEY, channel_id BIGINT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS recap_log (
        guild_id BIGINT NOT NULL, kind TEXT NOT NULL, period DATE NOT NULL,
        PRIMARY KEY (guild_id, kind, period))""",
    """CREATE TABLE IF NOT EXISTS stat_records (
        guild_id BIGINT NOT NULL, record TEXT NOT NULL, user_id BIGINT,
        value DOUBLE PRECISION NOT NULL, day DATE, detail TEXT,
        PRIMARY KEY (guild_id, record))""",
    """CREATE TABLE IF NOT EXISTS telemetry_batches (
        batch_id UUID PRIMARY KEY, applied_at TIMESTAMPTZ NOT NULL DEFAULT now())""",
    "ALTER TABLE log_reactions ADD COLUMN IF NOT EXISTS event_id UUID",
    "CREATE UNIQUE INDEX IF NOT EXISTS log_reactions_event_id ON log_reactions (event_id)",
    "ALTER TABLE log_voice ADD COLUMN IF NOT EXISTS event_id UUID",
    "CREATE UNIQUE INDEX IF NOT EXISTS log_voice_event_id ON log_voice (event_id)",
    "ALTER TABLE log_activity ADD COLUMN IF NOT EXISTS event_id UUID",
    "CREATE UNIQUE INDEX IF NOT EXISTS log_activity_event_id ON log_activity (event_id)",
    "ALTER TABLE log_spotify ADD COLUMN IF NOT EXISTS event_id UUID",
    "CREATE UNIQUE INDEX IF NOT EXISTS log_spotify_event_id ON log_spotify (event_id)",
    "ALTER TABLE log_events ADD COLUMN IF NOT EXISTS event_id UUID",
    "CREATE UNIQUE INDEX IF NOT EXISTS log_events_event_id ON log_events (event_id)",
    "ALTER TABLE log_music ADD COLUMN IF NOT EXISTS event_id UUID",
    "CREATE UNIQUE INDEX IF NOT EXISTS log_music_event_id ON log_music (event_id)",
]

_pool = None
_pool_lock = asyncio.Lock()
_schema_ready = False


async def pool():
    global _pool, _schema_ready
    async with _pool_lock:
        if _pool is None or _pool.closed:
            _pool = await aiopg.create_pool(DSN, minsize=1, maxsize=5)
        if not _schema_ready:
            async with _pool.acquire() as conn:
                async with conn.cursor() as cur:
                    for sql in SCHEMA:
                        await cur.execute(sql)
            _schema_ready = True
    return _pool


@asynccontextmanager
async def transaction():
    async with (await pool()).acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute("BEGIN")
            try:
                yield cur
                await cur.execute("COMMIT")
            except BaseException:
                await cur.execute("ROLLBACK")
                raise


async def execute(sql, params=None):
    async with (await pool()).acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(sql, params)


async def fetchone(sql, params=None):
    async with (await pool()).acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(sql, params)
            return await cur.fetchone()


async def fetchall(sql, params=None):
    async with (await pool()).acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(sql, params)
            return await cur.fetchall()


async def insert_many(prefix, rows, suffix="", chunk=500):
    """INSERT many rows in one round trip per chunk. psycopg2 escapes each row; lists become
    Postgres arrays, which unnest() cannot do for array columns."""
    if not rows:
        return
    template = "(" + ", ".join(["%s"] * len(rows[0])) + ")"
    async with (await pool()).acquire() as conn:
        async with conn.cursor() as cur:
            for start in range(0, len(rows), chunk):
                values = b", ".join(cur.mogrify(template, row) for row in rows[start:start + chunk])
                await cur.execute(prefix.encode() + b" VALUES " + values + b" " + suffix.encode())


def now():
    return datetime.datetime.now(IST)


def live(at=None):
    return (at or now()) >= START


def season_live(at=None):
    return (at or now()) >= SEASON


def today():
    return now().date()


def day_of(moment):
    return moment.astimezone(IST).date()


def month_of(day):
    return day.replace(day=1)


def week_days(end=None):
    end = end or today()
    return [end - datetime.timedelta(days=offset) for offset in range(6, -1, -1)]


def duration(seconds):
    seconds = int(seconds)
    minutes, _ = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    days, hours = divmod(hours, 24)
    if days:
        return f"{days}d {hours}h {minutes}m"
    if hours:
        return f"{hours}h {minutes}m"
    return f"{minutes}m" if minutes else f"{seconds}s"


def date_label(day):
    return f"{day.day} {day:%b %Y}"


# ─── CHARTS ─────────────────────────────────────────────────
# Drawn at 2x and scaled down, on a transparent canvas so they sit on any Discord theme.

_FONT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cogs", "assests",
                     "OpenSans-VariableFont_wdth,wght.ttf")
_RAMP = [(45, 226, 196), (88, 101, 242), (180, 92, 255)]
_TEXT = (148, 155, 164, 255)
_EMPTY = (148, 155, 164, 70)


def _font(size, bold=False):
    font = ImageFont.truetype(_FONT, size)
    try:
        font.set_variation_by_name("Bold" if bold else "Regular")
    except (OSError, ValueError):
        pass
    return font


def _ramp(t):
    seg = (len(_RAMP) - 1) * max(0.0, min(1.0, t))
    i = min(int(seg), len(_RAMP) - 2)
    a, b, f = _RAMP[i], _RAMP[i + 1], seg - i
    return tuple(round(a[k] + (b[k] - a[k]) * f) for k in range(3)) + (255,)


def bar_chart(labels, values, value_text=duration, highlight=None):
    """PNG bytes of a bar chart. highlight is the index drawn in full colour; the rest
    are lit along the teal-to-purple ramp of the sound-wave bar."""
    ss, width, height = 2, 900, 340
    w, h = width * ss, height * ss
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    label_font, value_font = _font(26 * ss), _font(24 * ss, bold=True)
    top, bottom = 60 * ss, h - 56 * ss
    n = max(1, len(values))
    slot = w / n
    bar_w = min(slot * 0.56, 90 * ss)
    peak = max(values) if values and max(values) > 0 else 1
    for i, (label, value) in enumerate(zip(labels, values)):
        cx = slot * (i + 0.5)
        x0, x1 = cx - bar_w / 2, cx + bar_w / 2
        bar_h = (bottom - top) * value / peak
        if value <= 0:
            draw.rounded_rectangle((x0, bottom - 10 * ss, x1, bottom), radius=5 * ss, fill=_EMPTY)
        else:
            colour = _ramp(i / max(1, n - 1))
            if highlight is not None and i != highlight:
                colour = colour[:3] + (190,)
            draw.rounded_rectangle((x0, bottom - max(bar_h, 12 * ss), x1, bottom),
                                   radius=min(bar_w / 2, 18 * ss), fill=colour)
            text = value_text(value)
            tw = draw.textlength(text, font=value_font)
            draw.text((cx - tw / 2, bottom - max(bar_h, 12 * ss) - 36 * ss), text,
                      font=value_font, fill=_TEXT)
        lw = draw.textlength(label, font=label_font)
        draw.text((cx - lw / 2, bottom + 12 * ss), label, font=label_font, fill=_TEXT)
    out = io.BytesIO()
    img.resize((width, height), Image.LANCZOS).save(out, "PNG", optimize=True)
    return out.getvalue()


async def render_bar_chart(*args, **kwargs):
    return await asyncio.get_running_loop().run_in_executor(None, lambda: bar_chart(*args, **kwargs))


def short_duration(seconds):
    hours = seconds / 3600
    if hours >= 10:
        return f"{hours:.0f}h"
    if hours >= 1:
        return f"{hours:.1f}h".replace(".0h", "h")
    return f"{seconds / 60:.0f}m"
