#!/usr/bin/env python3
"""
FerreiraKorp Phone Email Server + 2-Way VPS Relay + OTP-Protected PWA
Zero external dependencies (Python 3 stdlib only) for ultra-low RAM on Android/Termux.
"""
import base64
import hashlib
import hmac
import html as html_lib
import json
import os
import queue
import re
import secrets
import smtplib
import sqlite3
import threading
import time
import urllib.request
from email.message import EmailMessage
from email.utils import formataddr, parseaddr
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

# Auto-load .env if present
_env_file = Path(__file__).parent / ".env"
if _env_file.is_file():
    for _line in _env_file.read_text(encoding="utf-8").splitlines():
        _line = _line.strip()
        if _line and not _line.startswith("#") and "=" in _line:
            _k, _v = _line.split("=", 1)
            os.environ.setdefault(_k.strip(), _v.strip().strip('"').strip("'"))

# Auto-load fkmail.config.json (or fkmail.config.example.json) for plug-and-play reuse
_cfg_path = Path(os.environ.get("FKMAIL_CONFIG", str(Path(__file__).parent / "fkmail.config.json")))
if not _cfg_path.is_file():
    _example_cfg = Path(__file__).parent / "fkmail.config.example.json"
    if _example_cfg.is_file():
        _cfg_path = _example_cfg
CFG = json.loads(_cfg_path.read_text(encoding="utf-8")) if _cfg_path.is_file() else {}
_relay_cfg = CFG.get("relay") or {}

SERVICE_NAME = os.environ.get("SERVICE_NAME", CFG.get("service_name", "fkmail"))
PORT = int(os.environ.get("PORT", str(CFG.get("port", 8025))))
DB_PATH = os.environ.get("DB_PATH", CFG.get("db_path", str(Path(__file__).parent / "mail.db")))
STATIC_DIR = Path(__file__).parent / "static"
MAIL_DOMAIN = os.environ.get("MAIL_DOMAIN", CFG.get("domain", "example.com")).strip().lower().lstrip("@")
ALLOW_CUSTOM_DOMAINS = os.environ.get("ALLOW_CUSTOM_DOMAINS", str(CFG.get("allow_custom_domains", True))).lower() in ("1", "true", "yes")
ALLOW_ANY_LOGIN = os.environ.get("ALLOW_ANY_LOGIN", str(CFG.get("allow_any_login", True))).lower() in ("1", "true", "yes")
RELAY_SECRET = os.environ.get("RELAY_SECRET", _relay_cfg.get("relay_secret", "change-me-relay-secret"))
POSTAL_URL = os.environ.get("POSTAL_URL", _relay_cfg.get("postal_url", "")).rstrip("/")
POSTAL_API_KEY = os.environ.get("POSTAL_API_KEY", _relay_cfg.get("postal_api_key", ""))
SMTP_HOST = os.environ.get("SMTP_HOST", _relay_cfg.get("smtp_host", ""))
SMTP_PORT = int(os.environ.get("SMTP_PORT", str(_relay_cfg.get("smtp_port", 587))))
SMTP_USER = os.environ.get("SMTP_USER", _relay_cfg.get("smtp_user", ""))
SMTP_PASS = os.environ.get("SMTP_PASS", _relay_cfg.get("smtp_pass", ""))
SMTP_FROM = os.environ.get("SMTP_FROM", _relay_cfg.get("smtp_from", f"noreply@{MAIL_DOMAIN}"))

_env_allowed = os.environ.get("ALLOWED_EMAILS", "").strip()
if _env_allowed:
    ALLOWED_EXACT = {e.strip().lower() for e in _env_allowed.split(",") if e.strip()}
else:
    ALLOWED_EXACT = {e.strip().lower() for e in (CFG.get("allowed_login_emails") or []) if e.strip()}
DB_LOCK = threading.Lock()
SSE_CLIENTS: list[queue.Queue] = []
SSE_LOCK = threading.Lock()


def broadcast_event(event: str, payload: dict):
    msg = f"event: {event}\ndata: {json.dumps(payload)}\n\n".encode("utf-8")
    with SSE_LOCK:
        dead = []
        for q in SSE_CLIENTS:
            try:
                q.put_nowait(msg)
            except Exception:
                dead.append(q)
        for q in dead:
            SSE_CLIENTS.remove(q)


