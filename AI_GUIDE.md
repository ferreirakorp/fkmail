# FKMAIL — AI Agent & Developer Technical Reference

This document is structured so any AI coding agent or engineer can immediately understand, configure, extend, and deploy **FKMAIL** on either a **local Android device (Termux)** or **any Linux VPS / Docker host**.

## 1. Architecture Overview
- **Runtime:** Single-file Python 3 stdlib HTTP server (`server.py`, `ThreadingHTTPServer`) + SQLite (`mail.db`) + static PWA (`static/index.html`, `manifest.json`, `sw.js`).
- **Zero pip dependencies:** Runs out of the box on Android Termux (`pkg install python`), minimal Alpine Docker, or any Linux VPS.
- **Open Any-Domain Mode (Default):**
  - `allow_custom_domains: true` (`ALLOW_CUSTOM_DOMAINS=true`): Users can create custom inboxes on **any domain** (e.g., `sales@mybrand.com`, `support@otherdomain.io`).
  - `allow_any_login: true` (`ALLOW_ANY_LOGIN=true`): Any valid email can request an OTP login unless `allow_any_login` is set to `false` and `allowed_login_emails` / `ALLOWED_EMAILS` is populated.

## 2. Configuration Precedence
1. **Environment Variables / `.env`** (highest priority)
2. **`fkmail.config.json`** (or path in `FKMAIL_CONFIG`)
3. **`fkmail.config.example.json`** (fallback template)
4. Built-in defaults in `server.py`

### Key Config Fields
| Key (`fkmail.config.json`) | Env Var | Default | Purpose |
|---|---|---|---|
| `port` | `PORT` | `8025` | HTTP listening port |
| `db_path` | `DB_PATH` | `./mail.db` | SQLite database file path |
| `domain` | `MAIL_DOMAIN` | `example.com` | Default domain appended if user omits `@domain` |
| `allow_custom_domains` | `ALLOW_CUSTOM_DOMAINS` | `true` | Allow creating inboxes on any domain |
| `allow_any_login` | `ALLOW_ANY_LOGIN` | `true` | Allow any email to request OTP |
| `allowed_login_emails` | `ALLOWED_EMAILS` | `[]` | Comma-separated allowlist when `allow_any_login=false` |
| `relay.relay_secret` | `RELAY_SECRET` | `change-me-relay-secret` | Shared secret for `X-Relay-Secret` on `/api/relay/inbound` |
| `relay.postal_url` / `postal_api_key` | `POSTAL_URL` / `POSTAL_API_KEY` | `""` | Outbound Option A: Postal HTTP API |
| `relay.smtp_host/port/user/pass/from` | `SMTP_HOST`, etc. | `""` / `587` | Outbound Option B: Standard SMTP |

## 3. SQLite Schema (`mail.db`)
- `inboxes (id, address UNIQUE, label, display_name, use_signature, created_at)`
- `messages (id, inbox_address, direction ['in'|'out'], from_addr, to_addr, subject, body_text, images_json, relay_status, created_at)`
- `otps (email PRIMARY KEY, code_hash, expires_at)`
- `sessions (token PRIMARY KEY, email, expires_at)`
- `settings (key PRIMARY KEY, value)` — stores `sig_name`, `sig_role`, `sig_phone`, `sig_website`, `sig_location`, `sig_logo`, `sig_banner`.

## 4. HTTP & SSE API Endpoints
- `GET /api/health` → `{"ok": true, "service": "fkmail", "domain": "..."}`
- `POST /api/auth/request-otp` `{"email": "..."}` → Sends 6-digit OTP via relay (or logs/prints if no relay configured)
- `POST /api/auth/verify-otp` `{"email": "...", "code": "123456"}` → Sets `HttpOnly` session cookie
- `GET /api/auth/me` → Current authenticated session
- `GET /api/inboxes` → Lists all custom inboxes
- `POST /api/inboxes` `{"address": "custom@anydomain.com", "label": "Sales"}` → Creates custom inbox
- `POST /api/inboxes/delete` `{"address": "..."}` → Deletes inbox & its messages
- `GET /api/messages?inbox=...&direction=in|out` → Lists messages
- `POST /api/messages/send` `{"from": "...", "to": "...", "subject": "...", "body": "...", "include_signature": true}` → Sends via Postal/SMTP & stores in `messages`
- `POST /api/relay/inbound` (Header: `X-Relay-Secret: <RELAY_SECRET>`) → Stores inbound mail & broadcasts SSE `message` event
- `GET /api/events` → Server-Sent Events stream for real-time UI updates

## 5. Deployment Recipes

### A. Local Android Device as Server (Termux)
```bash
pkg update -y && pkg install -y git python cloudflared
git clone https://github.com/ferreirakorp/fkmail.git
cd fkmail
cp fkmail.config.example.json fkmail.config.json
cp .env.example .env
# Edit .env or fkmail.config.json with your SMTP/Postal relay credentials
python3 server.py
# Optional: expose publicly via Cloudflare Tunnel:
# cloudflared tunnel run --token <YOUR_TUNNEL_TOKEN>
```

### B. Any Linux VPS (Direct or Docker)
```bash
git clone https://github.com/ferreirakorp/fkmail.git
cd fkmail
cp fkmail.config.example.json fkmail.config.json
cp .env.example .env
docker compose up -d
```
For systemd without Docker: run `python3 /opt/fkmail/server.py` behind Nginx/Caddy/Cloudflare Tunnel on port `8025`.
