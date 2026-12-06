import discord
from discord.ext import commands
from discord.interactions import InteractionResponse
import os
from dotenv import load_dotenv
load_dotenv()
import json
import asyncio
import ui
from ui import icon, card, view
sent_users=[]
intents = discord.Intents().all()
# we need members intent too
intents.members = True
intents.message_content=True
bot = commands.Bot(command_prefix="=",intents=intents)
bot.remove_command("help")

TICKETS = 853590083739582474
GUILD = 767591734841835540
FOOTER = "Cosmic Shock · Help and support"
NO_PINGS = discord.AllowedMentions.none()


@bot.event
async def on_ready():
	print('We have logged in as {0.user}'.format(bot))
	if not bot.__dict__.get('_icons_loaded'):
		bot._icons_loaded = True
		await ui.load_icons(bot)
	await bot.change_presence(status=discord.Status.dnd ,activity=discord.Activity(type=discord.ActivityType.listening, name="COSMIC'S UNIVERSE | DM for help!"))
class invite2(discord.ui.View):
	def __init__(self):
		super().__init__()
	@discord.ui.button(label="⠀⠀⠀⠀⠀⠀Invite⠀⠀⠀⠀⠀⠀⠀", style=discord.ButtonStyle.green)
	async def callback(self,button,interaction):
		await interaction.response.send_message("https://tenor.com/view/rickroll-roll-rick-never-gonna-give-you-up-never-gonna-gif-22954713",ephemeral=True)

class delete(discord.ui.Button):
	def __init__(self,id,channel):
		self.channel=channel
		super().__init__(
			emoji="<:trashbin:943145548674916363>",
            style=discord.enums.ButtonStyle.red,
            custom_id=id
        )
	async def callback(self,interaction: discord.Interaction):
		message = await self.channel.fetch_message(int(self.custom_id))
		await message.delete()
		await interaction.response.send_message(f"Message deleted!")
async def collect_files(message):
	"""Attachments as files, ready to re-send. Build these before deleting the
	source message, because the CDN links stop working once it is gone."""
	files=[]
	for attachment in message.attachments:
		try:
			files.append(await attachment.to_file())
		except discord.HTTPException:
			pass
	return files

def describe_extras(message):
	"""Stickers and voice notes are not attachments, so nothing used to carry them."""
	lines=[]
	for sticker in message.stickers:
		lines.append(f"[sticker: {sticker.name}]({sticker.url})")
	if any(a.duration_secs for a in message.attachments):
		lines.append("[voice message]")
	return "\n".join(lines)

def relay_card(message,files,title,icon_name,author,buttons=None):
	body = message.content or ""
	extras = describe_extras(message)
	if extras:
		body = f"{body}\n{extras}".strip()
	container = card()
	container.add_section(
		discord.ui.TextDisplay(f"### {icon(icon_name)} {title}\n-# {author}"),
		accessory=discord.ui.Thumbnail(author.display_avatar.url))
	container.add_separator(divider=True)
	container.add_text(body[:3500] if body else "-# no text")
	# A container only shows attachments it points at: images in a gallery, the rest
	# as file blocks. They refer to the re-uploaded copies, not the original message.
	kinds = {a.filename: (a.content_type or "") for a in message.attachments}
	images = [f.filename for f in files if kinds.get(f.filename, "").startswith("image/")]
	if images:
		container.add_gallery(*[discord.MediaGalleryItem(f"attachment://{name}") for name in images[:10]])
	for f in files:
		if f.filename not in images[:10]:
			container.add_file(f"attachment://{f.filename}")
	if buttons:
		container.add_separator(divider=True)
		container.add_item(discord.ui.ActionRow(*buttons))
	return view(container)

def notice(icon_name,title,text=None,footer=FOOTER):
	container = card()
	container.add_text(f"### {icon(icon_name)} {title}")
	if text:
		container.add_text(text)
	if footer:
		container.add_separator(divider=True)
		container.add_text(f"-# {footer}")
	return view(container)

