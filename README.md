# Multi-Cloud VPS Manager Telegram Bot

A production-ready, async Telegram bot for managing VPS infrastructure across **Linode (Akamai Cloud)**, **DigitalOcean**, **Hetzner Cloud**, and **Vultr**. Built with aiogram 3, aiohttp, Pydantic, and SQLite.

## Features

- **4 Cloud Providers with Full Parity**: Linode, DigitalOcean, Hetzner Cloud, and Vultr — store multiple tokens simultaneously in RAM and switch clouds in 1 tap.
- **Guided VPS Provisioning + Quick Deploy Templates**: Country-grouped regions, step-by-step Back navigation, friendly review summary with pricing, and 2-tap **⚡ Quick Deploy Templates**.
- **Full Server Lifecycle**: Status filters & keyword search, live monthly cost estimator, power on/off/reboot, rename, reset root password, resize, rebuild, live CPU/Disk/Network metrics, snapshots & backups, and non-blocking background boot/rebuild notifications.
- **Firewall & SSH Key Management**: Inspect firewall rules, create 1-tap presets (Web / SSH / Strict), attach/detach servers, and add/delete cloud SSH public keys directly from Telegram.
- **Audit History & Billing**: Action audit log (`/history`), account balance, Linode promotional credits, transfer usage, and estimated monthly spend.
- **Production Ops**: Token-bucket anti-spam throttling, global error handler, HTTP `/healthz` server, optional webhook mode, non-root `Dockerfile`, `docker-compose.yml`, and GitHub Actions CI.

## Setup

1. Install Python 3.12+.
2. Create a virtual environment and install dependencies:

   ```powershell
   py -3.12 -m venv .venv
   .\.venv\Scripts\Activate.ps1
   pip install -e ".[dev]"
   ```

3. Copy `.env.example` to `.env` and set `TELEGRAM_BOT_TOKEN` (and optionally `ALLOWED_USER_IDS`, `PORT`, `WEBHOOK_URL`).
4. Run `python -m bot.main` (or `docker compose up -d --build`).
5. Open the bot in Telegram and tap **⚙️ Settings** to add your cloud API token(s).

## Testing & Linting

```powershell
python -m ruff check bot tests
python -m pytest -v
```

## Security & Privacy

- Cloud API tokens are stored **only in RAM** (FSM memory) for the active session — never written to SQLite, disk, or logs.
- All token and password messages sent by the user are deleted from chat immediately.
- Root passwords are never stored in deploy templates or logged.
