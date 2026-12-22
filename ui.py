"""Shared look for every card the bot sends.

Cards are Components V2 containers with no accent colour: the coloured side bar is what
made the old embeds look like embeds. Icons are the bot's own custom emojis, found by name
once at startup. Each one falls back to a standard emoji until its custom version is
uploaded, so a missing upload never breaks a card.
"""
import contextlib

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
    "r1": "🥇", "r2": "🥈", "r3": "🥉",
    "nav_first": "⏮️", "nav_prev": "◀️", "nav_next": "▶️", "nav_last": "⏭️",
    **{f"n{d}": "" for d in range(10)},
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
    """Medal for the top three, then the rank in digit emojis (11 is n1 n1). Plain
    numbers until every digit is uploaded, so a half-uploaded set never mixes styles."""
    if rank in MEDALS:
        return icon(f"r{rank}")
    if all(f"n{d}" in _icons for d in range(10)):
        return "".join(_icons[f"n{d}"] for d in str(rank))
    return f"`{rank:>2}`"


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


class Pager(discord.ui.ActionRow):
    """First, back, next and last buttons. Only owner_id may turn the page; turn(interaction,
    page) does the edit. Other users get hint privately."""

    def __init__(self, page, pages, owner_id, turn, hint):
        super().__init__()
        self.owner_id, self.turn, self.hint = owner_id, turn, hint
        last = pages - 1
        for name, target, disabled in (("nav_first", 0, page == 0), ("nav_prev", page - 1, page == 0),
                                       ("nav_next", page + 1, page >= last), ("nav_last", last, page >= last)):
            button = discord.ui.Button(emoji=icon(name), style=discord.ButtonStyle.secondary, disabled=disabled)
            button.callback = self._press(target)
            self.add_item(button)

    def _press(self, page):
        async def callback(interaction):
            if interaction.user.id != self.owner_id:
                await interaction.response.send_message(self.hint, ephemeral=True)
                return
            await self.turn(interaction, page)
        return callback


def owner_only(owner_id, hint):
    """Wrap a component callback so only owner_id can use it."""
    def wrap(func):
        async def callback(interaction):
            if interaction.user.id != owner_id:
                await interaction.response.send_message(hint, ephemeral=True)
                return
            await func(interaction)
        return callback
    return wrap


def stat_row(text, value):
    """A list row with its value in a grey pill on the right, so every value lines up in
    one column. The pill is a disabled button, so it cannot be pressed."""
    pill = discord.ui.Button(label=str(value)[:80], style=discord.ButtonStyle.secondary, disabled=True)
    return discord.ui.Section(discord.ui.TextDisplay(text), accessory=pill)


class QuietView(discord.ui.DesignerView):
    """A card that never pings. An edit forgets the allowed_mentions the message was sent
    with, and py-cord's own timeout edit passes none, so every mention would go live."""

    async def on_timeout(self):
        if not self.disable_on_timeout:
            return
        self.disable_all_items()
        sent = self._message
        private = not sent or sent.flags.ephemeral or sent.channel.type == discord.ChannelType.private
        message = self.parent if private else self.message
        if message:
            with contextlib.suppress(discord.NotFound, discord.Forbidden):
                await message.edit(view=self, allowed_mentions=discord.AllowedMentions.none())
