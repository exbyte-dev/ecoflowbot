"""What people see in Discord: embeds and the buttons under /status."""

import asyncio
import logging
from typing import TYPE_CHECKING

import discord

from ecoflow.auth import EcoFlowError
from ecoflow.monitor import LIVE, SAVER
from ecoflow.state import DeviceState

if TYPE_CHECKING:
    from bot import EcoFlowBot

logger = logging.getLogger("ecoflowbot.ui")

GREEN, RED, ORANGE, BLUE, GREY = 0x2ECC71, 0xE74C3C, 0xF39C12, 0x3498DB, 0x95A5A6
OUTPUTS = {"ac": "AC", "usb": "USB", "dc": "12 V"}
LOW_BATTERY = 20
VIEW_TIMEOUT = 600  # Discord lets us edit a private reply for 15 minutes


# ── Formatting ─────────────────────────────────────────────────────────

def fmt(value: float | None, unit: str) -> str:
    return "?" if value is None else f"{value:.0f}{'' if unit == '%' else ' '}{unit}"


def duration(minutes: float) -> str:
    minutes = int(minutes)
    if minutes < 1:
        return "under a minute"
    days, hours, mins = minutes // 1440, minutes % 1440 // 60, minutes % 60
    if days:
        return f"{days} d {hours} h"
    return f"{hours} h {mins} min" if hours else f"{mins} min"


def battery_line(state: DeviceState) -> str:
    if state.soc is None:
        return "Battery unknown"
    filled = max(0, min(10, round(state.soc / 10)))
    return f"`{'█' * filled}{'░' * (10 - filled)}` **{state.soc:.0f}%**"


def time_line(state: DeviceState) -> str:
    left = state.remaining_minutes
    if state.direction == "charging":
        return f"Charging, full in {duration(left)}" if left else "Charging"
    if state.direction == "discharging":
        return f"On battery, about {duration(left)} left" if left else "On battery"
    return "Idle"


def grid_text(state: DeviceState, high_volts: float) -> str:
    if state.grid is None:
        return "Unknown"
    if not state.grid:
        return "🔴 Off"
    if state.grid_volts and state.grid_volts > high_volts:
        return f"⚠️ {state.grid_volts:.0f} V, too high"
    return f"🟢 On, {state.grid_volts:.0f} V" if state.grid_volts else "🟢 On"


# ── Embeds ─────────────────────────────────────────────────────────────

def status_embed(state: DeviceState, high_volts: float, details: bool = False, note: str = "") -> discord.Embed:
    if state.soc is None:
        return discord.Embed(title=state.name, description=note or "Waiting for the first reading.", colour=GREY)

    offline = state.online is False
    too_high = bool(state.grid and state.grid_volts and state.grid_volts > high_volts)
    if offline:
        colour = GREY
    elif state.soc <= LOW_BATTERY:
        colour = RED
    elif too_high or state.grid is False:
        colour = ORANGE
    else:
        colour = GREEN

    lines = []
    if offline:
        lines.append("⚫ **Offline.** This is its last known reading.")
    lines += [battery_line(state), time_line(state)]
    if state.updated_at:
        lines.append(f"-# Updated <t:{int(state.updated_at)}:R>")
    if note:
        lines.append(f"\n{note}")

    embed = discord.Embed(title=state.name, description="\n".join(lines), colour=colour)
    embed.add_field(name="Grid", value=grid_text(state, high_volts))
    embed.add_field(name="In", value=fmt(state.watts_in, "W"))
    embed.add_field(name="Out", value=fmt(state.watts_out, "W"))
    outputs = [f"{'🟢' if on else '⚪'} {label}" for key, label in OUTPUTS.items()
               if (on := state.output(key)) is not None]
    if outputs:
        embed.add_field(name="Outputs", value="   ".join(outputs), inline=False)
    if details:
        add_details(embed, state)
    return embed


