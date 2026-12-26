import discord
from discord.ext import commands
from discord.commands import slash_command, Option
import asyncio
import re
import time
import os
import wavelink
from cogs.infinite_vc import music_blocked
from ui import icon, card, view


# ─── Spotify URL regex (used to detect Spotify links) ─────
SPOTIFY_REGEX = re.compile(r'https?://open\.spotify\.com/(track|album|playlist)/([a-zA-Z0-9]+)')


# ─── Song Wrapper ─────────────────────────────────────────

class Song:
    """Wraps a wavelink.Playable to provide a consistent interface
    that matches the old yt-dlp-based Song class."""

    def __init__(self, track: wavelink.Playable, requester: discord.Member = None):
        self.track = track
        self.title = track.title or 'Unknown'
        self.url = getattr(track, 'uri', '') or ''
        self.duration = (track.length or 0) / 1000  # Wavelink gives ms, we use seconds
        self.thumbnail = getattr(track, 'artwork', '') or ''
        self.uploader = getattr(track, 'author', '') or ''
        self.uploader_url = ''
        self.view_count = 0
        self.requester = requester

    @classmethod
    async def from_query(cls, query: str, requester: discord.Member = None) -> list['Song']:
        """Search for tracks and return a list of Song objects.
        Handles YouTube URLs, YouTube search, Spotify URLs (via LavaSrc),
        and YouTube playlists."""

        tracks: wavelink.Search = await wavelink.Playable.search(query)

        if not tracks:
            return []

        songs = []
        # If it's a playlist, tracks will be a Playlist object
        if isinstance(tracks, wavelink.Playlist):
            for track in tracks.tracks:
                songs.append(cls(track, requester))
        else:
            # Single track or search results — take the first result
            # Unless it's a direct URL which returns exactly one track
            if _is_url(query):
                # Direct URL — add all returned tracks (usually 1)
                for track in tracks:
                    songs.append(cls(track, requester))
            else:
                # Search query — take only the first result
                songs.append(cls(tracks[0], requester))

        return songs


def _is_url(query: str) -> bool:
    """Check if a query looks like a URL."""
    return query.startswith(('http://', 'https://'))


# ─── Progress Bar Helper ──────────────────────────────────

def _progress_bar(elapsed: int, total: int, length: int = 20) -> str:
    """Seek-bar style line like: `2:30` ━━━━━●─────────── `4:48`"""
    if total <= 0:
        return f"`{_fmt_time(elapsed)}` {'━' * length} `LIVE`"

    ratio = min(max(elapsed / total, 0.0), 1.0)
    pos = int(ratio * (length - 1))
    bar = '━' * pos + '●' + '─' * (length - 1 - pos)
    return f"`{_fmt_time(elapsed)}` {bar} `{_fmt_time(total)}`"


def _fmt_time(seconds: int) -> str:
    """Format seconds into MM:SS or HH:MM:SS."""
    seconds = max(0, int(seconds))
    h = seconds // 3600
    m = (seconds % 3600) // 60
    s = seconds % 60
    if h > 0:
        return f"{h:02d}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def _format_views(count: int) -> str:
    """Format large view counts into human-readable strings."""
    if count > 1_000_000_000:
        return f"{(count // 10_000_000) / 100}B views"
    elif count > 1_000_000:
        return f"{(count // 10_000) / 100}M views"
    elif count > 1_000:
        return f"{(count // 10) / 100}K views"
    return f"{count} views"


# ─── Custom Player ────────────────────────────────────────

