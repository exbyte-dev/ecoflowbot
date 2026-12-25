# EcoFlow Discord Bot

A Discord bot that monitors an EcoFlow power station in real time via the official EcoFlow Open API and tells you when grid power goes or comes back. Useful anywhere with unreliable grid power.

Originally built to deal with frequent load-shedding and grid instability, where knowing the exact moment power is restored (and the battery starts charging) or cut out again matters for planning.

## Features

- **Outage alerts**: a message in your channel (and optionally a DM) when the grid goes or comes back, with how long it lasted. Judged by voltage, so it also works when the battery is full.
- **High voltage alert**: when the grid goes above a limit you set
- **Offline alert**: when the station stops reporting, since an outage can take your router down too
- **Status with buttons**: battery, grid, power in and out, and how old the reading is. Each output button shows its state, and turning one off takes a second press.
- **Honest switching**: the bot only says an output changed once the station confirms it
- **Live or data saver**: updates every few seconds, or one check every few minutes

## Slash Commands

| Command | Description |
|---|---|
| `/status` | Battery, grid and outputs, with buttons to refresh, see details and switch things |
| `/ac on\|off` | Turn the AC output on or off |
| `/usb on\|off` | Turn the USB ports on or off |
| `/dc on\|off` | Turn the 12 V car port on or off |
| `/mode live\|saver` | Live updates, or a check every few minutes |

## How It Works

1. The bot gets a full snapshot and an MQTT login from the EcoFlow REST API (HMAC-SHA256 signed).
2. In live mode it subscribes to the station's updates. In saver mode it takes a snapshot every few minutes and only listens while a switch waits for confirmation.
3. A change has to last a few seconds before it becomes an alert, so a flicker doesn't spam you.
4. If EcoFlow is unreachable or the login expires, it retries with new credentials.

## Requirements

- Python 3.11+
- An [EcoFlow developer account](https://developer.ecoflow.com) with an Access Key and Secret Key
- A Discord bot token
- An EcoFlow power station connected to the internet

## Setup

### 1. Clone the repository

```bash
git clone https://github.com/your-username/ecoflowbot.git
cd ecoflowbot
```

### 2. Create a virtual environment and install dependencies

```bash
python3 -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate
pip install -r requirements.txt
```

### 3. Get EcoFlow API credentials

1. Register at [developer.ecoflow.com](https://developer.ecoflow.com)
2. Wait for developer access approval (typically a few days)
3. Go to **Access Management** and generate an **Access Key** and **Secret Key**
4. Find your device **Serial Number** in the EcoFlow app under Settings → Device Info → SN

### 4. Create a Discord bot

1. Go to [discord.com/developers/applications](https://discord.com/developers/applications) → **New Application**
2. Under **Bot**, click **Reset Token** and copy the token
3. Under **OAuth2 → URL Generator**, select scopes: `bot` + `applications.commands`
4. Bot permissions: `Send Messages`, `Embed Links`, `View Channels`
5. Open the generated URL to add the bot to your server
6. Enable **Developer Mode** in Discord (Settings → Advanced), then right-click your target channel → **Copy Channel ID**

### 5. Configure environment variables

```bash
cp .env.example .env
```

Edit `.env` with your credentials:

```env
ECOFLOW_ACCESS_KEY=your_access_key
ECOFLOW_SECRET_KEY=your_secret_key
DEVICE_SN=R331XXXXXXXXXXXX

DISCORD_TOKEN=your_bot_token
DISCORD_CHANNEL_ID=123456789012345678

# Optional: also DM this user when an event occurs
DISCORD_DM_USER_ID=0
```

### 6. Run the bot

```bash
python bot.py
```

You should see the bot come online in Discord. It only posts in the channel when something happens; use `/status` to check it.

## Configuration Reference

All configuration is via environment variables (`.env` file).

| Variable | Required | Default | Description |
|---|---|---|---|
| `ECOFLOW_ACCESS_KEY` | Yes | — | EcoFlow developer Access Key |
| `ECOFLOW_SECRET_KEY` | Yes | — | EcoFlow developer Secret Key |
| `DEVICE_SN` | Yes | — | Device serial number |
| `DISCORD_TOKEN` | Yes | — | Discord bot token |
| `DISCORD_CHANNEL_ID` | Yes | — | Channel ID for notifications |
| `DISCORD_DM_USER_ID` | No | `0` | User ID for DM notifications (0 = disabled) |
| `DISCORD_ALLOWED_USER_IDS` | No | empty | Who may switch outputs and change the mode, comma separated (empty = everyone in the server) |
| `ECOFLOW_API_HOST` | No | `https://api.ecoflow.com` | Use `https://api-e.ecoflow.com` for Europe |
| `ECOFLOW_MODE` | No | `live` | Starting mode, `live` or `saver` |
| `ECOFLOW_POLL_MINUTES` | No | `5` | Minutes between checks in saver mode |
| `HIGH_VOLTAGE_ALERT` | No | `260` | Alert above this grid voltage (about 135 on a 120 V grid) |
| `AC_OUT_VOLTAGE` | No | keep | AC output voltage sent when switching AC |
| `AC_OUT_FREQ` | No | keep | AC output frequency: `1` = 50 Hz, `2` = 60 Hz |
| `AC_XBOOST` | No | keep | Turn X-Boost on or off when switching AC |

## Running as a Service (Linux)

The included `setup.sh` script handles everything: creating the venv, installing dependencies, writing the systemd unit file, enabling the service on boot, and (re)starting it.

**First-time install or update:**

```bash
sudo ./setup.sh
```

Re-run the same command after pulling changes to update dependencies and restart the bot.

**Manual service control:**

```bash
sudo systemctl status ecoflowbot     # check status
sudo systemctl restart ecoflowbot    # restart
sudo systemctl stop ecoflowbot       # stop
journalctl -u ecoflowbot -f          # follow logs
```

## Project Structure

```
ecoflowbot/
├── bot.py              Discord bot: slash commands, alerts, lifecycle
├── ui.py               Embeds and buttons
├── config.py           Environment variable loading and validation
├── ecoflow/
│   ├── auth.py         Signed REST API client
│   ├── monitor.py      Connection, live and saver modes, outage detection, switching
│   └── state.py        Raw fields as typed values
├── setup.sh            Install / update systemd service (run with sudo)
├── .env.example        Configuration template (copy to .env)
├── requirements.txt    Python dependencies
└── LICENSE             MIT
```

## Supported Devices

Delta 2, Delta 2 Max and River 2 models. Other stations on the [EcoFlow Open API](https://developer.ecoflow.com) show whatever readings use the same field names. Open an issue or PR to add yours.

## Contributing

Contributions are welcome. Please:

1. Fork the repository and create a feature branch
2. Keep changes focused — one concern per PR
3. Make sure `python -m py_compile bot.py config.py ecoflow/auth.py ecoflow/monitor.py` passes
4. Open a pull request with a clear description of what changed and why

## License

MIT — see [LICENSE](LICENSE).