def add_details(embed: discord.Embed, state: DeviceState) -> None:
    ports = {
        "AC": state.num("inv.outputWatts"),
        "USB-A": sum(state.num(f"pd.{p}Watts") or 0 for p in ("usb1", "usb2", "qcUsb1", "qcUsb2")),
        "USB-C": sum(state.num(f"pd.{p}Watts") or 0 for p in ("typec1", "typec2")),
        "12 V": state.num("pd.carWatts"),
    }
    embed.add_field(name="Power per port", value="\n".join(f"{k}: {fmt(v, 'W')}" for k, v in ports.items()))
    battery = [
        ("Health", state.num("bms_bmsStatus.soh"), "%"),
        ("Cycles", state.num("bms_bmsStatus.cycles"), ""),
        ("Battery", state.num("bms_bmsStatus.temp"), "°C"),
        ("Inverter", state.num("inv.outTemp"), "°C"),
    ]
    embed.add_field(name="Condition", value="\n".join(f"{k}: {fmt(v, u).strip()}" for k, v, u in battery))
    embed.add_field(name="More", value="\n".join([
        f"Solar: {fmt(state.solar_watts, 'W')}",
        f"Charge to: {fmt(state.num('bms_emsStatus.maxChargeSoc'), '%')}",
        f"Drain to: {fmt(state.num('bms_emsStatus.minDsgSoc'), '%')}",
    ]))


def alert_embed(event: str, state: DeviceState, seconds: float) -> discord.Embed:
    lasted = duration(seconds / 60) if seconds else ""
    title, text, colour = {
        "grid_lost": ("🔌 Power is out", f"The grid was on for {lasted}." if lasted else "", RED),
        "grid_restored": ("⚡ Power is back", f"It was out for {lasted}." if lasted else "", GREEN),
        "voltage_high": (
            f"⚠️ Grid voltage is too high: {state.grid_volts or 0:.0f} V",
            "The station may refuse to charge. Unplug sensitive electronics from the wall.", ORANGE),
        "voltage_normal": ("Grid voltage is back to normal", f"Now {state.grid_volts or 0:.0f} V.", GREEN),
        "offline": ("⚫ Station offline",
                    "It stopped reporting to EcoFlow. If the router lost power, this may be an outage.", GREY),
        "online": ("Station is back online", f"It was away for {lasted}." if lasted else "", BLUE),
    }[event]
    lines = [text] if text else []
    lines += [battery_line(state)] + ([] if event == "offline" else [time_line(state)])
    if event == "offline" and state.updated_at:
        lines.append(f"-# Last reading <t:{int(state.updated_at)}:R>")
    return discord.Embed(title=title, description="\n".join(lines), colour=colour,
                         timestamp=discord.utils.utcnow())


def message_embed(text: str, colour: int = ORANGE) -> discord.Embed:
    return discord.Embed(description=text, colour=colour)


async def switch_text(bot: "EcoFlowBot", output: str, on: bool) -> tuple[str, int]:
    """Switch an output and say what really happened."""
    label, word = OUTPUTS[output], "on" if on else "off"
    try:
        confirmed = await asyncio.to_thread(bot.monitor.switch, output, on)
    except EcoFlowError as exc:
        return f"❌ {label} not switched: {exc}.", RED
    if confirmed:
        return f"✅ {label} is {word}.", GREEN
    return f"⚠️ {label}: sent, but the station didn't confirm it's {word}.", ORANGE


# ── Buttons ────────────────────────────────────────────────────────────

