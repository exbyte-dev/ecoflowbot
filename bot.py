"""
EcoFlow Discord bot: alerts when grid power goes or returns, plus slash
commands to check the station and switch its outputs.

Usage:
    python bot.py
"""

import asyncio
import logging
import sys
from pathlib import Path

import discord
from discord.ext import tasks

from config import Config
from ecoflow.auth import EcoFlowApi, EcoFlowError
from ecoflow.monitor import LIVE, SAVER, EcoFlowMonitor
from ecoflow.state import DeviceState
from ui import StatusView, alert_embed, message_embed, switch_text

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("ecoflowbot")

MODE_FILE = Path(__file__).with_name(".mode")  # the mode chosen in Discord, kept across restarts
ON_OFF = discord.Option(str, "on or off", choices=["on", "off"])


class EcoFlowCog(discord.Cog):
    def __init__(self, bot: "EcoFlowBot") -> None:
        self.bot = bot

    @discord.slash_command(name="status", description="Battery, grid and outputs, with buttons to control them")
    async def cmd_status(self, ctx: discord.ApplicationContext) -> None:
        await ctx.defer(ephemeral=True)
        note = ""
        try:
            await asyncio.to_thread(self.bot.monitor.refresh)
        except EcoFlowError as exc:
            note = f"❌ {exc}."  # still show the last reading, with its age
        view = StatusView(self.bot, self.bot.can_control(ctx.author))
        view.interaction = ctx.interaction
        await ctx.respond(embed=view.embed(note), view=view, ephemeral=True)

    async def _switch(self, ctx: discord.ApplicationContext, output: str, state: str) -> None:
        if not await self._allowed(ctx):
            return
        await ctx.defer(ephemeral=True)
        text, colour = await switch_text(self.bot, output, state == "on")
        await ctx.respond(embed=message_embed(text, colour), ephemeral=True)

    async def _allowed(self, ctx: discord.ApplicationContext) -> bool:
        if self.bot.can_control(ctx.author):
            return True
        await ctx.respond(embed=message_embed("You're not allowed to control this station."), ephemeral=True)
        return False

    @discord.slash_command(name="ac", description="Turn the AC output on or off")
    async def cmd_ac(self, ctx: discord.ApplicationContext, state: ON_OFF) -> None:
        await self._switch(ctx, "ac", state)

    @discord.slash_command(name="usb", description="Turn the USB ports on or off")
    async def cmd_usb(self, ctx: discord.ApplicationContext, state: ON_OFF) -> None:
        await self._switch(ctx, "usb", state)

    @discord.slash_command(name="dc", description="Turn the 12 V car port on or off")
    async def cmd_dc(self, ctx: discord.ApplicationContext, state: ON_OFF) -> None:
        await self._switch(ctx, "dc", state)

    @discord.slash_command(name="mode", description="Live updates, or a check every few minutes to save data")
    async def cmd_mode(
        self, ctx: discord.ApplicationContext,
        mode: discord.Option(str, "live or saver", choices=[LIVE, SAVER]),
    ) -> None:
        if not await self._allowed(ctx):
            return
        self.bot.set_mode(mode)
        await ctx.respond(embed=message_embed(self.bot.mode_text(), 0x3498DB), ephemeral=True)

    @discord.Cog.listener()
    async def on_application_command_error(self, ctx: discord.ApplicationContext, error: Exception) -> None:
        logger.error("/%s failed", ctx.command, exc_info=error)
        try:
            await ctx.respond(embed=message_embed("Something went wrong. Try again."), ephemeral=True)
        except discord.HTTPException:
            pass  # the interaction expired


