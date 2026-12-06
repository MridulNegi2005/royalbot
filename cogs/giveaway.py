import discord
from discord.commands import slash_command,SlashCommandGroup,permissions,Option
from discord.ext.commands.cog import Cog
from discord.ext import commands
from main import query,con
from ui import icon, card, view
import re
import time
from datetime import datetime, timezone, timedelta
from discord.ext import tasks
import aiohttp
import random
import base64,json
import heroku3
import os

#KEY=os.getenv('HEROKU_API_KEY')
#cloud = heroku3.from_key(KEY)
#app = cloud.apps()['royal-disc-bot']
#web = app.process_formation()['web']
extra = 150
min= 100
whitelist=[814016728950112317,883563221947125770] # 250,400,550,700,850,1000,1150,1300,1450
cooldown=[]
async def fetch_bs_player(tag):
    """Blocking requests.get here froze the whole bot for the length of the call."""
    headers = {"Authorization": f"Bearer {os.getenv('BRAWL_STARS_API_TOKEN')}"}
    url = f'https://bsproxy.royaleapi.dev/v1/players/%23{tag}'
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(url,headers=headers,timeout=aiohttp.ClientTimeout(total=10)) as r:
                return await r.json()
    except Exception as e:
        print(f"[giveaway] Brawl Stars lookup failed for {tag}: {e}")
        return {}

class Next(discord.ui.Button):
    def __init__(self,item,winners,picture,query,con,ctx,message,tag,role):
        self.ctx=ctx
        self.item = item
        self.winners = winners
        self.picture = picture
        self.query = query
        self.message=message
        self.tag=tag
        self.role=role
        self.con = con # YOUR user ID to receive DM
        super().__init__(
            label="Next",
            style=discord.enums.ButtonStyle.green,
            custom_id="Next"
        )
    async def callback(self,interaction:discord.Interaction):
        if self.ctx.author.id!=interaction.user.id:
            await interaction.response.send_message(f"You can't setup this giveaway. Command was called by <@{self.ctx.author.id}>",ephemeral=True)
            return
        day,hour,min='0','0','0'
        for x in self.view.children:
            if x.custom_id == '7':
                if x.placeholder != 'Select days':
                    day = x.placeholder
                else:day='0'
            if x.custom_id == '24':
                if x.placeholder != 'Select hours':
                    hour = x.placeholder
                else:hour='0'
            if x.custom_id == '60':
                if x.placeholder != 'Select minutes':
                    min = x.placeholder
                else:min='0'
        time2 = converttime(day+'d '+hour+'h '+min+'m')
        if time2==0:
            await interaction.response.send_message(f'Select duration!',ephemeral=True)
        else:
            channel = interaction.guild.get_channel(783973682137530388)
            details = GiveawayCard(item=self.item.capitalize(), ends=int(time.time()+time2),
                                   host=interaction.user.id, winners=self.winners, role=self.role,
                                   messages=self.message, tag=self.tag,
                                   picture=self.picture.url if self.picture else None)
            message = await channel.send(view=details.view(),allowed_mentions=discord.AllowedMentions.none())
            sql = 'INSERT INTO "gconfig" values (%s,%s,%s,%s,%s,%s)'
            val=(int(time.time())+time2,message.id,self.winners,self.message,self.tag,self.role)
            self.query.execute(sql,val)
            self.con.commit()
            #sql = 'DELETE FROM "giveaway"'
            #self.query.execute(sql)
            #self.con.commit()
        await interaction.response.edit_message(content="Giveaway successfully created in <#783973682137530388>.\n*Do not create any other giveaway while this is running. Else the current giveaway will stop!*",view=None)
        
