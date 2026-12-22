# Deploy Aviha on a VPS

This bot is a normal long-running Python process. Any small Linux VPS works
(Ubuntu 22.04/24.04, Debian 12, etc.). A 1 vCPU / 1 GB RAM server is plenty.

## 1. Clone the repository

On the VPS:

```bash
sudo apt update
sudo apt install -y python3 python3-venv git
git clone https://github.com/SWaSTIK67/aviha-bot.git
cd aviha-bot
```

The repository is public, but your runtime files (`.env`, `data/`, logs, virtualenv) stay local and are gitignored.

## 2. Install dependencies

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
```

## 3. Create the `.env` file

```bash
cp .env.example .env
nano .env
```

Fill in:

- `DISCORD_TOKEN` — your Discord bot token.
- `DISCORD_GUILD_ID` — the server ID where Aviha should live.
- `LLM_API_KEY` — your OpenRouter API key (or another OpenAI-compatible provider).
- Leave the OpenRouter `LLM_API_BASE`, `LLM_MODEL`, and `LLM_MODEL_FALLBACKS`
  values from `.env.example` unless you change providers.

Never share `.env` or commit it to git. After the bot is online, a Manage Server
member can also update the AI key and model from Discord with `/setai` (see
section 6).

## 4. Test it once in the foreground

```bash
source .venv/bin/activate
python scripts/smoke_llm.py
python run.py
```

You should see `Aviha is online`, `Synced 4 slash command(s)`, and
`Connected to guild`. Press `Ctrl+C` after confirming it works.

## 5. Run it as a systemd service

The repo ships the unit at `deploy/aviha.service`. Replace `YOUR_LINUX_USER`
with your VPS account and install it with:

```bash
cd ~/aviha-bot
sed "s/YOUR_LINUX_USER/$USER/g" deploy/aviha.service | sudo tee /etc/systemd/system/aviha.service
sudo systemctl daemon-reload
sudo systemctl enable --now aviha
sudo systemctl status aviha --no-pager
```

If you cloned somewhere other than `/home/$USER/aviha-bot`, edit
`WorkingDirectory` and `ExecStart` in `/etc/systemd/system/aviha.service`
before running `daemon-reload`.

Or create `/etc/systemd/system/aviha.service` manually:

```ini
[Unit]
Description=Aviha Discord bot
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=YOUR_LINUX_USER
Group=YOUR_LINUX_USER
WorkingDirectory=/home/YOUR_LINUX_USER/aviha-bot
ExecStart=/home/YOUR_LINUX_USER/aviha-bot/.venv/bin/python run.py
Restart=always
RestartSec=5
TimeoutStopSec=15
Environment=PYTHONUNBUFFERED=1
Environment=PYTHONDONTWRITEBYTECODE=1
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=full

[Install]
WantedBy=multi-user.target
```

Replace `YOUR_LINUX_USER` in both places, then:

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now aviha
sudo systemctl status aviha
```

Follow the logs:

```bash
journalctl -u aviha -f
```

Useful commands:

```bash
sudo systemctl restart aviha
sudo systemctl stop aviha
sudo systemctl start aviha
```

Only run one copy of the bot with a given `DISCORD_TOKEN`. If the old local
copy is still running while the VPS copy is online, both receive the same
messages and Aviha replies twice. Stop the local copy and confirm the VPS has
only one process:

```bash
pgrep -af run.py
```

## 6. Updating the bot

### From Discord

Use `/setai` (Manage Server required) to change the AI provider without SSH:

```text
/setai key:<your-openrouter-key>
```

That saves `LLM_API_KEY`, `LLM_API_BASE`, `LLM_MODEL`,
`LLM_MODEL_FALLBACKS`, and `MEMORY_EXTRACTION_MODEL` to the VPS-only `.env`,
then restarts Aviha. It defaults to OpenRouter with
`prime-intellect/intellect-4:free` and the fallback chain from `.env.example`.
Optional fields: `base_url`, `model`, `fallbacks` (comma-separated), and
`memory_model`. The key is not echoed or logged, and `.env` is never pushed to
GitHub.

If `/setai` is not available yet, run `/pull` once so the VPS fetches the code
that adds it and restarts.

Use `/pull` (Manage Server required) to update code. It checks GitHub for new
commits on the current branch, fast-forwards the checkout if the working tree
is clean, and restarts the Python process in place. If there are no updates,
nothing restarts. `/pull` never updates `.env`, so your key and model settings
survive code updates.

### Manually

```bash
cd ~/aviha-bot
git pull --ff-only
source .venv/bin/activate
pip install -r requirements.txt   # only if dependencies changed
sudo systemctl restart aviha
```

Runtime files (`.env`, `data/`, logs) are gitignored, so pulling updates never
overwrites your secrets or memory database.

## 7. Backups

The bot stores memory in `data/aviha.db`. Back it up occasionally:

```bash
cp data/aviha.db data/aviha-backup-$(date +%F).db
```

The `.env` file and the database are the only things you need to keep.
