import os
import json
import secrets
import sqlite3
import time
import uuid
from datetime import datetime
from functools import wraps
from pathlib import Path

from flask import (
    Flask, jsonify, redirect, render_template_string, request,
    send_from_directory, session, url_for
)
from flask_socketio import SocketIO, emit, join_room
from werkzeug.security import check_password_hash, generate_password_hash

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "ikimiz.db"
CREDS_PATH = BASE_DIR / "ilk_sifreler.txt"
UPLOAD_ROOT = BASE_DIR / "uploads"
for sub in ("images", "audio", "files"):
    (UPLOAD_ROOT / sub).mkdir(parents=True, exist_ok=True)

APP_VERSION = "1.0.5"
app = Flask(__name__)
app.config["SECRET_KEY"] = os.environ.get("IKIMIZ_SECRET") or (BASE_DIR / ".secret").read_text().strip() if (BASE_DIR / ".secret").exists() else None
if not app.config["SECRET_KEY"]:
    sec = secrets.token_urlsafe(32)
    (BASE_DIR / ".secret").write_text(sec, encoding="utf-8")
    app.config["SECRET_KEY"] = sec
app.config["MAX_CONTENT_LENGTH"] = 25 * 1024 * 1024  # 25 MB
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"

socketio = SocketIO(app, cors_allowed_origins="*", async_mode="threading")

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp"}
AUDIO_EXTS = {".webm", ".ogg", ".mp4", ".m4a", ".wav", ".mp3"}

# Canli durumlar (bellek ici)
USER_SIDS = {}     # username -> set(sid)
TYPING_STATE = {}  # username -> (mode, ts)  mode: "typing" | "recording"

def get_db():
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn

def init_db():
    with get_db() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                username TEXT PRIMARY KEY,
                display_name TEXT NOT NULL,
                password_hash TEXT NOT NULL,
                status_note TEXT DEFAULT '',
                last_seen REAL DEFAULT 0,
                settings_json TEXT DEFAULT '{}'
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                client_msg_id TEXT UNIQUE,
                sender TEXT NOT NULL,
                text TEXT DEFAULT '',
                msg_type TEXT DEFAULT 'text',
                media_url TEXT DEFAULT '',
                media_name TEXT DEFAULT '',
                reply_to INTEGER,
                reactions_json TEXT DEFAULT '{}',
                created_at TEXT NOT NULL,
                created_ts REAL NOT NULL,
                read_by_other INTEGER DEFAULT 0,
                deleted INTEGER DEFAULT 0
            )
        """)
        count = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        if count == 0:
            
            pw1 = os.environ.get("PW_BEN", "3131")
            pw2 = os.environ.get("PW_ARKADAS", "3169")

            default_settings = json.dumps({
                "show_online": True,
                "show_read": True,
                "show_typing": True,
                "sound": True,
                "notif_preview": True,
                "mute_until": 0,
                "theme": "dark",
                "accent": "#10b981"
            })
            conn.execute(
                "INSERT INTO users (username, display_name, password_hash, status_note, last_seen, settings_json) VALUES (?, ?, ?, ?, ?, ?)",
                ("ben", "Ben", generate_password_hash(pw1), "Çevrimiçi", time.time(), default_settings),
            )
            conn.execute(
                "INSERT INTO users (username, display_name, password_hash, status_note, last_seen, settings_json) VALUES (?, ?, ?, ?, ?, ?)",
                ("arkadas", "Arkadaşım", generate_password_hash(pw2), "Merhaba!", time.time(), default_settings),
            )
            CREDS_PATH.write_text(
                f"=== IKIMIZ ILK GIRIS BILGILERI ===\n"
                f"Kullanici 1: ben      | Sifre: {pw1}\n"
                f"Kullanici 2: arkadas  | Sifre: {pw2}\n",
                encoding="utf-8",
            )
        conn.commit()

def current_user():
    return session.get("user")

def get_other(username):
    return "arkadas" if username == "ben" else "ben"

def get_user_row(username):
    with get_db() as conn:
        return conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()

def get_user_settings(username):
    row = get_user_row(username)
    if not row:
        return {}
    try:
        return json.loads(row["settings_json"] or "{}")
    except Exception:
        return {}

def format_last_seen(ts):
    if not ts:
        return "Bilinmiyor"
    dt = datetime.fromtimestamp(ts)
    today = datetime.now().date()
    if dt.date() == today:
        return f"Son görülme bugün {dt.strftime('%H:%M')}"
    return f"Son görülme {dt.strftime('%d.%m %H:%M')}"

def login_required(f):
    @wraps(f)
    def wrapped(*args, **kwargs):
        if not current_user():
            if request.path.startswith("/api/"):
                return jsonify({"error": "Oturum gerekli"}), 401
            return redirect(url_for("login_page"))
        return f(*args, **kwargs)
    return wrapped

LOGIN_HTML = r"""<!DOCTYPE html>
<html lang="tr">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0" />
  <title>İkimiz • Giriş</title>
  <link rel="manifest" href="/manifest.json" />
  <meta name="theme-color" content="#0b1120" />
  <link rel="apple-touch-icon" href="/icon-192.png" />
  <meta name="apple-mobile-web-app-capable" content="yes" />
  <meta name="apple-mobile-web-app-status-bar-style" content="black-translucent" />
  <meta name="apple-mobile-web-app-title" content="İkimiz" />
  <meta name="mobile-web-app-capable" content="yes" />
  <style>
    * { box-sizing: border-box; margin: 0; padding: 0; }
    body {
      min-height: 100dvh;
      display: grid;
      place-items: center;
      padding: 20px;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background:
        radial-gradient(circle at 20% 20%, rgba(16,185,129,0.16), transparent 40%),
        radial-gradient(circle at 80% 80%, rgba(56,189,248,0.12), transparent 40%),
        #0b1120;
      color: #f8fafc;
    }
    .card {
      width: 100%; max-width: 360px;
      background: rgba(15, 23, 42, 0.9);
      border: 1px solid rgba(148,163,184,0.2);
      border-radius: 24px;
      padding: 28px 24px;
      box-shadow: 0 24px 60px rgba(0,0,0,0.45);
      backdrop-filter: blur(12px);
    }
    .logo {
      width: 56px; height: 56px; border-radius: 18px;
      background: linear-gradient(135deg, #10b981, #06b6d4);
      display: grid; place-items: center; font-size: 28px;
      margin: 0 auto 14px;
      box-shadow: 0 8px 24px rgba(16,185,129,0.35);
    }
    h1 { text-align: center; font-size: 22px; margin-bottom: 4px; }
    p.sub { text-align: center; font-size: 13px; color: #94a3b8; margin-bottom: 22px; }
    label { display: block; font-size: 12px; color: #cbd5e1; margin-bottom: 6px; margin-top: 12px; }
    input, select {
      width: 100%;
      background: #1e293b;
      border: 1px solid rgba(148,163,184,0.25);
      color: #f8fafc;
      padding: 12px 14px;
      border-radius: 12px;
      font-size: 15px;
      outline: none;
    }
    input:focus, select:focus { border-color: #10b981; }
    button {
      width: 100%;
      margin-top: 20px;
      padding: 13px;
      border: none;
      border-radius: 12px;
      background: #10b981;
      color: #022c22;
      font-weight: 700;
      font-size: 15px;
      cursor: pointer;
    }
    button:hover { background: #059669; color: #fff; }
    .err {
      margin-top: 12px;
      padding: 10px 12px;
      border-radius: 10px;
      background: rgba(239,68,68,0.15);
      border: 1px solid rgba(239,68,68,0.35);
      color: #fca5a5;
      font-size: 13px;
      text-align: center;
    }
  </style>
</head>
<body>
  <form class="card" method="POST" action="/login">
    <div class="logo">💬</div>
    <h1>İkimiz</h1>
    <p class="sub">Sadece iki kişilik özel sohbet alanı</p>
    <label for="username">Kullanıcı</label>
    <select id="username" name="username">
      <option value="ben">ben</option>
      <option value="arkadas">arkadas</option>
    </select>
    <label for="password">Şifre</label>
    <input id="password" name="password" type="password" placeholder="Şifreni gir" required />
    <button type="submit">Giriş Yap</button>
    {% if error %}<div class="err">{{ error }}</div>{% endif %}
  </form>
</body>
</html>
"""

APP_HTML = r"""<!DOCTYPE html>
<html lang="tr">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, viewport-fit=cover, interactive-widget=resizes-content" />
  <title>İkimiz</title>
  <link rel="manifest" href="/manifest.json" />
  <meta name="theme-color" content="#0b1120" />
  <link rel="apple-touch-icon" href="/icon-192.png" />
  <meta name="apple-mobile-web-app-capable" content="yes" />
  <meta name="apple-mobile-web-app-status-bar-style" content="black-translucent" />
  <meta name="apple-mobile-web-app-title" content="İkimiz" />
  <meta name="mobile-web-app-capable" content="yes" />
  <script src="https://cdn.socket.io/4.7.5/socket.io.min.js"></script>
  <style>
    :root {
      --bg: #0b1120;
      --panel: rgba(15, 23, 42, 0.9);
      --card: #1e293b;
      --text: #f8fafc;
      --muted: #94a3b8;
      --border: rgba(148, 163, 184, 0.16);
      --accent: #10b981;
      --me-bg: color-mix(in srgb, var(--accent) 42%, var(--bg));
      --other-bg: #1e293b;
    }
    body.light {
      --bg: #f1f5f9;
      --panel: rgba(255, 255, 255, 0.92);
      --card: #ffffff;
      --text: #0f172a;
      --muted: #64748b;
      --border: rgba(15, 23, 42, 0.12);
      --me-bg: color-mix(in srgb, var(--accent) 22%, #ffffff);
      --other-bg: #ffffff;
    }
    * { box-sizing: border-box; margin: 0; padding: 0; }
    html, body {
      height: 100%;
      width: 100%;
      max-width: 100vw;
      overflow: hidden;
      overscroll-behavior: none;
    }
    body {
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background: var(--bg);
      color: var(--text);
      position: fixed;
      inset: 0;
      height: 100dvh;
      display: flex;
      flex-direction: column;
      overflow: hidden;
    }
    header {
      background: var(--panel);
      border-bottom: 1px solid var(--border);
      padding: calc(10px + env(safe-area-inset-top)) 14px 10px;
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 10px;
      z-index: 10;
    }
    .peer { display: flex; align-items: center; gap: 10px; min-width: 0; cursor: pointer; }
    .media-tabs { display: flex; gap: 6px; margin-bottom: 10px; }
    .media-tab {
      flex: 1; padding: 8px 6px; border-radius: 10px;
      border: 1px solid var(--border); background: var(--bg);
      color: var(--muted); font-size: 13px; font-weight: 600; cursor: pointer;
    }
    .media-tab.active { background: var(--accent); color: #022c22; border-color: var(--accent); }
    .media-grid {
      display: grid; grid-template-columns: repeat(3, 1fr); gap: 6px;
    }
    .media-grid img, .media-grid video {
      width: 100%; aspect-ratio: 1 / 1; object-fit: cover;
      border-radius: 10px; cursor: pointer; border: 1px solid var(--border);
    }
    .media-list { display: flex; flex-direction: column; gap: 8px; }
    .media-list-item {
      padding: 10px; border-radius: 12px; background: var(--bg);
      border: 1px solid var(--border); display: flex; flex-direction: column; gap: 6px;
    }
    .media-list-meta { font-size: 11px; color: var(--muted); display: flex; justify-content: space-between; }
    .avatar {
      width: 40px; height: 40px; border-radius: 50%;
      background: linear-gradient(135deg, var(--accent), #06b6d4);
      display: grid; place-items: center; font-weight: 800; font-size: 16px;
      color: #fff; flex-shrink: 0; position: relative;
    }
    .dot-online {
      position: absolute; right: 0; bottom: 0;
      width: 11px; height: 11px; border-radius: 50%;
      background: #22c55e; border: 2px solid var(--bg);
      display: none;
    }
    .peer-info { min-width: 0; }
    .peer-name { font-size: 15.5px; font-weight: 700; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
    .peer-status { font-size: 12px; color: var(--muted); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
    .peer-status.active { color: var(--accent); font-weight: 600; }
    .h-actions { display: flex; gap: 6px; }
    .h-btn {
      width: 38px; height: 38px; border-radius: 12px;
      background: transparent; border: 1px solid var(--border);
      color: var(--text); font-size: 17px; cursor: pointer;
      display: grid; place-items: center;
    }
    .h-btn:hover { background: rgba(148,163,184,0.12); }

    #chat {
      flex: 1;
      overflow-y: auto;
      padding: 14px 12px 10px;
      display: flex;
      flex-direction: column;
      gap: 2px;
      scroll-behavior: smooth;
      -webkit-overflow-scrolling: touch;
      transform: translateZ(0);
      contain: layout style;
      overflow-anchor: none;
    }
    .msg.new-group { margin-top: 10px; }
    .msg.new-group:first-child { margin-top: 0; }
    .msg.me.grouped-mid { border-top-right-radius: 6px; border-bottom-right-radius: 6px; }
    .msg.me.grouped-start { border-bottom-right-radius: 6px; }
    .msg.me.grouped-end { border-top-right-radius: 6px; }
    .msg.other.grouped-mid { border-top-left-radius: 6px; border-bottom-left-radius: 6px; }
    .msg.other.grouped-start { border-bottom-left-radius: 6px; }
    .msg.other.grouped-end { border-top-left-radius: 6px; }
    .msg {
      max-width: min(82%, 460px);
      padding: 8px 12px;
      border-radius: 16px;
      position: relative;
      word-wrap: break-word;
      box-shadow: 0 2px 8px rgba(0,0,0,0.12);
      touch-action: pan-y;
      user-select: none;
      -webkit-user-select: none;
      -webkit-touch-callout: none;
    }
    .msg.swiping { will-change: transform; }
    .msg.swipe-anim { transition: transform 0.18s ease-out; }
    .msg .swipe-reply-ind {
      position: absolute;
      left: -30px;
      top: 50%;
      transform: translateY(-50%) scale(0.6);
      opacity: 0;
      font-size: 16px;
      pointer-events: none;
      transition: opacity 0.12s, transform 0.12s;
    }
    .msg.swipe-ready .swipe-reply-ind {
      opacity: 1;
      transform: translateY(-50%) scale(1.1);
    }
    .msg.me { align-self: flex-end; background: var(--me-bg); border-bottom-right-radius: 4px; }
    .msg.other { align-self: flex-start; background: var(--other-bg); border: 1px solid var(--border); border-bottom-left-radius: 4px; }
    .msg .reply-box {
      font-size: 12px; color: var(--muted);
      border-left: 3px solid var(--accent);
      padding: 3px 8px; margin-bottom: 5px;
      background: rgba(0,0,0,0.12); border-radius: 6px;
      white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
    }
    .msg .text { font-size: 14.8px; line-height: 1.4; white-space: pre-wrap; }
    .msg .deleted { font-style: italic; color: var(--muted); font-size: 13.5px; }
    .msg.emoji-only {
      background: transparent !important;
      border: none !important;
      box-shadow: none !important;
      padding: 2px 4px !important;
      backdrop-filter: none !important;
      -webkit-backdrop-filter: none !important;
    }
    .msg.emoji-only .text { line-height: 1.15; letter-spacing: 2px; }
    .msg.emoji-only.ec-1 .text { font-size: 56px; }
    .msg.emoji-only.ec-2 .text { font-size: 44px; }
    .msg.emoji-only.ec-3 .text { font-size: 36px; }
    .msg.emoji-only.ec-4 .text { font-size: 28px; }
    .msg.emoji-only.ec-many .text { font-size: 22px; }
    .msg.emoji-only .meta-row {
      background: rgba(0, 0, 0, 0.28);
      border-radius: 999px;
      padding: 2px 7px;
      width: fit-content;
      margin-left: auto;
      margin-top: 4px;
    }
    body.light .msg.emoji-only .meta-row {
      background: rgba(15, 23, 42, 0.08);
    }
    .msg img.media {
      display: block; max-width: 100%; max-height: 300px;
      border-radius: 12px; margin-bottom: 4px; cursor: zoom-in;
    }
    .msg video.media {
      display: block; max-width: 100%; max-height: 280px;
      border-radius: 12px; margin-bottom: 4px;
    }
    .audio-wrap { display: flex; align-items: center; gap: 8px; min-width: 220px; }
    .audio-wrap audio { flex: 1; height: 34px; max-width: 210px; }
    .speed-btn {
      font-size: 11px; font-weight: 700; padding: 4px 6px;
      border-radius: 8px; border: 1px solid var(--border);
      background: rgba(0,0,0,0.18); color: var(--text); cursor: pointer;
    }
    .file-link {
      display: inline-flex; align-items: center; gap: 6px;
      color: var(--accent); text-decoration: none; font-size: 13.5px; font-weight: 600;
      padding: 6px 10px; border-radius: 10px; background: rgba(0,0,0,0.14);
    }
    .meta-row {
      display: flex; align-items: center; justify-content: flex-end; gap: 6px;
      margin-top: 3px; font-size: 10.5px; color: var(--muted);
    }
    .tick { font-size: 11px; letter-spacing: -1px; }
    .edited-tag { font-style: italic; opacity: 0.78; font-size: 10px; }
    .msg .swipe-edit-ind { position: absolute; right: -30px; top: 50%; transform: translateY(-50%) scale(0.6); opacity: 0; font-size: 15px; pointer-events: none; transition: opacity 0.12s, transform 0.12s; }
    .msg.swipe-edit-ready .swipe-edit-ind { opacity: 1; transform: translateY(-50%) scale(1.1); }
    .tick.read { color: #38bdf8; }
    .reactions { display: flex; gap: 4px; margin-top: 4px; flex-wrap: wrap; }
    .react-pill {
      font-size: 12px; padding: 1px 6px; border-radius: 99px;
      background: rgba(0,0,0,0.18); border: 1px solid var(--border);
    }
    .msg-actions {
      position: absolute; top: -10px; right: 6px;
      display: none; gap: 3px; background: var(--card);
      border: 1px solid var(--border); border-radius: 99px; padding: 2px 5px;
      box-shadow: 0 4px 12px rgba(0,0,0,0.25); z-index: 3;
    }
    .msg:hover .msg-actions, .msg.selected .msg-actions { display: flex; }
    .msg-actions button {
      border: none; background: transparent; color: var(--text);
      font-size: 12px; padding: 2px 4px; cursor: pointer;
    }

    #replyBanner {
      display: none; align-items: center; justify-content: space-between;
      padding: 6px 14px; font-size: 12.5px;
      background: var(--card); border-top: 1px solid var(--border);
      border-left: 4px solid var(--accent);
    }
    #replyBanner button { background: none; border: none; color: var(--muted); font-size: 16px; cursor: pointer; }

    .composer {
      background: var(--panel);
      border-top: 1px solid var(--border);
      padding: 8px 10px calc(8px + env(safe-area-inset-bottom));
      display: flex; align-items: center; gap: 8px;
      width: 100%; max-width: 100vw; box-sizing: border-box;
    }
    .input-pill {
      flex: 1; min-width: 0;
      display: flex; align-items: center;
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 999px;
      padding: 2px 6px;
      gap: 4px;
      transition: border-color 0.15s;
    }
    .input-pill:focus-within { border-color: var(--accent); }
    .c-btn {
      width: 34px; height: 34px; border-radius: 50%;
      background: transparent; border: none;
      color: var(--text); font-size: 18px; cursor: pointer;
      display: grid; place-items: center; flex-shrink: 0;
    }
    .c-btn:active { background: rgba(148,163,184,0.16); }
    .c-btn.recording {
      background: #ef4444; color: #fff;
      animation: pulse 1s infinite;
    }
    .c-btn.hidden { display: none !important; }
    @keyframes pulse { 0%,100% { transform: scale(1); } 50% { transform: scale(1.08); } }
    #msgInput {
      flex: 1; min-width: 0; width: 100%;
      background: transparent; border: none;
      color: var(--text); padding: 9px 4px;
      font-size: 15px; outline: none;
      resize: none; font-family: inherit;
      line-height: 1.35; max-height: 110px;
      overflow-y: auto; display: block;
      scrollbar-width: none;
      -ms-overflow-style: none;
    }
    #msgInput::-webkit-scrollbar { display: none; width: 0; height: 0; }
    #sendBtn {
      width: 40px; height: 40px; border-radius: 50%;
      border: none; background: var(--accent); color: #022c22;
      cursor: pointer; flex-shrink: 0;
      display: grid; place-items: center; padding: 0;
      transition: transform 0.12s;
    }
    #sendBtn:active { transform: scale(0.92); }
    .ico { width: 20px; height: 20px; stroke: currentColor; fill: none; stroke-width: 2; stroke-linecap: round; stroke-linejoin: round; display: block; }
    .ico-sm { width: 15px; height: 15px; stroke: currentColor; fill: none; stroke-width: 2; stroke-linecap: round; stroke-linejoin: round; display: block; }
    .ico-xs { width: 14px; height: 14px; stroke: currentColor; fill: none; stroke-width: 2; stroke-linecap: round; stroke-linejoin: round; display: inline-block; vertical-align: middle; }

    /* Ayarlar Paneli (Modern iOS / Telegram Stili) */
    .drawer-bg {
      position: fixed; inset: 0;
      background: rgba(2, 6, 23, 0.72);
      display: none; justify-content: flex-end; z-index: 30;
    }
    .drawer {
      width: min(100%, 390px); height: 100%;
      background: var(--bg); color: var(--text);
      overflow-y: auto;
      padding: calc(14px + env(safe-area-inset-top)) 16px calc(32px + env(safe-area-inset-bottom));
      display: flex; flex-direction: column; gap: 16px;
      border-left: 1px solid var(--border);
      box-shadow: -12px 0 40px rgba(0, 0, 0, 0.45);
      animation: drawerIn 0.2s cubic-bezier(0.22, 1, 0.36, 1);
    }
    @keyframes drawerIn {
      from { transform: translateX(28px); opacity: 0.7; }
      to { transform: translateX(0); opacity: 1; }
    }
    .drawer-head {
      display: flex; justify-content: space-between; align-items: center;
      padding-bottom: 12px; border-bottom: 1px solid var(--border);
    }
    .drawer h2 { font-size: 20px; font-weight: 800; letter-spacing: -0.02em; }
    .sec {
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 18px;
      padding: 14px;
      display: flex; flex-direction: column; gap: 10px;
    }
    .sec-title {
      display: flex; align-items: center; gap: 8px;
      font-size: 12px; font-weight: 700; color: var(--accent);
      text-transform: uppercase; letter-spacing: 0.06em;
      margin-bottom: 2px;
    }
    .sec .row {
      display: flex; justify-content: space-between; align-items: center;
      gap: 12px; font-size: 14px; font-weight: 500;
      padding: 8px 0;
      border-bottom: 1px solid var(--border);
      cursor: pointer;
    }
    .sec .row:last-child { border-bottom: none; padding-bottom: 2px; }
    .sec .row-desc { font-size: 12px; color: var(--muted); font-weight: 400; margin-top: 2px; }
    .sec input[type="text"], .sec input[type="password"], .sec select {
      width: 100%; padding: 11px 13px; border-radius: 12px;
      background: var(--bg); border: 1px solid var(--border);
      color: var(--text); font-size: 14px; outline: none;
      transition: border-color 0.15s;
    }
    .sec input[type="text"]:focus, .sec input[type="password"]:focus, .sec select:focus {
      border-color: var(--accent);
    }
    /* Modern Toggle Switch */
    .switch {
      position: relative; display: inline-block;
      width: 44px; height: 26px; flex-shrink: 0;
    }
    .switch input { opacity: 0; width: 0; height: 0; }
    .slider {
      position: absolute; cursor: pointer; inset: 0;
      background: rgba(148, 163, 184, 0.28);
      border-radius: 999px;
      transition: background 0.2s;
    }
    .slider:before {
      content: ""; position: absolute;
      height: 20px; width: 20px; left: 3px; bottom: 3px;
      background: #fff; border-radius: 50%;
      box-shadow: 0 2px 4px rgba(0,0,0,0.25);
      transition: transform 0.2s cubic-bezier(0.22, 1, 0.36, 1);
    }
    .switch input:checked + .slider { background: var(--accent); }
    .switch input:checked + .slider:before { transform: translateX(18px); }
    .btn-sm {
      padding: 10px 14px; border-radius: 12px;
      border: 1px solid var(--border);
      background: var(--bg); color: var(--text);
      font-size: 13.5px; cursor: pointer; font-weight: 600;
      display: inline-flex; align-items: center; justify-content: center; gap: 7px;
      transition: opacity 0.15s, transform 0.1s;
    }
    .btn-sm:active { transform: scale(0.98); }
    .btn-sm.primary { background: var(--accent); color: #022c22; border-color: var(--accent); }
    .btn-sm.danger { background: rgba(239,68,68,0.14); color: #f87171; border-color: rgba(239,68,68,0.32); }
    .colors { display: flex; gap: 10px; align-items: center; }
    .swatch {
      width: 28px; height: 28px; border-radius: 50%; cursor: pointer;
      border: 2px solid transparent; transition: transform 0.15s, box-shadow 0.15s;
    }
    .swatch.active {
      border-color: var(--text);
      transform: scale(1.1);
      box-shadow: 0 0 0 2px var(--bg) inset;
    }
    .ip-log-card {
      padding: 9px 11px; border-radius: 12px;
      background: var(--bg); border: 1px solid var(--border);
      display: flex; flex-direction: column; gap: 3px;
    }
    .ip-log-top {
      display: flex; justify-content: space-between; align-items: center;
      color: var(--text); font-weight: 700; font-size: 12.5px;
    }
    .ip-log-badge {
      font-size: 10.5px; padding: 2px 7px; border-radius: 99px;
      background: rgba(16, 185, 129, 0.16); color: var(--accent); font-weight: 600;
    }

    /* Gelismis Tema & Gorunum */
    :root {
      --chat-font-size: 14.8px;
      --blur-px: 0px;
      --bubble-radius: 16px;
      --bubble-bg-alpha: 1;
    }
    body[data-preset="midnight"] {
      --bg: #050a14; --panel: rgba(9, 17, 34, 0.9); --card: #0f1b33;
      --text: #f1f5f9; --muted: #94a3b8; --border: rgba(148, 163, 184, 0.16);
      --me-bg: color-mix(in srgb, var(--accent) 45%, #050a14); --other-bg: #0f1b33;
    }
    body[data-preset="emerald"] {
      --bg: #04120e; --panel: rgba(6, 28, 21, 0.9); --card: #0a241c;
      --text: #ecfdf5; --muted: #6ee7b7; --border: rgba(16, 185, 129, 0.2);
      --me-bg: color-mix(in srgb, var(--accent) 45%, #04120e); --other-bg: #0a241c;
    }
    body[data-preset="nebula"] {
      --bg: #0e071a; --panel: rgba(21, 11, 38, 0.9); --card: #1b0f30;
      --text: #faf5ff; --muted: #c4b5fd; --border: rgba(168, 85, 247, 0.2);
      --me-bg: color-mix(in srgb, var(--accent) 45%, #0e071a); --other-bg: #1b0f30;
    }
    body[data-preset="rose"] {
      --bg: #16090f; --panel: rgba(34, 14, 24, 0.9); --card: #28111c;
      --text: #fff1f2; --muted: #fda4af; --border: rgba(244, 63, 94, 0.2);
      --me-bg: color-mix(in srgb, var(--accent) 45%, #16090f); --other-bg: #28111c;
    }
    /* Arka plan desenleri */
    body[data-pattern="dots"] #chat {
      background-image: radial-gradient(rgba(148, 163, 184, 0.16) 1px, transparent 1px);
      background-size: 20px 20px;
    }
    body[data-pattern="grid"] #chat {
      background-image:
        linear-gradient(rgba(148, 163, 184, 0.08) 1px, transparent 1px),
        linear-gradient(90deg, rgba(148, 163, 184, 0.08) 1px, transparent 1px);
      background-size: 26px 26px;
    }
    body[data-pattern="glow"] {
      background:
        radial-gradient(circle at 15% 20%, color-mix(in srgb, var(--accent) 22%, transparent), transparent 42%),
        radial-gradient(circle at 85% 80%, rgba(56, 189, 248, 0.16), transparent 42%),
        var(--bg) !important;
    }
    /* Balon stilleri */
    body[data-bubble="pill"] .msg { border-radius: 22px; }
    body[data-bubble="sharp"] .msg { border-radius: 6px; }
    body[data-bubble="outline"] .msg.me {
      background: transparent !important;
      border: 1.5px solid var(--accent);
      color: var(--text);
    }
    body[data-bubble="outline"] .msg.other {
      background: transparent !important;
      border: 1.5px solid var(--border);
    }
    .msg .text { font-size: var(--chat-font-size) !important; }
    /* Optimize edilmis Glassmorphism (0 GPU kasmasi) */
    body[data-glass="on"] header,
    body[data-glass="on"] .composer,
    body[data-glass="on"] .drawer {
      backdrop-filter: blur(var(--blur-px));
      -webkit-backdrop-filter: blur(var(--blur-px));
    }
    /* Mesaj balonlarinda blur YOK -> sadece yari saydam renk + ince kenarlik */
    body[data-glass="on"] .msg.me:not(.emoji-only) {
      background: color-mix(in srgb, var(--accent) 62%, transparent);
      border: 1px solid color-mix(in srgb, var(--accent) 45%, transparent);
    }
    body[data-glass="on"] .msg.other:not(.emoji-only) {
      background: color-mix(in srgb, var(--other-bg) 72%, transparent);
      border: 1px solid var(--border);
    }
    body[data-glass="on"] .input-pill {
      background: color-mix(in srgb, var(--card) 78%, transparent);
    }
    .preset-grid { display: grid; grid-template-columns: repeat(3, 1fr); gap: 6px; }
    .preset-btn {
      padding: 8px 6px; border-radius: 10px; border: 1px solid var(--border);
      background: var(--bg); color: var(--text); font-size: 12px; font-weight: 600;
      cursor: pointer; text-align: center;
    }
    .preset-btn.active { border-color: var(--accent); color: var(--accent); background: color-mix(in srgb, var(--accent) 12%, var(--bg)); }
    .seg-row { display: flex; gap: 6px; }
    .seg-btn {
      flex: 1; padding: 7px 6px; border-radius: 10px; border: 1px solid var(--border);
      background: var(--bg); color: var(--muted); font-size: 12px; font-weight: 600; cursor: pointer;
    }
    .seg-btn.active { background: var(--accent); color: #022c22; border-color: var(--accent); }


    /* Zorunlu Guncelleme Ekrani */
    #updateOverlay {
      position: fixed; inset: 0; z-index: 9999;
      background: rgba(2, 6, 23, 0.88);
      backdrop-filter: blur(10px);
      -webkit-backdrop-filter: blur(10px);
      display: none; align-items: center; justify-content: center;
      padding: 20px;
    }
    .update-card {
      width: min(100%, 340px);
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 22px;
      padding: 26px 22px;
      text-align: center;
      display: flex; flex-direction: column; align-items: center; gap: 12px;
      box-shadow: 0 20px 50px rgba(0, 0, 0, 0.55);
    }
    .update-icon {
      width: 54px; height: 54px; border-radius: 16px;
      background: color-mix(in srgb, var(--accent) 18%, transparent);
      color: var(--accent);
      display: grid; place-items: center;
    }
    .update-card h3 { font-size: 19px; font-weight: 800; color: var(--text); }
    .update-card p { font-size: 13.5px; color: var(--muted); line-height: 1.45; }
    .update-ver {
      font-size: 12px; font-weight: 700; color: var(--accent);
      padding: 4px 10px; border-radius: 999px;
      background: color-mix(in srgb, var(--accent) 12%, var(--bg));
      border: 1px solid color-mix(in srgb, var(--accent) 30%, transparent);
    }
    #updateReloadBtn {
      width: 100%; margin-top: 6px; padding: 12px 16px;
      border: none; border-radius: 14px;
      background: var(--accent); color: #022c22;
      font-size: 14.5px; font-weight: 800; cursor: pointer;
    }
    #updateReloadBtn:active { transform: scale(0.98); }


    #exitToast {
      position: fixed;
      left: 50%;
      bottom: calc(74px + env(safe-area-inset-bottom));
      transform: translateX(-50%) translateY(10px);
      background: rgba(15, 23, 42, 0.92);
      color: #f8fafc;
      border: 1px solid var(--border);
      padding: 8px 16px;
      border-radius: 999px;
      font-size: 13px;
      font-weight: 600;
      opacity: 0;
      pointer-events: none;
      transition: opacity 0.2s, transform 0.2s;
      z-index: 9000;
      white-space: nowrap;
      box-shadow: 0 8px 24px rgba(0,0,0,0.35);
    }
    #exitToast.show {
      opacity: 1;
      transform: translateX(-50%) translateY(0);
    }

    #lightbox {
      position: fixed; inset: 0; background: rgba(0,0,0,0.92);
      display: none; align-items: center; justify-content: center; padding: 16px; z-index: 40; cursor: zoom-out;
    }
    #lightbox img { max-width: 96vw; max-height: 92vh; border-radius: 12px; }
  </style>
</head>
<body>
  <header>
    <div class="peer">
      <div class="avatar" id="peerAvatar">A<span class="dot-online" id="onlineDot"></span></div>
      <div class="peer-info">
        <div class="peer-name" id="peerName">Arkadaşım</div>
        <div class="peer-status" id="peerStatus">Bağlanıyor...</div>
      </div>
    </div>
    <div class="h-actions">
      <button class="h-btn" id="muteQuickBtn" title="Sessize al" aria-label="Sessize al"></button>
      <button class="h-btn" id="settingsBtn" title="Ayarlar" aria-label="Ayarlar"><svg class="ico" viewBox="0 0 24 24"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 0 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 0 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 0 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 0 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"/></svg></button>
    </div>
  </header>

  <main id="chat"></main>

  <div id="replyBanner">
    <span id="replyText"></span>
    <button id="cancelReplyBtn" type="button" aria-label="İptal"><svg class="ico-sm" viewBox="0 0 24 24"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg></button>
  </div>

  <div class="composer">
    <input type="file" id="fileInput" hidden accept="image/*,video/*,.pdf,.doc,.docx,.txt,.zip" />
    <div class="input-pill">
      <button class="c-btn" id="attachBtn" type="button" title="Medya / dosya gönder" aria-label="Dosya ekle"><svg class="ico" viewBox="0 0 24 24"><path d="m21.44 11.05-9.19 9.19a6 6 0 0 1-8.49-8.49l8.57-8.57A4 4 0 1 1 18 8.84l-8.59 8.57a2 2 0 0 1-2.83-2.83l8.49-8.48"/></svg></button>
      <textarea
        id="msgInput"
        rows="1"
        name="chat_msg_no_autofill"
        placeholder="Mesaj yaz..."
        autocomplete="off"
        autocorrect="off"
        autocapitalize="sentences"
        spellcheck="false"
        inputmode="text"
        enterkeyhint="send"
        aria-autocomplete="none"
        data-lpignore="true"
        data-1p-ignore="true"
        data-form-type="other"
      ></textarea>
      <button class="c-btn" id="micBtn" type="button" title="Sesli mesaj" aria-label="Sesli mesaj"><svg class="ico" viewBox="0 0 24 24"><path d="M12 2a3 3 0 0 0-3 3v7a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3Z"/><path d="M19 10v2a7 7 0 0 1-14 0v-2"/><line x1="12" y1="19" x2="12" y2="22"/></svg></button>
    </div>
    <button id="sendBtn" type="button" title="Gönder" aria-label="Gönder"><svg class="ico" viewBox="0 0 24 24" style="margin-left:2px"><line x1="22" y1="2" x2="11" y2="13"/><polygon points="22 2 15 22 11 13 2 9 22 2"/></svg></button>
  </div>

  <!-- Ayarlar Cekmecesi -->
  <div class="drawer-bg" id="drawerBg">
    <div class="drawer">
      <div class="drawer-head">
        <h2>Ayarlar</h2>
        <button class="h-btn" id="closeSettingsBtn" aria-label="Kapat"><svg class="ico" viewBox="0 0 24 24"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg></button>
      </div>

      <div class="sec">
        <div class="sec-title">
          <svg class="ico-sm" viewBox="0 0 24 24"><path d="M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2"/><circle cx="12" cy="7" r="4"/></svg>
          <span>Profil & Güvenlik</span>
        </div>
        <input type="text" id="setDisplayName" placeholder="Görünen adın" maxlength="30" />
        <input type="text" id="setStatusNote" placeholder="Durum notun" maxlength="60" />
        <button class="btn-sm primary" id="saveProfileBtn" type="button">Profili Kaydet</button>
        <div style="height:1px;background:var(--border);margin:2px 0;"></div>
        <input type="password" id="setNewPw" placeholder="Yeni şifre (en az 4 karakter)" />
        <button class="btn-sm" id="savePwBtn" type="button">Şifreyi Güncelle</button>
      </div>

      <div class="sec">
        <div class="sec-title">
          <svg class="ico-sm" viewBox="0 0 24 24"><rect x="3" y="11" width="18" height="11" rx="2" ry="2"/><path d="M7 11V7a5 5 0 0 1 10 0v4"/></svg>
          <span>Gizlilik</span>
        </div>
        <label class="row">
          <div><div>Çevrimiçi / Son görülme</div><div class="row-desc">Aktifliğini karşı tarafa göster</div></div>
          <span class="switch"><input type="checkbox" id="optShowOnline" /><span class="slider"></span></span>
        </label>
        <label class="row">
          <div><div>Okundu bilgisi</div><div class="row-desc">Mavi çift tık gönder</div></div>
          <span class="switch"><input type="checkbox" id="optShowRead" /><span class="slider"></span></span>
        </label>
        <label class="row">
          <div><div>Yazıyor / Ses kaydediyor</div><div class="row-desc">Canlı durum göstergesi</div></div>
          <span class="switch"><input type="checkbox" id="optShowTyping" /><span class="slider"></span></span>
        </label>
      </div>

      <div class="sec">
        <div class="sec-title">
          <svg class="ico-sm" viewBox="0 0 24 24"><path d="M6 8a6 6 0 0 1 12 0c0 7 3 9 3 9H3s3-2 3-9"/><path d="M10.3 21a1.94 1.94 0 0 0 3.4 0"/></svg>
          <span>Bildirimler</span>
        </div>
        <select id="optMute">
          <option value="0">Bildirimler açık</option>
          <option value="3600">1 saat sessize al</option>
          <option value="28800">8 saat sessize al</option>
          <option value="999999999">Her zaman sessiz</option>
        </select>
        <label class="row">
          <div><div>Uygulama içi ses</div><div class="row-desc">Mesaj gelince kısa ses çal</div></div>
          <span class="switch"><input type="checkbox" id="optSound" /><span class="slider"></span></span>
        </label>
        <label class="row">
          <div><div>Bildirim önizlemesi</div><div class="row-desc">Mesaj içeriğini kilit ekranında göster</div></div>
          <span class="switch"><input type="checkbox" id="optPreview" /><span class="slider"></span></span>
        </label>
        <button class="btn-sm" id="reqNotifBtn" type="button">Tarayıcı Bildirim İznini Aç</button>
      </div>

      <div class="sec">
        <div class="sec-title">
          <svg class="ico-sm" viewBox="0 0 24 24"><circle cx="12" cy="12" r="5"/><path d="M12 1v2M12 21v2M4.22 4.22l1.42 1.42M18.36 18.36l1.42 1.42M1 12h2M21 12h2M4.22 19.78l1.42-1.42M18.36 5.64l1.42-1.42"/></svg>
          <span>Görünüm & Tema</span>
        </div>
        <div style="font-size:12px;color:var(--muted);">Tema Önayarı</div>
        <div class="preset-grid" id="presetGrid">
          <button type="button" class="preset-btn" data-p="dark">Koyu</button>
          <button type="button" class="preset-btn" data-p="midnight">Gece</button>
          <button type="button" class="preset-btn" data-p="emerald">Zümrüt</button>
          <button type="button" class="preset-btn" data-p="nebula">Nebula</button>
          <button type="button" class="preset-btn" data-p="rose">Gül</button>
          <button type="button" class="preset-btn" data-p="light">Açık</button>
        </div>
        <div style="font-size:12px;color:var(--muted);margin-top:4px;">Arka Plan Deseni</div>
        <div class="seg-row" id="patternRow">
          <button type="button" class="seg-btn" data-pat="none">Düz</button>
          <button type="button" class="seg-btn" data-pat="dots">Nokta</button>
          <button type="button" class="seg-btn" data-pat="grid">Kare</button>
          <button type="button" class="seg-btn" data-pat="glow">Işık</button>
        </div>
        <div style="font-size:12px;color:var(--muted);margin-top:4px;">Mesaj Balonu Stili</div>
        <div class="seg-row" id="bubbleRow">
          <button type="button" class="seg-btn" data-bub="classic">Klasik</button>
          <button type="button" class="seg-btn" data-bub="pill">Yuvarlak</button>
          <button type="button" class="seg-btn" data-bub="sharp">Keskin</button>
          <button type="button" class="seg-btn" data-bub="outline">Çizgi</button>
        </div>
        <div class="row" style="cursor:default;">
          <div><div>Saydamlık (Buzlu Cam)</div><div class="row-desc">0 = performans modu</div></div>
          <input type="range" id="optBlur" min="0" max="12" step="2" value="0" style="width:120px;accent-color:var(--accent);" />
        </div>
        <div style="font-size:12px;color:var(--muted);">Yazı Boyutu</div>
        <div class="seg-row" id="fontRow">
          <button type="button" class="seg-btn" data-fs="13.5px">Küçük</button>
          <button type="button" class="seg-btn" data-fs="15px">Normal</button>
          <button type="button" class="seg-btn" data-fs="16.5px">Büyük</button>
        </div>
        <div class="row" style="cursor:default;">
          <span>Vurgu rengi</span>
          <div class="colors" id="accentSwatches">
            <div class="swatch" data-c="#10b981" style="background:#10b981"></div>
            <div class="swatch" data-c="#38bdf8" style="background:#38bdf8"></div>
            <div class="swatch" data-c="#a855f7" style="background:#a855f7"></div>
            <div class="swatch" data-c="#f43f5e" style="background:#f43f5e"></div>
            <div class="swatch" data-c="#f59e0b" style="background:#f59e0b"></div>
            <div class="swatch" data-c="#06b6d4" style="background:#06b6d4"></div>
          </div>
        </div>
        <input type="checkbox" id="optLight" hidden />
      </div>

      <div class="sec">
        <div class="sec-title">
          <svg class="ico-sm" viewBox="0 0 24 24"><path d="M12 20h9"/><path d="M16.5 3.5a2.121 2.121 0 0 1 3 3L7 19l-4 1 1-4L16.5 3.5z"/></svg>
          <span>Mesaj Düzenleme</span>
        </div>
        <div style="font-size:12px;color:var(--muted);">Düzenleme Hareketi</div>
        <div class="seg-row" id="editTriggerRow">
          <button type="button" class="seg-btn" data-et="button">Buton</button>
          <button type="button" class="seg-btn" data-et="dbltap">Çift Tık</button>
          <button type="button" class="seg-btn" data-et="longpress">Uzun Bas</button>
          <button type="button" class="seg-btn" data-et="swipeleft">Sola Çek</button>
        </div>
        <label class="row">
          <div><div>"düzenlendi" etiketi</div><div class="row-desc">Düzenlenen mesajların yanında göster</div></div>
          <span class="switch"><input type="checkbox" id="optShowEdited" /><span class="slider"></span></span>
        </label>
      </div>

      {% if me == "ben" %}
      <div class="sec">
        <div class="sec-title">
          <svg class="ico-sm" viewBox="0 0 24 24"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/></svg>
          <span>Bağlantı & IP Kayıtları</span>
        </div>
        <button class="btn-sm" id="loadIpLogsBtn" type="button">IP Kayıtlarını Yenile</button>
        <div id="ipLogsBox" style="max-height:210px;overflow-y:auto;font-size:12px;display:flex;flex-direction:column;gap:7px;color:var(--muted);"></div>
      </div>
      {% endif %}

      <div class="sec">
        <div class="sec-title">
          <svg class="ico-sm" viewBox="0 0 24 24"><ellipse cx="12" cy="5" rx="9" ry="3"/><path d="M21 12c0 1.66-4 3-9 3s-9-1.34-9-3"/><path d="M3 5v14c0 1.66 4 3 9 3s9-1.34 9-3V5"/></svg>
          <span>Veri & Oturum</span>
        </div>
        <button class="btn-sm" id="exportBtn" type="button">Sohbeti İndir (JSON)</button>
        <button class="btn-sm danger" id="clearChatBtn" type="button">Tüm Geçmişi Sil</button>
        <a href="/logout" class="btn-sm" style="text-decoration:none;">Çıkış Yap</a>
      </div>
    </div>
  </div>

  <!-- Medya & Dosyalar Paneli -->
  <div class="drawer-bg" id="mediaDrawerBg">
    <div class="drawer">
      <div class="drawer-head">
        <h2>Medya & Dosyalar</h2>
        <button class="h-btn" id="closeMediaBtn" type="button" aria-label="Kapat"><svg class="ico" viewBox="0 0 24 24"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg></button>
      </div>
      <div class="media-tabs">
        <button class="media-tab active" data-tab="visual" type="button">Görseller</button>
        <button class="media-tab" data-tab="audio" type="button">Sesler</button>
        <button class="media-tab" data-tab="file" type="button">Dosyalar</button>
      </div>
      <div id="mediaContent" style="font-size:13px;color:var(--muted);">Yükleniyor...</div>
    </div>
  </div>

  <div id="updateOverlay" role="alertdialog" aria-modal="true">
    <div class="update-card">
      <div class="update-icon">
        <svg class="ico" style="width:28px;height:28px" viewBox="0 0 24 24"><path d="M21 12a9 9 0 0 0-9-9 9.75 9.75 0 0 0-6.74 2.74L3 8"/><path d="M3 3v5h5"/><path d="M3 12a9 9 0 0 0 9 9 9.75 9.75 0 0 0 6.74-2.74L21 16"/><path d="M16 16h5v5"/></svg>
      </div>
      <h3>Yeni sürüm mevcut</h3>
      <p>Sohbetin sorunsuz ve güncel çalışması için uygulamayı yeniden başlatıp güncellemelisin.</p>
      <div class="update-ver" id="updateVerText">Yeni sürüm hazır</div>
      <button id="updateReloadBtn" type="button">Yeniden Başlat ve Güncelle</button>
    </div>
  </div>

  <div id="exitToast">Çıkmak için tekrar geri basın</div>
  <div id="lightbox"><img id="lightboxImg" src="" alt="" /></div>

  <script>
    const ME = {{ me | tojson }};
    const chat = document.getElementById("chat");
    const msgInput = document.getElementById("msgInput");
    const sendBtn = document.getElementById("sendBtn");
    const fileInput = document.getElementById("fileInput");
    const attachBtn = document.getElementById("attachBtn");
    const micBtn = document.getElementById("micBtn");
    const peerNameEl = document.getElementById("peerName");
    const peerAvatarEl = document.getElementById("peerAvatar");
    const peerStatusEl = document.getElementById("peerStatus");
    const onlineDot = document.getElementById("onlineDot");
    const muteQuickBtn = document.getElementById("muteQuickBtn");
    const replyBanner = document.getElementById("replyBanner");
    const replyText = document.getElementById("replyText");
    const cancelReplyBtn = document.getElementById("cancelReplyBtn");
    const lightbox = document.getElementById("lightbox");
    const lightboxImg = document.getElementById("lightboxImg");

    const seenIds = new Set();
    const msgMap = new Map();
    const EMOJI_STRIP_RE = /[\p{Extended_Pictographic}\p{Emoji_Component}\u200d\ufe0f]/gu;
    const GRAPHEME_SEG = (typeof Intl !== "undefined" && Intl.Segmenter)
      ? new Intl.Segmenter("tr", { granularity: "grapheme" })
      : null;
    let settings = {};
    let replyToId = null;
    let editingMsgId = null;
    let lastTapTime = 0;
    let lastTapId = null;
    let longPressTimer = null;
    let peerState = { display_name: "Arkadaşım", online: false, last_seen_text: "", typing: null };
    let lastTypingEmit = 0;

    // Ses kaydi degiskenleri (Android + iOS uyumlu)
    let mediaRecorder = null;
    let audioChunks = [];
    let isRecording = false;
    let recMime = "";

    const socket = io();

    if ("serviceWorker" in navigator) {
      navigator.serviceWorker.register("/sw.js").catch(() => {});
    }

    // Klavye acilinca ust bar (header) ekranda sabit kalsin ve mesajlari yukari supursun
    let lastViewportH = window.visualViewport ? window.visualViewport.height : window.innerHeight;
    function syncViewport() {
      const newH = window.visualViewport ? window.visualViewport.height : window.innerHeight;
      const offsetTop = window.visualViewport ? window.visualViewport.offsetTop : 0;
      const delta = lastViewportH - newH;

      document.body.style.height = newH + "px";
      document.body.style.top = offsetTop + "px";

      // Klavye acildi (delta > 0) -> mesajlari yukari it, klavye oncesi en alttaki mesaj yerinde kalsin
      if (delta > 0) {
        const prevBehavior = chat.style.scrollBehavior;
        chat.style.scrollBehavior = "auto";
        chat.scrollTop += delta;
        chat.style.scrollBehavior = prevBehavior;
      }
      lastViewportH = newH;
      window.scrollTo(0, 0);
    }
    if (window.visualViewport) {
      window.visualViewport.addEventListener("resize", syncViewport);
      window.visualViewport.addEventListener("scroll", syncViewport);
    }
    window.addEventListener("resize", syncViewport);
    window.addEventListener("orientationchange", () => setTimeout(syncViewport, 200));
    syncViewport();

    function applyTheme() {
      const preset = settings.preset || (settings.theme === "light" ? "light" : "dark");
      document.body.classList.toggle("light", preset === "light");
      document.body.dataset.preset = preset;
      const pattern = settings.pattern || "none";
      document.body.dataset.pattern = pattern;
      const bubble = settings.bubble || "classic";
      document.body.dataset.bubble = bubble;
      const blur = Number(settings.blur || 0);
      document.documentElement.style.setProperty("--blur-px", blur + "px");
      document.body.dataset.glass = blur > 0 ? "on" : "off";
      const fs = settings.font_size || "15px";
      document.documentElement.style.setProperty("--chat-font-size", fs);
      const acc = settings.accent || "#10b981";
      document.documentElement.style.setProperty("--accent", acc);
      document.querySelectorAll(".swatch").forEach(s => s.classList.toggle("active", s.dataset.c === acc));
      document.querySelectorAll("#presetGrid .preset-btn").forEach(b => b.classList.toggle("active", b.dataset.p === preset));
      document.querySelectorAll("#patternRow .seg-btn").forEach(b => b.classList.toggle("active", b.dataset.pat === pattern));
      document.querySelectorAll("#bubbleRow .seg-btn").forEach(b => b.classList.toggle("active", b.dataset.bub === bubble));
      document.querySelectorAll("#fontRow .seg-btn").forEach(b => b.classList.toggle("active", b.dataset.fs === fs));
      const et = settings.edit_trigger || "longpress";
      document.querySelectorAll("#editTriggerRow .seg-btn").forEach(b => b.classList.toggle("active", b.dataset.et === et));
      const seEl = document.getElementById("optShowEdited");
      if (seEl) seEl.checked = settings.show_edited !== false;
      const blurEl = document.getElementById("optBlur");
      if (blurEl) blurEl.value = String(blur);
      const isMuted = (settings.mute_until || 0) > Date.now() / 1000;
      muteQuickBtn.innerHTML = isMuted
        ? '<svg class="ico" viewBox="0 0 24 24"><path d="M8.7 3A6 6 0 0 1 18 8a21.3 21.3 0 0 0 .6 5"/><path d="M17 17H3s3-2 3-9a4.67 4.67 0 0 1 .3-1.7"/><path d="M10.3 21a1.94 1.94 0 0 0 3.4 0"/><line x1="2" y1="2" x2="22" y2="22"/></svg>'
        : '<svg class="ico" viewBox="0 0 24 24"><path d="M6 8a6 6 0 0 1 12 0c0 7 3 9 3 9H3s3-2 3-9"/><path d="M10.3 21a1.94 1.94 0 0 0 3.4 0"/></svg>';
    }

    function playPing() {
      if (!settings.sound) return;
      if ((settings.mute_until || 0) > Date.now() / 1000) return;
      try {
        const ctx = new (window.AudioContext || window.webkitAudioContext)();
        const o = ctx.createOscillator();
        const g = ctx.createGain();
        o.type = "sine"; o.frequency.value = 660;
        g.gain.setValueAtTime(0.08, ctx.currentTime);
        g.gain.exponentialRampToValueAtTime(0.0001, ctx.currentTime + 0.18);
        o.connect(g); g.connect(ctx.destination);
        o.start(); o.stop(ctx.currentTime + 0.18);
      } catch (e) {}
    }

    function showNotification(m) {
      if ((settings.mute_until || 0) > Date.now() / 1000) return;
      if (!document.hidden) return;
      if ("Notification" in window && Notification.permission === "granted") {
        const body = settings.notif_preview ? (m.text || "Medya gönderdi") : "Yeni mesaj";
        new Notification(peerState.display_name || "İkimiz", { body });
      }
    }

    function updatePeerHeader() {
      peerNameEl.textContent = peerState.display_name || "Arkadaşım";
      const firstChar = (peerState.display_name || "A").charAt(0).toUpperCase();
      peerAvatarEl.firstChild.nodeValue = firstChar;
      if (peerState.typing === "typing") {
        peerStatusEl.textContent = "yazıyor...";
        peerStatusEl.classList.add("active");
        onlineDot.style.display = "block";
      } else if (peerState.typing === "recording") {
        peerStatusEl.textContent = "ses kaydediyor...";
        peerStatusEl.classList.add("active");
        onlineDot.style.display = "block";
      } else if (peerState.online) {
        peerStatusEl.textContent = "Çevrimiçi";
        peerStatusEl.classList.add("active");
        onlineDot.style.display = "block";
      } else {
        peerStatusEl.textContent = peerState.last_seen_text || "";
        peerStatusEl.classList.remove("active");
        onlineDot.style.display = "none";
      }
    }

    function renderMessage(m, prepend = false, insertBeforeEl = null) {
      msgMap.set(m.id, m);
      let div = document.getElementById("msg-" + m.id);
      if (!div) {
        if (seenIds.has(m.id)) return;
        seenIds.add(m.id);
        div = document.createElement("div");
        div.id = "msg-" + m.id;
        if (prepend && insertBeforeEl) chat.insertBefore(div, insertBeforeEl);
        else if (prepend) chat.insertBefore(div, chat.firstChild);
        else chat.appendChild(div);
      }
      const isMe = m.sender === ME;
      div.className = "msg " + (isMe ? "me" : "other");
      div.dataset.sender = m.sender;
      div.innerHTML = "";

      if (m.deleted) {
        const d = document.createElement("div");
        d.className = "deleted";
        d.textContent = "Bu mesaj silindi";
        div.appendChild(d);
        return;
      }

      // Alinti
      if (m.reply_to && msgMap.has(m.reply_to)) {
        const orig = msgMap.get(m.reply_to);
        const rb = document.createElement("div");
        rb.className = "reply-box";
        rb.textContent = orig.deleted ? "Silinmiş mesaj" : (orig.text || orig.media_name || "Medya");
        div.appendChild(rb);
      }

      // Medya
      if (m.msg_type === "image" && m.media_url) {
        const img = document.createElement("img");
        img.src = m.media_url; img.className = "media"; img.loading = "lazy";
        img.onclick = () => { lightboxImg.src = m.media_url; lightbox.style.display = "flex"; };
        div.appendChild(img);
      } else if (m.msg_type === "video" && m.media_url) {
        const v = document.createElement("video");
        v.src = m.media_url; v.className = "media"; v.controls = true; v.playsInline = true;
        div.appendChild(v);
      } else if (m.msg_type === "audio" && m.media_url) {
        const aw = document.createElement("div");
        aw.className = "audio-wrap";
        const a = document.createElement("audio");
        a.src = m.media_url; a.controls = true; a.preload = "metadata";
        const sb = document.createElement("button");
        sb.className = "speed-btn"; sb.textContent = "1x";
        const speeds = [1, 1.5, 2];
        let si = 0;
        sb.onclick = () => { si = (si + 1) % speeds.length; a.playbackRate = speeds[si]; sb.textContent = speeds[si] + "x"; };
        aw.appendChild(a); aw.appendChild(sb);
        div.appendChild(aw);
      } else if (m.msg_type === "file" && m.media_url) {
        const fl = document.createElement("a");
        fl.href = m.media_url; fl.target = "_blank"; fl.className = "file-link";
        fl.innerHTML = '<svg class="ico-xs" viewBox="0 0 24 24"><path d="M14.5 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7.5L14.5 2z"/><polyline points="14 2 14 8 20 8"/></svg> ' + (m.media_name || "Dosya");
        div.appendChild(fl);
      }

      if (m.text) {
        const isOnlyEmoji = !m.media_url && !m.reply_to && (() => {
          const stripped = m.text.replace(/\s+/g, "");
          if (!stripped) return false;
          try {
            return stripped.replace(EMOJI_STRIP_RE, "").length === 0;
          } catch (e) {
            return false;
          }
        })();
        if (isOnlyEmoji) {
          const compact = m.text.replace(/\s+/g, "");
          const count = GRAPHEME_SEG ? Array.from(GRAPHEME_SEG.segment(compact)).length : Array.from(compact).length;
          div.classList.add("emoji-only");
          if (count === 1) div.classList.add("ec-1");
          else if (count === 2) div.classList.add("ec-2");
          else if (count === 3) div.classList.add("ec-3");
          else if (count <= 6) div.classList.add("ec-4");
          else div.classList.add("ec-many");
        }
        const t = document.createElement("div");
        t.className = "text";
        t.textContent = m.text;
        div.appendChild(t);
      }

      // Tepkiler
      const reacts = m.reactions || {};
      const rVals = Object.values(reacts);
      if (rVals.length) {
        const rdiv = document.createElement("div");
        rdiv.className = "reactions";
        const counts = {};
        rVals.forEach(e => counts[e] = (counts[e] || 0) + 1);
        Object.entries(counts).forEach(([em, c]) => {
          const pill = document.createElement("span");
          pill.className = "react-pill";
          pill.textContent = c > 1 ? `${em} ${c}` : em;
          rdiv.appendChild(pill);
        });
        div.appendChild(rdiv);
      }

      // Saat + tik
      const mr = document.createElement("div");
      mr.className = "meta-row";
      if (m.edited && settings.show_edited !== false) {
        const ed = document.createElement("span");
        ed.className = "edited-tag";
        ed.textContent = "düzenlendi";
        mr.appendChild(ed);
      }
      const ts = document.createElement("span");
      ts.textContent = m.created_at;
      mr.appendChild(ts);
      if (isMe) {
        const tk = document.createElement("span");
        tk.className = "tick" + (m.read_by_other ? " read" : "");
        tk.textContent = m.read_by_other ? "✓✓" : "✓";
        mr.appendChild(tk);
      }
      div.appendChild(mr);

      // Hizli aksiyonlar
      const acts = document.createElement("div");
      acts.className = "msg-actions";
      ["❤️", "😂", "👍"].forEach(em => {
        const b = document.createElement("button");
        b.textContent = em;
        b.onclick = (e) => { e.stopPropagation(); socket.emit("react", { id: m.id, emoji: em }); div.classList.remove("selected"); };
        acts.appendChild(b);
      });
      const rb = document.createElement("button");
      rb.innerHTML = '<svg class="ico-sm" viewBox="0 0 24 24"><polyline points="9 17 4 12 9 7"/><path d="M20 18v-2a4 4 0 0 0-4-4H4"/></svg>';
      rb.onclick = (e) => {
        e.stopPropagation();
        replyToId = m.id;
        replyText.textContent = "Yanıtla: " + (m.text || m.media_name || "Medya").slice(0, 40);
        replyBanner.style.display = "flex";
        div.classList.remove("selected");
        msgInput.focus();
      };
      acts.appendChild(rb);
      if (m.text && !m.deleted) {
        const cb = document.createElement("button");
        cb.title = "Kopyala";
        cb.innerHTML = '<svg class="ico-sm" viewBox="0 0 24 24"><rect x="9" y="9" width="13" height="13" rx="2" ry="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>';
        cb.onclick = async (e) => {
          e.stopPropagation();
          try {
            if (navigator.clipboard && navigator.clipboard.writeText) {
              await navigator.clipboard.writeText(m.text);
            } else {
              const ta = document.createElement("textarea");
              ta.value = m.text;
              ta.style.position = "fixed";
              ta.style.opacity = "0";
              document.body.appendChild(ta);
              ta.select();
              document.execCommand("copy");
              ta.remove();
            }
            if (navigator.vibrate) navigator.vibrate(12);
          } catch (err) {}
          div.classList.remove("selected");
        };
        acts.appendChild(cb);
      }

      if (isMe && !m.deleted) {
        const eb = document.createElement("button");
        eb.title = "Düzenle";
        eb.innerHTML = '<svg class="ico-sm" viewBox="0 0 24 24"><path d="M12 20h9"/><path d="M16.5 3.5a2.121 2.121 0 0 1 3 3L7 19l-4 1 1-4L16.5 3.5z"/></svg>';
        eb.onclick = (e) => { e.stopPropagation(); startEdit(m); };
        acts.appendChild(eb);
      }
      if (isMe) {
        const db = document.createElement("button");
        db.innerHTML = '<svg class="ico-sm" viewBox="0 0 24 24"><path d="M3 6h18"/><path d="M19 6v14c0 1-1 2-2 2H7c-1 0-2-1-2-2V6"/><path d="M8 6V4c0-1 1-2 2-2h4c1 0 2 1 2 2v2"/></svg>';
        db.onclick = (e) => {
          e.stopPropagation();
          if (confirm("Mesajı herkesten sil?")) socket.emit("delete_msg", { id: m.id });
        };
        acts.appendChild(db);
      }
      div.appendChild(acts);
      const swipeInd = document.createElement("span");
      swipeInd.className = "swipe-reply-ind";
      swipeInd.innerHTML = '<svg class="ico" viewBox="0 0 24 24"><polyline points="9 17 4 12 9 7"/><path d="M20 18v-2a4 4 0 0 0-4-4H4"/></svg>';
      div.appendChild(swipeInd);

      let swStartX = 0, swStartY = 0, swDx = 0, swActive = false, swLocked = false;
      const SWIPE_THRESHOLD = 55;
      const MAX_SWIPE = 76;

      if (!div.dataset.listenersBound) {
      div.dataset.listenersBound = "1";
      div.addEventListener("touchstart", (e) => {
        if (m.deleted || !e.touches || !e.touches[0]) return;
        swStartX = e.touches[0].clientX;
        swStartY = e.touches[0].clientY;
        swDx = 0;
        swActive = true;
        swLocked = false;
        div.classList.remove("swipe-anim");
        div.classList.add("swiping");
      }, { passive: true });

      div.addEventListener("touchmove", (e) => {
        if (!swActive || !e.touches || !e.touches[0]) return;
        const dx = e.touches[0].clientX - swStartX;
        const dy = e.touches[0].clientY - swStartY;
        if (!swLocked) {
          if (Math.abs(dy) > 10 && Math.abs(dy) > Math.abs(dx)) {
            swActive = false;
            return;
          }
          if (Math.abs(dx) > 8) swLocked = true;
        }
        if (swLocked && dx > 0) {
          swDx = Math.min(dx * 0.85, MAX_SWIPE);
          div.style.transform = `translateX(${swDx}px)`;
          const ratio = Math.min(swDx / SWIPE_THRESHOLD, 1);
          swipeInd.style.opacity = String(ratio);
          swipeInd.style.transform = `translateY(-50%) scale(${0.6 + ratio * 0.5})`;
          div.classList.toggle("swipe-ready", swDx >= SWIPE_THRESHOLD);
        } else if (swLocked && dx < 0 && isMe && (settings.edit_trigger || "longpress") === "swipeleft") {
          swDx = Math.max(dx * 0.85, -MAX_SWIPE);
          div.style.transform = `translateX(${swDx}px)`;
        }
      }, { passive: true });

      const finishSwipe = () => {
        if (!swActive) return;
        swActive = false;
        div.classList.add("swipe-anim");
        div.style.transform = "translateX(0px)";
        swipeInd.style.opacity = "0";
        div.classList.remove("swipe-ready", "swiping");
        if (swDx >= SWIPE_THRESHOLD && !m.deleted) {
          replyToId = m.id;
          replyText.textContent = "Yanıtla: " + (m.text || m.media_name || "Medya").slice(0, 40);
          replyBanner.style.display = "flex";
          if (navigator.vibrate) navigator.vibrate(15);
          msgInput.focus();
        } else if (swDx <= -SWIPE_THRESHOLD && isMe && !m.deleted && (settings.edit_trigger || "longpress") === "swipeleft") {
          startEdit(m);
        }
        swDx = 0;
        swLocked = false;
      };
      div.addEventListener("touchstart", () => {
        if (!isMe || m.deleted) return;
        const trig = settings.edit_trigger || "longpress";
        if (trig === "longpress") {
          clearTimeout(longPressTimer);
          longPressTimer = setTimeout(() => {
            div.dataset.justLongPressed = "1";
            startEdit(m);
          }, 450);
        }
      }, { passive: true });
      div.addEventListener("touchmove", () => { clearTimeout(longPressTimer); }, { passive: true });
      div.addEventListener("touchend", (e) => {
        clearTimeout(longPressTimer);
        if (div.dataset.justLongPressed === "1") {
          // Tarayicinin mesaja focus kaydirip klavyeyi kapatip acmasini kesin engelle
          if (e.cancelable) e.preventDefault();
        }
        finishSwipe();
      }, { passive: false });
      div.addEventListener("touchcancel", () => {
        clearTimeout(longPressTimer);
        finishSwipe();
      }, { passive: true });
      div.addEventListener("dblclick", (e) => {
        if (!isMe || m.deleted) return;
        if ((settings.edit_trigger || "longpress") === "dbltap") {
          e.stopPropagation();
          startEdit(m);
        }
      });

      div.onclick = () => {
        if (div.dataset.justLongPressed === "1") {
          div.dataset.justLongPressed = "0";
          return;
        }
        document.querySelectorAll(".msg.selected").forEach(el => { if (el !== div) el.classList.remove("selected"); });
        div.classList.toggle("selected");
      };
      }
    }

    function updateGrouping() {
      const msgs = Array.from(chat.querySelectorAll(".msg"));
      for (let i = 0; i < msgs.length; i++) {
        const cur = msgs[i];
        const prev = i > 0 ? msgs[i - 1] : null;
        const next = i < msgs.length - 1 ? msgs[i + 1] : null;
        const samePrev = prev && prev.dataset.sender === cur.dataset.sender;
        const sameNext = next && next.dataset.sender === cur.dataset.sender;
        cur.classList.remove("new-group", "grouped-start", "grouped-mid", "grouped-end");
        if (!samePrev) cur.classList.add("new-group");
        if (samePrev && sameNext) cur.classList.add("grouped-mid");
        else if (!samePrev && sameNext) cur.classList.add("grouped-start");
        else if (samePrev && !sameNext) cur.classList.add("grouped-end");
      }
    }

    function scrollToBottom(smoothFromAbove = false) {
      if (smoothFromAbove) {
        const target = chat.scrollHeight;
        const start = Math.max(0, target - 260);
        chat.style.scrollBehavior = "auto";
        chat.scrollTop = start;
        requestAnimationFrame(() => {
          requestAnimationFrame(() => {
            chat.style.scrollBehavior = "smooth";
            chat.scrollTop = chat.scrollHeight;
          });
        });
      } else {
        chat.scrollTop = chat.scrollHeight;
      }
    }

    async function loadInitial() {
      const res = await fetch("/api/bootstrap");
      if (!res.ok) return;
      const data = await res.json();
      settings = data.settings || {};
      applyTheme();
      peerState = Object.assign(peerState, data.peer || {});
      updatePeerHeader();
      document.getElementById("setDisplayName").value = data.me.display_name || "";
      document.getElementById("setStatusNote").value = data.me.status_note || "";
      document.getElementById("optShowOnline").checked = settings.show_online !== false;
      document.getElementById("optShowRead").checked = settings.show_read !== false;
      document.getElementById("optShowTyping").checked = settings.show_typing !== false;
      document.getElementById("optSound").checked = settings.sound !== false;
      document.getElementById("optPreview").checked = settings.notif_preview !== false;
      document.getElementById("optLight").checked = settings.theme === "light";

      chat.innerHTML = ""; seenIds.clear(); msgMap.clear();
      hasMoreOld = Boolean(data.has_more);
      ensureLoadMoreBtn();
      (data.messages || []).forEach(m => renderMessage(m, false));
      updateGrouping();
      scrollToBottom(true);
      socket.emit("mark_read");
    }

    let hasMoreOld = false;
    let loadingOld = false;
    function ensureLoadMoreBtn() {
      let btn = document.getElementById("loadMoreBtn");
      if (hasMoreOld) {
        if (!btn) {
          btn = document.createElement("button");
          btn.id = "loadMoreBtn";
          btn.type = "button";
          btn.className = "btn-sm";
          btn.style.alignSelf = "center";
          btn.style.margin = "4px 0 8px";
          btn.textContent = "Daha eski mesajları yükle";
          btn.onclick = loadOlderMessages;
          chat.insertBefore(btn, chat.firstChild);
        }
      } else if (btn) {
        btn.remove();
      }
    }

    async function loadOlderMessages() {
      if (loadingOld || !hasMoreOld) return;
      const firstMsgEl = chat.querySelector(".msg");
      if (!firstMsgEl) return;
      const oldestId = Number(firstMsgEl.id.replace("msg-", ""));
      if (!oldestId) return;
      loadingOld = true;
      const btn = document.getElementById("loadMoreBtn");
      if (btn) btn.textContent = "Yükleniyor...";
      const prevHeight = chat.scrollHeight;
      const prevTop = chat.scrollTop;
      try {
        const r = await fetch(`/api/messages?before_id=${oldestId}&limit=40`);
        if (!r.ok) return;
        const data = await r.json();
        const older = data.messages || [];
        hasMoreOld = Boolean(data.has_more);
        const anchor = chat.querySelector(".msg");
        for (const m of older) {
          renderMessage(m, true, anchor);
        }
        updateGrouping();
        ensureLoadMoreBtn();
        const prevBeh = chat.style.scrollBehavior;
        chat.style.scrollBehavior = "auto";
        chat.scrollTop = chat.scrollHeight - prevHeight + prevTop;
        requestAnimationFrame(() => {
          chat.style.scrollBehavior = prevBeh;
        });
      } finally {
        loadingOld = false;
        const b2 = document.getElementById("loadMoreBtn");
        if (b2) b2.textContent = "Daha eski mesajları yükle";
      }
    }

    chat.addEventListener("scroll", () => {
      if (chat.scrollTop < 60 && hasMoreOld && !loadingOld) {
        loadOlderMessages();
      }
    }, { passive: true });


    function startEdit(m) {
      if (!m || m.sender !== ME || m.deleted) return;
      editingMsgId = m.id;
      replyToId = null;
      replyText.textContent = "Düzenle: " + (m.text || "").slice(0, 40);
      replyBanner.style.display = "flex";
      msgInput.value = m.text || "";
      updateMicVisibility();
      if (navigator.vibrate) navigator.vibrate(12);
      if (document.activeElement !== msgInput) {
        msgInput.focus({ preventScroll: true });
      }
      msgInput.setSelectionRange(msgInput.value.length, msgInput.value.length);
    }

    function sendText() {
      const text = msgInput.value.trim();
      if (!text) return;
      msgInput.value = "";
      updateMicVisibility();
      socket.emit("typing", { mode: null });
      if (editingMsgId) {
        socket.emit("edit_msg", { id: editingMsgId, text });
        editingMsgId = null;
        replyBanner.style.display = "none";
      } else {
        socket.emit("send_message", {
          client_msg_id: (crypto.randomUUID ? crypto.randomUUID() : String(Date.now()) + Math.random()),
          text,
          msg_type: "text",
          reply_to: replyToId
        });
        replyToId = null; replyBanner.style.display = "none";
      }
    }

    sendBtn.addEventListener("mousedown", (e) => { e.preventDefault(); });
    sendBtn.addEventListener("touchstart", (e) => {
      e.preventDefault();
      sendText();
      msgInput.focus();
    }, { passive: false });
    sendBtn.onclick = () => {
      sendText();
      msgInput.focus();
    };
    msgInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        sendText();
        msgInput.focus();
      }
    });
    function autoResizeInput() {
      msgInput.style.height = "auto";
      msgInput.style.height = Math.min(msgInput.scrollHeight, 110) + "px";
    }
    function updateMicVisibility() {
      const hasText = msgInput.value.trim().length > 0;
      micBtn.classList.toggle("hidden", hasText && !isRecording);
      autoResizeInput();
    }
    msgInput.addEventListener("input", () => {
      updateMicVisibility();
      const now = Date.now();
      if (!msgInput.value.trim()) { socket.emit("typing", { mode: null }); return; }
      if (now - lastTypingEmit > 1200) {
        lastTypingEmit = now;
        socket.emit("typing", { mode: "typing" });
      }
    });
    cancelReplyBtn.onclick = () => { replyToId = null; editingMsgId = null; msgInput.value = ""; updateMicVisibility(); replyBanner.style.display = "none"; };
    lightbox.onclick = () => { lightbox.style.display = "none"; lightboxImg.src = ""; };

    // Dosya / Medya yukleme
    attachBtn.onclick = () => fileInput.click();
    fileInput.onchange = async () => {
      const f = fileInput.files && fileInput.files[0];
      if (!f) return;
      fileInput.value = "";
      await uploadAndSend(f, "");
    };

    async function uploadAndSend(file, forcedType) {
      const fd = new FormData();
      fd.append("file", file);
      if (forcedType) fd.append("forced_type", forcedType);
      const res = await fetch("/api/upload", { method: "POST", body: fd });
      const data = await res.json();
      if (!res.ok) { alert(data.error || "Yükleme hatası"); return; }
      socket.emit("send_message", {
        client_msg_id: (crypto.randomUUID ? crypto.randomUUID() : String(Date.now()) + Math.random()),
        text: "",
        msg_type: data.msg_type,
        media_url: data.url,
        media_name: data.name,
        reply_to: replyToId
      });
      replyToId = null; replyBanner.style.display = "none";
    }

    // Sesli mesaj (Android webm + iOS mp4 uyumlu)
    micBtn.onclick = async () => {
      if (isRecording) {
        isRecording = false;
        micBtn.classList.remove("recording");
        micBtn.innerHTML = '<svg class="ico" viewBox="0 0 24 24"><path d="M12 2a3 3 0 0 0-3 3v7a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3Z"/><path d="M19 10v2a7 7 0 0 1-14 0v-2"/><line x1="12" y1="19" x2="12" y2="22"/></svg>';
        socket.emit("typing", { mode: null });
        if (mediaRecorder && mediaRecorder.state !== "inactive") mediaRecorder.stop();
        return;
      }
      if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
        alert("Tarayıcı mikrofon izni vermiyor. HTTPS bağlantısında olduğundan emin ol.");
        return;
      }
      try {
        const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
        recMime = "";
        for (const t of ["audio/webm;codecs=opus", "audio/webm", "audio/mp4", "audio/ogg"]) {
          if (window.MediaRecorder && MediaRecorder.isTypeSupported(t)) { recMime = t; break; }
        }
        mediaRecorder = recMime ? new MediaRecorder(stream, { mimeType: recMime }) : new MediaRecorder(stream);
        audioChunks = [];
        mediaRecorder.ondataavailable = (e) => { if (e.data && e.data.size > 0) audioChunks.push(e.data); };
        mediaRecorder.onstop = async () => {
          stream.getTracks().forEach(t => t.stop());
          const ext = recMime.includes("mp4") ? "m4a" : (recMime.includes("ogg") ? "ogg" : "webm");
          const blob = new Blob(audioChunks, { type: recMime || "audio/webm" });
          const file = new File([blob], `ses_${Date.now()}.${ext}`, { type: blob.type });
          await uploadAndSend(file, "audio");
        };
        mediaRecorder.start();
        isRecording = true;
        micBtn.classList.add("recording");
        micBtn.innerHTML = '<svg class="ico" viewBox="0 0 24 24" style="fill:currentColor;stroke:none"><rect x="6" y="6" width="12" height="12" rx="2"/></svg>';
        socket.emit("typing", { mode: "recording" });
      } catch (e) {
        alert("Mikrofon açılamadı: " + e.message);
      }
    };

    // Socket olaylari
    socket.on("new_message", (m) => {
      const distBottom = chat.scrollHeight - chat.scrollTop - chat.clientHeight;
      const shouldStick = (m.sender === ME) || (distBottom < 140);
      renderMessage(m);
      updateGrouping();
      pruneOldDomMessages(80);
      if (shouldStick) scrollToBottom();
      if (m.sender !== ME) {
        playPing();
        showNotification(m);
        if (!document.hidden) socket.emit("mark_read");
      }
    });
    socket.on("message_updated", (m) => renderMessage(m));
    socket.on("messages_read", () => {
      msgMap.forEach((m) => {
        if (m.sender === ME && !m.read_by_other) {
          m.read_by_other = 1;
          renderMessage(m);
        }
      });
    });
    socket.on("peer_status", (p) => {
      peerState = Object.assign(peerState, p);
      updatePeerHeader();
    });
    socket.on("chat_cleared", () => {
      chat.innerHTML = ""; seenIds.clear(); msgMap.clear();
    });
    document.addEventListener("visibilitychange", () => {
      if (!document.hidden) socket.emit("mark_read");
    });

    // Ayarlar
    const drawerBg = document.getElementById("drawerBg");
    const settingsBtnEl = document.getElementById("settingsBtn");
    const closeSettingsBtnEl = document.getElementById("closeSettingsBtn");
    if (settingsBtnEl) settingsBtnEl.addEventListener("click", () => { drawerBg.style.display = "flex"; });
    if (closeSettingsBtnEl) closeSettingsBtnEl.addEventListener("click", () => { drawerBg.style.display = "none"; });
    drawerBg.onclick = (e) => { if (e.target === drawerBg) drawerBg.style.display = "none"; };

    async function saveSettings(patch) {
      settings = Object.assign({}, settings, patch);
      applyTheme();
      try {
        await fetch("/api/settings", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(settings)
        });
      } catch (e) { console.error("Ayar kaydedilemedi:", e); }
    }

    document.getElementById("saveProfileBtn").onclick = async () => {
      await fetch("/api/profile", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          display_name: document.getElementById("setDisplayName").value.trim(),
          status_note: document.getElementById("setStatusNote").value.trim()
        })
      });
      alert("Profil kaydedildi");
    };
    document.getElementById("savePwBtn").onclick = async () => {
      const pw = document.getElementById("setNewPw").value.trim();
      if (pw.length < 4) { alert("Şifre en az 4 karakter olmalı"); return; }
      const r = await fetch("/api/password", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ password: pw })
      });
      if (r.ok) { document.getElementById("setNewPw").value = ""; alert("Şifre güncellendi"); }
    };
    document.getElementById("optShowOnline").onchange = (e) => saveSettings({ show_online: e.target.checked });
    document.getElementById("optShowRead").onchange = (e) => saveSettings({ show_read: e.target.checked });
    document.getElementById("optShowTyping").onchange = (e) => saveSettings({ show_typing: e.target.checked });
    document.getElementById("optSound").onchange = (e) => saveSettings({ sound: e.target.checked });
    document.getElementById("optPreview").onchange = (e) => saveSettings({ notif_preview: e.target.checked });
    document.getElementById("optLight").onchange = (e) => saveSettings({ theme: e.target.checked ? "light" : "dark" });
    document.getElementById("optMute").onchange = (e) => {
      const sec = Number(e.target.value);
      saveSettings({ mute_until: sec > 0 ? Math.floor(Date.now() / 1000) + sec : 0 });
    };
    muteQuickBtn.onclick = () => {
      const isMuted = (settings.mute_until || 0) > Date.now() / 1000;
      saveSettings({ mute_until: isMuted ? 0 : Math.floor(Date.now() / 1000) + 999999999 });
    };
    document.querySelectorAll(".swatch").forEach(sw => {
      sw.onclick = () => saveSettings({ accent: sw.dataset.c });
    });
    document.querySelectorAll("#presetGrid .preset-btn").forEach(b => {
      b.onclick = () => saveSettings({ preset: b.dataset.p, theme: b.dataset.p === "light" ? "light" : "dark" });
    });
    document.querySelectorAll("#patternRow .seg-btn").forEach(b => {
      b.onclick = () => saveSettings({ pattern: b.dataset.pat });
    });
    document.querySelectorAll("#bubbleRow .seg-btn").forEach(b => {
      b.onclick = () => saveSettings({ bubble: b.dataset.bub });
    });
    document.querySelectorAll("#fontRow .seg-btn").forEach(b => {
      b.onclick = () => saveSettings({ font_size: b.dataset.fs });
    });
    const optBlurEl = document.getElementById("optBlur");
    if (optBlurEl) {
      optBlurEl.oninput = (e) => {
        const v = Number(e.target.value);
        document.documentElement.style.setProperty("--blur-px", v + "px");
        document.body.dataset.glass = v > 0 ? "on" : "off";
      };
      optBlurEl.onchange = (e) => saveSettings({ blur: Number(e.target.value) });
    }

    // Canli DOM budama: en alttayken ekranda maks 80 mesaj tut (tarayici kasmasin)
    function pruneOldDomMessages(maxKeep = 80) {
      const distBottom = chat.scrollHeight - chat.scrollTop - chat.clientHeight;
      if (distBottom > 120) return; // Kullanici yukarida eski mesaj okurken silme
      const msgs = chat.querySelectorAll(".msg");
      const extra = msgs.length - maxKeep;
      if (extra > 0) {
        for (let i = 0; i < extra; i++) {
          const el = msgs[i];
          const mid = Number(el.id.replace("msg-", ""));
          if (mid) {
            seenIds.delete(mid);
            msgMap.delete(mid);
          }
          el.remove();
        }
        hasMoreOld = true;
        ensureLoadMoreBtn();
      }
    }
    document.getElementById("reqNotifBtn").onclick = async () => {
      if (!("Notification" in window)) { alert("Bu tarayıcı bildirim desteklemiyor"); return; }
      const perm = await Notification.requestPermission();
      alert("Bildirim izni: " + perm);
    };
    document.getElementById("exportBtn").onclick = () => { window.location = "/api/export"; };
    document.getElementById("clearChatBtn").onclick = async () => {
      if (!confirm("Tüm sohbet geçmişi silinecek. Emin misin?")) return;
      if (!confirm("Son onay: Gerçekten silinsin mi?")) return;
      await fetch("/api/clear", { method: "POST" });
    };

    const mediaDrawerBg = document.getElementById("mediaDrawerBg");
    const closeMediaBtn = document.getElementById("closeMediaBtn");
    const mediaContent = document.getElementById("mediaContent");
    const peerHeaderEl = document.querySelector(".peer");
    let allMediaItems = [];
    let activeMediaTab = "visual";

    function renderMediaTab() {
      let filtered = [];
      if (activeMediaTab === "visual") {
        filtered = allMediaItems.filter(x => x.msg_type === "image" || x.msg_type === "video");
      } else {
        filtered = allMediaItems.filter(x => x.msg_type === activeMediaTab);
      }
      mediaContent.innerHTML = "";
      if (!filtered.length) {
        mediaContent.textContent = "Bu bölümde henüz içerik yok.";
        return;
      }
      if (activeMediaTab === "visual") {
        const grid = document.createElement("div");
        grid.className = "media-grid";
        filtered.forEach(item => {
          if (item.msg_type === "image") {
            const img = document.createElement("img");
            img.src = item.media_url;
            img.loading = "lazy";
            img.onclick = () => { lightboxImg.src = item.media_url; lightbox.style.display = "flex"; };
            grid.appendChild(img);
          } else {
            const v = document.createElement("video");
            v.src = item.media_url;
            v.controls = true;
            v.playsInline = true;
            grid.appendChild(v);
          }
        });
        mediaContent.appendChild(grid);
      } else {
        const list = document.createElement("div");
        list.className = "media-list";
        filtered.forEach(item => {
          const card = document.createElement("div");
          card.className = "media-list-item";
          const meta = document.createElement("div");
          meta.className = "media-list-meta";
          meta.textContent = `${item.sender === ME ? "Sen" : (peerState.display_name || "Arkadaşım")} • ${item.created_at}`;
          card.appendChild(meta);
          if (item.msg_type === "audio") {
            const a = document.createElement("audio");
            a.src = item.media_url;
            a.controls = true;
            a.style.width = "100%";
            card.appendChild(a);
          } else {
            const link = document.createElement("a");
            link.href = item.media_url;
            link.target = "_blank";
            link.className = "file-link";
            link.textContent = "📄 " + (item.media_name || "Dosya");
            card.appendChild(link);
          }
          list.appendChild(card);
        });
        mediaContent.appendChild(list);
      }
    }

    async function openMediaDrawer() {
      mediaDrawerBg.style.display = "flex";
      mediaContent.textContent = "Yükleniyor...";
      try {
        const r = await fetch("/api/media");
        if (!r.ok) { mediaContent.textContent = "Medya yüklenemedi."; return; }
        const data = await r.json();
        allMediaItems = data.items || [];
        renderMediaTab();
      } catch (e) {
        mediaContent.textContent = "Hata: " + e.message;
      }
    }

    if (peerHeaderEl) peerHeaderEl.onclick = openMediaDrawer;
    if (closeMediaBtn) closeMediaBtn.onclick = () => { mediaDrawerBg.style.display = "none"; };
    if (mediaDrawerBg) mediaDrawerBg.onclick = (e) => { if (e.target === mediaDrawerBg) mediaDrawerBg.style.display = "none"; };
    document.querySelectorAll(".media-tab").forEach(btn => {
      btn.onclick = () => {
        activeMediaTab = btn.dataset.tab;
        document.querySelectorAll(".media-tab").forEach(b => b.classList.toggle("active", b === btn));
        renderMediaTab();
      };
    });

    // Ekranda baska bir yere basildiginda klavye kapanmasin (input/select/audio/video/button haric)
    document.addEventListener("mousedown", (e) => {
      if (document.activeElement !== msgInput) return;
      const t = e.target;
      if (t.closest("input, textarea, select, audio, video, .drawer, .drawer-bg, #lightbox, #settingsBtn, #muteQuickBtn, .peer")) return;
      e.preventDefault();
    });
    document.addEventListener("touchstart", (e) => {
      if (document.activeElement !== msgInput) return;
      const t = e.target;
      if (t.closest("input, textarea, select, audio, video, .drawer, .drawer-bg, #lightbox, #settingsBtn, #muteQuickBtn, .peer, .msg, .h-btn, .c-btn, #sendBtn, #cancelReplyBtn, #loadMoreBtn")) return;
      e.preventDefault();
    }, { passive: false });

    // Mobilde mesajlara uzun basinca contextmenu acilip klavyeyi dusurmesin
    document.addEventListener("contextmenu", (e) => {
      if (e.target && e.target.closest && e.target.closest(".msg")) {
        e.preventDefault();
      }
    });

        // Mesaj disinda herhangi bir yere basildiginda acik olan emoji/secenekler kutusunu kapat
    document.addEventListener("click", (e) => {
      if (e.target && e.target.closest && e.target.closest(".msg")) return;
      document.querySelectorAll(".msg.selected").forEach(el => el.classList.remove("selected"));
    });
    document.addEventListener("touchstart", (e) => {
      if (e.target && e.target.closest && e.target.closest(".msg")) return;
      if (document.querySelector(".msg.selected")) {
        document.querySelectorAll(".msg.selected").forEach(el => el.classList.remove("selected"));
      }
    }, { passive: true });

    // Mesaj Duzenleme ayar butonlari (kesin baglama)
    const _editRow = document.getElementById("editTriggerRow");
    if (_editRow) {
      _editRow.querySelectorAll(".seg-btn").forEach(btn => {
        btn.onclick = (e) => {
          e.preventDefault();
          e.stopPropagation();
          saveSettings({ edit_trigger: btn.dataset.et });
        };
      });
    }
    const _optShowEdited = document.getElementById("optShowEdited");
    if (_optShowEdited) {
      _optShowEdited.onchange = (e) => saveSettings({ show_edited: e.target.checked });
    }

    // Sunucu surum kontrolu & zorunlu guncelleme
    const CLIENT_VERSION = {{ (app_version or '1.0.0') | tojson }};
    const updateOverlay = document.getElementById("updateOverlay");
    const updateVerText = document.getElementById("updateVerText");
    const updateReloadBtn = document.getElementById("updateReloadBtn");

    function showForceUpdate(serverVer) {
      if (!updateOverlay) return;
      if (updateVerText) updateVerText.textContent = `v${CLIENT_VERSION} → v${serverVer}`;
      updateOverlay.style.display = "flex";
    }

    async function checkServerVersion() {
      try {
        const r = await fetch("/api/version?t=" + Date.now(), { cache: "no-store" });
        if (!r.ok) return;
        const data = await r.json();
        if (data && data.version && data.version !== CLIENT_VERSION) {
          showForceUpdate(data.version);
        }
      } catch (e) {}
    }

    if (updateReloadBtn) {
      updateReloadBtn.onclick = async () => {
        updateReloadBtn.textContent = "Güncelleniyor...";
        updateReloadBtn.disabled = true;
        try {
          if ("caches" in window) {
            const keys = await caches.keys();
            await Promise.all(keys.map(k => caches.delete(k)));
          }
          if ("serviceWorker" in navigator) {
            const regs = await navigator.serviceWorker.getRegistrations();
            await Promise.all(regs.map(reg => reg.update()));
          }
        } catch (e) {}
        const url = new URL(window.location.href);
        url.searchParams.set("v", String(Date.now()));
        window.location.replace(url.toString());
      };
    }

    socket.on("server_notice", (data) => {
      const msg = (data && data.message) ? data.message : "Uygulama kapatılıyor.";
      let ov = document.getElementById("noticeOverlay");
      if (!ov) {
        ov = document.createElement("div");
        ov.id = "noticeOverlay";
        ov.style.cssText = "position:fixed;inset:0;z-index:10000;background:rgba(2,6,23,0.9);backdrop-filter:blur(10px);-webkit-backdrop-filter:blur(10px);display:flex;align-items:center;justify-content:center;padding:20px;";
        ov.innerHTML = `<div class="update-card">
          <div class="update-icon" style="color:#f59e0b;background:rgba(245,158,11,0.16);">
            <svg class="ico" style="width:28px;height:28px" viewBox="0 0 24 24"><path d="M18.36 6.64a9 9 0 1 1-12.73 0"/><line x1="12" y1="2" x2="12" y2="12"/></svg>
          </div>
          <h3>Duyuru</h3>
          <p id="noticeMsgText" style="font-size:14.5px;color:var(--text);"></p>
          <button type="button" onclick="this.closest('#noticeOverlay').remove()" style="width:100%;margin-top:8px;padding:11px;border:none;border-radius:12px;background:var(--accent);color:#022c22;font-weight:800;cursor:pointer;">Tamam</button>
        </div>`;
        document.body.appendChild(ov);
      }
      const p = document.getElementById("noticeMsgText");
      if (p) p.textContent = msg;
    });

    socket.on("app_version", (data) => {
      if (data && data.version && data.version !== CLIENT_VERSION) {
        showForceUpdate(data.version);
      }
    });
    socket.on("connect", () => socket.emit("check_version"));
    setInterval(checkServerVersion, 30000);
    document.addEventListener("visibilitychange", () => {
      if (!document.hidden) checkServerVersion();
    });

    // Geri tusu yonetimi (panelleri kapat / yanlislikla cikisi engelle)
    const exitToast = document.getElementById("exitToast");
    let lastBackPress = 0;
    let exitToastTimer = null;

    function showExitToast() {
      if (!exitToast) return;
      exitToast.classList.add("show");
      clearTimeout(exitToastTimer);
      exitToastTimer = setTimeout(() => exitToast.classList.remove("show"), 1800);
    }

    // Ilk giriste bir history kaydi ekle
    if (window.history && window.history.pushState) {
      history.pushState({ app: "ikimiz" }, "", window.location.href);
    }

    window.addEventListener("popstate", () => {
      // 1) Lightbox aciksa kapat
      if (lightbox && lightbox.style.display === "flex") {
        lightbox.style.display = "none";
        lightboxImg.src = "";
        history.pushState({ app: "ikimiz" }, "", window.location.href);
        return;
      }
      // 2) Ayarlar cekmecesi aciksa kapat
      if (drawerBg && drawerBg.style.display === "flex") {
        drawerBg.style.display = "none";
        history.pushState({ app: "ikimiz" }, "", window.location.href);
        return;
      }
      // 3) Medya cekmecesi aciksa kapat
      if (mediaDrawerBg && mediaDrawerBg.style.display === "flex") {
        mediaDrawerBg.style.display = "none";
        history.pushState({ app: "ikimiz" }, "", window.location.href);
        return;
      }
      // 4) Secili mesaj kutusu aciksa kapat
      const selMsgs = document.querySelectorAll(".msg.selected");
      if (selMsgs.length > 0) {
        selMsgs.forEach(el => el.classList.remove("selected"));
        history.pushState({ app: "ikimiz" }, "", window.location.href);
        return;
      }
      // 5) Yanitla veya duzenle cubugu aciksa iptal et
      if (replyToId || editingMsgId) {
        replyToId = null;
        editingMsgId = null;
        replyBanner.style.display = "none";
        history.pushState({ app: "ikimiz" }, "", window.location.href);
        return;
      }
      // 6) Hicbiri acik degilse cift geri tusu kontrolu
      const now = Date.now();
      if (now - lastBackPress < 2000) {
        // Ikinci basista gercekten cikmaya izin ver
        return;
      }
      lastBackPress = now;
      showExitToast();
      history.pushState({ app: "ikimiz" }, "", window.location.href);
    });

    loadInitial();
  </script>