class Dropdown(discord.ui.Select):
    def __init__(self,x,ctx):
        options=[]
        self.ctx=ctx
        if x<25:
            for i in range(x):
                options.append(discord.SelectOption(label=f"{i}"))
        else:
            for i in range(0,x,5):
                options.append(discord.SelectOption(label=f"{i}"))
            options.append(discord.SelectOption(label="1"))
        if x==7:placeholder='Select days'
        if x==24:placeholder='Select hours'
        if x==60:placeholder='Select minutes'
        super().__init__(
            placeholder=placeholder,
            min_values=1,
            max_values=1,
            options=options,
            custom_id=str(x)
        )
    async def callback(self,interaction: discord.Interaction):
        if self.ctx.author.id!=interaction.user.id:
            await interaction.response.send_message(f"You can't setup this giveaway. Command was called by <@{self.ctx.author.id}>",ephemeral=True)
            return
        self.placeholder=str(self.values[0])
        await interaction.response.edit_message(view=self.view)

class remove(discord.ui.View):
    def __init__(self,query,con,message_id):
        self.query = query
        self.con = con
        self.message_id = message_id
        super().__init__()
    @discord.ui.button(emoji='<:BS_Tick:881610301152305202>', style=discord.ButtonStyle.green)
    async def yes(self,button,interaction):
        sql = 'DELETE FROM "giveaway" WHERE "user"= %s AND "message"=%s'
        val=(interaction.user.id,self.message_id)
        self.query.execute(sql,val)
        await interaction.response.edit_message(content="Your entry has been removed :(",view=None)
    @discord.ui.button(emoji='<:BS_Cross:881610413874225292>', style=discord.ButtonStyle.red)
    async def no(self,button,interaction:discord.Interaction):
        await interaction.response.edit_message(content="Your entry has not been removed :D",view=None)

class Continue(discord.ui.View):
    def __init__(self,player,query,con,ref,ctx,message_id):
        self.query = query
        self.con=con
        self.player = player
        self.ref=ref
        self.ctx=ctx
        self.message_id=message_id
        super().__init__()
    @discord.ui.button(emoji='<:BS_Tick:881610301152305202>', style=discord.ButtonStyle.green)
    async def yes(self,button,interaction:discord.Interaction):
        if self.ref == 'enter':
            sql = 'INSERT INTO "giveaway" ("user","tag","message") values (%s,%s,%s)'
            print("UPAR DEKH!")
            val=(interaction.user.id,self.player,self.message_id)
            self.query.execute(sql,val)
            self.con.commit()
            await interaction.response.edit_message(content="Giveaway entry confirmed!",view=None)
        elif self.ref=='end':
            await end2(interaction.client,self.message_id)
            await interaction.response.edit_message(content="Giveaway ended!",view=None)
    @discord.ui.button(emoji='<:BS_Cross:881610413874225292>', style=discord.ButtonStyle.red)
    async def no(self,button,interaction:discord.Interaction):
        if self.ref=='enter':
            await interaction.response.edit_message(content="Giveaway entry failed.Try again",view=None)
        elif self.ref=='end':
            await interaction.response.edit_message(content="Your giveaway is safely running!",view=None)

class tag(discord.ui.Modal):
    def __init__(self,query,con,message_id,*args, **kwargs):
        self.query=query
        self.con = con
        self.message_id=message_id
        super().__init__(
            discord.ui.InputText(
                label="Brawl Stars tag"
                
            ),*args, **kwargs
        )
    async def callback(self, interaction: discord.Interaction):
        bstag = self.children[0].value.replace('#','').strip()
        headers = {"Authorization": f"Bearer {os.getenv('BRAWL_STARS_API_TOKEN')}"}
        url = f'https://bsproxy.royaleapi.dev/v1/players/%23{bstag}'
        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(url,headers=headers,timeout=aiohttp.ClientTimeout(total=10)) as r:
                    data = await r.json()
        except Exception as e:
            await interaction.response.send_message(f"Could not reach the Brawl Stars API. Try again in a minute.\n`{e}`",ephemeral=True)
            return
        if 'name' not in data:
            reason = data.get('reason','unknown')
            if reason=='notFound':
                await interaction.response.send_message("Incorrect Brawl Stars Tag! Try again",ephemeral=True)
            else:
                await interaction.response.send_message(f"Error. Contact <@745884061066592266> for more guidance!\nSend a screenshot of this error code : {reason}",ephemeral=True)
            return
        view = Continue(bstag,self.query,self.con,'enter',self,self.message_id)
        await interaction.response.send_message(f"Are you **{data['name']}**? Click Yes to enter giveaway\n*You can't change your player tag later. You will receive item in this account only.*",ephemeral=True,view=view)