class EcoFlowBot(discord.Bot):
    def __init__(self, config: Config) -> None:
        super().__init__(intents=discord.Intents.default())
        self.cfg = config
        self._presence = ""
        self.monitor = EcoFlowMonitor(
            api=EcoFlowApi(config.api_host, config.ecoflow_access_key, config.ecoflow_secret_key),
            device_sn=config.device_sn,
            on_event=self._on_event,
            mode=self._saved_mode() or config.mode,
            poll_minutes=config.poll_minutes,
            high_volts=config.high_volts,
            ac_settings=config.ac_settings,
        )
        self._started = False
        self.add_cog(EcoFlowCog(self))

    async def on_ready(self) -> None:
        logger.info("Logged in as %s", self.user)
        if self._started:  # Discord fires this again after every reconnect
            self._presence = ""
            return
        self._started = True
        self.monitor.start()
        self._update_presence.start()

    async def close(self) -> None:
        if self._started:
            self._update_presence.cancel()
            await asyncio.to_thread(self.monitor.stop)
        await super().close()

    # ── Mode and permissions ───────────────────────────────────────────

    @staticmethod
    def _saved_mode() -> str:
        try:
            mode = MODE_FILE.read_text().strip()
        except OSError:
            return ""
        return mode if mode in (LIVE, SAVER) else ""

    def set_mode(self, mode: str) -> None:
        self.monitor.set_mode(mode)
        try:
            MODE_FILE.write_text(mode)
        except OSError as exc:
            logger.warning("Couldn't save the mode: %s", exc)

    def mode_text(self) -> str:
        if self.monitor.mode == LIVE:
            return "⚡ Live: updates every few seconds."
        every = f"{self.monitor.poll_minutes:g} min"
        return f"🕐 Data saver: checks every {every}, so alerts can be up to {every} late."

    def can_control(self, user: discord.abc.User) -> bool:
        return not self.cfg.allowed_user_ids or user.id in self.cfg.allowed_user_ids

    # ── Presence ───────────────────────────────────────────────────────

    @tasks.loop(seconds=30)
    async def _update_presence(self) -> None:
        state = self.monitor.state()
        if state.soc is None:
            return
        if state.online is False:
            text = f"{state.soc:.0f}%, offline"
        else:
            grid = {True: "grid on", False: "grid off", None: "grid unknown"}[state.grid]
            text = f"{'⚡' if state.direction == 'charging' else '🔋'} {state.soc:.0f}%, {grid}"
        if text != self._presence:
            try:
                await self.change_presence(activity=discord.Activity(type=discord.ActivityType.watching, name=text))
                self._presence = text
            except Exception as exc:  # e.g. mid-reconnect; an error here would end the loop for good
                logger.warning("Presence update failed: %s", exc)

    # ── Alerts ─────────────────────────────────────────────────────────

    def _on_event(self, event: str, state: DeviceState, seconds: float) -> None:
        """Called on the monitor's thread."""
        asyncio.run_coroutine_threadsafe(self._send(alert_embed(event, state, seconds)), self.loop)

    async def _send(self, embed: discord.Embed) -> None:
        targets: list[tuple[str, int]] = [("channel", self.cfg.discord_channel_id)]
        if self.cfg.discord_dm_user_id:
            targets.append(("user", self.cfg.discord_dm_user_id))
        for kind, target_id in targets:
            try:
                if kind == "channel":
                    target = self.get_channel(target_id) or await self.fetch_channel(target_id)
                else:
                    target = self.get_user(target_id) or await self.fetch_user(target_id)
                await target.send(embed=embed)
            except discord.DiscordException as exc:
                logger.error("Couldn't send the alert to %s %d: %s", kind, target_id, exc)


def main() -> None:
    try:
        config = Config.from_env()
    except EnvironmentError as exc:
        logger.error("Configuration error: %s", exc)
        sys.exit(1)

    # Python 3.12+ no longer creates an event loop on its own, and discord.Bot needs one.
    asyncio.set_event_loop(asyncio.new_event_loop())
    try:
        EcoFlowBot(config).run(config.discord_token, reconnect=True)
    except discord.LoginFailure:
        logger.error("Invalid Discord token. Check DISCORD_TOKEN.")
        sys.exit(1)


if __name__ == "__main__":
    main()
