from discord.ext import commands
from discord.ext.commands.cog import Cog
import discord
from discord.commands import slash_command,SlashCommandGroup,permissions,Option
import random
import datetime
from ui import icon, card, view

VERIFIED_ROLE = 804028250997260308
RESULT_CHANNEL = 819183528402223157
WELCOME_CHANNEL = 814016728950112317
OTP_DIGITS = 5


async def start_verification(interaction):
    await interaction.response.send_message(view=VerifyPad(random.randint(10000,99999)),ephemeral=True)


async def verify_help(interaction):
    await interaction.response.send_message("Follow the simple,quick guide if you have trouble verifying",file=discord.File(r"./cogs/assests/Verify Help.mp4"),ephemeral=True)


class PreVerify(discord.ui.View):
    """Registered at startup for the verification panel. Older panels were posted as an
    embed with these buttons, so the custom_ids must never change."""
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(emoji="<:White_Tick:1017507109568516147>",label=f"Verify Here", style=discord.ButtonStyle.blurple,custom_id="Preverify")
    async def preverify(self, button,interaction:discord.Interaction):
        await start_verification(interaction)
    @discord.ui.button(label=f"Help Me", style=discord.ButtonStyle.red,custom_id="Verify_Help")
    async def verifyhelp(self, button,interaction:discord.Interaction):
        await verify_help(interaction)


class PanelButtons(discord.ui.ActionRow):
    # Same custom_ids as PreVerify, so after a restart the registered view answers for
    # panels posted in either style.
    @discord.ui.button(emoji="<:White_Tick:1017507109568516147>",label=f"Verify Here", style=discord.ButtonStyle.blurple,custom_id="Preverify")
    async def preverify(self, button,interaction:discord.Interaction):
        await start_verification(interaction)
    @discord.ui.button(label=f"Help Me", style=discord.ButtonStyle.red,custom_id="Verify_Help")
    async def verifyhelp(self, button,interaction:discord.Interaction):
        await verify_help(interaction)


def panel_view():
    container = card()
    container.add_text(f"## {icon('i_shield')} Verification required")
    container.add_text("To keep out raids and spam accounts, everyone passes this short check first.")
    container.add_separator(divider=True)
    container.add_item(PanelButtons())
    return view(container)


class VerifyPad(discord.ui.DesignerView):
    """The typed digits used to live inside the embed and were read back on every press.
    A container has nowhere to keep them, so they live on this (ephemeral) view."""

    def __init__(self, otp):
        super().__init__(timeout=300)
        self.otp = otp
        self.typed = ""
        self.state = "typing"
        self.render()

    def _button(self, label, style, handler, emoji=None):
        button = discord.ui.Button(label=label, style=style, emoji=emoji, disabled=self.state != "typing")
        button.callback = handler
        return button

    def _digit(self, digit):
        async def press(interaction):
            if len(self.typed) < OTP_DIGITS:
                self.typed += digit
            self.render()
            await interaction.response.edit_message(view=self)
        return press

    async def _clear(self, interaction):
        self.typed = ""
        self.render()
        await interaction.response.edit_message(view=self)

    async def _confirm(self, interaction):
        if self.typed and self.otp == int(self.typed):
            self.state = "done"
            self.render()
            await interaction.response.edit_message(view=self)
            await verified(interaction)
        else:
            self.state = "failed"
            self.render()
            await interaction.response.edit_message(view=self)

    def render(self):
        self.clear_items()
        container = card()
        if self.state == "done":
            container.add_text(f"### {icon('i_ok')} You're verified\nHave fun in Cosmic's Universe!")
            self.add_item(container)
            return
        container.add_text(f"### {icon('i_shield')} Verification\nEnter **{self.otp}** below, then confirm.")
        shown = "Wrong code. Press **Verify Here** for a new one." if self.state == "failed" else (f"`{self.typed}`" if self.typed else "-# nothing yet")
        container.add_text(f"{icon('i_pencil')} **Input** · {shown}")
        container.add_separator(divider=True)
        blurple = discord.ButtonStyle.blurple
        for row in ("123", "456", "789"):
            container.add_item(discord.ui.ActionRow(*[self._button(d, blurple, self._digit(d)) for d in row]))
        container.add_item(discord.ui.ActionRow(
            self._button("Clear", discord.ButtonStyle.red, self._clear),
            self._button("0", blurple, self._digit("0")),
            self._button(None, discord.ButtonStyle.green, self._confirm, emoji="<:WhiteTick:1006961527737286726>")))
        self.add_item(container)


async def verified(interaction):
    role = interaction.guild.get_role(VERIFIED_ROLE)
    if role:
        await interaction.user.add_roles(role)
    time_gap = convert((datetime.datetime.now(datetime.timezone.utc)-interaction.user.joined_at).total_seconds())
    container = card()
    container.add_section(
        discord.ui.TextDisplay(f"### {icon('i_ok')} {interaction.user.name} verified\n-# {icon('i_hourglass')} {time_gap} after joining"),
        accessory=discord.ui.Thumbnail(interaction.user.display_avatar.url))
    channel = interaction.guild.get_channel(RESULT_CHANNEL)
    if channel:
        await channel.send(view=view(container),allowed_mentions=discord.AllowedMentions.none())
    channel = interaction.guild.get_channel(WELCOME_CHANNEL)
    if channel:
        await channel.send(content=f"Heya {interaction.user.mention} <a:nyaaCall:942016595495112735> ,\n**Welcome to Cosmic's Universe**! \nCome let's chat here and make some awesome friends <a:CS_BlueHearts:886856930516168705>",delete_after=120)


class Welcome(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
    @slash_command(description="Initiate Verification Process here",default_permission=False)
    @discord.default_permissions(administrator=True,)
    async def verify(self,ctx):
        await ctx.respond("Alright!",ephemeral=True)
        await ctx.send(view=panel_view())

    @commands.Cog.listener()
    async def on_ready(self):
        # on_ready fires again on every gateway resume.
        if not getattr(self, "views_ready", False):
            self.views_ready = True
            self.bot.add_view(PreVerify())
def convert(seconds):
    seconds = seconds % (24 * 3600)
    hour = seconds // 3600
    seconds %= 3600
    minutes = seconds // 60
    seconds %= 60
    if hour == 0:
        if minutes !=0:
            return "%02d min and %02d sec" % (minutes,seconds)
        else :
            return "%02d sec" % (seconds,)
    else:return "%02d hr, %02d min and %02d sec" % (hour,minutes,seconds)
def setup(bot):
    bot.add_cog(Welcome(bot))