class GiveawayCard:
    """Everything a giveaway card shows. The database keeps only the timing and the
    requirements, so ending a giveaway reads the rest back from the posted card."""

    def __init__(self, *, item, ends, host, winners, role=None, messages=None, tag="No", picture=None):
        self.item, self.ends, self.host, self.winners = item, ends, host, winners
        self.role, self.messages, self.tag, self.picture = role, messages, tag, picture

    def container(self, *, winner_ids=None, total=None):
        ended = winner_ids is not None
        container = card()
        when = f"Ended <t:{int(time.time())}:R>" if ended else f"Ends <t:{self.ends}:R> · <t:{self.ends}:f>"
        container.add_text(f"## {icon('i_gift')} {self.item}\n-# {when}")
        container.add_separator(divider=True)
        if self.host:
            container.add_text(f"{icon('i_crown')} **Hosted by** · <@{self.host}>")
        if ended:
            names = ", ".join(f"<@{w}>" for w in winner_ids) or "Nobody entered."
            container.add_text(f"{icon('i_trophy')} **Winner{'s' if len(winner_ids) != 1 else ''}** · {names}")
        else:
            container.add_text(f"{icon('i_trophy')} **Winners** · {self.winners}")
        if self.role:
            container.add_text(f"{icon('i_role')} **Required role** · <@&{self.role}>")
        if self.messages:
            container.add_text(f"{icon('i_chat')} **Messages needed** · {self.messages}")
        if self.tag == "Yes":
            container.add_text(f"{icon('i_ticket')} **Brawl Stars tag** · required to enter")
        if self.picture:
            container.add_gallery(discord.MediaGalleryItem(self.picture))
        container.add_separator(divider=True)
        if ended:
            container.add_text(f"-# {icon('i_members')} {total} participant{'' if total == 1 else 's'}")
        else:
            container.add_item(EnterRow())
        return container

    def view(self, **ended):
        return view(self.container(**ended))

    @classmethod
    def read(cls, message, ends, winners, messages, tag, role):
        texts, picture = [], None
        def walk(components):
            nonlocal picture
            for c in components:
                if isinstance(c, discord.components.TextDisplay):
                    texts.append(c.content)
                elif isinstance(c, discord.components.MediaGallery) and c.items and picture is None:
                    first = c.items[0]
                    picture = getattr(getattr(first, "media", None), "url", None) or getattr(first, "url", None)
                walk(getattr(c, "components", None) or [])
        walk(message.components)
        heading = texts[0].split("\n")[0] if texts else ""
        # "## <icon> Item": drop the markdown and the icon, keep the name.
        item = heading.removeprefix("## ").split(" ", 1)[-1] if heading.startswith("## ") else "Giveaway"
        host = next((int(m.group(1)) for t in texts if "Hosted by" in t
                     for m in [re.search(r"<@(\d+)>", t)] if m), None)
        return cls(item=item, ends=ends, host=host, winners=winners, role=role,
                   messages=messages, tag=tag, picture=picture)