</body>
</html>
"""

@app.route("/manifest.json")
def manifest():
    return send_from_directory(BASE_DIR, "manifest.json", mimetype="application/manifest+json")

@app.route("/icon-192.png")
def icon_192():
    return send_from_directory(BASE_DIR, "icon-192.png", mimetype="image/png")

@app.route("/icon-512.png")
def icon_512():
    return send_from_directory(BASE_DIR, "icon-512.png", mimetype="image/png")

@app.route("/sw.js")
def sw():
    return send_from_directory(BASE_DIR, "sw.js")

@app.route("/login", methods=["GET", "POST"])
def login_page():
    if request.method == "POST":
        username = (request.form.get("username") or "").strip()
        password = request.form.get("password") or ""
        row = get_user_row(username)
        if row and check_password_hash(row["password_hash"], password):
            session["user"] = username
            return redirect(url_for("index"))
        return render_template_string(LOGIN_HTML, error="Kullanıcı veya şifre hatalı.")
    return render_template_string(LOGIN_HTML, error=None)

@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login_page"))

@app.route("/")
@login_required
def index():
    return render_template_string(APP_HTML, me=current_user(), app_version=APP_VERSION)

@app.route("/uploads/<path:subpath>")
@login_required
def serve_upload(subpath):
    return send_from_directory(UPLOAD_ROOT, subpath)

def peer_payload(viewer):
    other = get_other(viewer)
    row = get_user_row(other)
    if not row:
        return {}
    other_settings = get_user_settings(other)
    online = bool(USER_SIDS.get(other)) and other_settings.get("show_online", True)
    last_seen_text = format_last_seen(row["last_seen"]) if other_settings.get("show_online", True) else ""
    t_info = TYPING_STATE.get(other)
    typing_mode = None
    if t_info and other_settings.get("show_typing", True) and time.time() - t_info[1] < 4:
        typing_mode = t_info[0]
    return {
        "username": other,
        "display_name": row["display_name"],
        "status_note": row["status_note"],
        "online": online,
        "last_seen_text": last_seen_text,
        "typing": typing_mode,
    }

def msg_to_dict(r):
    try:
        reacts = json.loads(r["reactions_json"] or "{}")
    except Exception:
        reacts = {}
    return {
        "id": r["id"],
        "client_msg_id": r["client_msg_id"],
        "sender": r["sender"],
        "text": r["text"],
        "msg_type": r["msg_type"],
        "media_url": r["media_url"],
        "media_name": r["media_name"],
        "reply_to": r["reply_to"],
        "reactions": reacts,
        "created_at": r["created_at"],
        "read_by_other": r["read_by_other"],
        "deleted": r["deleted"],
    }

@app.route("/api/_internal_notice", methods=["POST"])
def api_internal_notice():
    if request.remote_addr not in ("127.0.0.1", "::1"):
        return jsonify({"error": "forbidden"}), 403
    data = request.get_json(silent=True) or {}
    msg = (data.get("message") or "Uygulama kısa süreliğine kapatılıyor.").strip()
    socketio.emit("server_notice", {"message": msg})
    return jsonify({"ok": True, "sent": msg})

@app.route("/api/version")
def api_version():
    return jsonify({"version": APP_VERSION})

@app.route("/api/bootstrap")
@login_required
def api_bootstrap():
    me = current_user()
    row = get_user_row(me)
    limit = 40
    with get_db() as conn:
        rows = conn.execute(
            "SELECT * FROM messages ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
        rows = list(reversed(rows))
        has_more = False
        if rows:
            older = conn.execute(
                "SELECT 1 FROM messages WHERE id < ? LIMIT 1", (rows[0]["id"],)
            ).fetchone()
            has_more = bool(older)
    return jsonify({
        "me": {"username": me, "display_name": row["display_name"], "status_note": row["status_note"]},
        "settings": get_user_settings(me),
        "peer": peer_payload(me),
        "messages": [msg_to_dict(r) for r in rows],
        "has_more": has_more,
    })

@app.route("/api/messages")
@login_required
def api_messages():
    before_id = request.args.get("before_id", type=int)
    limit = min(max(request.args.get("limit", default=40, type=int), 10), 100)
    with get_db() as conn:
        if before_id:
            rows = conn.execute(
                "SELECT * FROM messages WHERE id < ? ORDER BY id DESC LIMIT ?",
                (before_id, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM messages ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        rows = list(reversed(rows))
        has_more = False
        if rows:
            older = conn.execute(
                "SELECT 1 FROM messages WHERE id < ? LIMIT 1", (rows[0]["id"],)
            ).fetchone()
            has_more = bool(older)
    return jsonify({
        "messages": [msg_to_dict(r) for r in rows],
        "has_more": has_more,
    })

@app.route("/api/upload", methods=["POST"])
@login_required
def api_upload():
    f = request.files.get("file")
    if not f or not f.filename:
        return jsonify({"error": "Dosya seçilmedi"}), 400
    ext = Path(f.filename).suffix.lower()
    forced = request.form.get("forced_type")
    if forced == "audio" or ext in AUDIO_EXTS:
        folder, msg_type = "audio", "audio"
    elif ext in IMAGE_EXTS:
        folder, msg_type = "images", "image"
    elif ext in {".mp4", ".mov", ".webm"} and forced != "audio":
        folder, msg_type = "files", "video"
    else:
        folder, msg_type = "files", "file"
    safe = f"{uuid.uuid4().hex}{ext or '.bin'}"
    f.save(UPLOAD_ROOT / folder / safe)
    return jsonify({
        "ok": True,
        "msg_type": msg_type,
        "url": f"/uploads/{folder}/{safe}",
        "name": Path(f.filename).name,
    })

@app.route("/api/settings", methods=["POST"])
@login_required
def api_settings():
    me = current_user()
    data = request.get_json(silent=True) or {}
    with get_db() as conn:
        conn.execute("UPDATE users SET settings_json = ? WHERE username = ?", (json.dumps(data), me))
        conn.commit()
    socketio.emit("peer_status", peer_payload(get_other(me)), room=get_other(me))
    return jsonify({"ok": True})

@app.route("/api/profile", methods=["POST"])
@login_required
def api_profile():
    me = current_user()
    data = request.get_json(silent=True) or {}
    dname = (data.get("display_name") or "").strip()[:30]
    snote = (data.get("status_note") or "").strip()[:60]
    if dname:
        with get_db() as conn:
            conn.execute("UPDATE users SET display_name = ?, status_note = ? WHERE username = ?", (dname, snote, me))
            conn.commit()
        socketio.emit("peer_status", peer_payload(get_other(me)), room=get_other(me))
    return jsonify({"ok": True})

@app.route("/api/password", methods=["POST"])
@login_required
def api_password():
    me = current_user()
    pw = ((request.get_json(silent=True) or {}).get("password") or "").strip()
    if len(pw) < 4:
        return jsonify({"error": "En az 4 karakter"}), 400
    with get_db() as conn:
        conn.execute("UPDATE users SET password_hash = ? WHERE username = ?", (generate_password_hash(pw), me))
        conn.commit()
    return jsonify({"ok": True})

@app.route("/api/media")
@login_required
def api_media():
    with get_db() as conn:
        rows = conn.execute(
            """SELECT id, sender, msg_type, media_url, media_name, created_at
               FROM messages
               WHERE deleted = 0 AND msg_type IN ('image', 'video', 'audio', 'file') AND media_url != ''
               ORDER BY id DESC"""
        ).fetchall()
    return jsonify({"items": [dict(r) for r in rows]})

@app.route("/api/export")
@login_required
def api_export():
    with get_db() as conn:
        rows = conn.execute("SELECT * FROM messages ORDER BY id ASC").fetchall()
    return app.response_class(
        json.dumps([msg_to_dict(r) for r in rows], ensure_ascii=False, indent=2),
        mimetype="application/json",
        headers={"Content-Disposition": "attachment; filename=ikimiz_sohbet.json"},
    )

@app.route("/api/clear", methods=["POST"])
@login_required
def api_clear():
    with get_db() as conn:
        conn.execute("DELETE FROM messages")
        conn.execute("DELETE FROM sqlite_sequence WHERE name='messages'")
        conn.commit()
    socketio.emit("chat_cleared")
    return jsonify({"ok": True})

@socketio.on("connect")
def on_connect():
    me = current_user()
    if not me:
        return False
    join_room(me)
    USER_SIDS.setdefault(me, set()).add(request.sid)
    with get_db() as conn:
        conn.execute("UPDATE users SET last_seen = ? WHERE username = ?", (time.time(), me))
        conn.commit()
    emit("peer_status", peer_payload(get_other(me)), room=get_other(me))

@socketio.on("disconnect")
def on_disconnect():
    me = current_user()
    if not me:
        return
    if me in USER_SIDS:
        USER_SIDS[me].discard(request.sid)
    TYPING_STATE.pop(me, None)
    with get_db() as conn:
        conn.execute("UPDATE users SET last_seen = ? WHERE username = ?", (time.time(), me))
        conn.commit()
    emit("peer_status", peer_payload(get_other(me)), room=get_other(me))

@socketio.on("typing")
def on_typing(data):
    me = current_user()
    if not me:
        return
    mode = (data or {}).get("mode")
    if mode in ("typing", "recording"):
        TYPING_STATE[me] = (mode, time.time())
    else:
        TYPING_STATE.pop(me, None)
    emit("peer_status", peer_payload(get_other(me)), room=get_other(me))

@socketio.on("send_message")
def on_send(data):
    me = current_user()
    if not me:
        return
    cid = (data.get("client_msg_id") or str(uuid.uuid4()))[:80]
    text = (data.get("text") or "").strip()[:2000]
    msg_type = data.get("msg_type") or "text"
    media_url = (data.get("media_url") or "").strip()
    media_name = (data.get("media_name") or "").strip()[:120]
    reply_to = data.get("reply_to")
    if not text and not media_url:
        return
    TYPING_STATE.pop(me, None)
    emit("peer_status", peer_payload(get_other(me)), room=get_other(me))
    now_ts = time.time()
    created_at = datetime.now().strftime("%H:%M")
    try:
        with get_db() as conn:
            cur = conn.execute(
                """INSERT INTO messages
                   (client_msg_id, sender, text, msg_type, media_url, media_name, reply_to, created_at, created_ts)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (cid, me, text, msg_type, media_url, media_name, reply_to, created_at, now_ts),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM messages WHERE id = ?", (cur.lastrowid,)).fetchone()
        socketio.emit("new_message", msg_to_dict(row))
    except sqlite3.IntegrityError:
        pass