class StatusView(discord.ui.View):
    """Buttons under /status. Each shows its current state; switching off takes a second press."""

    def __init__(self, bot: "EcoFlowBot", can_control: bool) -> None:
        super().__init__(timeout=VIEW_TIMEOUT)
        self.bot = bot
        self.can_control = can_control
        self.details = False
        self.confirming = ""  # the output waiting for its second press
        self.interaction: discord.Interaction | None = None  # the latest one, to edit the message on timeout
        self.build()

    def _add(self, label: str, action, row: int, style=discord.ButtonStyle.secondary, emoji=None, disabled=False) -> None:
        button = discord.ui.Button(label=label, style=style, emoji=emoji, row=row, disabled=disabled)

        async def callback(interaction: discord.Interaction) -> None:
            self.interaction = interaction
            await action(interaction)

        button.callback = callback
        self.add_item(button)

    def build(self, busy: str = "") -> None:
        """Redraw the buttons. busy = an output being switched right now."""
        self.clear_items()
        state = self.bot.monitor.state()
        if self.can_control:
            for key, label in OUTPUTS.items():
                on = state.output(key)
                if on is None:
                    continue
                style = discord.ButtonStyle.success if on else discord.ButtonStyle.secondary
                text = f"{label}: {'on' if on else 'off'}"
                if key == busy:
                    text = f"{label}: switching"
                elif key == self.confirming:
                    text, style = f"Turn {label} off?", discord.ButtonStyle.danger

                async def press(interaction: discord.Interaction, key: str = key) -> None:
                    await self.on_output(interaction, key)

                self._add(text, press, 0, style, disabled=bool(busy) or state.online is False)
        self._add("Refresh", self.on_refresh, 1, emoji="🔄", disabled=bool(busy))
        self._add("Less" if self.details else "Details", self.on_details, 1, disabled=bool(busy))
        if self.can_control:
            live = self.bot.monitor.mode == LIVE
            self._add("Live" if live else f"Every {self.bot.monitor.poll_minutes:g} min", self.on_mode, 1,
                      discord.ButtonStyle.primary if live else discord.ButtonStyle.secondary,
                      emoji="⚡" if live else "🕐", disabled=bool(busy))

    def embed(self, note: str = "") -> discord.Embed:
        return status_embed(self.bot.monitor.state(), self.bot.cfg.high_volts, self.details, note)

    async def _show(self, interaction: discord.Interaction, note: str = "", busy: str = "") -> None:
        self.build(busy)
        edit = interaction.edit_original_response if interaction.response.is_done() \
            else interaction.response.edit_message
        await edit(embed=self.embed(note), view=self)

    async def on_output(self, interaction: discord.Interaction, key: str) -> None:
        on = self.bot.monitor.state().output(key)
        if on and self.confirming != key:
            self.confirming = key
            await self._show(interaction, f"Anything running on {OUTPUTS[key]} will lose power. Press again to turn it off.")
            return
        self.confirming = ""
        await self._show(interaction, busy=key)
        note, _ = await switch_text(self.bot, key, not on)
        await self._show(interaction, note)

    async def on_refresh(self, interaction: discord.Interaction) -> None:
        self.confirming = ""
        await interaction.response.defer()
        try:
            await asyncio.to_thread(self.bot.monitor.refresh)
        except EcoFlowError as exc:
            await self._show(interaction, f"❌ {exc}.")
            return
        await self._show(interaction)

    async def on_details(self, interaction: discord.Interaction) -> None:
        self.confirming = ""
        self.details = not self.details
        await self._show(interaction)

    async def on_mode(self, interaction: discord.Interaction) -> None:
        self.confirming = ""
        self.bot.set_mode(SAVER if self.bot.monitor.mode == LIVE else LIVE)
        await self._show(interaction, self.bot.mode_text())

    async def on_error(self, error: Exception, item, interaction: discord.Interaction) -> None:
        logger.error("Button failed", exc_info=error)
        self.confirming = ""
        send = interaction.followup.send if interaction.response.is_done() else interaction.response.send_message
        await send("Something went wrong. Try again.", ephemeral=True)

    async def on_timeout(self) -> None:
        """Take the buttons away instead of leaving dead ones."""
        if self.interaction:
            try:
                await self.interaction.edit_original_response(view=None)
            except discord.HTTPException:
                pass