async def enter_giveaway(interaction):
    sql = 'SELECT * FROM "gconfig" where "message"=%s'
    query.execute(sql,(interaction.message.id,))
    message = query.fetchall()
    if not message:
        await interaction.response.send_message("This giveaway has already ended.",ephemeral=True)
        return
    message2=message[0][3]
    tag2=message[0][4]
    role = message[0][5]
    if role!=None:
        y=0
        for x in interaction.user.roles:
            if x.id==role:
                y=1
        if y==0:
            await interaction.response.send_message(f"You can't enter the giveaway because you are missing <@&{role}> role.",ephemeral=True)
            return
    if message2!=None:
        message2=int(message2)
        sql = 'SELECT * FROM "gmsg" where "user"=%s and "message"=%s'
        val=(interaction.user.id,interaction.message.id)
        query.execute(sql,val)
        count = query.fetchall()
        if len(count)==0:
            count = 0
        else:
            count = count[0][2]
        if count < message2:
            await interaction.response.send_message(f"You need to send atleast **{message2} messages** to enter the giveaway!\nYou current have **{count}** messages!",ephemeral=True)
            return
    sql = 'SELECT * FROM "giveaway" where "user" =%s and message=%s'
    val=(interaction.user.id,interaction.message.id)
    query.execute(sql,val)
    x = query.fetchall()
    if len(x)>0:
        await interaction.response.send_message("You have already entered the giveaway!\nWant to remove your entry?",ephemeral=True,view=remove(query,con,interaction.message.id))
    else:
        #tag='No'
        if tag2=='No':
            sql = 'INSERT INTO "giveaway" ("user","tag","message") values (%s,%s,%s)'
            val=(interaction.user.id,'None',interaction.message.id)
            query.execute(sql,val)
            con.commit()
            await interaction.response.send_message(content="Giveaway entry confirmed!",view=None,ephemeral=True)
        else:
            await interaction.response.send_modal(tag(query,con,interaction.message.id,title="Enter your Brawl Stars Tag!"))


async def giveaway_info(interaction):
    query.execute('SELECT * FROM giveaway where message=%s',(interaction.message.id,))
    container = card()
    container.add_text(f"{icon('i_members')} **Participants** · {len(query.fetchall())}")
    container.add_text(f"-# {icon('i_hourglass')} [Live timer](https://cosmicbot.web.app/?msg={interaction.message.id})")
    await interaction.response.send_message(view=view(container),ephemeral=True)


class enter(discord.ui.View):
    """Registered at startup. Giveaways posted as embeds carry these custom_ids, so they
    must never change; EnterRow uses the same ids for the container cards."""
    def __init__(self,query=None,con=None):
        super().__init__(timeout=None)

    @discord.ui.button(label=f"Enter giveaway", style=discord.ButtonStyle.green,custom_id="Enter")
    async def enter2(self, button,interaction:discord.Interaction):
        await enter_giveaway(interaction)
    @discord.ui.button(emoji='<:info:1110747166928015461>',style=discord.ButtonStyle.blurple,custom_id="Info")
    async def info(self,button,interaction:discord.Interaction):
        await giveaway_info(interaction)


class EnterRow(discord.ui.ActionRow):
    @discord.ui.button(label=f"Enter giveaway", style=discord.ButtonStyle.green,custom_id="Enter")
    async def enter2(self, button,interaction:discord.Interaction):
        await enter_giveaway(interaction)
    @discord.ui.button(emoji='<:info:1110747166928015461>',style=discord.ButtonStyle.blurple,custom_id="Info")
    async def info(self,button,interaction:discord.Interaction):
        await giveaway_info(interaction)