@socketio.on("check_version")
def on_check_version():
    emit("app_version", {"version": APP_VERSION})

@socketio.on("mark_read")
def on_mark_read():
    me = current_user()
    if not me:
        return
    if not get_user_settings(me).get("show_read", True):
        return
    other = get_other(me)
    with get_db() as conn:
        conn.execute("UPDATE messages SET read_by_other = 1 WHERE sender = ? AND read_by_other = 0", (other,))
        conn.commit()
    emit("messages_read", room=other)

@socketio.on("react")
def on_react(data):
    me = current_user()
    if not me:
        return
    mid = (data or {}).get("id")
    emoji = ((data or {}).get("emoji") or "")[:8]
    with get_db() as conn:
        row = conn.execute("SELECT * FROM messages WHERE id = ?", (mid,)).fetchone()
        if not row:
            return
        reacts = json.loads(row["reactions_json"] or "{}")
        if reacts.get(me) == emoji:
            reacts.pop(me, None)
        else:
            reacts[me] = emoji
        conn.execute("UPDATE messages SET reactions_json = ? WHERE id = ?", (json.dumps(reacts), mid))
        conn.commit()
        updated = conn.execute("SELECT * FROM messages WHERE id = ?", (mid,)).fetchone()
    socketio.emit("message_updated", msg_to_dict(updated))