class ConfirmButtons(discord.ui.ActionRow):
	def __init__(self,message):
		super().__init__()
		# Kept as origin: on a View, self.message is overwritten by py-cord with the
		# bot's own prompt, which is how the first message used to reach staff empty.
		self.origin=message
	@discord.ui.button(emoji ="<:BS_Tick:881610301152305202>", style=discord.ButtonStyle.green)
	async def tick(self,button,interaction):
		await interaction.response.send_message(view=notice(
			"i_ok","Your ticket is open","Describe your issue here. Staff will reply shortly."))

		guild = bot.get_guild(GUILD)
		categ = discord.utils.get(guild.categories, name = "Modmail tickets")
		mod = discord.utils.get(guild.roles, name = "TΞAM COSMIC")
		if not categ:
			overwrites = {
				guild.default_role : discord.PermissionOverwrite(read_messages = False),
				guild.me : discord.PermissionOverwrite(read_messages = True),
				mod : discord.PermissionOverwrite(read_messages = True)
			}
			categ = await guild.create_category(name = "Modmail tickets", overwrites = overwrites)

		channel = bot.get_channel(TICKETS)
		thread = discord.utils.get(channel.threads, name = f"{str(interaction.user.name)}{interaction.user.discriminator}",archived=False)
		if not thread:
			user = interaction.user
			opener = card()
			opener.add_section(
				discord.ui.TextDisplay(f"### {icon('i_inbox')} New ticket\n-# {user} · {user.id}"),
				accessory=discord.ui.Thumbnail(user.display_avatar.url))
			first = await channel.send(view=view(opener),allowed_mentions=NO_PINGS)
			thread = await first.create_thread(name = f"{str(user.name)}{user.discriminator}")
			# The bot finds the member again from this pin's text, so it stays a bare id.
			pinned = await thread.send(f"{user.id}")
			await pinned.pin(reason="Modmail Ticket")
			info = card()
			info.add_section(
				discord.ui.TextDisplay(f"## {icon('i_envelope')} New ticket\n-# {user} · {user.id}"),
				accessory=discord.ui.Thumbnail(user.display_avatar.url))
			info.add_separator(divider=True)
			info.add_text(f"{icon('i_user')} **User** · {user.mention}")
			info.add_text(f"{icon('i_chat')} Type in this thread to reply. Messages starting with `=` stay between staff, and bot messages are ignored.")
			info.add_text(f"{icon('i_lock')} Close the ticket with `=close [reason]`.")
			await thread.send(view=view(info),allowed_mentions=NO_PINGS)
			guild = bot.get_guild(GUILD)
			mod = discord.utils.get(guild.roles,id=816681109001207808)
			admin = discord.utils.get(guild.roles,id=767591734850879495)
			for staff_member in set((mod.members if mod else []) + (admin.members if admin else [])):
				try:
					await thread.add_user(staff_member)
				except discord.HTTPException:
					pass

		files = await collect_files(self.origin)
		await thread.send(view=relay_card(self.origin,files,"Message received","i_inbox",interaction.user),
						  files=files,allowed_mentions=NO_PINGS)
	@discord.ui.button(emoji ="<:BS_Cross:881610413874225292>", style=discord.ButtonStyle.red)
	async def cross(self,button,interaction):
		await interaction.response.send_message(view=notice("i_no","Request cancelled","No ticket was opened."))
		try:
			sent_users.remove(interaction.user.id)
		except ValueError:
			pass

def confirm_view(message):
	container = card()
	container.add_text(f"### {icon('i_envelope')} Contact the staff?\nOpen a ticket and your messages here go straight to the Cosmic's Universe team.")
	container.add_separator(divider=True)
	container.add_item(ConfirmButtons(message))
	container.add_text(f"-# Cosmic's Universe · Modmail")
	return view(container,timeout=600)

@bot.command()
async def invite(ctx):
    await ctx.message.reply("Thanks for using this bot! You can invite it from link below",view=invite2())
