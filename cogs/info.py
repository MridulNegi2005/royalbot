from datetime import datetime, timezone
from typing import Optional
import asyncio
import discord
import speedtest
from discord import Member
from discord.ext import commands
from discord.ext.commands import Cog
from discord.ext.commands import command
from discord.commands import slash_command,SlashCommandGroup,permissions,Option
from ui import icon, card, view

# Components V2 has no embed fields, so both cards are hand-laid text.

def _when(moment):
	return f"<t:{int(moment.timestamp())}:D> · <t:{int(moment.timestamp())}:R>" if moment else "Unknown"


def user_info_card(target):
	container = card()
	container.add_section(
		discord.ui.TextDisplay(f"## {icon('i_user')} {target.display_name}\n-# {target} · `{target.id}`"),
		accessory=discord.ui.Thumbnail(target.display_avatar.url))
	container.add_separator(divider=True)
	container.add_text(f"{icon('i_role')} **Top role** · {target.top_role.mention}")
	activity = f" · {target.activity.name}" if target.activity and target.activity.name else ""
	container.add_text(f"{icon('i_activity')} **Status** · {target.status}{activity}")
	if target.premium_since:
		container.add_text(f"{icon('i_gem')} **Boosting** · since {_when(target.premium_since)}")
	if target.bot:
		container.add_text(f"{icon('i_robot')} **Bot account**")
	container.add_separator(divider=True)
	container.add_text(f"{icon('i_calendar')} **Created** · {_when(target.created_at)}")
	container.add_text(f"{icon('i_door_in')} **Joined** · {_when(getattr(target, 'joined_at', None))}")
	container.add_separator(divider=True)
	container.add_text(f"-# {icon('i_image')} [Avatar]({target.display_avatar.url})")
	return view(container)


def server_info_card(guild, viewer):
	statuses = {"online": 0, "idle": 0, "dnd": 0, "offline": 0}
	for member in guild.members:
		state = str(member.status)
		if state in statuses:
			statuses[state] += 1

	text = voice = announcement = 0
	for channel in guild.text_channels:
		if channel.is_news():
			announcement += 1
		else:
			text += 1
	for channel in guild.voice_channels:
		voice += 1

	container = card()
	head = discord.ui.TextDisplay(f"## {icon('i_server_icon')} {guild.name}\n-# Server information")
	if guild.icon:
		container.add_section(head, accessory=discord.ui.Thumbnail(guild.icon.url))
	else:
		container.add_item(head)

	if guild.description:
		container.add_separator(divider=True)
		container.add_text(f"{icon('i_sparkles')} {guild.description}")

	container.add_separator(divider=True)
	container.add_text(f"{icon('i_crown')} **Owner** · {guild.owner} · `{guild.owner_id}`")
	container.add_text(f"{icon('i_id')} **Server ID** · `{guild.id}`")
	container.add_text(f"{icon('i_gem')} **Boosts** · {guild.premium_subscription_count} · level {guild.premium_tier}")
	container.add_text(f"{icon('i_shield')} **Verification** · {guild.verification_level}")

	container.add_separator(divider=True)
	container.add_text(f"{icon('i_calendar')} **Created** · {_when(guild.created_at)}")
	container.add_text(f"{icon('i_door_in')} **You joined** · {_when(getattr(viewer, 'joined_at', None))}")

	container.add_separator(divider=True)
	container.add_text(
		f"{icon('i_channel')} **Channels** · {len(guild.channels)} · "
		f"{icon('i_chat')} {text} · {icon('i_voice')} {voice} · {icon('i_megaphone')} {announcement}")
	container.add_text(
		f"{icon('i_members')} **Members** · {guild.member_count} · "
		f"<:online:884034069967556618> {statuses['online']} "
		f"<:idle:884034313119748106> {statuses['idle']} "
		f"<:dnd:884034275777847346> {statuses['dnd']} "
		f"<:offline:884034380048257074> {statuses['offline']}")

	links = []
	if guild.icon:
		links.append(f"[Icon]({guild.icon.url})")
	if guild.banner:
		links.append(f"[Banner]({guild.banner.url})")
	if links:
		container.add_separator(divider=True)
		container.add_text(f"-# {icon('i_image')} " + " · ".join(links))
	return view(container)


class Info(Cog):
	def __init__(self, bot):
		self.bot = bot

	@slash_command(description="Test the bot's internet speed!")
	@commands.cooldown(1, 120, commands.BucketType.guild)
	async def speedtest(self,ctx):
		await ctx.respond("Calculating <a:loading:886509142934683678>")

		def run_test():
			s = speedtest.Speedtest()
			return (s.download()//10000)/100, (s.upload()//10000)/100

		# speedtest-cli blocks for 10-30 seconds. Run on the event loop it stops
		# every command, event and voice heartbeat in the bot for that long.
		try:
			download, upload = await asyncio.to_thread(run_test)
		except Exception as e:
			await ctx.send(f"Speed test failed: {e}")
			return
		await ctx.send(f"Downloading Speed: {download} Mbps\nUploading Speed: {upload} Mbps")

	@slash_command(description="Check information regarding a user")
	async def user_info(self, ctx, target:Option(discord.Member,"Member whose info you wanted to check",required=False)):
		if target==None:target=ctx.author
		await ctx.respond(view=user_info_card(target), allowed_mentions=discord.AllowedMentions.none())

	@slash_command(description="Check the server's info")
	async def server_info(self, ctx):
		await ctx.respond(view=server_info_card(ctx.guild, ctx.author))


def setup(bot):
	bot.add_cog(Info(bot))
