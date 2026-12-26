import sys
# Cogs do `from main import query,con`. Without this alias Python imports main.py a
# second time under the name "main" and the whole file runs twice.
sys.modules.setdefault("main", sys.modules["__main__"])

from re import M
import discord
from discord.ext import commands
from discord.commands import permissions,Option
import os
import json
import asyncio
import requests
import random
import time
import datetime
import psycopg2
import sqlite3
import socket
import heroku3
import platform
import wavelink
import ui
from ui import icon, card, view
from dotenv import load_dotenv
load_dotenv()

if platform.system() == 'Windows':
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

temp_role='hello'
whitelist=[767591735295213580]
def get_connection():
    con = psycopg2.connect(
        database=os.getenv("POSTGRES_DB"),
        user=os.getenv("POSTGRES_USER"),
        password=os.getenv("POSTGRES_PASSWORD"),
        host=os.getenv("POSTGRES_HOST"),
        port=int(os.getenv("POSTGRES_PORT", 5432)),
        sslmode="require",
        connect_timeout=10,
        keepalives=1,
        keepalives_idle=30,
        keepalives_interval=10,
        keepalives_count=3,
    )
    con.autocommit = True
    return con

class Cursor:
    """Shared cursor that reconnects instead of staying dead after one failed query.

    autocommit is on, so a failed statement cannot leave the connection in the
    'current transaction is aborted' state that used to take every cog down."""

    def __init__(self):
        self._con = None
        self._cur = None

    def _open(self):
        self._con = get_connection()
        self._cur = self._con.cursor()

    def _drop(self):
        for obj in (self._cur, self._con):
            try:
                if obj is not None:
                    obj.close()
            except Exception:
                pass
        self._con = self._cur = None

    def execute(self, sql, params=None):
        for retry in (False, True):
            try:
                if self._cur is None:
                    self._open()
                return self._cur.execute(sql, params)
            except psycopg2.Error as e:
                self._drop()
                if retry:
                    print(f"[db] query failed: {e}", file=sys.stderr, flush=True)
                    raise

    def fetchall(self):
        return self._cur.fetchall()

    def fetchone(self):
        return self._cur.fetchone()

    @property
    def rowcount(self):
        return self._cur.rowcount if self._cur is not None else -1

    def commit(self):
        pass

    def rollback(self):
        pass

    @property
    def connection(self):
        if self._con is None:
            self._open()
        return self._con

query = Cursor()
con = query
conn = sqlite3.connect('help.db')
cur = conn.cursor()
child = True
sent_users = []
playing=[]
intents = discord.Intents().all()
intents.members = True
intents.message_content=True
intents.presences = True
prefix = '*'
class CosmicBot(commands.Bot):
    async def close(self):
        if not self.is_closed():
            for name in ("GameStats", "Recap", "Telemetry"):
                if cog := self.get_cog(name):
                    try:
                        await asyncio.wait_for(cog.flush(final=True), 15)
                    except Exception:
                        pass
            if (cog := self.get_cog("InfiniteVC")) and cog.channels and self.ws:
                # Code 1000 drops the bot from voice at once. Any other code keeps it there
                # for a few minutes, so a restart does not reset the channel's timer.
                close = self.ws.close
                self.ws.close = lambda code=4000: close(4000)
        await super().close()


bot = CosmicBot(command_prefix=prefix,intents=intents,activity=discord.Activity(type=discord.ActivityType.listening, name=f"COSMIC'S UNIVERSE | /help"),status=discord.Status.dnd)
bot.remove_command("help")
@bot.check
def check_commands(ctx):
	if isinstance(ctx, discord.ApplicationContext):
		return True
	elif ctx.command.name == "akinator":
		return True
	elif ctx.command.name == "lfg":
		return ctx.channel.id == 767591735559716910 or ctx.guild.get_role(767591734850879495) in ctx.author.roles or ctx.guild.get_role(816681109001207808) in ctx.author.roles or ctx.guild.id != 767591734841835540
	elif ctx.command.cog_name == "Music2":
		return True
	else : 
		return ctx.channel.id in whitelist or ctx.guild.get_role(767591734850879495) in ctx.author.roles or ctx.guild.get_role(816681109001207808) in ctx.author.roles or ctx.guild.id != 767591734841835540