@bot.command()
async def close(ctx,*,message="No reason was provided"):
	thread = ctx.channel
	msg = message
	parent = thread.parent_id
	if parent == TICKETS:
		messages = await thread.pins()
		member = ctx.guild.get_member(int(messages[0].content)) if messages else None
		if member :
			await member.send(view=notice("i_lock","Ticket closed",msg,f"Closed by {ctx.author}"))
			await thread.edit(archived=True)
			logs = bot.get_channel(TICKETS)
			closed = card()
			closed.add_section(
				discord.ui.TextDisplay(f"### {icon('i_lock')} Ticket closed\n-# {member} · {member.id}"),
				accessory=discord.ui.Thumbnail(member.display_avatar.url))
			closed.add_separator(divider=True)
			closed.add_text(f"{icon('i_chat')} **Reason** · {msg[:1500]}")
			closed.add_text(f"-# {icon('i_shield')} Closed by {ctx.author}")
			await logs.send(view=view(closed),allowed_mentions=NO_PINGS)
			try:
				sent_users.remove(member.id)
			except ValueError:
				pass


@bot.listen("on_message")
async def support(message):
	try:
		guild = bot.get_guild(GUILD)
		categ = discord.utils.get(guild.categories, name = "Modmail tickets")
		channel = bot.get_channel(TICKETS)
		thread = discord.utils.get(channel.threads, name = f"{str(message.author.name)}{message.author.discriminator}",archived=False)
		if not thread:
			try:
				sent_users.remove(message.author.id)
			except:
				pass
	except :
		pass
	if message.author == bot.user:
		return
	if str(message.channel.type) == "private":
		guild = bot.get_guild(GUILD)
		if guild.get_member(message.author.id) is not None:
			pass
		else:
			await message.author.send("You are not a member of Cosmic's Universe! Join the server for any help or support needed!")
			await message.author.send("https://discord.gg/9peGjQZpbF")
			return
		if message.author.id in sent_users: # Ensure the intial message hasn't been sent before
			guild = bot.get_guild(GUILD)
			categ = discord.utils.get(guild.categories, name = "Modmail tickets")
			channel = bot.get_channel(TICKETS)
			thread = discord.utils.get(channel.threads, name = f"{str(message.author.name)}{message.author.discriminator}",archived=False)
			if thread:
				files = await collect_files(message)
				await thread.send(view=relay_card(message,files,"Message received","i_inbox",message.author),
								  files=files,allowed_mentions=NO_PINGS)
				await message.add_reaction("<:BS_Tick:881610301152305202>")

		else:
			if guild.get_member(message.author.id) is not None:
				pass
			else:
				await message.author.send("You are not a member of Cosmic's Universe! Join the server for any help or support needed!")
				await message.author.send("discord.gg/sFj5b45ZY4")
				return
			await message.author.send(view=confirm_view(message))
			sent_users.append(message.author.id) # add this user to the list of sent users

	elif isinstance(message.channel, discord.Thread):
		thread = message.channel
		parent = thread.parent_id
		if parent == TICKETS:
			try:
				messages = await thread.pins()
				if not messages:
					return
				member = message.guild.get_member(int(messages[0].content))
				if member is None:
					member = await message.guild.fetch_member(int(messages[0].content))
				if member:
					if message.content.startswith('='):
						return
					if message.author.bot == True:
						await message.add_reaction("<:BS_Cross:881610413874225292>")
						return
					# Read once, up front. The echo below used to re-download them after
					# message.delete(), by which point the CDN links were dead.
					files_to_user = await collect_files(message)
					files_to_thread = await collect_files(message)
					message2 = await member.send(view=relay_card(message,files_to_user,"Message from staff","i_inbox",message.author),
												 files=files_to_user,allowed_mentions=NO_PINGS)
					dm = member.dm_channel or await member.create_dm()
					await message.delete()
					await message.channel.send(
						view=relay_card(message,files_to_thread,"Message sent","i_outbox",message.author,
										buttons=[delete(str(message2.id),dm)]),
						files=files_to_thread,allowed_mentions=NO_PINGS)
				else:
					await message.channel.send("The user left the server. You may now close ticket with `=close [reason]` command")
					return
			except Exception as e:
				print(e)


#https://discord.com/api/oauth2/authorize?client_id=847160870000656425&permissions=0&scope=bot
bot.run(os.getenv('DISCORD_MODMAIL_TOKEN'))