class giveaway(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.query = query
        self.con = con
        self.tracked = []
        self.views_ready = False
        self.refresh_tracked.start()

    def cog_unload(self):
        self.refresh_tracked.cancel()
    giveaway = SlashCommandGroup("giveaway", "giveaways related commands",default_member_permissions=permissions.Permissions(administrator=True))

    @giveaway.command(default_permission=False,description="Start the giveaway")
    @discord.default_permissions(administrator=True,)
    async def start(self,ctx,item:Option(str,"Item you want to giveaway [Eg. Banana Colt Skin]"),winners:Option(int,'Number of winners for this giveaway.',choices=[1,2,3,4,5,10,15]),tag:Option(str,"Do you want BS Tag requirement?",choices=['Yes','No']),message:Option(int,"Message requirement?", requirement=False,default=None),picture:Option(discord.Attachment,'Add a picture or gif of what you are giveawaying. Adds to the appeal!',required=False,default=None),role:Option(discord.Role,'Want a role requirement?',required=False,default=None)):
        view = discord.ui.View(timeout=300)
        view.add_item(Dropdown(7,ctx))
        view.add_item(Dropdown(24,ctx))
        view.add_item(Dropdown(60,ctx))
        print(role)
        if role:
            role=role.id
        view.add_item(Next(item,winners,picture,self.query,self.con,ctx,message,tag,role))
        await ctx.respond("Enter duration",view=view)
    @giveaway.command(default_permission=False)
    @discord.default_permissions(administrator=True,)
    async def end(self,ctx,message_id:Option(str,"Message id of the giveaway")):
        message_id=int(message_id)
        view = Continue('',self.query,self.con,'end',self,message_id)
        await ctx.respond("Do you really want to **end** giveaway?",ephemeral=True,view=view)

    @giveaway.command(default_permission=False,description="Get another winner")
    @discord.default_permissions(administrator=True,)
    async def reroll(self,ctx,winner:Option(int,'Number of winners to reroll.',choices=[1,2,3,4,5]),message_id:Option(str,"Message id of the giveaway")):
        message_id=int(message_id)
        entries={}
        sql='SELECT * FROM giveaway where message=%s'
        query.execute(sql,(message_id,))
        myresult = query.fetchall()
        for x in myresult:
            entries[x[0]]=x[1]
        winners=[]
        if int(winner)>len(list(entries.keys())):
            winner = len(list(entries.keys()))
        winners= random.sample(list(entries.keys()), int(winner))
        if len(winners)>1: 
            winner_text="# Rerolled winners:\n"
        else:winner_text="# Rerolled winner:\n"
        if entries[winners[0]]=="None" :
            tag=0
        else:
            tag=1
        counter=0
        winner_text2=''
        for x in winners:
            if counter!=0:
                winner_text+='\n'
                winner_text2+=','
            if tag==1:
                winner_text2+=f'<@{x}>'
                data = await fetch_bs_player(entries[x])
                winner_text+=f'- <@{x}>\n  - Ingame name : {data.get("name","unknown")}\n  - Brawl Stars Tag : #{entries[x]}'
            else:
                winner_text2+=f'<@{x}>'
                winner_text+=f'- <@{x}>\n'
            counter+=1
        message:discord.Message
        ctx:discord.ApplicationContext
        await ctx.respond(winner_text)
    @commands.Cog.listener()
    async def on_ready(self):
        if not self.views_ready:
            self.views_ready = True
            self.bot.add_view(enter(self.query,self.con))
        await self.refresh_tracked()

    @tasks.loop(minutes=2)
    async def refresh_tracked(self):
        """Message counting only matters while a giveaway with a message requirement
        is open. Caching that list keeps on_message off the database entirely."""
        try:
            query.execute('SELECT "message" FROM gconfig WHERE "message2" IS NOT NULL')
            self.tracked = [row[0] for row in query.fetchall()]
        except Exception as e:
            print(f"[giveaway] could not refresh tracked giveaways: {e}")

    @refresh_tracked.before_loop
    async def before_refresh_tracked(self):
        await self.bot.wait_until_ready()

    @Cog.listener("on_message")
    async def on_message(self,message):
        if message.guild is None:
            return
        if message.author.bot:
            return
        if message.guild.id != 767591734841835540:
            return
        if message.channel.id not in whitelist:
            return
        if not self.tracked or message.author.id in cooldown:
            return
        for giveaway_msg in self.tracked:
            # message2 is scoped to one giveaway, so both keys belong in the WHERE.
            query.execute(
                'UPDATE "gmsg" SET "message2" = "message2" + 1 where "user"=%s and "message"=%s',
                (message.author.id,giveaway_msg))
            if query.rowcount == 0:
                query.execute(
                    'INSERT INTO "gmsg" ("user","message","message2") values (%s,%s,%s)',
                    (message.author.id,giveaway_msg,1))
                await message.reply("You can now join the giveaway!",
                                    allowed_mentions=discord.AllowedMentions.none(),
                                    delete_after=30)




async def end2(bot,message_id):
    sql='SELECT * FROM gconfig where "message"=%s'
    query.execute(sql,(message_id,))
    myresult = query.fetchall()
    if not myresult:
        return
    lines = myresult[0]
    # Drop the row first. Anything that fails below used to leave the giveaway in
    # gconfig, so the 30s loop announced the same winners over and over.
    query.execute('DELETE FROM "gconfig" where "message"=%s',(message_id,))
    message = await bot.get_channel(783973682137530388).fetch_message(int(lines[1]))
    winner=lines[2]
    # Giveaways posted before the switch to containers still carry an embed.
    legacy = bool(message.embeds)
    if legacy:
        embed = message.embeds[0]
        embed.set_field_at(index=0,name='Giveaway ended:',value=embed.fields[0].value)
    else:
        details = GiveawayCard.read(message, lines[0], lines[2], lines[3], lines[4], lines[5])
    entries={}
    sql='SELECT * FROM giveaway where message=%s'
    val=(message_id,)
    query.execute(sql,val)
    myresult = query.fetchall()
    for x in myresult:
        entries[x[0]]=x[1]
    total = len(entries)
    if total==0:
        if legacy:
            embed.add_field(name="Winners",value="Nobody entered.")
            await message.edit(embed=embed,view=None)
        else:
            await message.edit(view=details.view(winner_ids=[],total=0))
        await message.reply("Giveaway ended with no entries.")
        return
    winner = min(int(winner),total)
    winners= random.sample(list(entries.keys()), winner)
    if len(winners)>1:
        winner_text="# Congratulations to the winners:\n"
    else:winner_text="# Congratulations to the winner:\n"
    if entries[winners[0]]=="None" :
        tag=0
    else:
        tag=1
    counter=0
    winner_text2=''
    for x in winners:
        if counter!=0:
            winner_text+='\n'
            winner_text2+=','
        if tag==1:
            winner_text2+=f'<@{x}>'
            data = await fetch_bs_player(entries[x])
            winner_text+=f'- <@{x}>\n  - Ingame name : {data.get("name","unknown")}\n  - Brawl Stars Tag : #{entries[x]}'
        else:
            winner_text2+=f'<@{x}>'
            winner_text+=f'- <@{x}>\n'
        counter+=1
    winner_text+=f"\n\nTotal Participants : {total}\n*P.S. : Winners had only {round(((winner/total)*100),2)}% chance of winning*"
    if legacy:
        embed.add_field(name="Winners",value=winner_text2)
        await message.edit(embed=embed,view=None)
    else:
        await message.edit(view=details.view(winner_ids=winners,total=total))
    await message.reply(winner_text)

def converttime(time):
    ftime=0
    time = time.split()
    units = ["s", "h", "m", "d"]
    for x in time:
        unit = x[-1]
        if unit not in units:
            return "error"
        try:
            t = int(x[:-1])
        except ValueError:
            return "error"

        if unit == "s":
            ftime=ftime+t
        elif unit == "h":
            ftime=ftime+( 60 * 60 * t)
        elif unit == "m":
            ftime=ftime+(60 * t)
        elif unit == 'd':
            ftime=ftime+(24*60*60*t)
    return ftime
def setup(bot):
    bot.add_cog(giveaway(bot))