# Claude Usage Tracker

> **macOS only** — this tool uses macOS-specific APIs (Keychain, Electron cookie decryption, `rumps` menu bar framework) and will not run on Windows or Linux.

A lightweight local dashboard + macOS menu bar app that shows your real-time Claude usage — session %, weekly %, monthly spend, routine runs, and design limit — pulled directly from the Claude desktop app without needing an API key.

![Menu bar showing session usage percentage with green/yellow/red indicator]

## What it does

- **Menu bar icon** — live session usage % with a color indicator (🟢 < 50%, 🟡 50–75%, 🔴 75%+)
- **Drop-down** — session reset countdown, weekly %, monthly spend vs budget, routine runs (1/5), design %
- **Web dashboard** — detailed view at `http://localhost:8080` with charts and CSV export
- **Auto-sync** — reads your Claude desktop session cookie every 2 minutes to fetch live usage from Claude's API (no manual token entry)
- **Notifications** — alerts at 25%, 50%, and 75% session usage

## Prerequisites

- macOS 12 or later
- [Claude desktop app](https://claude.ai/download) installed and signed in
- Python 3.10+ (comes with macOS, or install via [Homebrew](https://brew.sh))
- Homebrew (recommended): `brew install python`

## Setup

**1. Clone the repo**

```bash
git clone https://github.com/divaaker/claude-usage-tracker.git
cd claude-usage-tracker
```

**2. Install Python dependencies**

```bash
pip3 install -r requirements.txt
```

Or if you get a system package error on newer macOS:

```bash
pip3 install -r requirements.txt --break-system-packages
```

**3. Copy the example override file**

```bash
cp override.example.json override.json
```

**4. Run**

```bash
bash run.sh
```

This starts both the Flask dashboard (port 8080) and the menu bar app, then opens the dashboard in your browser.

## Usage

- **Menu bar** — click the icon to see live stats
- **Open Dashboard** — opens `http://localhost:8080` in your browser
- **⟳ Refresh Now** — manually trigger a data fetch
- **Quit** — stops the menu bar app (Flask keeps running in the background)

To stop everything:

```bash
pkill -f 'app.py|menubar.py'
```

## Configuration

Edit `override.json` to set your monthly budget or manually override values:

```json
{
  "monthlyBudget": 20,
  "routineRuns": 1
}
```

The app auto-updates `override.json` with live session data every 2 minutes — do not commit this file (it's in `.gitignore`).

Environment variables for token limits (optional):

| Variable | Default | Description |
|---|---|---|
| `SESSION_TOKEN_LIMIT` | 50,000 | Tokens per session |
| `WEEKLY_TOKEN_LIMIT` | 500,000 | Tokens per week |
| `MONTHLY_BUDGET` | 20.0 | Monthly spend budget in USD |
| `PORT` | 8080 | Flask server port |

## How it works

1. `app.py` — Flask server that reads the Claude desktop app's SQLite cookie database, decrypts the session key using macOS Keychain (`Claude Safe Storage`), and calls `claude.ai/api/organizations/{org}/usage` every 2 minutes.
2. `menubar.py` — `rumps`-based menu bar app that polls `localhost:8080/api/limits` every 30 seconds and updates the icon/menu items.
3. `run.sh` — starts both processes and opens the dashboard.

## Logs

```bash
tail -f /tmp/claude-flask.log     # Flask server
tail -f /tmp/claude-menubar.log   # Menu bar app
```

## Troubleshooting

**Menu bar shows `–` for all values**
- Make sure the Claude desktop app is running and you're signed in
- Check Flask is up: `curl http://localhost:8080/api/health`

**`import rumps` fails**
- `pip3 install rumps --break-system-packages`

**Session % never updates (stays at 0)**
- Open Claude desktop app, use it briefly, then click ⟳ Refresh Now
- Check logs: `tail -f /tmp/claude-flask.log`

## Contributing

PRs welcome. This is a Mac-only project by design — please don't add cross-platform abstractions.

## License

MIT
