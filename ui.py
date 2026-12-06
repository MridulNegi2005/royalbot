"""Shared look for every card the bot sends.

Cards are Components V2 containers with no accent colour: the coloured side bar is what
made the old embeds look like embeds. Icons are the bot's own custom emojis, found by name
once at startup. Each one falls back to a standard emoji until its custom version is
uploaded, so a missing upload never breaks a card.
"""
import discord

FALLBACK = {
    "i_help": "❓", "i_ok": "✅", "i_no": "❌", "i_hourglass": "⏳", "i_ping": "📶",
    "i_settings": "⚙️", "i_sparkles": "✨", "i_link": "🔗", "i_calendar": "📅", "i_id": "🪪",
    "i_user": "👤", "i_members": "👥", "i_crown": "👑", "i_server": "🗄️", "i_channel": "#️⃣",
    "i_voice": "🔊", "i_megaphone": "📢", "i_gem": "💎", "i_shield": "🛡️", "i_role": "🎖️",
    "i_robot": "🤖", "i_activity": "🎮", "i_server_icon": "🏰", "i_hammer": "🔨", "i_boot": "👢",
    "i_mute": "🔇", "i_warn": "⚠️", "i_eraser": "🧽", "i_broom": "🧹", "i_snail": "🐌",
    "i_tag": "🏷️", "i_chat": "💬", "i_weather": "⛅", "i_thermo": "🌡️", "i_drop": "💧",
    "i_gauge": "⏲️", "i_bell": "🔔", "i_star": "⭐", "i_trophy": "🏆", "i_chart": "📈",
    "i_music": "🎵", "i_queue": "📜", "i_history": "🕘", "i_gift": "🎁", "i_ticket": "🎟️",
    "i_envelope": "✉️", "i_inbox": "📥", "i_outbox": "📤", "i_lock": "🔒", "i_unlock": "🔓",
    "i_trash": "🗑️", "i_pencil": "✏️", "i_door_in": "🚪", "i_door_out": "🚶", "i_image": "🖼️",
    "i_camera": "📷", "i_abacus": "🧮", "i_party": "🎉", "i_down": "⬇️", "i_up": "⬆️",
    "vc_time": "⏱️", "vc_mic": "🎤", "vc_stream": "📺", "vc_sessions": "🎧", "vc_streak": "🔥",
}

_icons = {}


async def load_icons(bot):
    """Map icon names to '<:name:id>'. Discord renders a custom emoji from its id; the name
    is only how we find it, so a re-upload needs no code change."""
    found = {}
    try:
        for emoji in await bot.fetch_emojis():
            if emoji.name in FALLBACK:
                found[emoji.name] = str(emoji)
    except discord.HTTPException as e:
        print(f"[ui] could not list the bot's emojis: {e}")
    _icons.clear()
    _icons.update(found)
    print(f"[ui] custom icons: {len(found)} of {len(FALLBACK)}")


def icon(name):
    return _icons.get(name) or FALLBACK.get(name, "")


MEDALS = {1: "🥇", 2: "🥈", 3: "🥉"}


def rank_badge(rank):
    return MEDALS.get(rank, f"`{rank:>2}`")


def compact(num):
    if abs(num) < 1000:
        return str(int(num))
    for suffix in ("K", "M", "B"):
        num /= 1000
        # Round before deciding, or 999,999 prints as 1000K instead of 1M.
        if abs(round(num, 1)) < 1000 or suffix == "B":
            return f"{num:.1f}".rstrip("0").rstrip(".") + suffix


def card():
    return discord.ui.Container()


def view(*items, timeout=None):
    v = discord.ui.DesignerView(timeout=timeout)
    for item in items:
        v.add_item(item)
    return v
