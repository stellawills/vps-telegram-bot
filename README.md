<div align="center">

<img src="docs/images/banner.jpg" alt="VPS Telegram Bot — Multi-Cloud Infrastructure Cockpit" width="100%" />

# ☁️ VPS Telegram Bot

**Manage your multi-cloud VPS infrastructure directly from Telegram — Linode, DigitalOcean, Hetzner Cloud, and Vultr in one fast, privacy-first cockpit.**

[![CI Pipeline](https://github.com/stellawills/vps-telegram-bot/actions/workflows/ci.yml/badge.svg)](https://github.com/stellawills/vps-telegram-bot/actions/workflows/ci.yml)
[![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![aiogram 3](https://img.shields.io/badge/aiogram-3.x-2CA5E0?logo=telegram&logoColor=white)](https://docs.aiogram.dev/)
[![Docker Ready](https://img.shields.io/badge/docker-ready-2496ED?logo=docker&logoColor=white)](Dockerfile)
[![License: MIT](https://img.shields.io/badge/license-MIT-22C55E.svg)](LICENSE)

[Preview](#-interface-preview) •
[Features](#-features) •
[Supported Providers](#-supported-cloud-providers) •
[Architecture](#-architecture) •
[Quick Start](#-quick-start) •
[Commands](#-bot-commands) •
[Security](#-security--privacy-model) •
[Contributing](#-contributing)

</div>

---

## 📱 Interface Preview

<div align="center">
  <img src="docs/images/preview-core.png" alt="Main Menu, My Servers with Cost Estimator & Filters, and Server Details" width="100%" />
  <br />
  <sub><em>Main Menu with 1-tap cloud switcher • My Servers with live monthly cost &amp; search/filters • Full Server Controls</em></sub>
  <br /><br />
  <img src="docs/images/preview-ops.png" alt="Live Server Metrics, Firewall Inspector, and 4-Cloud RAM-only Settings" width="100%" />
  <br />
  <sub><em>Live CPU/IO/Network Telemetry • Firewall Rules &amp; Server Attachment • 4-Cloud RAM-Only API Key Settings (demo data)</em></sub>
</div>

---

## ✨ Features

| Category | Capabilities |
| :--- | :--- |
| **☁️ Multi-Cloud Cockpit** | Connect **Linode**, **DigitalOcean**, **Hetzner Cloud**, and **Vultr** simultaneously. Switch active clouds in **1 tap** from the main menu without losing cached catalogues. |
| **🚀 Guided Provisioning** | Country-grouped region picker with flags, step-by-step Back navigation, smart "Use last" shortcuts, friendly pricing review, and double-click duplicate-server protection. |
| **⚡ Quick Deploy Templates** | Save favorite deployment specs (region, OS, plan, firewall, SSH key, tags) from the review screen and spin up new servers in **2 taps** (hostname + root password). |
| **🖥 Full Server Lifecycle** | Status filters (`All` / `Running` / `Offline`), keyword search (name, region, tag, IP), power on/off, reboot, rename, reset root password, resize, rebuild, and delete with safety confirmations. |
| **📊 Live Telemetry & Backups** | Visual CPU utilization gauges, Disk I/O, Network In/Out rates, on-demand snapshots, and confirmed snapshot restore. |
| **🛡 Firewall & SSH Keys** | Inspect active firewall rules, deploy **1-tap presets** (`Web 22/80/443`, `SSH Only`, `Strict`), attach/detach servers, and add/delete cloud SSH public keys from Telegram. |
| **💳 Billing & Cost Estimator** | Live estimated monthly spend (`$XX.XX/mo`) across active servers, account balance, uninvoiced usage, Linode promotional credits, and monthly transfer quotas. |
| **📜 Action Audit Log** | Built-in SQLite history (`/history`) recording every server create, rebuild, resize, rename, reboot, snapshot, and firewall change with timestamps. |
| **⚙️ Production Operations** | Non-blocking background boot/rebuild monitors with push notifications, token-bucket rate limiting, global error handler, `/healthz` HTTP server, optional webhook mode, and non-root Docker support. |

---

## 🌐 Supported Cloud Providers

All four providers implement a unified [`CloudService`](bot/services/base.py) interface with 10-minute catalogue caching and automatic retries:

| Feature | 🔷 Linode | 🌊 DigitalOcean | 🔴 Hetzner Cloud | 🟣 Vultr |
| :--- | :---: | :---: | :---: | :---: |
| Provision / Delete / Power / Reboot | ✅ | ✅ | ✅ | ✅ |
| Rename / Resize / Rebuild | ✅ | ✅ | ✅ | ✅ |
| Reset Root Password | ✅ Custom | ✅ Email | ✅ Generated | ⚠️ Console only |
| Live Metrics / Hardware Specs | ✅ CPU/IO/Net | ✅ Specs | ✅ CPU/IO/Net | ✅ Specs |
| Snapshots & Restore | ✅ | ✅ | ✅ | ✅ |
| Firewalls (Presets + Attach/Detach) | ✅ | ✅ | ✅ | ✅ |
| Cloud SSH Key Management | ✅ | ✅ | ✅ | ✅ |
| Billing & Monthly Cost Estimator | ✅ + Promos | ✅ + Cost | ✅ Est. Cost | ✅ + Cost |

---

## 🏗 Architecture

```mermaid
flowchart LR
    TG["Telegram User"] -->|Polling / Webhook| MW["Middlewares\n1. Throttling (Token Bucket)\n2. Access Control (Whitelist)\n3. Per-User Cloud Injector"]
    MW --> H["Handlers\ncommon · provisioning · servers\nfirewalls · templates · account · history · settings"]
    H --> BG["Background Workers\nBoot & Rebuild Monitors"]
    H --> DB[("SQLite\nPreferences · Templates\nAudit History (No Secrets)")]
    H --> CS["CloudService Interface\n(10-min Catalogue TTL Cache)"]
    BG --> CS
    CS --> L["🔷 Linode v4"]
    CS --> DO["🌊 DigitalOcean v2"]
    CS --> HZ["🔴 Hetzner v1"]
    CS --> VU["🟣 Vultr v2"]
```

---

## 🚀 Quick Start

### Option 1: Docker Compose (Recommended)

```bash
git clone https://github.com/stellawills/vps-telegram-bot.git
cd vps-telegram-bot
cp .env.example .env
# Edit .env and set TELEGRAM_BOT_TOKEN (and optionally ALLOWED_USER_IDS)
docker compose up -d --build
```

Verify the container health endpoint:

```bash
curl http://localhost:8080/healthz
# {"status": "ok", "app": "cloud-telegram-bot"}
```

### Option 2: Local Python (3.12+)

```bash
git clone https://github.com/stellawills/vps-telegram-bot.git
cd vps-telegram-bot

python -m venv .venv
# Windows PowerShell: .\.venv\Scripts\Activate.ps1
# Linux / macOS:      source .venv/bin/activate

pip install -e ".[dev]"
cp .env.example .env
# Edit .env and add your TELEGRAM_BOT_TOKEN

python -m bot.main
```

Once started, open your bot in Telegram, run `/settings`, and add one or more cloud API keys.

---

## ⚙️ Configuration

All settings are loaded from `.env` or environment variables via [`bot/config.py`](bot/config.py):

| Variable | Required | Default | Description |
| :--- | :---: | :--- | :--- |
| `TELEGRAM_BOT_TOKEN` | **Yes** | — | Bot token from [@BotFather](https://t.me/BotFather) |
| `ALLOWED_USER_IDS` | No | *(all users)* | Comma-separated Telegram numeric user IDs for private access |
| `DATABASE_PATH` | No | `database/linode_bot.sqlite3` | SQLite file path for preferences, templates, and audit logs |
| `LOG_LEVEL` | No | `INFO` | Logging verbosity (`DEBUG`, `INFO`, `WARNING`, `ERROR`) |
| `PORT` | No | `8080` | Port for `/healthz` HTTP server and optional webhook listener |
| `HOST` | No | `0.0.0.0` | Bind address for HTTP server |
| `WEBHOOK_URL` | No | *(polling)* | Public HTTPS URL ending in `/webhook` to switch from polling to webhook mode |
| `WEBHOOK_SECRET` | No | — | Secret token verified on incoming Telegram webhook requests |
| `RATE_LIMIT_PER_SECOND` | No | `3.0` | Per-user token-bucket rate limit to debounce rapid clicks |

---

## 🤖 Bot Commands

| Command | Description |
| :--- | :--- |
| `/start` or `/menu` | Open the main menu with live server count and 1-tap cloud switcher |
| `/servers` | Browse, filter, search, and manage servers with live monthly spend |
| `/firewalls` | Inspect firewall rules, deploy 1-tap presets, and attach/detach servers |
| `/templates` | View and 2-tap quick-deploy saved VPS templates |
| `/history` | View your recent infrastructure action audit log |
| `/settings` | Add/switch API keys (Linode, DO, Hetzner, Vultr) and manage cloud SSH keys |
| `/help` | Display command reference and privacy summary |

---

## 🔒 Security & Privacy Model

- **RAM-Only API Tokens**: User cloud API keys live strictly in in-memory FSM state (`MemoryStorage`) for the active session. They are **never written to SQLite, disk, or logs** and are wiped automatically on bot restart or when cleared in Settings.
- **Zero-Secret Templates**: Saved Quick Deploy Templates store only non-sensitive specs (region, OS, plan, tags, IDs) — root passwords are **never** stored.
- **Instant Chat Deletion**: Every API token, root password, and SSH key message sent to the bot is deleted from Telegram chat immediately after reading.
- **Shell-Safe Cloud-Init**: Passwords passed to cloud-init user-data scripts are quoted with `shlex.quote` and `printf`, preventing shell injection from special characters.
- **Non-Root Container**: The [Dockerfile](Dockerfile) runs as unprivileged `botuser` (UID `10001`) with a built-in `/healthz` check.

---

## 📁 Project Structure

```text
vps-telegram-bot/
├── bot/
│   ├── handlers/        # Telegram routers (common, provisioning, servers, firewalls, templates, account, history, settings)
│   ├── keyboards/       # Reusable inline keyboard builders
│   ├── middlewares/     # Throttling, access control, per-user cloud service injection
│   ├── models/          # Pydantic v2 models shared across all cloud providers
│   ├── repositories/    # Async SQLite persistence (preferences, templates, audit logs)
│   ├── services/        # CloudService ABC + Linode, DigitalOcean, Hetzner, Vultr & background workers
│   ├── states/          # aiogram FSM state groups
│   ├── utils/           # Cost estimator, Telegram helpers, formatting & IP utilities
│   ├── config.py        # Pydantic Settings configuration
│   ├── server.py        # aiohttp /healthz & webhook server
│   └── main.py          # Entry point & graceful shutdown
├── tests/               # 42 automated pytest unit & async tests
├── .github/workflows/   # GitHub Actions CI (ruff + pytest)
├── Dockerfile
├── docker-compose.yml
└── pyproject.toml
```

---

## 🛠 Development & Testing

```bash
# Lint codebase
python -m ruff check .

# Run full test suite (42 tests)
python -m pytest -v
```

---

## 🤝 Contributing

Contributions are welcome! Whether it's adding a new `CloudService` provider adapter (AWS Lightsail, Oracle Cloud, Scaleway, etc.), improving UX, or adding tests:

1. Fork the repository
2. Create a feature branch (`git checkout -b feat/my-feature`)
3. Make sure `ruff check .` and `pytest -v` pass cleanly
4. Open a Pull Request

---

## 📄 License

Distributed under the **MIT License**. See [LICENSE](LICENSE) for more information.