def is_allowed_email(email: str) -> bool:
    cleaned = email.strip().lower()
    if not cleaned or "@" not in cleaned:
        return False
    if ALLOW_ANY_LOGIN or not ALLOWED_EXACT:
        return True
    return cleaned in ALLOWED_EXACT


def get_db():
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with DB_LOCK:
        conn = get_db()
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS inboxes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                address TEXT UNIQUE NOT NULL,
                label TEXT NOT NULL DEFAULT '',
                display_name TEXT NOT NULL DEFAULT '',
                use_signature INTEGER NOT NULL DEFAULT 1,
                created_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                inbox_address TEXT NOT NULL,
                direction TEXT NOT NULL CHECK(direction IN ('in', 'out')),
                from_addr TEXT NOT NULL,
                to_addr TEXT NOT NULL,
                subject TEXT NOT NULL DEFAULT '',
                body_text TEXT NOT NULL DEFAULT '',
                images_json TEXT NOT NULL DEFAULT '[]',
                relay_status TEXT NOT NULL DEFAULT 'stored',
                created_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS otps (
                email TEXT PRIMARY KEY,
                code_hash TEXT NOT NULL,
                expires_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS sessions (
                token TEXT PRIMARY KEY,
                email TEXT NOT NULL,
                expires_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            """
        )
        # Migration if use_signature / display_name column missing
        cols = [r[1] for r in conn.execute("PRAGMA table_info(inboxes)").fetchall()]
        if "use_signature" not in cols:
            conn.execute("ALTER TABLE inboxes ADD COLUMN use_signature INTEGER NOT NULL DEFAULT 1")
        if "display_name" not in cols:
            conn.execute("ALTER TABLE inboxes ADD COLUMN display_name TEXT NOT NULL DEFAULT ''")
        msg_cols = [r[1] for r in conn.execute("PRAGMA table_info(messages)").fetchall()]
        if "images_json" not in msg_cols:
            conn.execute("ALTER TABLE messages ADD COLUMN images_json TEXT NOT NULL DEFAULT '[]'")

        _sig_cfg = CFG.get("signature") or {}
        defaults = {
            "sig_name": _sig_cfg.get("sig_name", "Admin"),
            "sig_role": _sig_cfg.get("sig_role", "Support"),
            "sig_phone": _sig_cfg.get("sig_phone", ""),
            "sig_website": _sig_cfg.get("sig_website", MAIL_DOMAIN),
            "sig_location": _sig_cfg.get("sig_location", ""),
            "sig_logo": _sig_cfg.get("sig_logo", ""),
            "sig_banner": _sig_cfg.get("sig_banner", ""),
        }
        for k, v in defaults.items():
            conn.execute("INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", (k, v))

        default_inboxes = CFG.get("default_inboxes") or [{"address": f"info@{MAIL_DOMAIN}", "label": "Info"}]
        for ib in default_inboxes:
            addr = (ib.get("address") or "").strip().lower()
            lbl = (ib.get("label") or addr.split("@")[0]).strip()
            if addr:
                conn.execute(
                    "INSERT OR IGNORE INTO inboxes (address, label, use_signature, created_at) VALUES (?, ?, 1, ?)",
                    (addr, lbl, int(time.time())),
                )
        conn.commit()
        conn.close()


def get_signature_vars() -> dict:
    with DB_LOCK:
        conn = get_db()
        rows = conn.execute("SELECT key, value FROM settings WHERE key LIKE 'sig_%'").fetchall()
        conn.close()
    return {r["key"]: r["value"] for r in rows}


def parse_data_url(data_url: str) -> tuple[str, str, bytes] | None:
    if not data_url or not isinstance(data_url, str):
        return None
    m = re.match(r"^data:(image/[a-zA-Z0-9.+-]+);base64,(.+)$", data_url.strip(), re.DOTALL)
    if not m:
        return None
    ctype = m.group(1).lower()
    try:
        raw = base64.b64decode(m.group(2))
    except Exception:
        return None
    maintype, subtype = ctype.split("/", 1)
    return maintype, subtype, raw


def render_signature(from_addr: str) -> tuple[str, str, list[tuple[str, str, str, str, bytes]]]:
    v = get_signature_vars()
    name = html_lib.escape(v.get("sig_name", "Leonel Ferreira"))
    role = html_lib.escape(v.get("sig_role", "Programmer"))
    phone = html_lib.escape(v.get("sig_phone", "945 321 186"))
    web = html_lib.escape(v.get("sig_website", "ferreirakorp.com"))
    loc = html_lib.escape(v.get("sig_location", "Luanda, Angola"))
    sig_atts: list[tuple[str, str, str, str, bytes]] = []

    logo = v.get("sig_logo", "")
    logo_html = ""
    parsed_logo = parse_data_url(logo)
    if parsed_logo:
        mt, st, raw = parsed_logo
        cid = "siglogo@ferreirakorp.com"
        sig_atts.append((cid, f"sig_logo.{st}", mt, st, raw))
        logo_html = f"<img src='cid:{cid}' width='56' height='56' style='border-radius:8px;object-fit:cover;display:block;margin-bottom:10px' />"
    elif logo:
        logo_html = f"<img src='{html_lib.escape(logo)}' width='56' height='56' style='border-radius:8px;object-fit:cover;display:block;margin-bottom:10px' />"

    banner = v.get("sig_banner", "")
    banner_html = ""
    parsed_banner = parse_data_url(banner)
    if parsed_banner:
        mt, st, raw = parsed_banner
        cid = "sigbanner@ferreirakorp.com"
        sig_atts.append((cid, f"sig_banner.{st}", mt, st, raw))
        banner_html = f"<div style='margin-top:10px'><img src='cid:{cid}' style='max-width:320px;width:100%;height:auto;border-radius:6px;display:block' /></div>"
    elif banner:
        banner_html = f"<div style='margin-top:10px'><img src='{html_lib.escape(banner)}' style='max-width:320px;width:100%;height:auto;border-radius:6px;display:block' /></div>"

    plain = f"\n\n--\n{v.get('sig_name', 'Leonel Ferreira')}\n{v.get('sig_role', 'Programmer')}\n{v.get('sig_location', 'Luanda, Angola')}\n{v.get('sig_phone', '945 321 186')}\n{from_addr} | {v.get('sig_website', 'ferreirakorp.com')}"
    html = (
        f"<br><br><div style='font-family:system-ui,-apple-system,sans-serif;font-size:13px;color:#374151;border-top:1px solid #e5e7eb;padding-top:12px;margin-top:12px'>"
        f"<div style='font-weight:700;font-size:15px;color:#111827'>{name}</div>"
        f"<div style='color:#6b7280;margin-bottom:8px'>{role}</div>"
        f"{logo_html}"
        f"<div style='font-weight:600;color:#111827'>{loc}</div>"
        f"<div>{phone}</div>"
        f"<div><a href='mailto:{html_lib.escape(from_addr)}' style='color:#2563eb;text-decoration:none'>{html_lib.escape(from_addr)}</a> | "
        f"<a href='https://{web}' style='color:#2563eb;text-decoration:none'>{web}</a></div>"
        f"{banner_html}"
        f"</div>"
    )
    return plain, html, sig_atts


def build_mime_message(
    from_addr: str,
    to_addr: str,
    subject: str,
    body: str,
    html_body: str | None = None,
    inline_images: list[tuple[str, str, str, str, bytes]] | None = None,
    from_header: str | None = None,
) -> EmailMessage:
    msg = EmailMessage()
    msg["From"] = from_header or from_addr
    msg["To"] = to_addr
    msg["Subject"] = subject
    msg.set_content(body)
    if html_body:
        msg.add_alternative(html_body, subtype="html")
        if inline_images:
            html_part = msg.get_payload()[1]
            for cid, filename, maintype, subtype, raw in inline_images:
                html_part.add_related(
                    raw,
                    maintype=maintype,
                    subtype=subtype,
                    cid=f"<{cid}>",
                    filename=filename,
                    disposition="inline",
                )
    return msg


def send_via_relay(
    to_addr: str,
    subject: str,
    body: str,
    from_addr: str = SMTP_FROM,
    html_body: str | None = None,
    inline_images: list[tuple[str, str, str, str, bytes]] | None = None,
    from_name: str = "",
) -> tuple[bool, str]:
    from_header = formataddr((from_name.strip(), from_addr)) if from_name and from_name.strip() else from_addr
    if POSTAL_URL and POSTAL_API_KEY:
        try:
            if inline_images:
                msg = build_mime_message(from_addr, to_addr, subject, body, html_body, inline_images, from_header=from_header)
                payload = json.dumps({
                    "mail_from": from_addr,
                    "rcpt_to": [to_addr],
                    "data": base64.b64encode(msg.as_bytes()).decode("ascii"),
                }).encode("utf-8")
                endpoint = f"{POSTAL_URL}/api/v1/send/raw"
            else:
                msg_obj = {
                    "to": [to_addr],
                    "from": from_header,
                    "subject": subject,
                    "plain_body": body,
                }
                if html_body:
                    msg_obj["html_body"] = html_body
                payload = json.dumps(msg_obj).encode("utf-8")
                endpoint = f"{POSTAL_URL}/api/v1/send/message"
            req = urllib.request.Request(
                endpoint,
                data=payload,
                headers={
                    "Content-Type": "application/json",
                    "X-Server-API-Key": POSTAL_API_KEY,
                    "User-Agent": "FerreiraKorpMail/1.0",
                },
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=20) as r:
                res = json.loads(r.read().decode("utf-8"))
                if res.get("status") == "success":
                    return True, "relayed_postal"
                return False, f"postal_error: {res}"
        except Exception as e:
            return False, f"postal_error: {e}"
    if not SMTP_HOST:
        return False, "SMTP/Postal not configured (stored locally)"
    try:
        msg = build_mime_message(from_addr, to_addr, subject, body, html_body, inline_images, from_header=from_header)
        with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=15) as s:
            s.ehlo()
            if SMTP_PORT in (587, 25):
                try:
                    s.starttls()
                    s.ehlo()
                except Exception:
                    pass
            if SMTP_USER and SMTP_PASS:
                s.login(SMTP_USER, SMTP_PASS)
            s.send_message(msg)
        return True, "relayed"
    except Exception as e:
        return False, f"relay_error: {e}"


class MailHandler(BaseHTTPRequestHandler):
    server_version = "FerreiraKorpMail/1.1"

    def log_message(self, fmt, *args):
        print(f"[{time.strftime('%H:%M:%S')}] {self.address_string()} - {fmt % args}", flush=True)

    def _json(self, status: int, data: dict, extra_headers: list[tuple[str, str]] | None = None):
        raw = json.dumps(data).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(raw)))
        if extra_headers:
            for k, v in extra_headers:
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(raw)

    def _read_json(self) -> dict:
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0 or length > 15_000_000:
            return {}
        return json.loads(self.rfile.read(length).decode("utf-8"))

    def _current_user(self) -> str | None:
        raw_cookie = self.headers.get("Cookie", "")
        c = cookies.SimpleCookie()
        c.load(raw_cookie)
        morsel = c.get("fk_session")
        if not morsel:
            return None
        token = morsel.value
        with DB_LOCK:
            conn = get_db()
            row = conn.execute(
                "SELECT email, expires_at FROM sessions WHERE token = ?", (token,)
            ).fetchone()
            conn.close()
        if not row or row["expires_at"] < int(time.time()):
            return None
        return row["email"]

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path

        if path == "/api/health":
            return self._json(200, {"ok": True, "service": SERVICE_NAME, "domain": MAIL_DOMAIN})

        if path == "/api/auth/me":
            user = self._current_user()
            return self._json(200, {"authenticated": bool(user), "email": user})

        if path == "/api/events":
            if not self._current_user():
                return self._json(401, {"error": "unauthorized"})
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache, no-store")
            self.send_header("X-Accel-Buffering", "no")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            q: queue.Queue = queue.Queue()
            with SSE_LOCK:
                SSE_CLIENTS.append(q)
            try:
                self.wfile.write(b": connected\n\n")
                self.wfile.flush()
                while True:
                    try:
                        chunk = q.get(timeout=20)
                        self.wfile.write(chunk)
                        self.wfile.flush()
                    except queue.Empty:
                        self.wfile.write(b": ping\n\n")
                        self.wfile.flush()
            except Exception:
                pass
            finally:
                with SSE_LOCK:
                    if q in SSE_CLIENTS:
                        SSE_CLIENTS.remove(q)
            return

        if path == "/api/inboxes":
            if not self._current_user():
                return self._json(401, {"error": "unauthorized"})
            with DB_LOCK:
                conn = get_db()
                rows = conn.execute("SELECT id, address, label, display_name, use_signature, created_at FROM inboxes ORDER BY id ASC").fetchall()
                conn.close()
            return self._json(200, {"inboxes": [dict(r) for r in rows]})

        if path == "/api/signature":
            if not self._current_user():
                return self._json(401, {"error": "unauthorized"})
            return self._json(200, {"vars": get_signature_vars()})

        if path == "/api/messages":
            if not self._current_user():
                return self._json(401, {"error": "unauthorized"})
            qs = parse_qs(parsed.query)
            inbox = (qs.get("inbox") or [""])[0].strip().lower()
            direction = (qs.get("direction") or [""])[0].strip().lower()
            query = "SELECT * FROM messages WHERE 1=1"
            params = []
            if inbox:
                query += " AND inbox_address = ?"
                params.append(inbox)
            if direction in ("in", "out"):
                query += " AND direction = ?"
                params.append(direction)
            query += " ORDER BY id DESC LIMIT 100"
            with DB_LOCK:
                conn = get_db()
                rows = conn.execute(query, params).fetchall()
                conn.close()
            return self._json(200, {"messages": [dict(r) for r in rows]})

        # Static PWA files
        rel = "index.html" if path == "/" else path.lstrip("/")
        target = (STATIC_DIR / rel).resolve()
        if not str(target).startswith(str(STATIC_DIR.resolve())) or not target.is_file():
            target = STATIC_DIR / "index.html"
        ctype = "text/html; charset=utf-8"
        if target.suffix == ".json":
            ctype = "application/manifest+json; charset=utf-8"
        elif target.suffix == ".js":
            ctype = "application/javascript; charset=utf-8"
        data = target.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        path = urlparse(self.path).path
        data = self._read_json()

        if path == "/api/auth/request-otp":
            email = (data.get("email") or "").strip().lower()
            if not is_allowed_email(email):
                return self._json(403, {"error": "Email not authorized."})
            code = f"{secrets.randbelow(1000000):06d}"
            code_hash = hashlib.sha256(code.encode()).hexdigest()
            exp = int(time.time()) + 600
            with DB_LOCK:
                conn = get_db()
                conn.execute(
                    "INSERT INTO otps (email, code_hash, expires_at) VALUES (?, ?, ?) "
                    "ON CONFLICT(email) DO UPDATE SET code_hash=excluded.code_hash, expires_at=excluded.expires_at",
                    (email, code_hash, exp),
                )
                conn.commit()
                conn.close()
            ok, note = send_via_relay(
                email,
                "FerreiraKorp Mail - Codigo OTP",
                f"O teu codigo de acesso e: {code}\nValido por 10 minutos.",
            )
            print(f"[OTP] {email} -> {code} (relay={ok}: {note})", flush=True)
            return self._json(200, {"ok": True, "sent": ok, "note": note})

        if path == "/api/auth/verify-otp":
            email = (data.get("email") or "").strip().lower()
            code = (data.get("code") or "").strip()
            with DB_LOCK:
                conn = get_db()
                row = conn.execute("SELECT code_hash, expires_at FROM otps WHERE email = ?", (email,)).fetchone()
                if not row or row["expires_at"] < int(time.time()):
                    conn.close()
                    return self._json(401, {"error": "OTP expired or not found"})
                if not hmac.compare_digest(row["code_hash"], hashlib.sha256(code.encode()).hexdigest()):
                    conn.close()
                    return self._json(401, {"error": "Invalid OTP"})
                conn.execute("DELETE FROM otps WHERE email = ?", (email,))
                token = secrets.token_urlsafe(32)
                conn.execute(
                    "INSERT INTO sessions (token, email, expires_at) VALUES (?, ?, ?)",
                    (token, email, int(time.time()) + 86400 * 30),
                )
                conn.commit()
                conn.close()
            cookie = f"fk_session={token}; Path=/; HttpOnly; SameSite=Lax; Max-Age=2592000"
            return self._json(200, {"ok": True, "email": email}, [("Set-Cookie", cookie)])

        if path == "/api/auth/logout":
            return self._json(200, {"ok": True}, [("Set-Cookie", "fk_session=; Path=/; Max-Age=0")])

        if path == "/api/relay/inbound":
            secret = self.headers.get("X-Relay-Secret", "")
            if RELAY_SECRET != "change-me-relay-secret" and not hmac.compare_digest(secret, RELAY_SECRET):
                return self._json(403, {"error": "forbidden"})
            # Support both simple JSON and Postal HTTP Endpoint webhook format
            rcpt = data.get("rcpt_to") or data.get("to") or ""
            mail_from = data.get("mail_from") or data.get("from") or ""
            subject = data.get("subject") or ""
            body = data.get("plain_body") or data.get("body") or ""
            if not body and data.get("html_body"):
                body = re.sub(r"<[^>]+>", " ", str(data.get("html_body"))).strip()
            if isinstance(rcpt, list):
                rcpt = rcpt[0] if rcpt else ""
            to_addr = (parseaddr(str(rcpt))[1] or str(rcpt)).strip().lower()
            from_addr = (parseaddr(str(mail_from))[1] or str(mail_from)).strip().lower()
            if not to_addr or not from_addr:
                return self._json(400, {"error": "missing to/from"})
            in_images = []
            for att in (data.get("attachments") or []):
                if isinstance(att, dict):
                    ct = (att.get("content_type") or "").lower()
                    b64 = att.get("data") or ""
                    if ct.startswith("image/") and b64:
                        in_images.append(f"data:{ct};base64,{b64}")
            images_json = json.dumps(in_images[:4])
            now = int(time.time())
            with DB_LOCK:
                conn = get_db()
                conn.execute(
                    "INSERT OR IGNORE INTO inboxes (address, label, use_signature, created_at) VALUES (?, ?, 1, ?)",
                    (to_addr, to_addr.split("@")[0], now),
                )
                cur = conn.execute(
                    "INSERT INTO messages (inbox_address, direction, from_addr, to_addr, subject, body_text, images_json, relay_status, created_at) "
                    "VALUES (?, 'in', ?, ?, ?, ?, ?, 'received', ?)",
                    (to_addr, from_addr, to_addr, subject, body, images_json, now),
                )
                msg_id = cur.lastrowid
                conn.commit()
                conn.close()
            broadcast_event("message", {"id": msg_id, "inbox_address": to_addr, "direction": "in", "from_addr": from_addr, "to_addr": to_addr, "subject": subject, "body_text": body, "images_json": images_json, "relay_status": "received", "created_at": now})
            return self._json(200, {"ok": True})

        user = self._current_user()
        if not user:
            return self._json(401, {"error": "unauthorized"})

        if path == "/api/inboxes":
            addr = (data.get("address") or "").strip().lower()
            label = (data.get("label") or "").strip() or addr.split("@")[0]
            if "@" not in addr:
                addr = f"{addr}@{MAIL_DOMAIN}"
            if not ALLOW_CUSTOM_DOMAINS and not addr.endswith(f"@{MAIL_DOMAIN}"):
                return self._json(400, {"error": f"Only @{MAIL_DOMAIN} addresses allowed"})
            with DB_LOCK:
                conn = get_db()
                conn.execute(
                    "INSERT OR IGNORE INTO inboxes (address, label, use_signature, created_at) VALUES (?, ?, 1, ?)",
                    (addr, label, int(time.time())),
                )
                conn.commit()
                conn.close()
            return self._json(200, {"ok": True, "address": addr})

        if path == "/api/inboxes/delete":
            addr = (data.get("address") or "").strip().lower()
            with DB_LOCK:
                conn = get_db()
                conn.execute("DELETE FROM inboxes WHERE address = ?", (addr,))
                conn.execute("DELETE FROM messages WHERE inbox_address = ?", (addr,))
                conn.commit()
                conn.close()
            return self._json(200, {"ok": True})

        if path == "/api/inboxes/toggle-signature":
            addr = (data.get("address") or "").strip().lower()
            use_sig = 1 if data.get("use_signature") else 0
            with DB_LOCK:
                conn = get_db()
                conn.execute("UPDATE inboxes SET use_signature = ? WHERE address = ?", (use_sig, addr))
                conn.commit()
                conn.close()
            return self._json(200, {"ok": True, "use_signature": use_sig})

        if path == "/api/signature":
            allowed_keys = {"sig_name", "sig_role", "sig_phone", "sig_website", "sig_location", "sig_logo", "sig_banner"}
            with DB_LOCK:
                conn = get_db()
                for k, v in data.items():
                    if k in allowed_keys:
                        conn.execute(
                            "INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                            (k, str(v)),
                        )
                conn.commit()
                conn.close()
            return self._json(200, {"ok": True, "vars": get_signature_vars()})

        if path == "/api/inboxes/display-name":
            addr = (data.get("address") or "").strip().lower()
            dname = (data.get("display_name") or "").strip()
            with DB_LOCK:
                conn = get_db()
                conn.execute("UPDATE inboxes SET display_name = ? WHERE address = ?", (dname, addr))
                conn.commit()
                conn.close()
            return self._json(200, {"ok": True, "display_name": dname})

        if path == "/api/messages/send":
            default_from = (CFG.get("default_inboxes") or [{}])[0].get("address", f"info@{MAIL_DOMAIN}")
            from_addr = (data.get("from") or default_from).strip().lower()
            from_name = (data.get("from_name") or "").strip()
            to_addr = (data.get("to") or "").strip().lower()
            subject = data.get("subject") or "(sem assunto)"
            body = data.get("body") or ""
            include_sig = bool(data.get("include_signature", True))
            raw_images = data.get("images") or []
            if not isinstance(raw_images, list):
                raw_images = []
            raw_images = raw_images[:2]
            if not to_addr:
                return self._json(400, {"error": "missing recipient"})
            inline_images: list[tuple[str, str, str, str, bytes]] = []
            saved_images: list[str] = []
            img_tags = []
            for idx, item in enumerate(raw_images):
                durl = item.get("data_url") if isinstance(item, dict) else str(item)
                parsed = parse_data_url(durl)
                if parsed:
                    mt, st, raw = parsed
                    cid = f"img{idx}@{MAIL_DOMAIN}"
                    fname = (item.get("name") if isinstance(item, dict) else None) or f"image_{idx+1}.{st}"
                    inline_images.append((cid, fname, mt, st, raw))
                    saved_images.append(durl)
                    img_tags.append(
                        f"<div style='margin-top:10px'><img src='cid:{cid}' style='max-width:100%;height:auto;border-radius:8px;display:block' /></div>"
                    )
            escaped_body = html_lib.escape(body)
            html_body = f"<div style='font-family:system-ui,-apple-system,sans-serif;white-space:pre-wrap'>{escaped_body}</div>{''.join(img_tags)}"
            plain_body = body
            if include_sig:
                sig_plain, sig_html, sig_atts = render_signature(from_addr)
                plain_body += sig_plain
                html_body += sig_html
                inline_images.extend(sig_atts)
            ok, status_msg = send_via_relay(
                to_addr, subject, plain_body, from_addr=from_addr, html_body=html_body, inline_images=inline_images, from_name=from_name
            )
            shown_from = formataddr((from_name, from_addr)) if from_name else from_addr
            images_json = json.dumps(saved_images)
            now = int(time.time())
            with DB_LOCK:
                conn = get_db()
                if from_name:
                    conn.execute("UPDATE inboxes SET display_name = ? WHERE address = ?", (from_name, from_addr))
                cur = conn.execute(
                    "INSERT INTO messages (inbox_address, direction, from_addr, to_addr, subject, body_text, images_json, relay_status, created_at) "
                    "VALUES (?, 'out', ?, ?, ?, ?, ?, ?, ?)",
                    (from_addr, shown_from, to_addr, subject, plain_body, images_json, status_msg, now),
                )
                msg_id = cur.lastrowid
                conn.commit()
                conn.close()
            broadcast_event("message", {"id": msg_id, "inbox_address": from_addr, "direction": "out", "from_addr": shown_from, "to_addr": to_addr, "subject": subject, "body_text": plain_body, "images_json": images_json, "relay_status": status_msg, "created_at": now})
            return self._json(200, {"ok": True, "relayed": ok, "status": status_msg})

        return self._json(404, {"error": "not found"})


if __name__ == "__main__":
    init_db()
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), MailHandler)
    print(f"FerreiraKorp Phone Mail Server listening on :{PORT}", flush=True)
    srv.serve_forever()
