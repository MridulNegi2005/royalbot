"""Keeps the bot in one voice channel per server so the channel's timer never resets.

Joining is a single gateway message. No voice connection is opened, so nothing is heard,
played or sent to Lavalink, and it costs no CPU or bandwidth."""
import asyncio
import logging

import discord
from discord.ext import commands, tasks

import stats
from ui import card, icon, view

NO_PINGS = discord.AllowedMentions.none()
REJOIN_DELAY = 2
logger = logging.getLogger(__name__)


def notice(text):
    container = card()
    container.add_text(text)
    return view(container)


async def music_blocked(ctx):
    """True, after telling the user, when this server's bot is parked in its infinite VC."""
    cog = ctx.bot.get_cog("InfiniteVC")
    channel_id = cog and cog.channels.get(ctx.guild.id)
    if not channel_id:
        return False
    await ctx.respond(view=notice(
        f"{icon('i_lock')} I'm keeping <#{channel_id}> alive, so music is off in this server.\n"
        "-# An admin can use /infinitevc off to bring it back."), ephemeral=True, allowed_mentions=NO_PINGS)
    return True


class InfiniteVC(commands.Cog):
    infinitevc = discord.SlashCommandGroup(
        "infinitevc", "Keep a voice channel's timer running", guild_only=True,
        default_member_permissions=discord.Permissions(manage_channels=True))

    def __init__(self, bot):
        self.bot = bot
        self.channels = {}
        self.loaded = False
        self.watchdog.start()

    def cog_unload(self):
        self.watchdog.cancel()

    async def hold(self, guild_id, force=False):
        guild = self.bot.get_guild(guild_id)
        channel_id = self.channels.get(guild_id)
        if guild is None or guild.unavailable or channel_id is None:
            return
        channel = guild.get_channel(channel_id)
        if channel is None:
            await self.forget(guild_id)
            return
        voice = guild.me.voice
        if force or voice is None or voice.channel != channel:
            await guild.change_voice_state(channel=channel, self_mute=True, self_deaf=True)

    async def forget(self, guild_id):
        self.channels.pop(guild_id, None)
        await stats.execute("DELETE FROM infinite_vc WHERE guild_id = %s", (guild_id,))

    async def load(self):
        if not self.loaded:
            self.channels = dict(await stats.fetchall("SELECT guild_id, channel_id FROM infinite_vc"))
            self.loaded = True

    async def hold_all(self, force=False):
        await self.load()
        for guild_id in list(self.channels):
            try:
                await self.hold(guild_id, force)
            except Exception:
                logger.exception("Could not hold the voice channel in %s", guild_id)

    @commands.Cog.listener()
    async def on_ready(self):
        # After a restart Discord still shows the old session in the channel. Joining again
        # moves it to this session before the old one times out.
        try:
            await self.hold_all(force=True)
        except Exception:
            logger.exception("Could not load infinite voice channels")

    @commands.Cog.listener()
    async def on_voice_state_update(self, member, before, after):
        target = self.channels.get(member.guild.id)
        if member.id != self.bot.user.id or target is None:
            return
        if after.channel is None or after.channel.id != target:
            await asyncio.sleep(REJOIN_DELAY)
            await self.hold(member.guild.id)

    @tasks.loop(seconds=30)
    async def watchdog(self):
        try:
            await self.hold_all()
        except Exception:
            logger.exception("Infinite VC check failed")

    @watchdog.before_loop
    async def before_watchdog(self):
        await self.bot.wait_until_ready()

    @infinitevc.command(description="Stay in a voice channel forever. Turns music off in this server")
    async def on(self, ctx, channel: discord.Option(discord.VoiceChannel, "Defaults to the channel you are in",
                                                    required=False) = None):
        channel = channel or (ctx.author.voice and ctx.author.voice.channel)
        if not isinstance(channel, discord.VoiceChannel):
            await ctx.respond(view=notice("Join a voice channel first, or pick one in the command."), ephemeral=True)
            return
        allowed = channel.permissions_for(ctx.guild.me)
        if not (allowed.view_channel and allowed.connect):
            await ctx.respond(view=notice(f"I'm not allowed to join <#{channel.id}>."), ephemeral=True)
            return
        await ctx.defer()
        await self.load()
        await stats.execute("""INSERT INTO infinite_vc (guild_id, channel_id) VALUES (%s, %s)
                               ON CONFLICT (guild_id) DO UPDATE SET channel_id = EXCLUDED.channel_id, since = now()""",
                            (ctx.guild.id, channel.id))
        if player := ctx.guild.voice_client:
            if hasattr(player, "clear_queue"):
                player.clear_queue()
            await player.disconnect()
        self.channels[ctx.guild.id] = channel.id
        await self.hold(ctx.guild.id, force=True)
        await ctx.followup.send(view=notice(
            f"## {icon('vc_time')} Infinite VC is on\nI'll stay in <#{channel.id}> and keep its timer running.\n"
            "-# Muted and deafened, no music. If someone moves or disconnects me, I come straight back."),
            allowed_mentions=NO_PINGS)

    @infinitevc.command(description="Leave the infinite voice channel and turn music back on")
    async def off(self, ctx):
        await self.load()
        if ctx.guild.id not in self.channels:
            await ctx.respond(view=notice("Infinite VC is already off."), ephemeral=True)
            return
        await ctx.defer()
        await self.forget(ctx.guild.id)
        await ctx.guild.change_voice_state(channel=None)
        await ctx.followup.send(view=notice(f"{icon('i_ok')} Infinite VC is off. Music commands work again."))


def setup(bot):
    bot.add_cog(InfiniteVC(bot))