t = "Cosmic Bot"

def get_quote():
	response = requests.get("https://zenquotes.io/api/random")
	json_data = json.loads(response.text)
	quote = json_data[0]['q'] + " -" + json_data[0]['a']
	return (quote)
 
class invite2(discord.ui.View):
	def __init__(self):
		super().__init__()
	@discord.ui.button(label="⠀⠀⠀⠀⠀Invite⠀⠀⠀⠀⠀", style=discord.ButtonStyle.green)
	async def callback(self,button,interaction):
		await interaction.response.send_message("https://tenor.com/view/rickroll-roll-rick-never-gonna-give-you-up-never-gonna-gif-22954713",ephemeral=True)
	async def on_timeout(self,interaction):
		await interaction.response.send_message("WTF")

# Icon names, not emoji: the custom icons are only known once the bot has logged in.
HELP_MODULES = (
	("Main Menu", "i_help", "View main page"),
	("General", "i_sparkles", "General common commands"),
	("Server Config", "i_settings", "Commands related to server config."),
	("Moderation", "i_shield", "Help to moderate the server. Mods must see it!"),
	("Music", "i_music", "Listen to the music and enjoy! :)"),
)
HELP_TITLES = ("Cosmic Bot help", "General commands", "Server config", "Moderation commands", "Music")
HELP_CATEGORIES = (None, "general", "server config", "moderation", "music")
TEXT_BUDGET = 3600


class HelpPages:
	def __init__(self, bodies, footer, owner):
		self.bodies = bodies
		self.footer = footer
		self.owner = owner


def build_help_pages(rows, footer, owner):
	"""rows come from the help.db `command` table: category, name, description."""
	grouped = {category: [] for category in HELP_CATEGORIES if category}
	for row in rows:
		bucket = grouped.get(row[0].lower())
		if bucket is not None:
			bucket.append(f"**{row[1]}**\n{row[2]}")

	bodies = [[f"{icon(name)} **{label}** · {description}"
			   for label, name, description in HELP_MODULES[1:]]]
	for category in HELP_CATEGORIES[1:]:
		bodies.append("\n".join(grouped[category]) or "No commands listed yet.")
	return HelpPages(bodies, footer, owner)


class Dropdown(discord.ui.Select):
	def __init__(self, pages, page):
		self.pages = pages
		super().__init__(
			placeholder="Choose module",
			min_values=1,
			max_values=1,
			options=[discord.SelectOption(label=label, description=description, emoji=icon(name),
										  default=index == page)
					 for index, (label, name, description) in enumerate(HELP_MODULES)],
		)

	async def callback(self, interaction: discord.Interaction):
		if interaction.user.id != self.pages.owner:
			await interaction.response.send_message(
				"Run `/help` yourself to browse the modules.", ephemeral=True)
			return
		labels = [label.lower() for label, _, _ in HELP_MODULES]
		page = labels.index(self.values[0].lower())
		await interaction.response.edit_message(view=Help(self.pages, page))


class Help(discord.ui.DesignerView):
	"""One container, swapped per selection. A V2 view cannot share a message with
	content or an embed, so the whole page lives in the container."""

	def __init__(self, pages, page=0):
		super().__init__(timeout=180, disable_on_timeout=True)
		page = max(0, min(page, len(pages.bodies) - 1))
		container = card()
		container.add_text(f"## {icon(HELP_MODULES[page][1])} {HELP_TITLES[page]}")
		container.add_separator(divider=True)
		body = pages.bodies[page]
		if isinstance(body, list):
			for line in body:
				container.add_text(line)
		else:
			container.add_text(body[:TEXT_BUDGET])
		container.add_separator(divider=True)
		container.add_text(f"-# {pages.footer}")
		container.add_row(Dropdown(pages, page))
		self.add_item(container)


