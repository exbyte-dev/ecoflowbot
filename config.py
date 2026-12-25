import os
from dataclasses import dataclass

from dotenv import load_dotenv

load_dotenv()


@dataclass
class Config:
    # EcoFlow developer API credentials
    # Obtain from https://developer.ecoflow.com -> Access Management
    ecoflow_access_key: str
    ecoflow_secret_key: str

    # Your device serial number (found on the device label or EcoFlow app)
    device_sn: str

    # Discord bot token (from https://discord.com/developers/applications)
    discord_token: str

    # Channel ID to send notifications to (right-click channel -> Copy ID)
    discord_channel_id: int

    # Optional: also DM this user ID when an event occurs (0 = disabled)
    discord_dm_user_id: int

    # EcoFlow API host — use "https://api-e.ecoflow.com" for Europe
    api_host: str

    # "live" (pushes every few seconds) or "saver" (a check every poll_minutes).
    # Only the starting value: /mode and the status button change it.
    mode: str
    poll_minutes: float

    # Alert when the grid voltage goes above this
    high_volts: float

    # Who may switch outputs and change the mode (empty = everyone who can use the commands)
    allowed_user_ids: frozenset[int]

    # AC settings sent along with /ac. Anything not set keeps the station's own setting.
    ac_settings: dict[str, int]

    @classmethod
    def from_env(cls) -> "Config":
        missing = []

        def require(key: str) -> str:
            val = os.getenv(key, "").strip()
            if not val:
                missing.append(key)
            return val

        access_key = require("ECOFLOW_ACCESS_KEY")
        secret_key = require("ECOFLOW_SECRET_KEY")
        device_sn = require("DEVICE_SN")
        discord_token = require("DISCORD_TOKEN")
        discord_channel_id_str = require("DISCORD_CHANNEL_ID")

        if missing:
            raise EnvironmentError(
                f"Missing required environment variables: {', '.join(missing)}"
            )

        try:
            channel_id = int(discord_channel_id_str)
        except ValueError:
            raise EnvironmentError("DISCORD_CHANNEL_ID must be an integer")

        dm_user_id_str = os.getenv("DISCORD_DM_USER_ID", "0").strip()
        try:
            dm_user_id = int(dm_user_id_str)
        except ValueError:
            dm_user_id = 0

        api_host = os.getenv("ECOFLOW_API_HOST", "https://api.ecoflow.com").strip().rstrip("/")

        def number(key: str, default: str) -> float:
            raw = os.getenv(key, "").strip() or default
            try:
                return float(raw)
            except ValueError:
                raise EnvironmentError(f"{key} must be a number") from None

        mode = (os.getenv("ECOFLOW_MODE", "").strip() or "live").lower()
        if mode not in ("live", "saver"):
            raise EnvironmentError("ECOFLOW_MODE must be live or saver")
        poll_minutes = max(1.0, number("ECOFLOW_POLL_MINUTES", "5"))
        high_volts = number("HIGH_VOLTAGE_ALERT", "260")

        allowed = os.getenv("DISCORD_ALLOWED_USER_IDS", "").replace(",", " ").split()
        if not all(user_id.isdigit() for user_id in allowed):
            raise EnvironmentError("DISCORD_ALLOWED_USER_IDS must be user IDs separated by commas")

        ac_settings = {}
        if os.getenv("AC_OUT_VOLTAGE", "").strip():
            ac_settings["out_voltage"] = int(number("AC_OUT_VOLTAGE", ""))
        if os.getenv("AC_OUT_FREQ", "").strip():
            ac_settings["out_freq"] = int(number("AC_OUT_FREQ", ""))
        if xboost := os.getenv("AC_XBOOST", "").strip().lower():
            ac_settings["xboost"] = int(xboost not in {"0", "false", "no"})

        return cls(
            ecoflow_access_key=access_key,
            ecoflow_secret_key=secret_key,
            device_sn=device_sn,
            discord_token=discord_token,
            discord_channel_id=channel_id,
            discord_dm_user_id=dm_user_id,
            api_host=api_host,
            mode=mode,
            poll_minutes=poll_minutes,
            high_volts=high_volts,
            allowed_user_ids=frozenset(map(int, allowed)),
            ac_settings=ac_settings,
        )
