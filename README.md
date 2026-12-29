# FKMAIL — Plug-and-Play Custom Inbox Mail Server & PWA

Ultra-lightweight, zero-dependency Python 3 mail server + OTP-protected PWA that runs identically on **any Linux/VPS server**, **Docker**, or **Android (Termux)**.

## Features
- **Zero external Python dependencies** (Python 3 stdlib + SQLite only — ~15 MB RAM).
- **Custom Inboxes (Any Domain):** Create & manage custom addresses on **any domain** out of the box (`allow_custom_domains: true`), or lock it down to a single `domain`.
- **2-Way Relay:** Outbound via **Postal API** or **SMTP**, inbound via `POST /api/relay/inbound` (`X-Relay-Secret`).
- **Real-time SSE + PWA:** Live inbox updates and installable web app (`static/`).
- **Open or Restricted OTP Auth:** Open to any email by default (`allow_any_login: true`), or restrict login to `allowed_login_emails` in `fkmail.config.json` / `.env`.

## Quick Start (Any Server or Android Termux)

1. Copy the example config and edit your domain, allowed login emails, and SMTP/Postal settings:
   ```bash
   cp fkmail.config.example.json fkmail.config.json
   cp .env.example .env
   ```
2. Run with one command:
   ```bash
   bash install.sh
   ```
   Or directly:
   ```bash
   python3 server.py
   ```

## Docker Deployment
```bash
cp fkmail.config.example.json fkmail.config.json
cp .env.example .env
docker compose up -d
```

## Configuration (`fkmail.config.json`)
- `domain`: Primary domain for custom inboxes (e.g. `ferreirakorp.com`).
- `allow_custom_domains`: Set `true` to allow creating inboxes on any domain, or `false` to restrict to `domain`.
- `allowed_login_emails`: List of email addresses allowed to request OTP login.
- `default_inboxes`: Pre-seeded inboxes created on first boot.
- `relay`: `relay_secret`, `postal_url` + `postal_api_key`, or `smtp_host` + `smtp_port` + `smtp_user` + `smtp_pass` + `smtp_from`.
- `signature`: Default HTML/plain-text signature variables.