def command_help_card(hint, note):
	"""hint is a help.db row: category, name, description, syntax, example."""
	container = card()
	container.add_text(f"## {icon('i_help')} {prefix}{hint[1]}\n-# {note}")
	container.add_separator(divider=True)
	container.add_text(f"**Description**\n{hint[2]}"[:TEXT_BUDGET // 2])
	container.add_text(f"**Syntax** · `{prefix}{hint[3]}`")
	container.add_text(f"**Example** · {hint[4].format(prefix)}"[:TEXT_BUDGET // 4])
	return view(container)

async def connect_lavalink():
	uri = os.getenv("LAVALINK_URI", "http://127.0.0.1:2333")
	password = os.getenv("LAVALINK_PASSWORD")
	if not password:
		print('[main.py] LAVALINK_PASSWORD is not set, music will not work.', file=sys.stderr, flush=True)
		return
	node = wavelink.Node(identifier="CosmicNode", uri=uri, password=password)
	try:
		await wavelink.Pool.connect(nodes=[node], client=bot)
	except Exception as e:
		print(f'[main.py] Failed to reach Lavalink at {uri}: {e}', file=sys.stderr, flush=True)
		return
	# Pool.connect returns before the websocket handshake finishes, so a wrong
	# password or a dead node only shows up a moment later.
	for _ in range(10):
		await asyncio.sleep(1)
		if node.status == wavelink.NodeStatus.CONNECTED:
			print('[main.py] Connected to Lavalink node!')
			return
	print(f'[main.py] Lavalink node is {node.status.name} after 10s. '
	      f'Check that Lavalink is up at {uri} and that LAVALINK_PASSWORD matches '
	      f'lavalink/application.yml.', file=sys.stderr, flush=True)

@bot.event
async def on_ready():
	print('We have logged in as {0.user}'.format(bot))
	if not bot.__dict__.get('_startup_done'):
		bot._startup_done = True
		await ui.load_icons(bot)
		try_load_extension("cogs.sub")
		await connect_lavalink()
def try_load_extension(name):
	try:
		bot.load_extension(name)
		print(f'[main.py] Loaded {name} successfully.', file=sys.stderr, flush=True)
	except Exception as e:
		print(f'[main.py] Failed to load {name}: {e}', file=sys.stderr, flush=True)
		import traceback
		traceback.print_exc()

try_load_extension("cogs.info")
try_load_extension("cogs.codeshock")
#try_load_extension("cogs.wikipedia")
try_load_extension("cogs.weather")
try_load_extension("cogs.eval")
try_load_extension("cogs.fake")
try_load_extension("cogs.highlight")
try_load_extension("cogs.music")
try_load_extension("cogs.perm")
try_load_extension("cogs.welcome")
try_load_extension("cogs.buttonrole")
try_load_extension("cogs.levelling")
#try_load_extension("cogs.christmas")
try_load_extension("cogs.moderation")
try_load_extension("cogs.afk")
try_load_extension("cogs.casino")
try_load_extension("cogs.role")
try_load_extension("cogs.gsearch")
try_load_extension("cogs.starboard")
try_load_extension("cogs.import")
try_load_extension("cogs.giveaway")
try_load_extension("cogs.vc_levelling")
try_load_extension("cogs.game_stats")
try_load_extension("cogs.recap")
try_load_extension("cogs.telemetry")
try_load_extension("cogs.infinite_vc")
print('All cogs loaded!')
@bot.slash_command(description="Check out the response time!")
async def ping(ctx):
    container = card()
    container.add_text(f"### {icon('i_ping')} Pong")
    container.add_text(f"{icon('i_server')} **Gateway latency** · {round(bot.latency * 1000)} ms")
    await ctx.respond(view=view(container))
@bot.slash_command(description="Love this bot? Invite right now!!")
async def invite(ctx):
    await ctx.respond("Thanks for using this bot! You can invite it from link below!",view=invite2())
    
def get_all_cog_names():
	"""Get all cog file names from the cogs/ directory."""
	cog_names = []
	cogs_dir = os.path.join(os.path.dirname(__file__), "cogs")
	for f in os.listdir(cogs_dir):
		if f.endswith(".py") and not f.startswith("_"):
			cog_names.append(f[:-3])  # strip .py
	cog_names.sort()
	return cog_names

def is_cog_loaded(cog_name):
	"""Check if a cog is currently loaded."""
	return f"cogs.{cog_name}" in bot.extensions

class CogActions(discord.ui.ActionRow):
	"""Buttons to Load / Unload / Reload a selected cog."""
	def __init__(self, cog_name):
		super().__init__()
		self.cog_name = cog_name

	@discord.ui.button(label="Load", style=discord.ButtonStyle.green, emoji="📥")
	async def load_button(self, button, interaction):
		ext = f"cogs.{self.cog_name}"
		if ext in bot.extensions:
			await interaction.response.send_message(f"⚠️ `{self.cog_name}` is already loaded.", ephemeral=True)
			return
		try:
			bot.load_extension(ext)
			await interaction.response.send_message(f"✅ Loaded `{self.cog_name}` successfully!", ephemeral=True)
		except Exception as e:
			await interaction.response.send_message(f"❌ Failed to load `{self.cog_name}`:\n```{e}```", ephemeral=True)

	@discord.ui.button(label="Unload", style=discord.ButtonStyle.red, emoji="📤")
	async def unload_button(self, button, interaction):
		ext = f"cogs.{self.cog_name}"
		if ext not in bot.extensions:
			await interaction.response.send_message(f"⚠️ `{self.cog_name}` is not loaded.", ephemeral=True)
			return
		try:
			bot.unload_extension(ext)
			await interaction.response.send_message(f"✅ Unloaded `{self.cog_name}` successfully!", ephemeral=True)
		except Exception as e:
			await interaction.response.send_message(f"❌ Failed to unload `{self.cog_name}`:\n```{e}```", ephemeral=True)

	@discord.ui.button(label="Reload", style=discord.ButtonStyle.blurple, emoji="🔄")
	async def reload_button(self, button, interaction):
		ext = f"cogs.{self.cog_name}"
		try:
			if ext in bot.extensions:
				bot.unload_extension(ext)
			bot.load_extension(ext)
			await interaction.response.send_message(f"✅ Reloaded `{self.cog_name}` successfully!", ephemeral=True)
		except Exception as e:
			await interaction.response.send_message(f"❌ Failed to reload `{self.cog_name}`:\n```{e}```", ephemeral=True)

class CogSelect(discord.ui.Select):
	"""Dropdown that lists all available cogs with their load status."""
	def __init__(self):
		cog_names = get_all_cog_names()
		options = []
		for name in cog_names[:25]:  # Discord limit: 25 options
			status = "✅ Loaded" if is_cog_loaded(name) else "❌ Not loaded"
			options.append(discord.SelectOption(label=name, description=status, emoji="🔧"))
		super().__init__(placeholder="Select a cog to manage...", min_values=1, max_values=1, options=options)

	async def callback(self, interaction: discord.Interaction):
		selected_cog = self.values[0]
		loaded = is_cog_loaded(selected_cog)
		container = card()
		container.add_text(f"### {icon('i_settings')} `{selected_cog}`")
		container.add_text(f"{icon('i_ok' if loaded else 'i_no')} **Status** · {'Loaded' if loaded else 'Not loaded'}")
		container.add_item(CogActions(selected_cog))
		await interaction.response.send_message(view=view(container, timeout=60), ephemeral=True)

@bot.slash_command(description="Manage bot extensions (load/unload/reload)", default_permission=False)
@discord.default_permissions(administrator=True)
async def cogs(ctx):
	cog_names = get_all_cog_names()
	loaded = [n for n in cog_names if is_cog_loaded(n)]
	container = card()
	container.add_text(f"## {icon('i_settings')} Cog manager\n-# {len(loaded)} of {len(cog_names)} cogs loaded")
	container.add_separator(divider=True)
	container.add_row(CogSelect())
	await ctx.respond(view=view(container, timeout=120), ephemeral=True)

@bot.slash_command(description="Resync application commands", default_permission=False)
@discord.default_permissions(administrator=True)
async def resync(ctx):
    await ctx.defer(ephemeral=True)
    try:
        await bot.sync_commands()
        await ctx.respond("All application commands synchronized globally!")
    except Exception as e:
        await ctx.respond(f"Failed to sync commands: {e}")
'''	
@bot.slash_command()
async def enlarge(ctx, emoji:discord.PartialEmoji):
	try:
		if not emoji:
			await ctx.respond("You need to provide an emoji!")
		else:
			await ctx.respond(emoji.url)
	except:
		await ctx.respond(f"Couldn't convert {emoji} to emoji")
'''
@bot.slash_command(description="Shows yours or another user's avatar!")
async def avatar(ctx,user:Option(discord.User,"User whose avatar you want to enlarge",required=False,default=None),guild_avatar:Option(str,"Choose if to display guild specific avatar (only works in servers)",choices=["True","False"],default=False,required=False)):
	if user==None:user=ctx.author
	if guild_avatar =="True" and ctx.guild:
		try:
			# Try to get the member object for guild avatar
			member = ctx.guild.get_member(user.id)
			if member and member.guild_avatar:
				avatar = member.guild_avatar.url
			else:
				avatar = user.display_avatar.url
		except:
			avatar = user.display_avatar.url
	else:
		avatar = user.display_avatar.url
	await ctx.respond(avatar)
@bot.command()
@commands.has_role('LFG')
@commands.cooldown(1, 900, commands.BucketType.guild)
async def lfg(ctx,*, msg="Somebody wants to play?"):
	if ctx.channel.id == 767591735559716910 :
		user = ctx.author.name
		await ctx.send(f"<@&877427025508450344> **{user}** : *{msg}*")
	else : 
		msg = await ctx.send("You can use this command only in <#767591735559716910>")


@bot.slash_command(description="Get inspired!")
async def quote(ctx):
	msg = get_quote()
	container = card()
	container.add_text(f"### {icon('i_sparkles')} Quote of the moment")
	container.add_text(f"> {msg}")
	await ctx.respond(view=view(container))


async def send_list(ctx, heading, icon_name, lines):
	"""Long lists split across cards, each under Discord's text limit."""
	page, used, first = [], 0, True
	async def flush():
		container = card()
		container.add_text(f"## {icon(icon_name)} {heading}" if first else f"-# {heading}, continued")
		container.add_separator(divider=True)
		container.add_text("\n".join(page))
		await ctx.send(view=view(container), allowed_mentions=discord.AllowedMentions.none())
	for line in lines:
		if used + len(line) + 1 > TEXT_BUDGET:
			await flush()
			page, used, first = [], 0, False
		page.append(line)
		used += len(line) + 1
	if page:
		await flush()


@bot.slash_command(description="Get list of roles",default_permission=False)
@discord.default_permissions(administrator=True,)
async def roles(ctx):
	await ctx.respond(f"Listing {len(ctx.guild.roles)} roles\u2026", ephemeral=True)
	await send_list(ctx, f"{len(ctx.guild.roles)} roles", "i_role",
					[role.mention for role in reversed(ctx.guild.roles)])


@bot.slash_command(description="Get list of all channels",default_permission=False)
@discord.default_permissions(administrator=True,)
async def channels(ctx):
	await ctx.respond(f"Listing {len(ctx.guild.text_channels)} channels\u2026", ephemeral=True)
	await send_list(ctx, f"{len(ctx.guild.text_channels)} text channels", "i_channel",
					[channel.mention for channel in ctx.guild.text_channels])

@bot.slash_command(description="Get help related this bot.")
async def help(ctx,query:Option(str,"Help regarding particular module/command",required=False,default=None)):
	dev = bot.get_user(745884061066592266) or await bot.fetch_user(745884061066592266)

	module = None
	if query is None:
		module = 0
	else:
		aliases = {"general": 1, "server": 2, "moderation": 3, "mod": 3, "music": 4}
		module = aliases.get(query.lower())

	if module is None:
		cur.execute("SELECT * FROM command WHERE name like ?", (query,))
		hint = cur.fetchone()
		if hint is None:
			await ctx.respond(f"No help found for `{query}`.",ephemeral=True)
			return
		await ctx.respond(view=command_help_card(
			hint,"Values in () are optional and values in [] are required"))
		return

	cur.execute("SELECT * FROM command")
	pages = build_help_pages(cur.fetchall(),f"Developed by {dev.name}",ctx.author.id)
	await ctx.respond(view=Help(pages,module))


#-----------------AKINATOR------------------------
'''
@bot.command(name="akinator", aliases=["aki"])
async def akinator_game(ctx):
	guild = bot.get_guild(884886495301885952)
	thonk = guild.emojis
	if ctx.channel.id != 843860718268448778 :
		message = await ctx.reply("You can use this command only in <#843860718268448778>")
		return
	elif ctx.author.id in playing:
		message = await ctx.reply("Complete your ongoing game! Or \n React with <:BS_Cross:881610413874225292> to quit")
		await message.add_reaction("<:BS_Cross:881610413874225292>")
		def check(reaction, user):
			return user == ctx.author and str(reaction.emoji) in [
			"<:BS_Cross:881610413874225292>"
			]
		try:
			reaction, user = await bot.wait_for('reaction_add', check=check, timeout=60)
			if str(reaction.emoji) == "<:BS_Cross:881610413874225292>":
				playing.remove(ctx.author.id)
				await ctx.send("Game Ended")
				return
		except : 
			await message.delete()
		return
	else:
		
		right = 0
		playing.append(ctx.author.id)
		option = discord.Embed(title="Akinator",color=0xFFFF05)
		option.add_field(name="Choose Game mode",value="👫 Character\n 🐼 Animal\n<:BS_Cross:881610413874225292> Quit")
		message = await ctx.send(embed=option)
		# getting the message object for editing and reacting

		await message.add_reaction(
			"👫")
		await message.add_reaction("🐼")
		await message.add_reaction("<:BS_Cross:881610413874225292>")

		def check(reaction, user):
			return user == ctx.author and str(reaction.emoji) in [
				"👫",
				"🐼",
				"⚽",
				"<:BS_Cross:881610413874225292>"
			]
			# This makes sure nobody except the command sender can interact with the "menu"

		try:
			reaction, user = await bot.wait_for("reaction_add",
													timeout=60,
													check=check)
				# waiting for a reaction to be added - times out after 60 seconds
				
			if str(reaction.emoji) == "👫":
				lang = 'en'
			elif str(reaction.emoji) == "🐼":
				lang='en_animals'
			elif str(reaction.emoji) == "⚽":
				lang='en_objects'
			elif str(reaction.emoji) == "<:BS_Cross:881610413874225292>":
				await message.delete()
				playing.remove(ctx.author.id)
				return
			else:
				await message.remove_reaction(reaction, user)
					# removes reactions if the user tries to go forward on the last page or
					# backwards on the first page
			
			aki = Akinator()
			first = await ctx.send("Starting Akinator Game! Hold On!")
			q = await aki.start_game(language=lang,child_mode=True)
			game_embed = discord.Embed(title=f"Question : {aki.step + 1}", color=0xFFFFE0)
			game_embed.add_field(name=q,value="[Yes(**y**) \ No(**n**)\ I dont know(**idk**)] \n [Probably(**p**)\ Probably Not(**pn**)\ Back(**b**)\ Quit(**q**)]")
			game_embed.set_footer(text=f"You have 45 sec to answer!")

			
			def check(msg):   #a check function which takes the user's response
				return msg
			def option_check(reaction, user):   #a check function which takes the user's response
				return user==ctx.author and str(reaction.emoji) in ['<:BS_Tick:881610301152305202>', '<:BS_Cross:881610413874225292>']
			n=80
			while aki.step<79:
				while True:    #Keeps running code until it guessed right. Or until its last question!
					if aki.step == 0:
						try:
							await first.delete()
							game_message = await ctx.send(embed=game_embed)
						except:
							pass
					while True :
						msg = await bot.wait_for('message',check=check,timeout=45)#Waits for the user to answer the question within 45 sec
						if msg.channel.id != 843860718268448778:
							return
						if msg.author == ctx.author:
							if msg.content.lower() in ['y','n','p','pn','idk','b','q','yes','no','i','probably']:
								ans = msg.content.lower()
								break
						
					if msg.content.lower() == 'q':      
						playing.remove(ctx.author.id)
						right = 1 #Just a variable to know wether loop has to be breaked.
						await aki.close()
						return await msg.reply("Game ended.")
					async with ctx.channel.typing():
						if msg.content.lower() == 'b' :   #to go back to previous question
							try:
								q = await aki.back()
							except:   #excepting trying-to-go-beyond-first-question error
								pass 
							#editing embed for next question
							game_embed = discord.Embed(title=f"Question : {aki.step +1}",color=0xFFFFE0)
							game_embed.add_field(name=q,value="[Yes(**y**) \ No(**n**)\ I dont know(**idk**)] \n [Probably(**p**)\ Probably Not(**pn**)\ Back(**b**)\ Quit(**q**)]")
							game_embed.set_footer(text=f"You have 45 sec to answer!")
							game_message = await msg.reply(embed=game_embed)
							continue
						else:
							
							if aki.progression >= n :#Checks the progression before asking question
								await ctx.send(random.choice(thonk))
								await aki.win()
								result_embed = discord.Embed(title="Is this your character?", colour=discord.Color.blue())
								result_embed.add_field(name=f"**{aki.first_guess['name']}**", value=f"{aki.first_guess['description']}\nRanking as **#{aki.first_guess['ranking']}**", inline=False)
								result_embed.add_field(name="\u200b",value="\u200b")
								result_embed.add_field(name="Am I right?",value="Add the reaction accordingly.")
								result_embed.set_image(url=aki.first_guess['absolute_picture_path'])
								result_message = await ctx.send(embed=result_embed)
								await result_message.add_reaction('<:BS_Tick:881610301152305202>')
								await result_message.add_reaction("<:BS_Cross:881610413874225292>")
								option, user = await bot.wait_for('reaction_add', check=option_check, timeout=45)
								if str(option.emoji) ==  '<:BS_Tick:881610301152305202>' :
									playing.remove(ctx.author.id)
									final_embed = discord.Embed(title="Akinator",description="It was nice playing with you! Hope to meet you again!", color=discord.Color.green())
									final_embed.set_thumbnail(url="https://cdn.discordapp.com/attachments/843860718268448778/884907894603149342/PicsArt_09-03-09.20.28.png")
									await ctx.send(embed=final_embed)
									guess = 1 #Just a variable to know wether loop has to be breaked.
									await aki.close()
									break
								elif str(option.emoji) == '<:BS_Cross:881610413874225292>':
									guess = 0
									n = n+7
									if aki.step>=79:
										right =0
										break
									q = await aki.answer(ans)
									#editing embed for next question
									game_embed = discord.Embed(title=f"Question : {aki.step +1}", color=0xFFFFE0)
									game_embed.add_field(name=q,value="[Yes(**y**) \ No(**n**)\ I dont know(**idk**)] \n [Probably(**p**)\ Probably Not(**pn**)\ Back(**b**)\ Quit(**q**)]")
									game_embed.set_footer(text=f"You have 45 sec to answer!")
									game_message = await msg.reply(embed=game_embed)
									continue
							else:
								if aki.step>=79:
									right =0
									break
								q = await aki.answer(ans)
										#editing embed for next question
								game_embed = discord.Embed(title=f"Question : {aki.step +1}", color=0xFFFFE0)
								game_embed.add_field(name=q,value="[Yes(**y**) \ No(**n**)\ I dont know(**idk**)] \n [Probably(**p**)\ Probably Not(**pn**)\ Back(**b**)\ Quit(**q**)]")
								game_embed.set_footer(text=f"You have 45 sec to answer!")
								game_message = await msg.reply(embed=game_embed)
								continue
				if guess == 1: # Guess right! So loops break
					right = 1 # Just a avriable to know whether thats last question
					break
				else:
					right = 0 # Guessed wrong but last question
					break
			if right == 0: # GUessed wrong but will make last guess As its last question
				await ctx.send(random.choice(thonk))
				await aki.win()
				result_embed = discord.Embed(title="Akinator", colour=discord.Color.blue())
				result_embed.add_field(name=f"**{aki.first_guess['name']}**", value=f"{aki.first_guess['description']}\nRanking as **#{aki.first_guess['ranking']}**", inline=False)
				result_embed.add_field(name="\u200b",value="\u200b")
				result_embed.add_field(name="Am I right?",value="Add the reaction accordingly.")
				result_embed.set_image(url=aki.first_guess['absolute_picture_path'])
				result_message = await ctx.send(embed=result_embed)
				await result_message.add_reaction('<:BS_Tick:881610301152305202>')
				await result_message.add_reaction("<:BS_Cross:881610413874225292>")
				option, user = await bot.wait_for('reaction_add', check=option_check, timeout=15)
				if str(option.emoji) ==  '<:BS_Tick:881610301152305202>':
					playing.remove(ctx.author.id)
					final_embed = discord.Embed(title="Akinator",description="It was nice playing with you! Hope to meet you again!", color=discord.Color.green())
					final_embed.set_thumbnail(url="https://cdn.discordapp.com/attachments/843860718268448778/884907894603149342/PicsArt_09-03-09.20.28.png")
					await ctx.send(embed=final_embed)
					await aki.close()
					
				elif str(option.emoji) == '<:BS_Cross:881610413874225292>':
					playing.remove(ctx.author.id)
					final_embed = discord.Embed(title="Akinator",description="I lost this time. Hope to meet you again!", color=discord.Color.red())
					final_embed.set_thumbnail(url="https://cdn.discordapp.com/attachments/843860718268448778/884907894603149342/PicsArt_09-03-09.20.28.png")
					await ctx.send(embed=final_embed)
					await aki.close()

		except asyncio.TimeoutError:
			playing.remove(ctx.author.id)
			await ctx.send("Didn't answered in time!")

@akinator_game.error
async def akinator_game_error(ctx,error):
	try:
		playing.remove(ctx.author.id)
	except :
		pass
	print(error)
'''
#------------------------------------------------------------
@bot.event
async def on_command_error(ctx, error):
	if isinstance(error, commands.CommandNotFound):
		pass
	elif 'Forbidden' in str(error):
		await ctx.send("The bot lacks permissions to do that task")
	elif isinstance(error, commands.MissingPermissions):
		await ctx.send("You dont have permission to use that command")
	elif isinstance(error, commands.CommandOnCooldown):
		container = card()
		container.add_text(f"### {icon('i_hourglass')} On cooldown")
		container.add_text(f"That command was used recently. Try again <t:{int(time.time() + error.retry_after)}:R>.")
		await ctx.send(view=view(container))
	elif isinstance(error,commands.MissingRequiredArgument):
		cur.execute("SELECT * FROM command WHERE name like ?", (ctx.command.name,))
		hint = cur.fetchone()
		if hint is None:
			return
		await ctx.send(view=command_help_card(
			hint,"Values in () are optional and values in [] are required"))


	else:
		raise error

def convert(seconds):
    seconds = seconds % (24 * 3600)
    hour = seconds // 3600
    seconds %= 3600
    minutes = seconds // 60
    seconds %= 60
      
    return "%02d min %02d sec" % (minutes, seconds)

bot.run(os.getenv('DISCORD_BOT_TOKEN'))