class CosmicPlayer(wavelink.Player):
    """Custom Wavelink Player that adds queue, history, and loop state."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.queue_list: list[Song] = []
        self.history: list[Song] = []
        self.current_song: Song | None = None
        self.song_loop: bool = False
        self.queue_loop: bool = False
        self.text_channel: discord.TextChannel | None = None
        self.playback_start_time: float | None = None
        # Persistent "now playing" card + background task that advances its progress bar
        self.np_message: discord.Message | None = None
        self._np_task: asyncio.Task | None = None

    async def play_song(self, song: Song):
        """Play a Song object on this player."""
        self.current_song = song
        self.playback_start_time = time.time()

        # Volume is 0-1000 in Lavalink. We store as 0-100 user-facing.
        await self.play(song.track)

    async def play_next(self):
        """Advance to the next song in the queue."""
        # If looping current song, replay it
        if self.song_loop and self.current_song:
            await self.play_song(self.current_song)
            return

        # If queue looping, push current song to end of queue
        if self.queue_loop and self.current_song:
            self.queue_list.append(self.current_song)

        # Add current song to history
        if self.current_song:
            self.history.append(self.current_song)

        # Play next song in queue
        if self.queue_list:
            next_song = self.queue_list.pop(0)
            await self.play_song(next_song)
        else:
            self.current_song = None
            self.playback_start_time = None

    async def add_and_play(self, songs: list[Song]) -> Song | None:
        """Add songs to the queue. If nothing is playing, start playback."""
        if not songs:
            return None

        if self.current_song is None or (not self.playing and not self.paused):
            # Nothing playing => play the first song immediately, queue the rest
            first = songs[0]
            self.queue_list.extend(songs[1:])
            await self.play_song(first)
            return first
        else:
            # Something is playing => queue everything
            self.queue_list.extend(songs)
            return None

    def clear_queue(self):
        """Clear the queue and reset state."""
        self.queue_list.clear()
        self.current_song = None
        self.song_loop = False
        self.queue_loop = False
        self.playback_start_time = None
        self.stop_np_updater()

    # ─── Now Playing card updater ─────────────────────────
    def attach_now_playing(self, message: discord.Message):
        """Track a now-playing card message and start advancing its progress bar."""
        self.np_message = message
        self.start_np_updater()

    def start_np_updater(self):
        self.stop_np_updater()
        self._np_task = asyncio.create_task(self._np_updater())

    def stop_np_updater(self):
        if self._np_task and not self._np_task.done():
            self._np_task.cancel()
        self._np_task = None

    async def _np_updater(self):
        """Re-render the now-playing card so the bar moves.

        Every edit is a REST call against the same message, which eats the bot's
        rate limit budget, so keep the interval coarse and stop as soon as there is
        nothing moving. Three consecutive failed edits mean the card is gone."""
        failures = 0
        try:
            while True:
                await asyncio.sleep(15)
                if self.np_message is None or self.current_song is None or not self.connected:
                    break
                if self.paused:
                    continue
                try:
                    await self.np_message.edit(view=NowPlayingView(self))
                    failures = 0
                except discord.NotFound:
                    self.np_message = None
                    break
                except Exception:
                    failures += 1
                    if failures >= 3:
                        break
        except asyncio.CancelledError:
            pass


# Global reference for the NowPlayingView to access players
# (wavelink.Player is accessed via guild.voice_client)
def _get_cosmic_player(guild: discord.Guild) -> CosmicPlayer | None:
    """Get the CosmicPlayer for a guild, if it exists."""
    vc = guild.voice_client
    if isinstance(vc, CosmicPlayer):
        return vc
    return None


# ─── Now Playing Card (Components V2) ─────────────────────

def build_now_playing_container(player: CosmicPlayer) -> discord.ui.Container:
    """Build a Spotify-style now-playing card using Components V2."""
    song = player.current_song
    if not song:
        return discord.ui.Container(
            discord.ui.TextDisplay("### ⏹️  Nothing playing"),
        )

    elapsed = int((player.position or 0) / 1000)
    total = int(song.duration)

    status = "⏸️  Paused" if player.paused else "▶️  Now playing"

    if player.song_loop:
        loop_text = "\U0001f502 Song"
    elif player.queue_loop:
        loop_text = "\U0001f501 Queue"
    else:
        loop_text = "Off"

    queue_len = len(player.queue_list)
    requester = song.requester.mention if song.requester else "Unknown"

    title = f"## [{song.title}]({song.url})" if song.url else f"## {song.title}"
    artist = f"\n-# 🎤 {song.uploader}" if song.uploader else ""
    glyph = "⏸" if player.paused else "▶"

    container = discord.ui.Container()

    # Header + title/artist with small album art beside the text
    head = discord.ui.TextDisplay(f"### {status}\n{title}{artist}")
    if song.thumbnail:
        container.add_item(discord.ui.Section(head, accessory=discord.ui.Thumbnail(song.thumbnail)))
    else:
        container.add_item(head)

    container.add_separator(divider=True)
    container.add_item(discord.ui.TextDisplay(f"{glyph} {_progress_bar(elapsed, total)}"))
    container.add_separator(divider=True)
    container.add_item(discord.ui.TextDisplay(
        f"-# 👤 {requester}　　🎧 {queue_len} in queue　　🔁 {loop_text}"
    ))
    container.add_separator(divider=False)
    container.add_item(NowPlayingControls())
    return container


# ─── Now Playing Controls (Components V2 ActionRow) ───────

class NowPlayingControls(discord.ui.ActionRow):
    """Media controls rendered inside the now-playing Container."""

    @staticmethod
    def _get_player(interaction: discord.Interaction) -> CosmicPlayer | None:
        guild = interaction.guild
        return _get_cosmic_player(guild) if guild else None

    async def _check_vc(self, interaction: discord.Interaction) -> bool:
        """Verify the user is in the same VC as the bot."""
        player = self._get_player(interaction)
        if not player or not player.connected:
            await interaction.response.send_message("Bot is not connected to a voice channel.", ephemeral=True)
            return False
        if not interaction.user.voice or not interaction.user.voice.channel:
            await interaction.response.send_message("You are not in a voice channel.", ephemeral=True)
            return False
        if interaction.user.voice.channel != player.channel:
            await interaction.response.send_message("You must be in the same voice channel as the bot.", ephemeral=True)
            return False
        return True

    @discord.ui.button(emoji="⏮️", style=discord.ButtonStyle.secondary, custom_id="np_prev")
    async def prev_button(self, button: discord.ui.Button, interaction: discord.Interaction):
        if not await self._check_vc(interaction):
            return
        player = self._get_player(interaction)
        if not player or not player.history:
            await interaction.response.send_message("No previous song in history.", ephemeral=True)
            return
        prev_song = player.history.pop()
        player.queue_list.insert(0, prev_song)
        await interaction.response.send_message(f"Playing previous: **{prev_song.title}**", ephemeral=True)
        await player.stop()

    @discord.ui.button(emoji="⏯️", style=discord.ButtonStyle.success, custom_id="np_pause")
    async def pause_resume_button(self, button: discord.ui.Button, interaction: discord.Interaction):
        if not await self._check_vc(interaction):
            return
        player = self._get_player(interaction)
        if not player or not player.current_song:
            await interaction.response.send_message("Nothing is playing.", ephemeral=True)
            return
        await player.pause(not player.paused)
        await interaction.response.edit_message(view=NowPlayingView(player))

    @discord.ui.button(emoji="⏭️", style=discord.ButtonStyle.secondary, custom_id="np_skip")
    async def skip_button(self, button: discord.ui.Button, interaction: discord.Interaction):
        if not await self._check_vc(interaction):
            return
        player = self._get_player(interaction)
        if not player or not player.current_song:
            await interaction.response.send_message("Nothing is playing.", ephemeral=True)
            return
        if player.song_loop:
            await interaction.response.send_message("Disable loop first.", ephemeral=True)
            return
        await interaction.response.send_message("Skipped!", ephemeral=True)
        await player.stop()

    @discord.ui.button(emoji="⏹️", style=discord.ButtonStyle.danger, custom_id="np_stop")
    async def stop_button(self, button: discord.ui.Button, interaction: discord.Interaction):
        if not await self._check_vc(interaction):
            return
        player = self._get_player(interaction)
        await interaction.response.send_message("Stopped and disconnected.", ephemeral=True)
        if player:
            player.stop_np_updater()
            np = player.np_message
            player.clear_queue()
            await player.disconnect()
            if np:
                try:
                    await np.edit(view=NowPlayingView(player))
                except Exception:
                    pass

    @discord.ui.button(emoji="\U0001f501", style=discord.ButtonStyle.secondary, custom_id="np_loop")
    async def loop_button(self, button: discord.ui.Button, interaction: discord.Interaction):
        if not await self._check_vc(interaction):
            return
        player = self._get_player(interaction)
        if not player:
            await interaction.response.send_message("No active player.", ephemeral=True)
            return
        # Cycle: Off -> Song -> Queue -> Off
        if not player.song_loop and not player.queue_loop:
            player.song_loop, player.queue_loop = True, False
        elif player.song_loop:
            player.song_loop, player.queue_loop = False, True
        else:
            player.song_loop, player.queue_loop = False, False
        await interaction.response.edit_message(view=NowPlayingView(player))


# ─── Now Playing View ─────────────────────────────────────

class NowPlayingView(discord.ui.DesignerView):
    """Holds the now-playing Container and its controls."""

    def __init__(self, player: CosmicPlayer):
        super().__init__(timeout=None)
        self.add_item(build_now_playing_container(player))


# ─── Queue and history cards ──────────────────────────────

QUEUE_PAGE = 10


def song_line(number, song):
    # A display name, not a mention: mentions inside a container would ping the requester.
    who = f" · {song.requester.display_name}" if song.requester else ""
    return f"`{number:>2}` **{discord.utils.escape_markdown(song.title[:80])}**{who}"


def queue_view(player, page, owner):
    songs = player.queue_list
    pages = max(1, -(-len(songs) // QUEUE_PAGE))
    page = max(0, min(page, pages - 1))
    container = card()
    container.add_text(f"## {icon('i_queue')} Queue\n-# {len(songs)} song{'' if len(songs) == 1 else 's'} up next")
    if player.current_song:
        container.add_separator(divider=True)
        container.add_text(f"{icon('i_music')} **Now playing** · "
                           f"{discord.utils.escape_markdown(player.current_song.title[:80])}")
    container.add_separator(divider=True)
    start = page * QUEUE_PAGE
    container.add_text("\n".join(song_line(start + i + 1, s) for i, s in enumerate(songs[start:start + QUEUE_PAGE])))
    if pages > 1:
        container.add_separator(divider=True)
        container.add_text(f"-# Page {page + 1} of {pages}")
        container.add_item(QueueControls(owner, page, pages))
    return view(container, timeout=300)


class QueueControls(discord.ui.ActionRow):
    def __init__(self, owner, page, pages):
        super().__init__()
        self.owner = owner
        self.page = page
        self.back.disabled = page == 0
        self.forward.disabled = page >= pages - 1

    async def _turn(self, interaction, page):
        if interaction.user.id != self.owner:
            await interaction.response.send_message("Run /queue yourself to page through it.", ephemeral=True)
            return
        # Re-read the live queue: songs may have played or been added since.
        player = _get_cosmic_player(interaction.guild)
        if not player or not player.queue_list:
            container = card()
            container.add_text(f"{icon('i_queue')} The queue is empty now.")
            await interaction.response.edit_message(view=view(container))
            return
        await interaction.response.edit_message(view=queue_view(player, page, self.owner))

    @discord.ui.button(emoji="◀", style=discord.ButtonStyle.secondary)
    async def back(self, button, interaction):
        await self._turn(interaction, self.page - 1)

    @discord.ui.button(emoji="▶", style=discord.ButtonStyle.secondary)
    async def forward(self, button, interaction):
        await self._turn(interaction, self.page + 1)


# ─── Music Cog ────────────────────────────────────────────

class Music(commands.Cog, name="Music"):
    def __init__(self, bot):
        self.bot = bot

    def _get_player(self, ctx) -> CosmicPlayer | None:
        return _get_cosmic_player(ctx.guild)

    # ─── Wavelink Events ──────────────────────────────────

    @commands.Cog.listener()
    async def on_wavelink_node_ready(self, payload: wavelink.NodeReadyEventPayload):
        print(f"[LAVALINK] Node '{payload.node.identifier}' is ready! "
              f"(Resumed: {payload.resumed}, Session: {payload.session_id})")

    @commands.Cog.listener()
    async def on_wavelink_track_end(self, payload: wavelink.TrackEndEventPayload):
        """Called when a track finishes. Advance the queue."""
        player = payload.player
        if not isinstance(player, CosmicPlayer):
            return

        # Advance on a natural end, a load failure and a skip, but not on REPLACED —
        # there a new track was already started by player.play().
        # Lavalink spells these "finished" / "loadFailed" / "stopped", so strip the
        # separators before comparing instead of guessing at the exact casing.
        reason = str(payload.reason).upper().replace("_", "")
        if reason in ("FINISHED", "LOADFAILED", "STOPPED"):
            await player.play_next()

    @commands.Cog.listener()
    async def on_wavelink_track_start(self, payload: wavelink.TrackStartEventPayload):
        """Called when a track starts playing. Update playback time."""
        player = payload.player
        if isinstance(player, CosmicPlayer):
            player.playback_start_time = time.time()

    @commands.Cog.listener()
    async def on_voice_state_update(self, member, before, after):
        """Leave once the channel is empty. A forgotten player keeps a voice
        websocket and the now-playing updater alive for as long as the bot runs."""
        if member.bot or before.channel is None:
            return
        player = _get_cosmic_player(member.guild)
        if player is None or player.channel is None:
            return
        if before.channel != player.channel or after.channel == player.channel:
            return
        if any(not m.bot for m in player.channel.members):
            return
        await asyncio.sleep(120)
        if player.connected and player.channel and not any(not m.bot for m in player.channel.members):
            player.clear_queue()
            await player.disconnect()

    # ─── Play ─────────────────────────────────────────────

    @slash_command(description="Searches for the song and plays it if available.")
    async def play(self, ctx, query: Option(str, "Song name or Song/Playlist link from YT or Spotify")):
        if await music_blocked(ctx):
            return
        await ctx.defer()

        # 1. Check if user is in a voice channel
        if not ctx.author.voice or not ctx.author.voice.channel:
            await ctx.send_followup("<:call_disconnect:918875403567910933> You are not connected to a Voice Channel.")
            return

        channel = ctx.author.voice.channel

        # Without a live node every call below fails with a wavelink traceback the
        # user cannot act on, so say what is actually wrong.
        if not any(n.status == wavelink.NodeStatus.CONNECTED for n in wavelink.Pool.nodes.values()):
            await ctx.send_followup("The music server is not reachable right now. Ask an admin to check Lavalink.")
            return

        # 2. Connect or get existing player
        player: CosmicPlayer | None = self._get_player(ctx)
        if not player:
            try:
                player = await channel.connect(cls=CosmicPlayer)
                player.text_channel = ctx.channel
                await ctx.send_followup(f"<:call_connect:918875388527145091> Joined <#{channel.id}>")
            except Exception as e:
                print(f"[MUSIC] Failed to connect: {e}")
                await ctx.send_followup("Failed to connect to voice channel. Please try again.")
                return
        elif not player.connected:
            try:
                await player.connect(timeout=60.0)
                player.text_channel = ctx.channel
                await ctx.send_followup(f"<:call_connect:918875388527145091> Joined <#{channel.id}>")
            except Exception as e:
                print(f"[MUSIC] Failed to reconnect: {e}")
                await ctx.send_followup("Failed to connect to voice channel. Please try again.")
                return

        # 3. Search for tracks
        await ctx.send_followup(f"Searching for **{query}**...")

        # Detect Spotify URL and prefix for LavaSrc
        spotify_match = SPOTIFY_REGEX.search(query)
        if spotify_match and not query.startswith(('http://', 'https://')):
            # Shouldn't happen but just in case
            pass

        try:
            songs = await Song.from_query(query, ctx.author)
        except Exception as e:
            print(f"[MUSIC] Search error: {e}")
            await ctx.send_followup(f"Error searching: {e}")
            return

        if not songs:
            await ctx.send_followup("Query not found.")
            return

        # 4. Play
        first_played = await player.add_and_play(songs)

        if first_played:
            msg = await ctx.send_followup(view=NowPlayingView(player), allowed_mentions=discord.AllowedMentions.none())
            player.attach_now_playing(msg)

            if len(songs) > 1:
                await ctx.send_followup(f"Added **{len(songs) - 1}** more song(s) to the queue.")
        else:
            if len(songs) == 1:
                await ctx.send_followup(f"**{songs[0].title}** added to queue.")
            else:
                await ctx.send_followup(f"Added **{len(songs)}** song(s) to the queue.")

    # ─── Join ─────────────────────────────────────────────

    @slash_command(description="Joins the VC you are currently in.")
    async def join(self, ctx):
        if await music_blocked(ctx):
            return
        if not ctx.author.voice or not ctx.author.voice.channel:
            await ctx.respond("<:call_disconnect:918875403567910933> You are not connected to a Voice Channel.")
            return

        player = self._get_player(ctx)
        if player and player.connected:
            await player.move_to(ctx.author.voice.channel)
        else:
            await ctx.author.voice.channel.connect(cls=CosmicPlayer)

        await ctx.respond(f"<:call_connect:918875388527145091> Joined <#{ctx.author.voice.channel.id}>")

    # ─── Leave ────────────────────────────────────────────

    @slash_command(description="Disconnects the bot from VC")
    async def leave(self, ctx):
        if await music_blocked(ctx):
            return
        player = self._get_player(ctx)
        if player:
            player.clear_queue()
            await player.disconnect()
            await ctx.respond("<:call_disconnect:918875403567910933> Left Voice Channel")
        else:
            await ctx.respond("I'm not connected to a voice channel!")

    # ─── Now Playing ──────────────────────────────────────

    @slash_command(description="Shows the currently playing song with controls.")
    async def now_playing(self, ctx):
        player = self._get_player(ctx)
        if not player or not player.current_song:
            await ctx.respond("No song is being played currently!")
            return

        await ctx.respond(view=NowPlayingView(player), allowed_mentions=discord.AllowedMentions.none())
        player.attach_now_playing(await ctx.interaction.original_response())

    # ─── Skip ─────────────────────────────────────────────

    @slash_command(description="Skips the song")
    async def skip(self, ctx, index: Option(int, "Song index number", required=False, default=1)):
        player = self._get_player(ctx)
        if not player or not player.current_song:
            await ctx.respond("No song is being played currently!")
            return

        if player.song_loop:
            await ctx.respond("Disable loop first!")
            return

        if index > 1 and index - 1 < len(player.queue_list):
            for _ in range(index - 1):
                skipped = player.queue_list.pop(0)
                player.history.append(skipped)

        # Stop triggers track_end which calls play_next
        await player.stop()
        await ctx.respond("<:next:887770665250345021> Skipped!")

    # ─── Queue ────────────────────────────────────────────

    @slash_command(description="Shows the song queue")
    async def queue(self, ctx):
        player = self._get_player(ctx)
        if not player or not player.queue_list:
            await ctx.respond("Queue is Empty")
            return

        await ctx.respond(view=queue_view(player, 0, ctx.author.id))

    # ─── History ──────────────────────────────────────────

    @slash_command(description="Shows recently played songs")
    async def history(self, ctx):
        player = self._get_player(ctx)
        if not player or not player.history:
            await ctx.respond("No history yet!")
            return

        recent = list(reversed(player.history[-10:]))
        container = card()
        container.add_text(f"## {icon('i_history')} Recently played\n-# The last {len(recent)} song{'' if len(recent) == 1 else 's'}")
        container.add_separator(divider=True)
        container.add_text("\n".join(song_line(i + 1, s) for i, s in enumerate(recent)))
        await ctx.respond(view=view(container))

    # ─── Delete ───────────────────────────────────────────

    @slash_command(description="Deletes a particular song from the queue")
    async def delete(self, ctx, index: Option(str, "Write 'all' to clear or put a number to delete particular song")):
        player = self._get_player(ctx)
        if not player:
            await ctx.respond("No active player!")
            return

        if index == 'all':
            player.queue_list.clear()
            await ctx.respond("Queue cleared!")
        elif index.isnumeric():
            idx = int(index) - 1
            if 0 <= idx < len(player.queue_list):
                removed = player.queue_list.pop(idx)
                await ctx.respond(f"Removed **{removed.title}** from queue.")
            else:
                await ctx.respond("Invalid index!")
        else:
            await ctx.respond("Please enter only a number or type `all` to clear.")

    # ─── Pause ────────────────────────────────────────────

    @slash_command(description="Pauses the song")
    async def pause(self, ctx):
        player = self._get_player(ctx)
        if player and player.playing and not player.paused:
            await player.pause(True)
            await ctx.respond("<:pause:918871873650053162> Song Paused!")
        else:
            await ctx.respond("Nothing is playing!")

    # ─── Resume ───────────────────────────────────────────

    @slash_command(description="Resumes the song")
    async def resume(self, ctx):
        player = self._get_player(ctx)
        if player and player.paused:
            await player.pause(False)
            await ctx.respond("<:play:918874928219050094> Song was resumed!")
        else:
            await ctx.respond("Nothing is paused!")

    # ─── Volume ───────────────────────────────────────────

    @slash_command(description="Changes the volume of the player.")
    async def volume(self, ctx, volume: Option(int, "Volume number [0-100]")):
        player = self._get_player(ctx)
        if not player:
            await ctx.respond("No active player!")
            return

        vol = max(0, min(100, volume))
        # In Lavalink 100 is already normal volume. Sending vol*10 played everything
        # at up to 10x gain, which is where the clipping came from.
        await player.set_volume(vol)

        await ctx.respond(f"Volume set to **{vol}%**")

    # ─── Loop ─────────────────────────────────────────────

    @slash_command(description="Toggles loop")
    async def loop(self, ctx):
        player = self._get_player(ctx)
        if not player:
            await ctx.respond("No active player!")
            return

        player.song_loop = not player.song_loop
        if player.song_loop:
            player.queue_loop = False
        status = "Enabled" if player.song_loop else "Disabled"
        await ctx.respond(f"<:Loop:956597783744372756> Looping {status}")

    # ─── Queue Loop ───────────────────────────────────────

    @slash_command(description="Toggles queue looping")
    async def queueloop(self, ctx):
        player = self._get_player(ctx)
        if not player:
            await ctx.respond("No active player!")
            return

        player.queue_loop = not player.queue_loop
        if player.queue_loop:
            player.song_loop = False
        status = "Enabled" if player.queue_loop else "Disabled"
        await ctx.respond(f"<:Loop:956597783744372756> Queue Looping {status}")

    # ─── Spotify Info ─────────────────────────────────────

    @slash_command(description="Shows Spotify song details, user is listening to")
    async def spotifyinfo(self, ctx, member: Option(discord.Member, "Specify member", required=False, default=None)):
        member = member if member else ctx.author
        spotify_result = next(
            (
                activity
                for activity in member.activities
                if isinstance(activity, discord.Spotify)
            ),
            None,
        )

        if spotify_result is None:
            await ctx.respond(f"{member.display_name} is not listening to Spotify.")
            return

        duration = spotify_result.duration
        container = card()
        container.add_section(
            discord.ui.TextDisplay(
                f"## {icon('i_music')} {discord.utils.escape_markdown(spotify_result.title)}\n"
                f"-# by {discord.utils.escape_markdown(', '.join(spotify_result.artists))}"),
            accessory=discord.ui.Thumbnail(spotify_result.album_cover_url))
        container.add_separator(divider=True)
        container.add_text(f"{icon('i_image')} **Album** · {discord.utils.escape_markdown(spotify_result.album)}")
        container.add_text(f"{icon('vc_time')} **Length** · {duration.seconds // 60}:{duration.seconds % 60:02d}")
        container.add_separator(divider=True)
        container.add_text(f"-# {icon('i_user')} {member.display_name} is listening on Spotify")
        await ctx.respond(view=view(container))

    # ─── Before Invoke Checks ─────────────────────────────

    @skip.before_invoke
    @leave.before_invoke
    @resume.before_invoke
    @pause.before_invoke
    @loop.before_invoke
    @queueloop.before_invoke
    @delete.before_invoke
    @volume.before_invoke
    async def voice_state(self, ctx):
        # Allow if user has specific roles OR if in a non-restricted guild
        has_role = (
            ctx.guild.get_role(767591734850879495) in ctx.author.roles
            or ctx.guild.get_role(816681109001207808) in ctx.author.roles
        )
        is_restricted_guild = ctx.guild.id in (767591734841835540, 1102496776700833825)

        if has_role or not is_restricted_guild:
            # Just check that user is in a VC
            if not ctx.author.voice or not ctx.author.voice.channel:
                await ctx.respond("<:call_disconnect:918875403567910933> You are not connected to a Voice Channel.")
                raise commands.CommandError()
        else:
            # Restricted guild, non-privileged user
            allowed_channels = (767591735693410370, 888410427896242194, 1205935346899095552)
            allowed_vcs = (888315285629722624, 1205935289269493842)

            if ctx.channel.id not in allowed_channels:
                await ctx.respond("You can use this command only in <#767591735693410370>")
                raise commands.CommandError()
            if not ctx.author.voice or not ctx.author.voice.channel:
                await ctx.respond("<:call_disconnect:918875403567910933> You are not connected to a Voice Channel.")
                raise commands.CommandError()
            if ctx.author.voice.channel.id not in allowed_vcs:
                await ctx.respond("I can play music only in <#888315285629722624>")
                raise commands.CommandError()
            if ctx.voice_client and ctx.author.voice.channel != ctx.voice_client.channel:
                await ctx.respond("<:call_disconnect:918875403567910933> You are not connected to Bot's Voice Channel.")
                raise commands.CommandError()

    @join.before_invoke
    async def voice_channel(self, ctx):
        has_role = (
            ctx.guild.get_role(767591734850879495) in ctx.author.roles
            or ctx.guild.get_role(816681109001207808) in ctx.author.roles
        )
        is_restricted_guild = ctx.guild.id in (767591734841835540, 1102496776700833825)

        if has_role or not is_restricted_guild:
            if not ctx.author.voice or not ctx.author.voice.channel:
                raise commands.CommandError()
        else:
            allowed_channels = (767591735693410370, 888410427896242194, 1205935346899095552)
            allowed_vcs = (888315285629722624, 1205935289269493842)

            if ctx.channel.id not in allowed_channels:
                await ctx.respond("You can use this command only in <#767591735693410370>")
                raise commands.CommandError()
            if not ctx.author.voice or not ctx.author.voice.channel:
                await ctx.respond("<:call_disconnect:918875403567910933> You are not connected to a Voice Channel.")
                raise commands.CommandError()
            if ctx.author.voice.channel.id not in allowed_vcs:
                await ctx.respond("I can play music only in <#888315285629722624>")
                raise commands.CommandError()

    @queue.before_invoke
    @now_playing.before_invoke
    async def bruh(self, ctx):
        has_role = (
            ctx.guild.get_role(767591734850879495) in ctx.author.roles
            or ctx.guild.get_role(816681109001207808) in ctx.author.roles
        )
        is_restricted_guild = ctx.guild.id in (767591734841835540, 1102496776700833825)

        if has_role or not is_restricted_guild:
            pass
        else:
            allowed_channels = (767591735693410370, 888410427896242194, 1205935346899095552)
            if ctx.channel.id not in allowed_channels:
                await ctx.respond("You can use this command only in <#767591735693410370>")
                raise commands.CommandError()


def setup(bot):
    bot.add_cog(Music(bot))