@socketio.on("edit_msg")
def on_edit_msg(data):
    me = current_user()
    if not me:
        return
    raw_id = (data or {}).get("id")
    new_text = ((data or {}).get("text") or "").strip()
    if raw_id is None or not new_text:
        return
    try:
        msg_id = int(raw_id)
    except Exception:
        return
    with get_db() as conn:
        try:
            conn.execute("ALTER TABLE messages ADD COLUMN edited INTEGER DEFAULT 0")
        except Exception:
            pass
        row = conn.execute("SELECT * FROM messages WHERE id = ?", (msg_id,)).fetchone()
        if not row or row["sender"] != me or row["deleted"]:
            return
        conn.execute(
            "UPDATE messages SET text = ?, edited = 1 WHERE id = ?",
            (new_text, msg_id),
        )
        conn.commit()
        updated = conn.execute("SELECT * FROM messages WHERE id = ?", (msg_id,)).fetchone()
    emit("message_updated", msg_to_dict(updated), broadcast=True)

@socketio.on("delete_msg")
def on_delete(data):
    me = current_user()
    if not me:
        return
    mid = (data or {}).get("id")
    with get_db() as conn:
        row = conn.execute("SELECT * FROM messages WHERE id = ?", (mid,)).fetchone()
        if not row or row["sender"] != me:
            return
        conn.execute("UPDATE messages SET deleted = 1, text = '', media_url = '' WHERE id = ?", (mid,))
        conn.commit()
        updated = conn.execute("SELECT * FROM messages WHERE id = ?", (mid,)).fetchone()
    socketio.emit("message_updated", msg_to_dict(updated))
init_db()
if __name__ == "__main__":
    
    socketio.run(app, host="127.0.0.1", port=7860, debug=False, allow_unsafe_werkzeug=True)
