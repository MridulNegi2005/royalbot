import discord
from discord.ext import commands
import aiohttp
import os
from discord.commands import slash_command,SlashCommandGroup,permissions,Option
from ui import icon, card, view

base_url = "https://api.openweathermap.org/data/2.5/weather"
ICON = "https://i.ibb.co/CMrsxdX/weather.png"


def weather_view(name,report,requester):
  sky = report["weather"][0]
  main = report["main"]
  # OpenWeather's own picture for the current sky (sun, rain, snow...), not one fixed image.
  art = f"https://openweathermap.org/img/wn/{sky['icon']}@4x.png" if sky.get("icon") else ICON
  container = card()
  container.add_section(
    discord.ui.TextDisplay(f"## {icon('i_weather')} {name}\n-# {sky['description'].capitalize()}"),
    accessory=discord.ui.Thumbnail(art))
  container.add_separator(divider=True)
  container.add_text(f"{icon('i_thermo')} **Temperature** · {round(main['temp'])}°C"
                     f" · feels like {round(main.get('feels_like', main['temp']))}°C")
  container.add_text(f"{icon('i_drop')} **Humidity** · {main['humidity']}%")
  container.add_text(f"{icon('i_gauge')} **Pressure** · {main['pressure']} hPa")
  container.add_separator(divider=True)
  container.add_text(f"-# Requested by {requester}")
  return view(container)


class Weather(commands.Cog):
  def __init__(self,bot):
    self.bot = bot

  @slash_command(description="Check weather of a particular City/State/Country")
  async def weather(self,ctx, city:Option(str,"Region Name")):
    api_key = os.getenv("OPENWEATHER_API_KEY")
    if not api_key:
      await ctx.respond("The weather API key is not configured.",ephemeral=True)
      return

    await ctx.defer()
    params = {"appid": api_key, "q": city, "units": "metric"}
    try:
      async with aiohttp.ClientSession() as session:
        async with session.get(base_url,params=params,timeout=aiohttp.ClientTimeout(total=10)) as r:
          x = await r.json()
    except Exception as e:
      await ctx.send_followup(f"Could not reach the weather service: {e}")
      return

    if str(x.get("cod")) != "200":
      await ctx.send_followup(f"Could not find weather for **{city}**.")
      return

    await ctx.send_followup(view=weather_view(x.get("name",city), x, ctx.author.name))


def setup(bot):
  bot.add_cog(Weather(bot))
