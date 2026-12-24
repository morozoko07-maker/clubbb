#!/usr/bin/env python3
"""Clubbb — a self-hostable club portal.

Python standard library only. Run:  python3 app.py  → http://localhost:8770
"""
from __future__ import annotations

import csv
import gzip
import hashlib
import hmac
import io
import html
import json
import os
import re
import secrets
import signal
import smtplib
import sqlite3
import ssl
import sys
import threading
import time
import traceback
import urllib.parse
import zipfile
from datetime import date, datetime, timedelta
from email.message import EmailMessage
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DB_PATH = Path(os.environ.get("PORTAL_DB", ROOT / "portal.db"))
STATIC = ROOT / "static"
DATA = Path(os.environ.get("PORTAL_DATA", ROOT / "data"))
UPLOADS = DATA / "uploads"
PORT = int(os.environ.get("PORT", "8770"))
HOST = os.environ.get("HOST", "127.0.0.1")

SITE_URL = os.environ.get("SITE_URL", "").rstrip("/") or f"http://localhost:{PORT}"
SMTP_HOST = os.environ.get("SMTP_HOST", "")
SMTP_PORT = int(os.environ.get("SMTP_PORT", "587"))
SMTP_USER = os.environ.get("SMTP_USER", "")
SMTP_PASS = os.environ.get("SMTP_PASS", "")
SMTP_FROM = os.environ.get("SMTP_FROM", SMTP_USER or "reminders@clubbb.example")
EMAIL_ON = bool(SMTP_HOST)
# set to 1 only when a proxy (Caddy, Nginx, cloudflared) sits in front: it tells the site the visitor's real address
TRUST_PROXY = os.environ.get("TRUST_PROXY", "") == "1"
KEEP_BACKUPS = int(os.environ.get("KEEP_BACKUPS", "14"))

CATEGORIES = ["technical", "cultural", "sports", "social", "academic", "media"]
KINDS = ["hackathon", "talk", "workshop", "interview", "meetup", "sports", "cultural"]
BANNERS = ["solid", "grid", "dots"]

SCHEMA = """
CREATE TABLE IF NOT EXISTS clubs (
  id INTEGER PRIMARY KEY, slug TEXT UNIQUE NOT NULL, name TEXT NOT NULL,
  category TEXT NOT NULL, tagline TEXT DEFAULT '', about TEXT DEFAULT '',
  accent TEXT DEFAULT '#8fa68e', banner TEXT DEFAULT 'solid',
  email TEXT DEFAULT '', instagram TEXT DEFAULT '', website TEXT DEFAULT '',
  join_open INTEGER DEFAULT 1, status TEXT DEFAULT 'pending',
  manage_hash TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY, club_id INTEGER NOT NULL, title TEXT NOT NULL,
  kind TEXT NOT NULL, starts_at TEXT NOT NULL, ends_at TEXT DEFAULT '',
  venue TEXT DEFAULT '', description TEXT DEFAULT '', link TEXT DEFAULT '',
  capacity INTEGER DEFAULT 0, cover TEXT DEFAULT '', created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS outbox (
  id INTEGER PRIMARY KEY, email TEXT NOT NULL, subject TEXT NOT NULL, body TEXT NOT NULL,
  tries INTEGER DEFAULT 0, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS rsvps (
  id INTEGER PRIMARY KEY, event_id INTEGER NOT NULL, name TEXT NOT NULL,
  email TEXT NOT NULL, created_at TEXT NOT NULL, UNIQUE(event_id, email)
);
CREATE TABLE IF NOT EXISTS reminders (
  id INTEGER PRIMARY KEY, event_id INTEGER NOT NULL, email TEXT NOT NULL, token TEXT NOT NULL,
  sent_day INTEGER DEFAULT 0, sent_hour INTEGER DEFAULT 0, created_at TEXT NOT NULL,
  UNIQUE(event_id, email)
);
CREATE TABLE IF NOT EXISTS highlights (
  id INTEGER PRIMARY KEY, club_id INTEGER NOT NULL, event_id INTEGER,
  kind TEXT NOT NULL DEFAULT 'event', title TEXT NOT NULL, caption TEXT DEFAULT '',
  winners TEXT DEFAULT '[]', photos TEXT DEFAULT '[]',
  created_at TEXT NOT NULL, home_until TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS applications (
  id INTEGER PRIMARY KEY, club_id INTEGER NOT NULL, name TEXT NOT NULL,
  email TEXT NOT NULL, year TEXT DEFAULT '', message TEXT DEFAULT '',
  created_at TEXT NOT NULL
);
"""


# --------------------------------------------------------------------------
# storage
# --------------------------------------------------------------------------
def connect() -> sqlite3.Connection:
    con = sqlite3.connect(DB_PATH, timeout=15)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    return con


def admin_key() -> str:
    return os.environ.get("ADMIN_KEY", "").strip() or _secret_file(".admin_key", lambda: secrets.token_urlsafe(18))


# --------------------------------------------------------------------------
# access: a campus code for students, a password login for club organisers
# --------------------------------------------------------------------------
REQ = threading.local()          # per-request cookies in, cookies out


def _secret_path(name: str) -> Path:
    return ROOT / name if (ROOT / name).exists() or "PORTAL_DATA" not in os.environ else DATA / name


def _secret_file(name: str, make) -> str:
    f = _secret_path(name)
    if not f.exists():
        write_private(f, make())
    return f.read_text().strip()


def write_private(f: Path, text: str) -> None:
    """Only the account that runs the site can read it."""
    f.parent.mkdir(parents=True, exist_ok=True)
    with os.fdopen(os.open(f, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as out:
        out.write(text)


def secret_key() -> bytes:
    return _secret_file(".secret_key", lambda: secrets.token_hex(32)).encode()


def campus_code() -> str:
    """The code students type once to save a seat, apply, set reminders or register a club."""
    env = os.environ.get("CAMPUS_CODE", "").strip()
    if env:
        return env
    words = ["ROSE", "BLOOM", "PETAL", "STEM", "THORN", "IVY", "FERN", "LILY"]
    return _secret_file(".campus_code", lambda: f"{secrets.choice(words)}-{secrets.randbelow(9000) + 1000}")


def set_campus_code(code: str) -> None:
    write_private(_secret_path(".campus_code"), code)


def sign(msg: str) -> str:
    return hmac.new(secret_key(), msg.encode(), hashlib.sha256).hexdigest()[:40]


HASH_ROUNDS = 600_000


def hash_password(pw: str) -> str:
    salt = secrets.token_hex(16)
    h = hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(salt), HASH_ROUNDS).hex()
    return f"pbkdf2${HASH_ROUNDS}${salt}${h}"


def check_password(pw: str, stored: str) -> bool:
    try:
        _, it, salt, h = (stored or "").split("$")
        got = hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(salt), int(it)).hex()
        return hmac.compare_digest(got, h)
    except ValueError:
        return False


def cookie(name: str) -> str:
    c = getattr(REQ, "cookies", None)
    return c[name].value if c is not None and name in c else ""


def set_cookie(name: str, value: str, max_age: int) -> None:
    secure = "; Secure" if getattr(REQ, "https", False) or SITE_URL.startswith("https") else ""
    REQ.out.append(f"{name}={value}; Path=/; Max-Age={max_age}; HttpOnly; SameSite=Lax{secure}")


def student_token() -> str:
    return sign("student:" + campus_code().strip().lower())


SESSION_DAYS = 30


def session_club(con):
    """The club whose organiser is logged in on this browser, or None. A new password ends every session."""
    m = re.fullmatch(r"(\d{1,12})\.(\d{1,12})\.([0-9a-f]+)", cookie("cb_club"))
    if not m or int(m[2]) < time.time():
        return None
    club = con.execute("select * from clubs where id=?", (int(m[1]),)).fetchone()
    if club and club["pw_hash"] and club["status"] != "suspended" and hmac.compare_digest(m[3], sign(f"club:{m[1]}:{m[2]}:{club['pw_hash']}")):
        return club
    return None


def session_value(club) -> str:
    until = int(time.time()) + SESSION_DAYS * 86400
    return f"{club['id']}.{until}." + sign(f"club:{club['id']}:{until}:{club['pw_hash']}")


def login_club(club) -> None:
    set_cookie("cb_club", session_value(club), SESSION_DAYS * 86400)
    set_cookie("cb_student", student_token(), 180 * 86400)   # organisers are students too
    REQ.student_now = True


def admin_cookie() -> str:
    return sign("admin:" + admin_key())


def is_admin() -> bool:
    return hmac.compare_digest(cookie("cb_admin").encode(), admin_cookie().encode())


def is_student(con=None) -> bool:
    if hmac.compare_digest(cookie("cb_student").encode(), student_token().encode()):
        return True
    return bool(con is not None and session_club(con))


def student_ok(con, form) -> bool:
    """True if this browser already has access, or the form carries the right campus code (then remember it)."""
    if is_student(con):
        return True
    typed = (form.get("campus_code") or "").strip().lower()
    if typed and too_many("code", 60):
        return False
    if typed and hmac.compare_digest(typed.encode(), campus_code().strip().lower().encode()):
        set_cookie("cb_student", student_token(), 180 * 86400)
        REQ.student_now = True
        return True
    if typed:
        count_try("code")
    return False


def picks(label: str, name: str, options, current: str = "") -> str:
    """A short list of choices as tap-to-pick pills (plain radio buttons underneath)."""
    current = current if current in options else options[0]
    return (f'<fieldset class="field picks"><legend>{label}</legend>' + "".join(
        f'<label><input type="radio" name="{name}" value="{esc(o)}"{" checked" if o == current else ""}><span>{esc(o)}</span></label>' for o in options) + "</fieldset>")


def known_categories(con) -> list:
    """The usual categories, then any that approved clubs have added themselves."""
    used = [r[0] for r in con.execute("select distinct category from clubs where status='approved' and role='club' order by category")]
    return CATEGORIES + [c for c in used if c and c not in CATEGORIES]


def category_field(con, current: str = "") -> str:
    """Pick a category, or write a new one."""
    options = known_categories(con)
    if current and current not in options:
        options.append(current)
    base = picks("Category", "category", options, current)
    return base.replace("</fieldset>", '<label class="own"><input type="radio" name="category" value="+own"><span>+ your own</span></label>'
                        '<input class="own-in" name="category_own" maxlength="24" placeholder="e.g. astronomy" aria-label="Your own category" autocomplete="off"></fieldset>')


def read_category(con, form, fallback: str) -> str:
    """The chosen category. A new one is kept short, lower case and plain."""
    if form.get("category") == "+own":
        own = re.sub(r"[^\w &+'-]", "", form.get("category_own", ""))
        return re.sub(r"\s+", " ", own).strip().lower()[:24].strip() or fallback
    return form.get("category") if form.get("category") in known_categories(con) else fallback


def code_field() -> str:
    if getattr(REQ, "student_now", False) or hmac.compare_digest(cookie("cb_student").encode(), student_token().encode()) or getattr(REQ, "club_now", False):
        return ""
    return ('<label class="field"><span>Campus code</span><input name="campus_code" required maxlength="40" autocomplete="off" '
            'placeholder="From the posters or your class group"></label>')


CODE_ERR = '<p class="notice err">That campus code is not right. Ask a club or check the posters around campus.</p>'

_tries: dict = {}
_tries_lock = threading.Lock()


def too_many(what: str, most: int, who: str = "", minutes: int = 10) -> bool:
    """True when this visitor (or `who`) has used up `most` tries in the last few minutes."""
    key, since = (what, who or getattr(REQ, "ip", "")), time.time() - minutes * 60
    with _tries_lock:
        if len(_tries) > 20_000:                          # never let the list grow without end
            for k in [k for k, v in _tries.items() if v[-1] < time.time() - 3600]:
                del _tries[k]
        return sum(t > since for t in _tries.get(key, ())) >= most


def count_try(what: str, who: str = "") -> None:
    with _tries_lock:
        _tries[(what, who or getattr(REQ, "ip", ""))] = _tries.get((what, who or getattr(REQ, "ip", "")), [])[-299:] + [time.time()]


def init_db() -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    UPLOADS.mkdir(parents=True, exist_ok=True)
    con = connect()
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript(SCHEMA)
    cols = [r[1] for r in con.execute("pragma table_info(events)")]
    if "cover" not in cols:
        con.execute("ALTER TABLE events ADD COLUMN cover TEXT DEFAULT ''")
    ccols = [r[1] for r in con.execute("pragma table_info(clubs)")]
    if "cover" not in ccols:
        con.execute("ALTER TABLE clubs ADD COLUMN cover TEXT DEFAULT ''")
    for table, have in (("events", cols), ("clubs", ccols)):      # uploaded posters: events, and hiring
        if "poster" not in have:
            con.execute(f"ALTER TABLE {table} ADD COLUMN poster TEXT DEFAULT ''")
    if "photos" not in cols:                              # photos added after an event
        con.execute("ALTER TABLE events ADD COLUMN photos TEXT DEFAULT '[]'")
    if "role" not in ccols:                               # 'club', or 'events' for people who only post events
        con.execute("ALTER TABLE clubs ADD COLUMN role TEXT DEFAULT 'club'")
    if "pw_hash" not in ccols:
        con.execute("ALTER TABLE clubs ADD COLUMN pw_hash TEXT DEFAULT ''")
    for table, have in (("events", cols), ("clubs", ccols)):      # how people sign up, and what they are asked
        if "signup" not in have:
            con.execute(f"ALTER TABLE {table} ADD COLUMN signup TEXT DEFAULT ''")
    for table in ("rsvps", "applications"):
        if "answers" not in [r[1] for r in con.execute(f"pragma table_info({table})")]:
            con.execute(f"ALTER TABLE {table} ADD COLUMN answers TEXT DEFAULT '[]'")
    for col in ("cancelled", "cancel_note", "changed"):   # called off, why, and what was announced before a change
        if col not in cols:
            con.execute(f"ALTER TABLE events ADD COLUMN {col} TEXT DEFAULT ''")
    seats = [r[1] for r in con.execute("pragma table_info(rsvps)")]
    for col, kind in (("token", "TEXT DEFAULT ''"), ("waiting", "INTEGER DEFAULT 0"), ("here", "TEXT DEFAULT ''")):
        if col not in seats:                              # a private link, the waiting list, and the door
            con.execute(f"ALTER TABLE rsvps ADD COLUMN {col} {kind}")
    for row in con.execute("select id from rsvps where token=''").fetchall():
        con.execute("update rsvps set token=? where id=?", (secrets.token_urlsafe(16), row[0]))
    for col in ("roles", "offers", "recruit_until"):      # the registrations page
        if col not in ccols:
            con.execute(f"ALTER TABLE clubs ADD COLUMN {col} TEXT DEFAULT ''")
    con.commit()
    con.close()


def save_uploads(files, field: str, limit: int = 8) -> list:
    out = []
    for item in (files or {}).get(field + "[]", [])[:limit]:
        url = save_upload({"cover": item})
        if url:
            out.append(url)
    return out


def save_upload(files) -> str:
    item = files.get("cover")
    if not item:
        return ""
    _filename, ctype, data = item
    if len(data) > 5 * 1024 * 1024:
        return ""
    sig = data[:12]
    if sig.startswith(b"\xff\xd8\xff"):
        ext = ".jpg"
    elif sig.startswith(b"\x89PNG"):
        ext = ".png"
    elif sig.startswith(b"GIF8"):
        ext = ".gif"
    elif sig[:4] == b"RIFF" and sig[8:12] == b"WEBP":
        ext = ".webp"
    else:
        return ""
    name = secrets.token_hex(10) + ext
    (UPLOADS / name).write_bytes(data)
    return f"/uploads/{name}"


def drop_upload(url: str) -> None:
    f = (UPLOADS / (url or "").rsplit("/", 1)[-1]).resolve()
    if url and f.parent == UPLOADS.resolve() and f.is_file():
        f.unlink()


def set_poster(con, table: str, row, form, files) -> str:
    """Save, replace or remove the poster of an event or a club. Returns a notice."""
    assert table in ("events", "clubs")
    item = (files or {}).get("poster")
    if item and item[2]:
        url = save_upload({"cover": item})
        if not url:
            return '<p class="notice err">That poster could not be used. Choose a JPG, PNG or WebP under 5 MB.</p>'
    elif form.get("poster_remove"):
        url = ""
    else:
        return ""
    old = row["poster"]
    con.execute(f"update {table} set poster=? where id=?", (url, row["id"]))
    con.commit()
    drop_upload(old)
    return f'<p class="notice ok">Poster {"saved" if url else "removed"}.</p>'


def poster_figure(url: str, name: str, cls: str = "") -> str:
    """An uploaded poster, shown whole. Opens full size on click."""
    if not url:
        return ""
    return (f'<button type="button" class="poster-fig {cls}" data-gallery=\'{esc(json.dumps([url]))}\' aria-label="Open the poster for {esc(name)} full size">'
            f'<img src="{esc(url)}" alt="Poster for {esc(name)}" loading="lazy" decoding="async"></button>')


def poster_field(current: str, label: str, hint: str) -> str:
    now_ = (f'<span class="poster-now"><img src="{esc(current)}" alt="Current poster"><label class="check"><input type="checkbox" name="poster_remove" value="1"> Remove this poster</label></span>'
            if current else "")
    return (f'<label class="field"><span>{label}</span><input name="poster" type="file" accept="image/jpeg,image/png,image/webp" data-shrink></label>'
            f'{now_}<p class="muted small">{hint}</p>')


def now() -> str:
    return datetime.now().replace(microsecond=0).isoformat()


def slugify(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:48]
    return s or "club"


def unique_slug(con: sqlite3.Connection, name: str) -> str:
    base = slugify(name)
    slug, n = base, 2
    while con.execute("select 1 from clubs where slug=?", (slug,)).fetchone():
        slug = f"{base}-{n}"
        n += 1
    return slug


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def club_by_slug(con, slug):
    return con.execute("select * from clubs where slug=? and status='approved' and role='club'", (slug,)).fetchone()


def club_by_token(con, token):
    if isinstance(token, int):           # logged-in organiser: the club id from the session
        return con.execute("select * from clubs where id=?", (token,)).fetchone()
    return con.execute("select * from clubs where manage_hash=? and status!='suspended'", (token_hash(token),)).fetchone()


def host_link(row, tail: str = "") -> str:
    """Who runs it: a link for a club, plain text for someone who only posts events."""
    if row["club_role"] == "events":
        return esc(row["club_name"])
    return f'<a href="/c/{esc(row["club_slug"])}" data-bloom>{esc(row["club_name"])}{tail}</a>'


def base_url(token) -> str:
    return "/club" if isinstance(token, int) else f"/manage/{token}"


def approved_clubs(con):
    return con.execute("select * from clubs where status='approved' and role='club' order by name").fetchall()


def upcoming_events(con, limit=50, since=None):
    since = since or datetime.now().strftime("%Y-%m-%dT%H:%M")
    return con.execute(
        "select e.*, c.name as club_name, c.slug as club_slug, c.accent as club_accent, "
        "(select count(*) from rsvps r where r.event_id=e.id and r.waiting=0) as going "
        "from events e join clubs c on c.id=e.club_id "
        "where e.starts_at >= ? and c.status='approved' order by e.starts_at limit ?",
        (since, limit),
    ).fetchall()


def event_by_id(con, eid):
    """An event anyone may see: its club is approved, or it belongs to whoever is logged in."""
    ev = con.execute(
        "select e.*, c.name as club_name, c.slug as club_slug, c.accent as club_accent, c.role as club_role, c.status as club_status "
        "from events e join clubs c on c.id=e.club_id where e.id=?", (eid,)).fetchone()
    if ev and ev["club_status"] != "approved":
        me = session_club(con)
        return ev if me and me["id"] == ev["club_id"] else None
    return ev


def parse_dt(value):
    try:
        return datetime.fromisoformat(value) if value else None
    except ValueError:
        return None


def event_span(starts: str, ends: str):
    """(start, end) datetimes; an event with no end is treated as one hour long."""
    a = parse_dt(starts)
    b = parse_dt(ends)
    if not a:
        return None, None
    if not b or b <= a:
        b = a + timedelta(hours=1)
    return a, b


def same_venue(x: str, y: str) -> bool:
    norm = lambda v: re.sub(r"[^a-z0-9]+", " ", (v or "").lower()).strip()
    return bool(norm(x)) and norm(x) == norm(y)


def find_clashes(con, starts: str, ends: str = "", venue: str = "", exclude_id=None, include_club=None):
    """Events that overlap the given time, across every approved club (plus include_club's own).
    Each result says whether it is in the same venue, which is the serious kind of clash."""
    a, b = event_span(starts, ends)
    if not a:
        return []
    lo, hi = (a - timedelta(days=2)).strftime("%Y-%m-%dT%H:%M"), b.strftime("%Y-%m-%dT%H:%M")
    rows = con.execute(
        "select e.*, c.name as club_name, c.slug as club_slug, c.accent as club_accent from events e "
        "join clubs c on c.id=e.club_id where (c.status='approved' or c.id=?) and e.cancelled='' and e.starts_at >= ? and e.starts_at < ? "
        "order by e.starts_at", (include_club or -1, lo, hi)).fetchall()
    out = []
    for r in rows:
        if exclude_id and r["id"] == exclude_id:
            continue
        ra, rb = event_span(r["starts_at"], r["ends_at"])
        if ra and ra < b and rb > a:
            out.append({"id": r["id"], "title": r["title"], "club": r["club_name"], "club_slug": r["club_slug"],
                        "starts_at": r["starts_at"], "ends_at": r["ends_at"], "venue": r["venue"],
                        "same_venue": same_venue(r["venue"], venue)})
    out.sort(key=lambda c: (not c["same_venue"], c["starts_at"]))
    return out


def clash_html(clashes, own_club_name="") -> str:
    if not clashes:
        return ""
    items = "".join(
        f'<li class="{"hard" if c["same_venue"] else "soft"}"><strong>{esc(c["title"])}</strong> · {esc(c["club"])}'
        f' · {fmt_dt(c["starts_at"])}{(" · " + esc(c["venue"])) if c["venue"] else ""}'
        f'{" · <em>same venue</em>" if c["same_venue"] else ""}</li>' for c in clashes)
    hard = any(c["same_venue"] for c in clashes)
    head = "Venue double-booked" if hard else "Other events at the same time"
    return f'<div class="clash{" is-hard" if hard else ""}"><p class="mono">{head}</p><ul>{items}</ul></div>'


def ics_stamp(dt: datetime) -> str:
    return dt.strftime("%Y%m%dT%H%M%S")


def google_calendar_link(ev) -> str:
    a, b = event_span(ev["starts_at"], ev["ends_at"])
    q = urllib.parse.urlencode({
        "action": "TEMPLATE", "text": ev["title"], "dates": f"{ics_stamp(a)}/{ics_stamp(b)}",
        "details": f"{ev['club_name']} · {SITE_URL}/e/{ev['id']}\n\n{(ev['description'] or '')[:600]}",
        "location": ev["venue"] or "",
    })
    return "https://calendar.google.com/calendar/render?" + q


def when_label(starts: str) -> str:
    """'Today', 'Tomorrow', or '' — used for the soon tag on cards."""
    a = parse_dt(starts)
    if not a:
        return ""
    d = (a.date() - date.today()).days
    return "Today" if d == 0 else "Tomorrow" if d == 1 else ""


# --------------------------------------------------------------------------
# sign-ups: on this site with questions the club picks, or a link to its own page
# --------------------------------------------------------------------------
# id: (label, type, what to type)
ASKS = {
    "year": ("Year", "one", ["1st", "2nd", "3rd", "4th", "PG"]),
    "course": ("Course or branch", "text", "Computer Science"),
    "roll": ("Student ID", "text", "Roll number or USN"),
    "phone": ("Phone", "tel", "+91"),
    "age": ("Age", "number", ""),
    "college": ("College", "text", ""),
    "why": ("Why this club?", "long", ""),
}
Q_TYPES = [("text", "Short answer"), ("long", "Long answer"), ("one", "Pick one"), ("many", "Pick any"), ("yes", "Yes or no")]
MAX_OWN = 8


def clean_url(value: str) -> str:
    """A normal web address, or nothing. Adds https:// when it was left out."""
    url = clean(value, 400)
    if url and not re.match(r"[a-z][a-z0-9+.-]*:", url, re.I):
        url = "https://" + url
    try:
        host = urllib.parse.urlsplit(url).hostname or ""
    except ValueError:
        return ""
    ok = re.match(r"https?://", url, re.I) and "." in host.strip(".") and not re.search(r"[\s<>\"']", url)
    return url if ok else ""


def link_host(url: str) -> str:
    host = (urllib.parse.urlsplit(url).hostname or "").removeprefix("www.")
    return "Google Forms" if host == "forms.gle" or url.startswith("https://docs.google.com/forms") else host


def signup_of(row) -> dict:
    """The saved sign-up settings of an event or a club."""
    try:
        cfg = json.loads(row["signup"] or "")
    except (ValueError, IndexError):
        cfg = {"asks": {} if "club_id" in row.keys() else {"year": 2, "why": 1}}
    return {"mode": cfg.get("mode", "site"), "link": cfg.get("link", ""), "asks": cfg.get("asks", {}), "own": cfg.get("own", [])}


def read_signup(form) -> tuple:
    """Settings from the club's form, and what is wrong with them (or nothing)."""
    cfg = {"mode": "link" if form.get("su_mode") == "link" else "site", "link": clean_url(form.get("su_link", "")), "asks": {}, "own": []}
    err = ""
    if cfg["mode"] == "link" and not cfg["link"]:
        cfg["link"] = clean(form.get("su_link", ""), 400)
        err = "Paste the full link to your sign-up page, for example https://forms.gle/abc123."
    for k in ASKS:
        if form.get("su_ask_" + k) in ("1", "2"):
            cfg["asks"][k] = int(form["su_ask_" + k])
    for i in range(MAX_OWN):
        q = clean(form.get(f"su_q{i}", ""), 120)
        if not q:
            continue
        kind = form.get(f"su_t{i}") if form.get(f"su_t{i}") in dict(Q_TYPES) else "text"
        opts = list(dict.fromkeys(clean(o, 60) for o in re.split(r"[,\n]", form.get(f"su_o{i}", "")) if o.strip()))[:12]
        if kind in ("one", "many") and len(opts) < 2:
            err = err or f"\u201c{q}\u201d needs at least two choices, with a comma between them."
        cfg["own"].append({"q": q, "type": kind, "options": opts, "must": bool(form.get(f"su_m{i}"))})
    return cfg, err


def signup_editor(cfg: dict, club: bool = False) -> str:
    """Where a club chooses how people sign up and what to ask them."""
    link = cfg["mode"] == "link"
    rows = ""
    for k, (label, _, _) in ASKS.items():
        if k == "why" and not club:
            continue
        at = cfg["asks"].get(k, 0)
        rows += f'<fieldset class="su-row"><legend>{label}</legend>' + "".join(
            f'<label><input type="radio" name="su_ask_{k}" value="{n}"{" checked" if n == at else ""}><span>{w}</span></label>'
            for n, w in enumerate(("Don\u2019t ask", "Optional", "Required"))) + "</fieldset>"
    own = ""
    for i in range(MAX_OWN):
        q = cfg["own"][i] if i < len(cfg["own"]) else {"q": "", "type": "text", "options": [], "must": False}
        own += f"""<div class="su-q"{' data-empty' if not q["q"] else ''}>
        <label class="field su-q-text"><span>Your question {i + 1}</span><input name="su_q{i}" maxlength="120" value="{esc(q['q'])}" placeholder="{'Have you done this before?' if i % 2 else 'What should we call your team?'}"></label>
        <label class="field"><span>Answer</span><select name="su_t{i}">{''.join(f'<option value="{t}"{" selected" if t == q["type"] else ""}>{w}</option>' for t, w in Q_TYPES)}</select></label>
        <label class="field su-opts"><span>Choices, with commas between them</span><input name="su_o{i}" maxlength="800" value="{esc(', '.join(q['options']))}" placeholder="Veg, Non-veg, Vegan"></label>
        <label class="check"><input type="checkbox" name="su_m{i}" value="1"{' checked' if q['must'] else ''}> Required</label>
      </div>"""
    return f"""<div class="su">
    <fieldset class="field picks su-mode"><legend>Where do students {'apply' if club else 'sign up'}?</legend>
      <label><input type="radio" name="su_mode" value="site"{'' if link else ' checked'}><span>Here on Clubbb</span></label>
      <label><input type="radio" name="su_mode" value="link"{' checked' if link else ''}><span>On our own page</span></label></fieldset>
    <div class="su-link"><label class="field"><span>Link to your page or Google Form</span><input name="su_link" type="text" inputmode="url" maxlength="400" value="{esc(cfg['link'])}" placeholder="https://forms.gle/..." autocomplete="off"></label>
      <p class="muted small">Students get one button that opens this link. Their answers stay on your page, so they will not be listed here.</p></div>
    <div class="su-site"><p class="su-h">What do you want to know?</p>
      <p class="muted small">Name and email are always asked.</p>
      <div class="su-rows">{rows}</div>
      <p class="su-h">Your own questions</p>
      <div class="su-own">{own}</div>
      <button class="btn btn-ghost su-add" type="button" hidden>+ Add a question</button></div>
  </div>"""


def questions(cfg: dict) -> list:
    """Every extra question to ask: (field name, label, type, options or hint, required)."""
    out = [("a_" + k, ASKS[k][0], ASKS[k][1], ASKS[k][2], cfg["asks"][k] == 2) for k in ASKS if k != "why" and cfg["asks"].get(k)]
    out += [(f"q{i}", q["q"], "one" if q["type"] == "yes" else q["type"], ["Yes", "No"] if q["type"] == "yes" else q["options"], q["must"]) for i, q in enumerate(cfg["own"])]
    if cfg["asks"].get("why"):
        out.append(("a_why", ASKS["why"][0], "long", "", cfg["asks"]["why"] == 2))
    return out


def ask_fields(cfg: dict, form=None) -> str:
    """Name, email and the club's questions, keeping what was typed if something was wrong."""
    f = form or {}
    v = lambda k: esc(f.get(k, ""))
    out = (f'<label class="field"><span>Name</span><input name="name" required maxlength="80" autocomplete="name" value="{v("name")}"></label>'
           f'<label class="field"><span>Email</span><input name="email" type="email" required maxlength="120" autocomplete="email" value="{v("email")}"></label>')
    for name, label, kind, extra, must in questions(cfg):
        head = esc(label) + ("" if must else ' <i class="opt">optional</i>')
        req = " required" if must else ""
        if kind == "one":
            out += f'<fieldset class="field picks"><legend>{head}</legend>' + "".join(
                f'<label><input type="radio" name="{name}" value="{esc(o)}"{req}{" checked" if f.get(name) == o else ""}><span>{esc(o)}</span></label>' for o in extra) + "</fieldset>"
        elif kind == "many":
            out += f'<fieldset class="field picks"><legend>{head}</legend>' + "".join(
                f'<label><input type="checkbox" name="{name}_{j}" value="1"{" checked" if f.get(f"{name}_{j}") else ""}><span>{esc(o)}</span></label>' for j, o in enumerate(extra)) + "</fieldset>"
        elif kind == "long":
            out += f'<label class="field"><span>{head}</span><textarea name="{name}" rows="3" maxlength="800"{req}>{v(name)}</textarea></label>'
        else:
            hint = f' placeholder="{esc(extra)}"' if extra and isinstance(extra, str) else ""
            more = {"tel": ' type="tel" autocomplete="tel" maxlength="20"', "number": ' type="number" min="10" max="99"'}.get(kind, ' maxlength="200"')
            out += f'<label class="field"><span>{head}</span><input name="{name}"{more}{hint}{req} value="{v(name)}"></label>'
    return out


def read_answers(cfg: dict, form) -> tuple:
    """[[question, answer], ...] as asked at the time, and what is missing (or nothing)."""
    out = []
    for name, label, kind, extra, must in questions(cfg):
        if kind == "many":
            a = ", ".join(o for j, o in enumerate(extra) if form.get(f"{name}_{j}"))
        else:
            a = clean(form.get(name, ""), 800 if kind == "long" else 200)
        if kind == "one" and a not in extra:
            a = ""
        if a and kind == "number" and not (a.isdigit() and 10 <= int(a) <= 99):
            return [], f"{label} should be a number."
        if a and kind == "tel" and not re.fullmatch(r"\+?[\d ()-]{7,20}", a):
            return [], "That phone number does not look right."
        if must and not a:
            return [], f"Please answer: {label}"
        if a:
            out.append([label, a])
    return out, ""


def out_button(url: str, words: str) -> str:
    return (f'<div class="form go-out"><a class="btn" href="{esc(url)}" target="_blank" rel="noopener noreferrer">{words}</a>'
            f'<p class="muted small">Opens {esc(link_host(url))} in a new tab.</p></div>')


def rsvp_count(con, eid):
    return con.execute("select count(*) from rsvps where event_id=? and waiting=0", (eid,)).fetchone()[0]


def is_over(ev) -> bool:
    return (event_span(ev["starts_at"], ev["ends_at"])[1] or datetime.max) <= datetime.now()


def fill_seats(con, eid) -> list:
    """Give free seats to the waiting list, longest wait first. The caller holds the write lock and commits."""
    ev = con.execute("select * from events where id=?", (eid,)).fetchone()
    if not ev or ev["cancelled"] or is_over(ev):
        return []
    free = ev["capacity"] - rsvp_count(con, eid) if ev["capacity"] else -1        # -1: no limit
    if ev["capacity"] and free <= 0:
        return []
    lucky = con.execute("select * from rsvps where event_id=? and waiting=1 order by id limit ?", (eid, free)).fetchall()
    for r in lucky:
        con.execute("update rsvps set waiting=0 where id=?", (r["id"],))
        add_reminder(con, eid, r["email"])
        queue_mail(con, r["email"], f"You have a seat: {ev['title']}",
                   f"A seat opened up, and it is yours.\n\n{event_lines(ev)}\n\nCannot make it? Give the seat to the next person: {SITE_URL}/seat/{r['token']}\n")
    return lucky


def event_lines(ev) -> str:
    return f"{ev['title']}\n{fmt_dt(ev['starts_at'])} · {ev['venue'] or 'Venue to be announced'}\n{SITE_URL}/e/{ev['id']}"


def queue_mail(con, to: str, subject: str, body: str) -> None:
    """Email waits in the database until it is sent, so nobody waits for the mail server and a restart loses nothing."""
    if EMAIL_ON:
        con.execute("insert into outbox(email,subject,body,created_at) values(?,?,?,?)", (to, subject, body, now()))


def tell_everyone(con, ev, subject: str, text: str) -> int:
    """Email everyone with a seat, on the waiting list, or with a reminder. Returns how many people that is."""
    emails = {r[0].lower() for r in con.execute("select email from rsvps where event_id=? union select email from reminders where event_id=?", (ev["id"], ev["id"]))}
    for to in sorted(emails):
        queue_mail(con, to, subject, text)
    return len(emails)


# --------------------------------------------------------------------------
# html helpers
# --------------------------------------------------------------------------
def esc(value) -> str:
    return html.escape(str(value if value is not None else ""), quote=True)


def paragraphs(text: str) -> str:
    blocks = [b.strip() for b in (text or "").split("\n\n") if b.strip()]
    return "".join(f"<p>{esc(b)}</p>" for b in blocks) or "<p>No description yet.</p>"


def fmt_dt(value: str, with_time=True) -> str:
    try:
        dt = datetime.fromisoformat(value)
    except Exception:
        return esc(value)
    return dt.strftime("%a %d %b · %H:%M") if with_time else dt.strftime("%a %d %b %Y")


def safe_accent(value: str) -> str:
    return value if re.fullmatch(r"#[0-9a-fA-F]{6}", value or "") else "#8fa68e"

# href, label in the row, big word on the stage, script word over it
MENU = [
    ("/clubs", "Clubs", "Clubs", "find your people"),
    ("/events", "Events", "Events", "what is on"),
    ("/registrations", "Club registrations", "Join", "who is hiring"),
    ("/register", "How to register", "Register", "start one"),
    ("/contact", "Contact us", "Contact", "say hello"),
    ("/login", "Login", "Login", "clubs and events"),
]


def initials(name: str) -> str:
    return "".join(w[0] for w in (name or "?").split()[:2]).upper()


def layout(title: str, body: str, active: str = "", description: str = "", home: bool = False) -> str:
    cur = lambda href: " aria-current=page" if href.strip("/") == active else ""
    menu, me = list(MENU), getattr(REQ, "me", None)
    if me:                                            # whoever is logged in gets their own page in the menu
        menu.insert(3, ("/club", esc(me["name"]) if len(me["name"]) <= 20 else "My club", "", "your dashboard"))
    listed = "".join(
        f'<li style="--i:{i}"><a href="{href}" data-bloom{cur(href)}><span class="m-num">0{i + 1}</span>'
        f'<span class="m-label">{label}</span><span class="m-sub">{script}</span></a></li>'
        for i, (href, label, word, script) in enumerate(menu)
    )
    return f"""<!DOCTYPE html>
<html lang="en" data-theme="neon" data-mode="dark">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>{esc(title)} · Clubbb</title>
<meta name="description" content="{esc(description or "Every club on campus, in one place.")}">
<meta name="theme-color" content="#0b0b0c">
<meta name="darkreader-lock">
<meta name="color-scheme" content="dark light">
<link rel="icon" href="/static/favicon.svg" type="image/svg+xml">
<link rel="preload" href="/static/fonts/Panchang-Variable.woff2" as="font" type="font/woff2" crossorigin>
<link rel="stylesheet" href="/static/style.css">
<script src="/static/mode.js"></script>
</head>
<body{' data-home' if home else ''}>
<header class="top">
  <button class="menu-btn" type="button" aria-expanded="false" aria-controls="menu" aria-label="Open menu"><span class="bars"><span></span><span></span><span></span></span><span class="label">Menu</span></button>
  <a class="brand" href="/" data-bloom>Clubbb</a>
</header>
<nav id="menu" class="menu" aria-hidden="true" inert>
  <ol class="menu-list{' has-own' if me else ''}">{listed}</ol>
  <div class="menu-foot">
    <div class="themes modes" role="group" aria-label="Light or dark"><button type="button" data-mode-set="light">Light</button><button type="button" data-mode-set="dark">Dark</button></div>
  </div>
</nav>
<main>
{body}
</main>
<footer class="foot mono">
  <span>Clubbb · student run · not affiliated with any institution</span>
  <a href="/contact" data-bloom>Contact</a>
</footer>
<script src="/static/portal.js"></script>
</body>
</html>"""


def glitch_title(text: str, cls: str = "") -> str:
    """A page heading: one line per word, each sliced and echoed. Screen readers get the plain text."""
    words = (text or "").split() or [""]
    size = max(len(w) for w in words)
    lines = "".join(f'<span class="gt-line"><span class="gt-echo">{esc(w)}</span><span class="gt-echo e2">{esc(w)}</span>{glitch(w, "g2")}</span>' for w in words)
    return f'<h1 class="gt {cls}" style="--len:{size};--rows:{len(words)}"><span class="sr-only">{esc(text)}</span><span class="gt-in" aria-hidden="true">{lines}</span></h1>'


def sub_deco() -> str:
    """Texture, dots and sparkles behind the headings of the inner pages."""
    spots = [(9, 24, 30), (22, 68, 18), (31, 15, 14), (46, 80, 24), (63, 12, 20), (74, 74, 36), (86, 22, 24), (93, 58, 16), (5, 82, 14), (56, 90, 12)]
    sparks = "".join(f'<span class="nh-spark" style="left:{x}%;top:{y}%;width:{w}px;animation-delay:-{k * 0.7 % 3.2:.1f}s">{SPARK}</span>' for k, (x, y, w) in enumerate(spots))
    return f'<div class="neon-hero" aria-hidden="true"><div class="nh-tex"></div><div class="nh-dots d1"></div><div class="nh-dots d2"></div>{sparks}</div>'


def melt_deco() -> str:
    """Behind the headings of the form pages: a melted colour gradient under a warped wire grid."""
    return '<div class="neon-hero melt" aria-hidden="true"><div class="nh-tex"></div><div class="ml-glow"></div><div class="ml-warp"></div></div>'


def hero(word: str, kicker: str = "", fill: float = 0.34, tall: bool = False, cue: str = "Scroll", script: str = "", deco: str = "", look: str = "") -> str:
    return f"""<section class="intro{' intro-tall' if tall else ''}{' has-deco' if deco else ' has-tex'}" data-intro>
  <div class="intro-stage">
    {deco or sub_deco()}
    {f'<p class="kicker mono">{esc(kicker)}</p>' if kicker else ''}
    {f'<h1 class="sr-only neon-title">{esc(word)}</h1>' if deco else glitch_title(word, look)}
    {f'<p class="neon-script" aria-hidden="true">{esc(script)}</p>' if script else ''}
    {f'<p class="cue mono"><span>{cue}</span></p>' if cue else ''}
  </div>
</section>"""


SPARK = '<svg viewBox="0 0 40 40"><path d="M20 0C21 13 27 19 40 20 27 21 21 27 20 40 19 27 13 21 0 20 13 19 19 13 20 0Z"/></svg>'


def neon_deco(n_clubs: int, n_open: int) -> str:
    """Layers for the Neon landing page: texture, chrome object, ring text, sparkles."""
    ring = "Every club on campus · one portal · find your people · "
    sparks = "".join(f'<span class="nh-spark s{i}">{SPARK}</span>' for i in range(7))
    return f"""<div class="neon-hero" aria-hidden="true">
  <div class="nh-tex"></div>
  <div class="nh-dots d1"></div><div class="nh-dots d2"></div>
  <canvas class="nh-gl"></canvas><div class="nh-blob"></div><div class="nh-still"></div>
  <svg class="nh-ring" viewBox="0 0 400 400"><defs><path id="nh-circle" d="M200 200m-160 0a160 160 0 1 1 320 0a160 160 0 1 1 -320 0"/></defs>
    <text><textPath href="#nh-circle">{esc(ring * 2)}</textPath></text></svg>
  {sparks}
  <span class="nh-meta l mono">Nº{datetime.now():%m} · {datetime.now():%Y}</span>
  <span class="nh-meta r mono">{n_clubs} clubs · {n_open} recruiting</span>
</div>"""


def glitch(word: str, cls: str) -> str:
    """A word cut into horizontal slices, each pushed sideways. (from top %, to %, shift in em)"""
    cuts = [(-20, 19, 0), (19, 31, .09), (31, 46, -.05), (46, 53, .2), (53, 70, 0), (70, 79, -.13), (79, 125, .03)]
    return f'<span class="gl {cls}" aria-hidden="true">' + "".join(
        f'<i style="--a:{a}%;--b:{100 - b}%;--x:{x}em;--d:{k}">{esc(word)}</i>' for k, (a, b, x) in enumerate(cuts)) + "</span>"


def event_poster(e) -> str:
    """The next event as a poster. A 6 x 8 grid lies over the art; some cells show the wrong piece of it,
    zoomed or recoloured. Hover or focus puts every cell back."""
    a, b = event_span(e["starts_at"], e["ends_at"])
    day, mon = (f"{a:%d}", f"{a:%b}") if a else ("··", "")
    art = e["poster"] or e["cover"]
    cover = f'<image href="{esc(art)}" width="600" height="{800 if e["poster"] else 640}" preserveAspectRatio="xMidYMid {"meet" if e["poster"] else "slice"}"/>' if art else ""
    high = 800 if e["poster"] else 640          # an uploaded poster gets a taller frame, so it is shown whole
    # column, row, columns wide, shift x, shift y, zoom, palette
    cells = [(0, 1, 2, 70, 0, 1, 0), (3, 0, 1, -90, 60, 1, 1), (5, 1, 1, -60, 40, 2, 2), (2, 2, 1, 40, -50, 1, 1), (4, 2, 2, -80, 0, 1, 0),
             (0, 3, 1, 130, 20, 3, 3), (3, 3, 2, 50, 10, 1, 2), (1, 4, 1, 60, 0, 1, 1), (2, 4, 1, 0, 0, 4, 0), (5, 4, 1, -150, -30, 1, 3),
             (0, 5, 3, -45, 0, 1, 0), (4, 5, 1, 40, -90, 2, 1), (3, 6, 1, -30, -110, 1, 2), (5, 6, 1, -210, -60, 1, 1), (1, 6, 1, 90, -80, 3, 3), (2, 7, 2, 20, -190, 1, 0)]
    if e["poster"]:                              # shift pieces of the poster itself, no recolouring
        cells = [(c, r_, w, dx, dy // 2, min(z, 2), 0) for c, r_, w, dx, dy, z, _ in cells] + [(0, 8, 2, 60, -40, 1, 0), (4, 9, 2, -70, -30, 1, 0)]
    grid = "".join(
        f'<svg class="gc p{p}" style="--d:{k * 7 % 16}" x="{c * 100}" y="{r * 80}" width="{w * 100}" height="80" '
        f'viewBox="{c * 100 + dx} {r * 80 + dy} {w * 100 / z:g} {80 / z:g}"><use href="#ev-art"/></svg>'
        for k, (c, r, w, dx, dy, z, p) in enumerate(cells))
    lines = "".join(f"M{x * 100} 0V{high}" for x in range(1, 6)) + "".join(f"M0 {y * 80}H600" for y in range(1, high // 80))
    date = "" if art else f"""<text class="ev-mon" x="300" y="180" text-anchor="middle">{mon}</text>
    <text class="ev-day" x="300" y="540" text-anchor="middle" textLength="540" lengthAdjust="spacingAndGlyphs">{day}</text>"""
    when = f"{a:%a %d %b · %H:%M}–{b:%H:%M}" if a else ""
    return f"""<a class="ev-poster{' has-poster' if e["poster"] else ''}" href="/e/{e['id']}" data-bloom>
  <svg class="ev-grid" viewBox="0 0 600 {high}" aria-hidden="true"><defs><g id="ev-art">
    <rect class="ev-bg" x="-300" y="-300" width="1200" height="1300"/>{cover}{date}</g></defs>
    <use href="#ev-art"/>{grid}<path class="ev-lines" d="{lines}"/></svg>
  <span class="ev-copy"><span class="mono">Next up · {esc(e['kind'])}</span><strong>{esc(e['title'])}</strong>
    <span class="ev-by">{esc(e['club_name'])}, {esc(e['venue'] or 'venue to be announced')}</span>
    <span class="ev-foot mono"><span>{when}</span><span>Save a seat →</span></span></span>
</a>"""


def interlude(event) -> str:
    """Neon home page: upright poster type beside the next event."""
    echo = "".join(f'<span style="--e:{k}">People</span>' for k in range(1, 5))
    # sparkles carried over from the landing: (left %, top %, size px), fewer and fainter further down
    trail = [(12, 2, 30), (31, 4, 14), (52, 1.5, 22), (71, 4, 40), (90, 2, 16), (22, 8, 20), (44, 9, 34), (63, 8, 12), (84, 10, 24),
             (7, 14, 16), (36, 16, 26), (57, 15, 30), (94, 17, 18), (3, 23, 24), (47, 22, 16), (58, 26, 34), (96, 27, 26), (32, 30, 20),
             (53, 34, 22), (4, 36, 14), (92, 38, 30), (41, 42, 28), (61, 44, 14), (14, 48, 32), (78, 49, 22), (34, 53, 16), (55, 56, 30),
             (90, 58, 18), (8, 61, 22), (68, 63, 26), (43, 67, 14), (85, 71, 24), (24, 73, 18), (60, 77, 16), (76, 82, 14), (38, 86, 12)]
    sparks = "".join(f'<span class="nh-spark" style="left:{x}%;top:{y}%;width:{w}px;animation-delay:-{k * 0.7 % 3.2:.1f}s">{SPARK}</span>'
                     for k, (x, y, w) in enumerate(trail))
    return f"""<section class="interlude">
  <div class="il-sparks" aria-hidden="true">{sparks}</div>
  <p class="sr-only">Find your people. Make some noise.</p>
  <div class="il-poster">
    <div class="il-tilt" aria-hidden="true">{glitch("Find your", "g1")}<div class="il-people"><div class="il-echo">{echo}</div>{glitch("People", "g2")}</div></div>
    <svg class="il-wave" aria-hidden="true" viewBox="0 0 300 1300"><path id="il-path" d="M70 10C290 230 250 420 120 640S20 1030 190 1290" fill="none"/>
      <text><textPath href="#il-path" startOffset="1%">Make&#160; some&#160; noise</textPath></text></svg>
    {event_poster(event) if event else '<span class="il-side">every club on campus, one portal</span>'}
  </div>
</section>"""


def page_hero(word: str, kicker: str = "", script: str = "", look: str = "") -> str:
    """Short heading for inner pages (no scroll stage)."""
    return f"""<section class="page-hero">
  {melt_deco()}
  {f'<p class="kicker mono">{esc(kicker)}</p>' if kicker else ''}
  {glitch_title(word, ("gt-page " + look).strip())}
  {f'<p class="neon-script" aria-hidden="true">{esc(script)}</p>' if script else ''}
</section>"""


HOME_DAYS = {"event": 14, "outside": 7}   # how long a highlight stays on the home page
PLACES = ["1st", "2nd", "3rd"]


def hl_rows(con, where: str, args=()):
    return con.execute(
        "select h.*, c.name as club_name, c.slug as club_slug, c.accent as club_accent, c.role as club_role, e.starts_at as event_start "
        "from highlights h join clubs c on c.id=h.club_id left join events e on e.id=h.event_id "
        f"where {where} order by h.created_at desc", args).fetchall()


def hl_card(h, show_club=True, i=0) -> str:
    photos = json.loads(h["photos"] or "[]")
    winners = json.loads(h["winners"] or "[]")
    when = fmt_dt(h["event_start"], with_time=False) if h["event_start"] else fmt_dt(h["created_at"], with_time=False)
    if photos:
        more = f'<span class="hl-more mono">+{len(photos) - 1}</span>' if len(photos) > 1 else ""
        vis = (f'<button type="button" class="hl-photo" data-gallery=\'{esc(json.dumps(photos))}\' aria-label="Open photos">'
               f'<img src="{esc(photos[0])}" alt="" loading="lazy">{more}</button>')
    else:
        top = next((w["place"] for w in winners if w["place"] in PLACES), "")
        vis = f'<span class="hl-photo hl-empty">{esc(top or "Wow")}</span>'
    wl = "".join(f'<li><span class="mono">{esc(w["place"])}</span>{esc(w["name"])}</li>' for w in winners[:6])
    kind = {"outside": "Outside event", "memory": "Memory"}.get(h["kind"], "Club event")
    by = host_link(h) if show_club else ""
    return f"""<article class="hl" data-reveal style="--club:{safe_accent(h['club_accent'])};--i:{i}">
  {vis}
  <div class="hl-body">
    <p class="hl-kick mono">{kind} · {when}{(' · ' + by) if by else ''}</p>
    <h3>{esc(h['title'])}</h3>
    {f'<ol class="hl-winners">{wl}</ol>' if wl else ''}
    {f'<p class="hl-cap">{esc(h["caption"])}</p>' if h['caption'] else ''}
  </div>
</article>"""


def moments_section(rows, title="Moments", sub="", show_club=True) -> str:
    if not rows:
        return ""
    return f"""<section class="moments" id="moments" data-branch data-label="{esc(title)}">
  <div class="moments-head" data-reveal><h2>{glitch(title, "g2")}<span class="sr-only">{esc(title)}</span></h2><p>{esc(sub)}</p></div>
  <div class="moments-row">{''.join(hl_card(h, show_club, i) for i, h in enumerate(rows))}</div>
</section>"""


def club_event_counts(con) -> dict:
    nowiso = datetime.now().strftime("%Y-%m-%dT%H:%M")
    return {r[0]: r[1] for r in con.execute("select club_id, count(*) from events where starts_at>=? and cancelled='' group by club_id", (nowiso,))}


def excerpt(text: str, n: int = 150) -> str:
    t = re.sub(r"\s+", " ", text or "").strip()
    return t if len(t) <= n else t[:n].rsplit(" ", 1)[0] + "…"


def card_reveal(cover: str, lines: list, desc: str) -> str:
    """The panel that slides up on hover: details over the photo or the card."""
    pic = '<span class="reveal-shade"></span>' if cover else ''
    meta = "".join(f'<span class="mono">{l}</span>' for l in lines if l)
    return f'<span class="card-reveal">{pic}<span class="reveal-text">{meta}<span class="reveal-desc">{esc(desc)}</span><span class="reveal-go mono">Open →</span></span></span>'


def club_card3d(c, n_events: int = 0) -> str:
    keys = c.keys()
    cover = c["cover"] or c["poster"] or ""
    lines = [esc(c["category"]), f"{n_events} upcoming event{'s' if n_events != 1 else ''}" if n_events else "",
             "Taking applications" if c["join_open"] else ""]
    return f"""<a class="card3d{' has-img' if cover else ''}" href="/c/{esc(c['slug'])}" data-bloom style="--club:{safe_accent(c['accent'])}">
  <span class="card-vis" data-initials="{esc(initials(c['name']))}">{f'<img class="card-img" src="{esc(cover)}" alt="" loading="lazy" decoding="async">' if cover else f''}
  {card_reveal(cover, lines, excerpt(c['about']) or c['tagline'])}</span>
  <span class="card-copy">
    <span class="card-kick mono">Club · {esc(c['category'])}</span>
    <strong>{esc(c['name'])}</strong>
    <span class="card-desc">{esc(c['tagline'] or 'A student club on campus.')}</span>
  </span>
</a>"""


def event_card3d(e) -> str:
    try:
        dt = datetime.fromisoformat(e["starts_at"])
        day, mon = dt.strftime("%d"), dt.strftime("%b · %H:%M")
    except Exception:
        day, mon = "··", ""
    off = bool(e["cancelled"])
    soon = "Cancelled" if off else when_label(e["starts_at"])
    a, b = event_span(e["starts_at"], e["ends_at"])
    when = f"{a:%a %d %b · %H:%M}–{b:%H:%M}" if a else ""
    going = e["going"] if "going" in e.keys() else 0
    lines = [when, esc(e["venue"] or "Venue to be announced"),
             f"{going} going" + (f" of {e['capacity']}" if e["capacity"] else "") if going or e["capacity"] else ""]
    cover = e["cover"] or e["poster"] or ""
    return f"""<a class="card3d{' has-img' if cover else ''}" href="/e/{e['id']}" data-bloom style="--club:{safe_accent(e['club_accent'])}">
  <span class="card-vis" data-initials="{day}">{f'<img class="card-img" src="{esc(cover)}" alt="" loading="lazy" decoding="async">' if cover else f''}<span class="card-date mono">{esc(mon)}</span>{f'<span class="card-soon mono">{soon}</span>' if soon else ''}
  {card_reveal(cover, lines, excerpt(e["description"]))}</span>
  <span class="card-copy">
    <span class="card-kick mono">{"Cancelled" if off else "Event"} · {esc(e['kind'])}</span>
    <strong>{esc(e['title'])}</strong>
    <span class="card-desc">{esc(e['club_name'])}</span>
  </span>
</a>"""


def spiral(cards: list, title: str, empty: str) -> str:
    if not cards:
        return f'<section class="spiral-empty"><p class="mono">{esc(empty)}</p></section>'
    n = len(cards)
    return f"""<section class="spiral" data-spiral style="--n:{n}">
  <div class="spiral-stage">
    <p class="spiral-title" aria-hidden="true">{esc(title)}</p>
    <div class="helix">{''.join(cards)}</div>
    <div class="spiral-hud mono"><span class="spiral-idx">01 / {n:02d}</span><span class="spiral-track"><span class="spiral-bar"></span></span></div>
  </div>
</section>"""


def page_home(con):
    clubs = approved_clubs(con)
    events = [e for e in upcoming_events(con, 40) if not e["cancelled"]]
    counts = club_event_counts(con)
    mixed = []
    for i in range(max(len(clubs), len(events[:8]))):
        if i < len(clubs):
            mixed.append(club_card3d(clubs[i], counts.get(clubs[i]["id"], 0)))
        if i < len(events[:8]):
            mixed.append(event_card3d(events[i]))
    body = f"""
{hero("Welcome", "Clubbb · the campus portal", 0.36, tall=True, script="to the portal", deco=neon_deco(len(clubs), sum(1 for c in clubs if c["join_open"])))}
{interlude(events[0] if events else None)}
{spiral(mixed, "Clubs & Events", "Nothing here yet. Register the first club.")}
{moments_section(hl_rows(con, "h.home_until >= ? and c.status='approved'", (now(),))[:12], "Moments", "Winners and memories from the last two weeks")}
<section class="doors" data-branch data-label="Enter">
  <a class="door" href="/clubs" data-bloom data-reveal>
    <span class="door-num mono">01</span>
    <span class="door-word">Clubs</span>
    <span class="door-desc">{len(clubs)} clubs, each with a page of its own. Find your people, see what they make, and apply to join.</span>
    <span class="door-go mono">Enter →</span>
  </a>
  <a class="door" href="/events" data-bloom data-reveal>
    <span class="door-num mono">02</span>
    <span class="door-word">Events</span>
    <span class="door-desc">{len(events)} upcoming hackathons, talks, workshops and meets, in one place. Save a seat in a few seconds.</span>
    <span class="door-go mono">Enter →</span>
  </a>
</section>
"""
    return 200, layout("Welcome", body, "", home=True)


def club_history(con, c, limit: int = 6) -> list:
    """What the club has done, newest first: past events and outside results, with who won."""
    nowiso = datetime.now().strftime("%Y-%m-%dT%H:%M")
    hls = con.execute("select * from highlights where club_id=?", (c["id"],)).fetchall()
    podium = lambda h: [w for w in json.loads(h["winners"] or "[]") if w.get("place") in PLACES]
    wins = {}
    for h in hls:
        if h["event_id"]:
            wins.setdefault(h["event_id"], []).extend(podium(h))
    items = [(e["starts_at"], f'<a href="/e/{e["id"]}" data-bloom>{esc(e["title"])}</a>', wins.get(e["id"], []))
             for e in con.execute("select id, title, starts_at from events where club_id=? and starts_at<? and cancelled=''", (c["id"], nowiso))]
    items += [(h["created_at"], esc(h["title"]), podium(h)) for h in hls if not h["event_id"]]
    return sorted(items, key=lambda x: x[0], reverse=True)[:limit]


def club_poster(c, n: int) -> str:
    """The club's own poster, or one drawn from its name, category and tagline."""
    if c["poster"]:
        return f'<img class="own-poster" src="{esc(c["poster"])}" alt="" loading="lazy" decoding="async">'
    k = n % 5 + 1
    return f"""<div class="reg-poster cp n{k}" aria-hidden="true" style="--len:{longest(c['name'])}">
    <span class="rp-top mono"><span>{esc(c['category'])}</span><span>Clubbb {(c['created_at'] or '')[:4]}</span></span>
    <span class="rp-mark">{f"<i>{esc(c['name'][:1])}</i>" * 4}</span>
    <strong>{esc(c['name'])}</strong><span class="rp-tag">{esc(c['tagline'] or '')}</span></div>"""


def club_photos(con, c) -> list:
    """Every photo the club has shared, newest first."""
    out = []
    for row in con.execute("select photos, created_at as t from highlights where club_id=? union all "
                           "select photos, starts_at from events where club_id=? order by t desc", (c["id"], c["id"])):
        out += [u for u in json.loads(row["photos"] or "[]") if u not in out]
    return out


def club_story(con, c, n: int = 0, full: bool = False, links: str = "") -> str:
    """What a club is about, and its history."""
    slug = esc(c["slug"])
    since = parse_dt(c["created_at"]) or datetime.now()
    if full:
        photos = club_photos(con, c)
        past = [e for e in past_events(con, 40, c["id"])]
        extra = con.execute("select * from highlights where club_id=? and kind='outside'", (c["id"],)).fetchall()
        rows = [(e["starts_at"], past_row(e, False)) for e in past]
        for h in extra:
            d = parse_dt(h["created_at"]) or datetime.now()
            won = "".join(f'<li><b>{esc(w["place"])}</b> {esc(w["name"])}</li>' for w in json.loads(h["winners"] or "[]"))
            rows.append((h["created_at"], f'''<li class="pe" data-reveal><time class="pe-date"><b>{d:%d}</b><span>{d:%b %Y}</span></time>
  <div class="pe-main"><h3 style="--len:{longest(h['title'])}">{esc(h['title'])}</h3><p class="pe-by">Outside event</p></div>
  <div class="pe-more"><p>{esc(h['caption'])}</p>{f'<ol class="pe-won">{won}</ol>' if won else ''}</div>{photo_strip(json.loads(h['photos'] or '[]'), h['title'], 5)}</li>'''))
        rows.sort(key=lambda x: x[0], reverse=True)
        return f"""<article class="tale" style="--hot:var(--n{n % 5 + 1})">
  <div class="tale-side" data-reveal>{poster_figure(c["poster"], c["name"], "is-own") or club_poster(c, n)}</div>
  <div class="tale-text" data-reveal><p class="tale-tag">{esc(c["tagline"] or "")}</p><div class="tale-body">{paragraphs(c["about"])}</div>{f'<p class="tale-links">{links}</p>' if links else ''}</div>
  {f'<div class="tale-photos" data-reveal>{photo_strip(photos, c["name"], 8)}</div>' if photos else ''}
</article>
<section class="past tale-past" id="history"><div class="moments-head" data-reveal><h2>{glitch("History", "g2")}<span class="sr-only">History</span></h2><p>{len(rows)} event{'s' if len(rows) != 1 else ''} so far</p></div>
  <ol class="pe-list">{''.join(r for _, r in rows)}<li class="pe pe-start" data-reveal><time class="pe-date"><b>{since:%d}</b><span>{since:%b %Y}</span></time><div class="pe-main"><h3>Joined Clubbb</h3></div></li></ol></section>"""
    rows = ""
    for when, title, won in club_history(con, c, 3):
        win = f'<span class="st-win">{esc(won[0]["place"])} · {esc(won[0]["name"])}</span>' if won else ""
        rows += f'<li><time class="mono">{fmt_dt(when, with_time=False)}</time><span>{title}{win}</span></li>'
    rows += f'<li class="st-start"><time class="mono">{since:%a %d %b %Y}</time><span>Joined Clubbb</span></li>'
    return f"""<article class="story" style="--hot:var(--n{n % 5 + 1})" data-reveal>
  <a class="st-poster" href="/c/{slug}" data-bloom tabindex="-1" aria-hidden="true">{club_poster(c, n)}</a>
  <div class="st-about"><h3 class="st-name" style="--len:{longest(c['name'])}"><a href="/c/{slug}" data-bloom>{esc(c["name"])}</a></h3><p class="st-tag">{esc(c["tagline"] or "")}</p>
    <div class="st-text"><p>{esc(excerpt(c["about"], 260))}</p></div>
    <p class="st-more"><a href="/c/{slug}" data-bloom>Club page →</a>{f'<a href="/c/{slug}#join" data-bloom>Join →</a>' if c["join_open"] else ""}</p>
    {photo_strip(club_photos(con, c), c["name"], 4)}
    <div class="st-past"><h4>History</h4><ol>{rows}</ol></div></div>
</article>"""


def page_clubs(con, query):
    clubs = approved_clubs(con)
    counts = club_event_counts(con)
    body = hero("Clubs", "", 0.4, script="find your people") + spiral([club_card3d(c, counts.get(c["id"], 0)) for c in clubs], "Clubs", "No clubs yet.")
    if clubs:
        stories = "".join(club_story(con, c, c["id"] - 1) for c in clubs)
        body += f"""<section class="stories" id="stories"><div class="moments-head" data-reveal><h2>{glitch("Stories", "g2")}<span class="sr-only">Stories</span></h2><p>What each club is about, and what it has done.</p></div>{stories}</section>"""
        body += moments_section(hl_rows(con, "c.status='approved'")[:24], "Memories", "Past events, winners and photos from every club")
    return 200, layout("Clubs", body, "clubs")


def past_events(con, limit=40, club_id=None):
    """Finished events, newest first, each with what the club shared about it afterwards."""
    return con.execute(
        "select e.*, c.name as club_name, c.slug as club_slug, c.role as club_role, "
        "(select h.photos from highlights h where h.event_id=e.id and h.photos!='[]' order by h.id desc limit 1) as shared, "
        "(select h.winners from highlights h where h.event_id=e.id order by h.id desc limit 1) as winners "
        "from events e join clubs c on c.id=e.club_id "
        "where e.starts_at < ? and c.status='approved' and e.cancelled='' and (? is null or c.id=?) order by e.starts_at desc limit ?",
        (datetime.now().strftime("%Y-%m-%dT%H:%M"), club_id, club_id, limit)).fetchall()


def past_row(e, show_club: bool = True) -> str:
    a, b = event_span(e["starts_at"], e["ends_at"])
    photos = json.loads(e["photos"] or "[]") + json.loads(e["shared"] or "[]")
    pic = e["poster"] or e["cover"]
    won = "".join(f'<li><b>{esc(w["place"])}</b> {esc(w["name"])}</li>' for w in json.loads(e["winners"] or "[]") if w.get("place") in PLACES)
    where = ", ".join(x for x in (esc(e["venue"]), f"{a:%H:%M} to {b:%H:%M}" if a and e["ends_at"] else "") if x)
    return f"""<li class="pe{' has-pic' if pic and not photos else ''}" data-reveal>
  <time class="pe-date" datetime="{esc(e['starts_at'])}"><b>{f"{a:%d}" if a else "··"}</b><span>{f"{a:%b %Y}" if a else ""}</span></time>
  <div class="pe-main"><h3 style="--len:{longest(e['title'])}"><a href="/e/{e['id']}" data-bloom>{esc(e['title'])}</a></h3>
    <p class="pe-by">{host_link(e) + ", " if show_club else ""}{esc(e['kind'])}</p></div>
  <div class="pe-more"><p>{esc(excerpt(e['description'], 180))}</p>{f'<p class="pe-where">{where}</p>' if where else ''}{f'<ol class="pe-won">{won}</ol>' if won else ''}</div>
  {f'<img class="pe-pic" src="{esc(pic)}" alt="" loading="lazy" decoding="async">' if pic and not photos else ''}
  {photo_strip(photos, e["title"], 5)}
</li>"""


def photo_strip(photos: list, title: str, show: int = 12) -> str:
    """Photos in a row. Any of them opens the full set, starting from the one picked."""
    if not photos:
        return ""
    out = []
    for i, url in enumerate(photos[:show]):
        more = f'<span class="ph-more">+{len(photos) - show}</span>' if i == show - 1 and len(photos) > show else ""
        out.append(f'<button type="button" data-gallery=\'{esc(json.dumps(photos[i:] + photos[:i]))}\' aria-label="Open photo {i + 1} from {esc(title)}">'
                   f'<img src="{esc(url)}" alt="" loading="lazy" decoding="async">{more}</button>')
    return f'<div class="ph-strip">{"".join(out)}</div>'



def tape(href: str, words: str, aside: str, extra: str = "") -> str:
    """A link printed along a strip of tape. The words repeat to fill it; screen readers get them once."""
    run = f"<b>{words}</b><i></i><span>{aside}</span><i></i>" * 6
    return f'<a class="tape" href="{href}" aria-label="{words}"{extra}><span class="tape-run" aria-hidden="true">{run}</span></a>'


def page_events(con, query):
    events = upcoming_events(con, 60)
    body = (hero("Events", "", 0.4, script="what is on")
            + spiral([event_card3d(e) for e in events], "Events", "No upcoming events.")
            + '<nav class="tapes" aria-label="Events">' + tape("/calendar", "See the calendar", "Every event by date", " data-bloom") + tape("/organise", "Post your own event", "No club needed", " data-bloom") + "</nav>")
    past = past_events(con)
    if past:
        body += f"""<section class="past" id="past"><div class="moments-head" data-reveal><h2>{glitch("Past", "g2")}<span class="sr-only">Past events</span></h2><p>What already happened, newest first</p></div>
  <ol class="pe-list">{''.join(past_row(e) for e in past)}</ol></section>"""
    body += moments_section(hl_rows(con, "c.status='approved'")[:24], "Memories", "Winners and photos from every club")
    return 200, layout("Events", body, "events")


def page_calendar(con, query):
    """One month of events on a grid. On phones the grid shows colours and the list under it has the names."""
    today = date.today()
    m = re.fullmatch(r"(20\d\d)-(0[1-9]|1[0-2])", (query.get("m") or [""])[0])
    if m:
        first = date(int(m[1]), int(m[2]), 1)
    else:                                            # the month of the next event, so it never opens empty
        coming = upcoming_events(con, 1)
        a = parse_dt(coming[0]["starts_at"]) if coming else None
        first = (a.date() if a else today).replace(day=1)
    after = (first + timedelta(days=32)).replace(day=1)
    before = (first - timedelta(days=1)).replace(day=1)
    rows = con.execute(
        "select e.*, c.name as club_name, c.slug as club_slug, c.role as club_role from events e join clubs c on c.id=e.club_id "
        "where c.status='approved' and e.starts_at < ? and (e.starts_at >= ? or e.ends_at >= ?) order by e.starts_at",
        (after.isoformat(), first.isoformat(), first.isoformat())).fetchall()
    days: dict = {}
    listing = []
    for e in rows:
        a, b = event_span(e["starts_at"], e["ends_at"])
        if not a:
            continue
        last = max(a.date(), (b - timedelta(hours=6)).date())      # a night that ends at 2 am belongs to one day
        day = max(a.date(), first)
        if last < first:
            continue
        used = [t for _, _, t in days.get(day, [])]          # events on one day get different colours
        hue = next((h for h in (f"t{(e['club_id'] + k) % 4}" for k in range(4)) if not any(t.startswith(h) for t in used)), f"t{(int(used[-1][1]) + 1) % 4}" if used else "t0")
        tone = hue + (" is-off" if e["cancelled"] else " is-over" if b < datetime.now() else "")
        listing.append((day, a, b, e, tone))
        while day <= last and day < after:
            days.setdefault(day, []).append((a, e, tone))
            day += timedelta(days=1)
    cells = "<li class=\"cal-pad\" aria-hidden=\"true\"></li>" * first.weekday()
    for n in range((after - first).days):
        d = first + timedelta(days=n)
        on = days.get(d, [])
        block = lambda a, e, tone: (f'<a class="cal-ev {tone}" href="/e/{e["id"]}" title="{esc(e["title"])}" data-bloom><b>{esc(e["title"])}</b>'
                                    f'<span>{"Cancelled" if e["cancelled"] else f"{a:%H:%M}"}</span></a>')
        if len(on) > 1:                                      # a busy day: tap it to see everything that is on
            rows_ = "".join(f'<a class="{t}" href="/e/{e["id"]}" data-bloom><time>{a:%H:%M}</time><span><b>{esc(e["title"])}</b>'
                            f'{"Cancelled. " if e["cancelled"] else ""}{esc(e["venue"] or "Venue to be announced")}<br>{esc(e["club_name"])}</span></a>' for a, e, t in on)
            bands = "".join(f'<i class="{t}"></i>' for _, _, t in on[:4])
            links = (f'<details class="cal-busy"><summary aria-label="{d:%d %B}: {len(on)} events"><span class="bands" aria-hidden="true">{bands}</span>'
                     f'<b class="n"><span>{len(on)}</span> events</b><b class="d">{d.day}</b></summary>'
                     f'<div class="cal-sheet"><p>{d:%A} {d.day} {d:%B}<button type="button" class="cal-x" aria-label="Close">×</button></p>{rows_}</div></details>')
            jump = ""
        else:
            links = "".join(block(*x) for x in on)
            jump = f'<a class="cal-jump {on[0][2]}" href="#e{on[0][1]["id"]}" aria-label="{d:%d %B}, 1 event">{d.day}</a>' if on else ""
        cells += f'<li class="cal-day{" has-ev" if on else ""}{" is-busy" if len(on) > 1 else ""}{" is-today" if d == today else ""}"{" aria-current=date" if d == today else ""}><time datetime="{d}">{d.day}</time>{jump}{links}</li>'
    cells += "<li class=\"cal-pad\" aria-hidden=\"true\"></li>" * (-(first.weekday() + (after - first).days) % 7)
    items = "".join(
        f'<li id="e{e["id"]}"{" class=same" if n and listing[n - 1][0] == day else ""}><a class="{tone}" href="/e/{e["id"]}" data-bloom><time datetime="{esc(e["starts_at"])}"><b>{a:%d}</b>{a:%a}</time>'
        f'<span><b>{esc(e["title"])}</b>{"Cancelled" if e["cancelled"] else f"{a:%H:%M}"}{", " + esc(e["venue"]) if e["venue"] else ""}<br>{esc(e["club_name"])}</span></a></li>'
        for n, (day, a, b, e, tone) in enumerate(listing))
    body = page_hero("Calendar", script="what is on, and when") + f"""
<section class="cal" id="month">
  <div class="cal-head"><h2>{first:%B} <span>{first:%Y}</span></h2>
    <nav aria-label="Change month"><a href="/calendar?m={before:%Y-%m}#month">← {before:%b}</a><a href="/calendar?m={after:%Y-%m}#month">{after:%b} →</a></nav></div>
  <ol class="cal-week" aria-hidden="true">{''.join(f"<li>{d}</li>" for d in ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"))}</ol>
  <ol class="cal-grid">{cells}</ol>
  {f'<ol class="cal-list">{items}</ol>' if items else '<p class="cal-none">Nothing planned this month yet.</p>'}
</section>"""
    return 200, layout("Calendar", body, "events")


def page_club(con, slug, notice="", mem_error="", draft=None, form=None, done=False):
    club = club_by_slug(con, slug)
    if not club:
        return 404, layout("Not found", page_hero("Not found") + '<p class="after mono">This club does not exist or is awaiting approval.</p>')
    events = con.execute(
        "select e.*, c.name as club_name, c.slug as club_slug, c.accent as club_accent "
        "from events e join clubs c on c.id=e.club_id where e.club_id=? and e.starts_at>=? "
        "order by e.starts_at",
        (club["id"], datetime.now().strftime("%Y-%m-%dT%H:%M")),
    ).fetchall()
    links = []
    if club["website"]:
        links.append(f'<a href="{esc(club["website"])}" rel="noopener">Website</a>')
    if club["instagram"]:
        handle = club["instagram"].lstrip("@")
        links.append(f'<a href="https://instagram.com/{esc(handle)}" rel="noopener">@{esc(handle)}</a>')
    if club["email"]:
        links.append(f'<a href="mailto:{esc(club["email"])}">Email</a>')
    join = ""
    if club["join_open"]:
        su = signup_of(club)
        word = f'<span class="sr-only">Apply to join</span><span class="jb-word" aria-hidden="true">{glitch("Apply", "g2")} {glitch("to join", "g2")}</span>'
        if su["mode"] == "link":
            join = f"""
<div class="sheet join-big" id="join" data-reveal data-branch data-label="Join">
  <a class="jb-out" href="{esc(su['link'])}" target="_blank" rel="noopener noreferrer">{word}<span class="jb-host">Opens {esc(link_host(su['link']))}</span></a>
</div>"""
        else:
            fields = "" if done else f"""<form class="form" method="post" action="/c/{esc(club['slug'])}/apply#join">
    {ask_fields(su, form)}
    {code_field()}
    <button class="btn" type="submit">Send application</button>
  </form>"""
            join = f"""
<details class="sheet join-big" id="join" data-reveal data-branch data-label="Join"{' open' if notice else ''}>
  <summary>{word}</summary>
  {notice}
  {fields}
</details>"""
    rows = hl_rows(con, "h.club_id=? and h.kind in ('event','memory')", (club["id"],))
    me = session_club(con)
    if me and me["id"] == club["id"]:
        d = lambda x: esc((draft or {}).get(x, ""))
        add = f"""<details class="mem-add" id="add-memory"{' open' if mem_error else ''}><summary>Add a memory</summary>
    {mem_error}
    <form class="form" method="post" action="/club/memory" enctype="multipart/form-data">
      <div class="grid two">
        <label class="field"><span>What was it?</span><input name="title" required maxlength="120" value="{d('title')}" placeholder="Sunday run, week one"></label>
        <label class="field"><span>When</span><input name="day" type="date" required max="{datetime.now():%Y-%m-%d}" value="{d('day') or format(datetime.now(), '%Y-%m-%d')}"></label>
      </div>
      <label class="field"><span>Photos (up to 8)</span><input name="photos" type="file" accept="image/jpeg,image/png,image/webp" multiple data-shrink></label>
      <label class="field"><span>A line or two about it</span><textarea name="caption" rows="2" maxlength="300">{d('caption')}</textarea></label>
      <button class="btn" type="submit">Add memory</button>
    </form>
    <p class="mem-note">To remove one, use <a href="/club?tab=photos">your dashboard</a>.</p></details>"""
    else:
        add = '<p class="mem-note">Run this club? <a href="/login" data-bloom>Log in</a> to add memories and photos.</p>'
    cards = (f'<div class="moments-row">{"".join(hl_card(h, False, i) for i, h in enumerate(rows))}</div>' if rows
             else '<p class="mem-empty">No memories here yet. The first one is waiting to happen.</p>')
    memories = f"""<section class="moments" id="memories"><div class="moments-head" data-reveal><h2>{glitch("Memories", "g2")}<span class="sr-only">Memories</span></h2><p>Photos, winners and good days</p></div>
  {cards}<div class="mem-foot">{add}</div></section>"""
    body = f"""
<div style="--club:{safe_accent(club['accent'])}">
{hero(club['name'], club['category'], 0.36, cue="", look="gt-clear")}
{f'<figure class="cover-wide" data-reveal><img src="{esc(club["cover"])}" alt="" decoding="async"></figure>' if club['cover'] else ''}
<section class="stories is-single">{club_story(con, club, club["id"] - 1, full=True, links=" · ".join(links))}</section>
{spiral([event_card3d(e) for e in events], "Events", "No upcoming events from this club.") if events else ''}
{memories}
{join}
</div>"""
    return 200, layout(club["name"], body, "clubs", description=club["tagline"] or "")


def off_tape(note: str = "") -> str:
    """The big Cancelled strip."""
    return (f'<div class="off" role="status"><p class="off-tape"><span class="sr-only">Cancelled</span><span aria-hidden="true">{"<b>Cancelled</b><i></i>" * 9}</span></p>'
            f'<p class="off-note">{esc(note) or "This event is not happening."}</p></div>')


def changes(ev) -> list:
    """[(what, old value), ...] since the event was first announced."""
    try:
        old = json.loads(ev["changed"] or "{}")
    except ValueError:
        return []
    out = [("time", fmt_dt(old["starts_at"]))] if old.get("starts_at") and old["starts_at"] != ev["starts_at"] else []
    return out + ([("place", old["venue"])] if old.get("venue") and old["venue"] != ev["venue"] else [])


def changed_note(ev) -> str:
    got = changes(ev)
    if not got or is_over(ev):
        return ""
    fresh = {"time": fmt_dt(ev["starts_at"]), "place": ev["venue"] or "Venue to be announced"}
    return '<div class="moved" role="status">' + "".join(
        f'<p><b>New {what}</b><span>{esc(fresh[what])}</span><s><span class="sr-only">It was </span>{esc(was)}</s></p>' for what, was in got) + "</div>"


def page_seat(con, token, notice=""):
    """The private page of one seat: whether you are in, and a way to give the seat up."""
    seat = con.execute("select * from rsvps where token=? and token!=''", (token,)).fetchone()
    ev = event_by_id(con, seat["event_id"]) if seat else None
    if not ev:
        return 404, layout("Not found", page_hero("Not found") + '<p class="after mono">That seat was given up, or the link is not complete.</p>')
    place = con.execute("select count(*) from rsvps where event_id=? and waiting=1 and id<=?", (ev["id"], seat["id"])).fetchone()[0]
    state = "This event is cancelled" if ev["cancelled"] else f"Number {place} on the waiting list" if seat["waiting"] else "You have a seat"
    leave = "" if ev["cancelled"] or is_over(ev) or seat["here"] else f"""
  <form method="post" action="/seat/{esc(token)}/leave"><button class="btn btn-ghost" type="submit">{"Leave the waiting list" if seat["waiting"] else "I cannot make it, give my seat away"}</button></form>"""
    body = f"""
{page_hero("Your seat")}
{changed_note(ev) if not ev["cancelled"] else ""}
<section class="sheet open seat-page">
  {notice}
  <p class="seat-state">{state}</p>
  <h2><a href="/e/{ev['id']}">{esc(ev['title'])}</a></h2>
  <p>{fmt_dt(ev['starts_at'])}<br>{esc(ev['venue'] or 'Venue to be announced')}<br>{esc(ev['club_name'])}</p>
  <p class="muted small">In the name of {esc(seat['name'])}. Keep this page private: anyone with the link can give the seat away.</p>
  {leave}
</section>"""
    return 200, layout("Your seat", body, "events")


def handle_leave(con, token):
    con.execute("begin immediate")
    seat = con.execute("select * from rsvps where token=? and token!=''", (token,)).fetchone()
    ev = event_by_id(con, seat["event_id"]) if seat else None
    if not ev or ev["cancelled"] or is_over(ev) or seat["here"]:
        con.rollback()
        return page_seat(con, token)
    con.execute("delete from rsvps where id=?", (seat["id"],))
    con.execute("delete from reminders where event_id=? and email=?", (ev["id"], seat["email"].lower()))
    fill_seats(con, ev["id"])
    con.commit()
    return 200, layout("Done", page_hero("Done") + f'<p class="after mono">{"You are off the waiting list" if seat["waiting"] else "Your seat is free for someone else"}. <a href="/e/{ev["id"]}">Back to the event</a></p>', "events")


def page_event(con, eid, notice="", draft=None, done=False):
    ev = event_by_id(con, eid)
    if not ev or ev["club_name"] is None:
        return 404, layout("Not found", page_hero("Not found"))
    count = rsvp_count(con, eid)
    cap = ev["capacity"] or 0
    su = signup_of(ev)
    away = su["mode"] == "link"
    capacity_line = (f"{cap} seats" if cap else "") if away else f"{count}/{cap} seats" if cap else f"{count} going"
    full = bool(cap and count >= cap)
    ends = (' – ' + fmt_dt(ev['ends_at'])[-5:]) if ev['ends_at'] and ev['ends_at'] != ev['starts_at'] else ''
    if away:
        form = out_button(su["link"], "Save my seat")
    elif done:
        form = ""
    else:
        queue = con.execute("select count(*) from rsvps where event_id=? and waiting=1", (eid,)).fetchone()[0]
        form = (f'<p class="full-up"><b>All seats are taken</b>{f"{queue} on the waiting list. " if queue else ""}Join the waiting list and the next free seat goes to whoever waited longest.</p>' if full else "") + f'''
  <form class="form" method="post" action="/e/{eid}/rsvp#seat">
    {ask_fields(su, draft)}
    {code_field()}
    <button class="btn" type="submit">{"Join the waiting list" if full else "Save my seat"}</button>
  </form>'''
    off = bool(ev["cancelled"])
    clashes = [] if off else find_clashes(con, ev["starts_at"], ev["ends_at"], ev["venue"], exclude_id=eid)
    also = ""
    if clashes:
        also = '<section class="club-info also" data-reveal data-branch data-label="Same time"><p class="mono">Also happening at the same time</p><ul class="also-list">' + "".join(
            f'<li><a href="/e/{c["id"]}" data-bloom>{esc(c["title"])}</a> <span class="muted">· {esc(c["club"])} · {fmt_dt(c["starts_at"])}</span></li>'
            for c in clashes[:6]) + "</ul></section>"
    remind_email = f"""
    <form class="form remind-form" method="post" action="/e/{eid}/remind">
      <label class="field"><span>Email me a reminder</span><input name="email" type="email" required maxlength="120" autocomplete="email" placeholder="you@college.edu"></label>
      {code_field()}
      <button class="btn btn-ghost" type="submit">Remind me</button>
    </form>
    <p class="muted small">One email a day before, one an hour before. Every email has a one-click stop link.</p>""" if EMAIL_ON else ""
    upcoming = not off and (parse_dt(ev["starts_at"]) or datetime.min) > datetime.now()
    remind = f"""
<section class="sheet open remind" id="remind" data-reveal data-branch data-label="Reminders">
  <p class="mono sheet-h">Reminders</p>
  <div class="remind-row">
    <a class="btn btn-ghost" href="{esc(google_calendar_link(ev))}" target="_blank" rel="noopener">Google Calendar</a>
    <a class="btn btn-ghost" href="/e/{eid}.ics">Apple / Outlook (.ics)</a>
    <button class="btn btn-ghost" type="button" data-remind data-id="{eid}" data-title="{esc(ev['title'])}" data-start="{esc(ev['starts_at'])}" data-venue="{esc(ev['venue'])}">Remind me on this site</button>
  </div>
  <p class="muted small">Calendar files come with alerts a day and an hour before.</p>
  {remind_email}
</section>""" if upcoming else ""
    me = session_club(con)
    edit = f' · <a href="/club/event/{eid}/edit">Edit this event</a>' if me and me["id"] == ev["club_id"] else ""
    body = f"""
<div style="--club:{safe_accent(ev['club_accent'])}">
{page_hero(ev['title'], ev['kind'])}
{off_tape(ev["cancel_note"]) if off else changed_note(ev)}
{f'<figure class="cover-wide" data-reveal><img src="{esc(ev["cover"])}" alt="" decoding="async"></figure>' if ev['cover'] else ''}
{'<div class="with-poster">' + poster_figure(ev["poster"], ev["title"]) if ev["poster"] else ''}
<section class="club-info" data-reveal data-branch data-label="Details">
  <p class="meta mono">{fmt_dt(ev['starts_at'])}{ends} · {esc(ev['venue'] or 'Venue TBA')}{' · ' + capacity_line if capacity_line else ''}</p>
  <p class="mono">{host_link(ev, " →")}{edit}</p>

  <div class="prose">{paragraphs(ev['description'])}</div>
</section>
{'</div>' if ev["poster"] else ''}
{f'<section class="ev-photos" data-reveal><h2>Photos</h2>{photo_strip(json.loads(ev["photos"] or "[]"), ev["title"], 24)}</section>' if json.loads(ev["photos"] or "[]") else ''}
{moments_section(hl_rows(con, "h.event_id=?", (eid,)), "Moments", "From this event", show_club=False)}
{also}
{f'''<section class="sheet open" id="seat" data-reveal data-branch data-label="Save my seat">
  {notice}{form}
</section>''' if not off and not is_over(ev) else ""}
{remind}
</div>"""
    return 200, layout(ev["title"], body, "events")


def lines_of(text: str, limit: int = 8) -> list:
    return [l.strip(" -•·\t") for l in (text or "").splitlines() if l.strip(" -•·\t")][:limit]


def longest(name: str) -> int:
    return max([len(w) for w in name.split()] or [1])


def rec_block(con, c, n: int) -> str:
    """One club on the registrations page, set like a poster: name, roles, perks, past."""
    keys = c.keys()
    nowiso = datetime.now().strftime("%Y-%m-%dT%H:%M")
    roles = lines_of(c["roles"] if "roles" in keys else "") or ["New members, any year, any branch"]
    offers = lines_of(c["offers"] if "offers" in keys else "")
    past = con.execute("select id, title, kind, starts_at from events where club_id=? and starts_at<? and cancelled='' order by starts_at desc limit 4",
                       (c["id"], nowiso)).fetchall()
    n_past = con.execute("select count(*) from events where club_id=? and starts_at<? and cancelled=''", (c["id"], nowiso)).fetchone()[0]
    n_next = con.execute("select count(*) from events where club_id=? and starts_at>=? and cancelled=''", (c["id"], nowiso)).fetchone()[0]
    hls = con.execute("select title, winners, kind from highlights where club_id=? order by created_at desc limit 3", (c["id"],)).fetchall()
    wins = []
    for h in hls:
        for w in json.loads(h["winners"] or "[]"):
            if w.get("place") in PLACES:
                wins.append(f'{esc(w["place"])} · {esc(w["name"])} <span class="muted">({esc(h["title"])})</span>')
    until = parse_dt(c["recruit_until"]) if "recruit_until" in keys and c["recruit_until"] else None
    if until and until.date() < datetime.now().date():
        until = None
    status = f"Open until {until:%d %b}" if until else "Open now"
    if not offers:
        offers = [f"{n_next} upcoming event{'s' if n_next != 1 else ''} to help run" if n_next else "A seat at every event the club runs",
                  "People who care about the same thing you do"]
    past_li = "".join(f'<li><span class="mono">{fmt_dt(e["starts_at"], with_time=False)}</span><a href="/e/{e["id"]}" data-bloom>{esc(e["title"])}</a></li>' for e in past)
    win_li = "".join(f"<li>{w}</li>" for w in wins[:3])
    stats = f"{n_past} event{'s' if n_past != 1 else ''} run" + (f" · {len(wins)} podium finish{'es' if len(wins) != 1 else ''}" if wins else "")
    since = (parse_dt(c["created_at"]) or datetime.now()).strftime("%b %Y")
    cover = c["cover"] if "cover" in keys else ""
    su = signup_of(c)
    apply_to = f'href="{esc(su["link"])}" target="_blank" rel="noopener noreferrer"' if su["mode"] == "link" else f'href="/c/{esc(c["slug"])}#join" data-bloom'
    return f"""<article class="rec{' has-img' if cover else ''}{' has-poster' if c['poster'] else ''}" id="{esc(c['slug'])}" data-reveal style="--club:{safe_accent(c['accent'])};--k:{n % 5}">
  <header class="rec-head mono"><span>Nº{n + 1:02d} · {esc(c['category'])}</span><span class="rec-status">{status}</span></header>
  <h2 class="rec-name" style="--len:{longest(c["name"])}"><a href="/c/{esc(c['slug'])}" data-bloom>{esc(c['name'])}</a></h2>
  {f'<p class="rec-tag">{esc(c["tagline"])}</p>' if c['tagline'] else ''}
  {f'<figure class="rec-pic"><img src="{esc(cover)}" alt="" loading="lazy" decoding="async"></figure>' if cover else ''}
  {poster_figure(c["poster"], c["name"], "rec-poster")}
  <div class="rec-cols">
    <section><h3 class="mono">Looking for</h3><ul>{''.join(f'<li>{esc(r)}</li>' for r in roles)}</ul></section>
    <section><h3 class="mono">What you get</h3><ul>{''.join(f'<li>{esc(o)}</li>' for o in offers)}</ul></section>
    <section><h3 class="mono">Their past</h3>
      {f'<ol class="rec-past">{past_li}</ol>' if past_li else '<p class="muted">New this year: you would be there from the start.</p>'}
      {f'<ul class="rec-wins">{win_li}</ul>' if win_li else ''}
      <p class="mono muted small">{stats} · on Clubbb since {since}</p>
    </section>
  </div>
  <footer class="rec-foot"><a class="btn" {apply_to}>Apply to {esc(c['name'])} →</a><a class="mono" href="/c/{esc(c['slug'])}" data-bloom>See the club page</a></footer>
</article>"""


def page_registrations(con, query):
    clubs = approved_clubs(con)
    cat = (query.get("cat") or [""])[0]
    if cat not in known_categories(con):
        cat = ""
    open_ = [c for c in clubs if c["join_open"] and (not cat or c["category"] == cat)]
    closed = [c for c in clubs if not c["join_open"] and (not cat or c["category"] == cat)]
    cats = [k for k in known_categories(con) if any(c["category"] == k and c["join_open"] for c in clubs)]
    chips = "".join(
        f'<a class="chip{" is-on" if k == cat else ""}" href="/registrations{"?cat=" + urllib.parse.quote(k) if k else ""}"{" aria-current=true" if k == cat else ""}>{esc(k or "All")}</a>'
        for k in [""] + cats)
    blocks = "".join(rec_block(con, c, i) for i, c in enumerate(open_))
    shut = "".join(f'<li><a href="/c/{esc(c["slug"])}" data-bloom>{esc(c["name"])}</a><span class="mono muted">{esc(c["category"])}</span></li>' for c in closed)
    body = f"""
{page_hero("Registrations", "Club registrations", "who is hiring")}
<section class="rec-intro" data-reveal data-branch data-label="Open">
  <p class="rec-count"><strong>{len(open_)}</strong> club{'s' if len(open_) != 1 else ''} taking new members{' in ' + esc(cat) if cat else ''}.</p>
  <p class="muted">What each one is looking for, what you get, and what they have done before. Apply on the club page; the club reads every application.</p>
  <nav class="chips" aria-label="Filter by category">{chips}</nav>
</section>
<div class="rec-list">{blocks or '<p class="after mono">No club is taking members right now. Check back soon.</p>'}</div>
{f'<section class="rec-closed" data-reveal data-branch data-label="Closed"><h2 class="mono">Closed for now</h2><ul>{shut}</ul></section>' if shut else ''}
"""
    return 200, layout("Club registrations", body, "registrations", description="Which clubs are taking new members, what they offer, and what they have done.")


def page_register(con, error=""):
    body = f"""
{page_hero("Register", "How to register", "start one")}
<nav class="join-as reg-as" aria-label="What do you want to register?"><a href="#form"><strong>Running a club?</strong><span>Register it and get a page ↓</span></a>
  <a href="/organise" data-bloom><strong>Just posting events?</strong><span>Make an events login, no club needed →</span></a></nav>
<section class="steps steps-wide" data-reveal data-branch data-label="Steps">
  <ol>
    <li><span class="mono">01</span><strong>Fill the form</strong><p>Name, category, one line about the club, a club email and a password. You need the campus code from the posters or your class group.</p></li>
    <li><span class="mono">02</span><strong>Log in any time</strong><p>Use Login in the menu with your club email and password. You also get a one-time backup link; keep it safe.</p></li>
    <li><span class="mono">03</span><strong>Wait for approval</strong><p>An administrator checks the club is real, then it joins the other clubs.</p></li>
    <li><span class="mono">04</span><strong>Post events</strong><p>From your dashboard, publish events, add your own posters, and read applications.</p></li>
  </ol>
</section>
<div class="reg" id="form">
<section class="sheet open" data-reveal data-branch data-label="Register">
{error}
<form class="form" method="post" action="/register" enctype="multipart/form-data" data-club-preview>
  <label class="field"><span>Club name</span><input name="name" required maxlength="80" placeholder="Robotics Club"></label>
  {category_field(con)}
  <label class="field"><span>Tagline</span><input name="tagline" maxlength="120" placeholder="It worked on our machine."></label>
  <label class="field"><span>About</span><textarea name="about" rows="5" maxlength="2000" placeholder="Two short paragraphs. Leave a blank line between them."></textarea></label>
  <label class="field"><span>Club colour</span><input name="accent" type="color" value="#ff3ea5"></label>
  <label class="field"><span>Your own poster (optional, any shape)</span><input name="poster" type="file" accept="image/jpeg,image/png,image/webp" data-shrink></label>
  <label class="field"><span>Club email (you log in with this)</span><input name="email" type="email" required maxlength="120" placeholder="club@example.com" autocomplete="email"></label>
  <div class="grid two">
    <label class="field"><span>Password (8+ characters)</span><input name="password" type="password" required minlength="8" autocomplete="new-password"></label>
    <label class="field"><span>Repeat password</span><input name="password2" type="password" required minlength="8" autocomplete="new-password"></label>
  </div>
  <label class="field"><span>Instagram</span><input name="instagram" maxlength="60" placeholder="@club"></label>
  <label class="field"><span>Website</span><input name="website" type="url" maxlength="160" placeholder="https://example.com"></label>
  <input type="hidden" name="banner" value="solid">
  <label class="check"><input type="checkbox" name="join_open" value="1" checked> Show an application form on the page</label>
  <label class="field"><span>Looking for, one per line (optional)</span><textarea name="roles" rows="3" maxlength="800" placeholder="First-years who like building things"></textarea></label>
  <label class="field"><span>What members get, one per line (optional)</span><textarea name="offers" rows="3" maxlength="800" placeholder="Weekly build nights"></textarea></label>
  {code_field()}
  <button class="btn" type="submit">Create club page</button>
</form>
</section>
<aside class="reg-side" aria-hidden="true">
  <div class="rp-tilt"><div class="reg-poster">
    <span class="rp-top mono"><span data-pv="category">technical</span><span>Clubbb {datetime.now():%Y}</span></span>
    <span class="rp-mark"><i></i><i></i><i></i><i data-pv="mark">Y</i></span>
    <strong data-pv="name">Your club</strong>
    <span class="rp-tag" data-pv="tagline">It worked on our machine.</span>
  </div></div>
  <p class="rp-note">Your poster, drawn as you type</p>
</aside>
</div>
"""
    return 200, layout("How to register", body, "register")


def page_organise(con, error="", form=None):
    v = lambda k: esc((form or {}).get(k, ""))
    body = f"""
{page_hero("Host", "Events login", "no club needed")}
<div class="reg org">
<section class="sheet open">
{error}
<form class="form" method="post" action="/organise">
  <label class="field"><span>Your name or group, as shown on the event</span><input name="name" required maxlength="80" value="{v('name')}" placeholder="Hostel Block C"></label>
  <label class="field"><span>Email (you log in with this)</span><input name="email" type="email" required maxlength="120" value="{v('email')}" placeholder="you@example.com" autocomplete="username"></label>
  <div class="grid two">
    <label class="field"><span>Password (8+ characters)</span><input name="password" type="password" required minlength="8" autocomplete="new-password"></label>
    <label class="field"><span>Repeat password</span><input name="password2" type="password" required minlength="8" autocomplete="new-password"></label>
  </div>
  {code_field()}
  <button class="btn" type="submit">Create events login</button>
</form>
</section>
<aside class="org-side">
  <h2>Just here to post events</h2>
  <ol><li>Make a login. No club page, no applications.</li><li>Add your event, with your own poster.</li><li>An administrator approves you once, then your events go public.</li><li>Add photos when it is over.</li></ol>
  <p>Already have one? <a href="/login">Log in</a><br>Running a club? <a href="/register">Register it</a></p>
</aside>
</div>"""
    return 200, layout("Events login", body, "register")


def handle_organise(con, form):
    bad = lambda status, msg: (status, page_organise(con, msg if msg.startswith("<") else f'<p class="notice err">{msg}</p>', form)[1])
    if not student_ok(con, form):
        return bad(403, CODE_ERR)
    name, email, pw = clean(form.get("name", ""), 80), clean(form.get("email", ""), 120).lower(), form.get("password", "")
    if len(name) < 2:
        return bad(400, "A name is required.")
    if not ok_email(email):
        return bad(400, "An email is required: it is how you log in.")
    if len(pw) < 8 or pw != form.get("password2", ""):
        return bad(400, "The password must be 8+ characters and both boxes must match.")
    token = secrets.token_urlsafe(18)
    cur = con.execute("insert into clubs(slug,name,category,email,join_open,status,manage_hash,created_at,pw_hash,role) values(?,?,?,?,0,'pending',?,?,?,'events')",
                      (unique_slug(con, name), name, "social", email, token_hash(token), now(), hash_password(pw)))
    con.commit()
    club = con.execute("select * from clubs where id=?", (cur.lastrowid,)).fetchone()
    login_club(club)
    return page_registered(con, club, token)


CONTACT_EMAIL = os.environ.get("CONTACT_EMAIL", "hello@clubbb.example")


def page_contact(con):
    body = f"""
{page_hero("Contact", "Contact us", "say hello")}
<div class="ct">
<section class="steps" data-reveal data-branch data-label="Steps">
  <ol>
    <li><span class="mono">01</span><strong>Write to us</strong><p><a href="mailto:{esc(CONTACT_EMAIL)}">{esc(CONTACT_EMAIL)}</a></p></li>
    <li><span class="mono">02</span><strong>Lost your manage link?</strong><p>Email from the club address on your page and we will issue a new one.</p></li>
    <li><span class="mono">03</span><strong>Something wrong on a page?</strong><p>Tell us the address of the page and what needs to change.</p></li>
  </ol>
</section>
<div class="ct-hello" aria-hidden="true"><div class="ct-turn"><i>Hello</i><i>Hello</i><i>Hello</i>{glitch("Hello", "g2")}</div></div>
</div>
"""
    return 200, layout("Contact", body, "contact")


def page_registered(con, club, token):
    body = f"""
<section class="hero compact">
  <p class="eyebrow">Saved</p>
  <h1>{esc(club['name'])} is {"ready" if club["role"] == "events" else "registered"}.</h1>
  <p class="lede">{"You can add events now. They go public once an administrator approves you." if club["role"] == "events" else "It is pending administrator approval."} You are logged in on this device. Next time, use
     <a href="/login">Login</a> with {esc(club['email'])} and your password.</p>
</section>
<section class="card">
  <p class="mono muted">Backup link (works if you forget the password; shown only once)</p>
  <p class="copyline"><code id="manage-url">/manage/{esc(token)}</code>
     <button class="btn btn-ghost" type="button" data-copy="/manage/{esc(token)}">Copy</button></p>
  <p class="muted">Open it on this device now so you do not lose it.</p>
  <p><a class="btn" href="/club">Open dashboard</a></p>
</section>
"""
    return 201, layout("Registered", body)


def signup_line(cfg: dict) -> str:
    """The sign-up settings in a few words."""
    if cfg["mode"] == "link":
        return "Opens " + esc(link_host(cfg["link"]))
    asked = [q[1] for q in questions(cfg)]
    return "Asks name, email" + "".join(", " + esc(a[:1].lower() + a[1:] if a in [v[0] for v in ASKS.values()] else a) for a in asked)


def page_manage(con, token, notice="", error="", draft=None, clashes=None, tab=""):
    REQ.bad = bool(error)
    club = club_by_token(con, token)
    if not club:
        return 404, layout("Not found", '<h1>Invalid manage link</h1>')
    apps = con.execute("select count(*) from applications where club_id=?", (club["id"],)).fetchone()[0]
    evs = con.execute("select count(*) from events where club_id=?", (club["id"],)).fetchone()[0]
    status = (
        ('<p class="notice ok">Approved. Your events are public.</p>' if club["role"] == "events" else '<p class="notice ok">Live in the directory.</p>')
        if club["status"] == "approved"
        else ('<p class="notice">Pending approval. You can add events now; they go public once an administrator approves you.</p>' if club["role"] == "events"
              else '<p class="notice">Pending approval. The page is not public yet.</p>')
    )
    d = draft or {}
    v = lambda k, default="": esc(d.get(k, default))
    src = con.execute("select * from events where id=? and club_id=?", (to_int(d.get("copy_of")), club["id"])).fetchone()
    copied = (f'<p class="notice ok">Copied from {esc(src["title"])}, {fmt_dt(src["starts_at"])}. Check the date, then publish.</p><input type="hidden" name="copy_of" value="{src["id"]}">'
              + ('<p class="muted small">Its pictures come along unless you choose new ones.</p>' if src["cover"] or src["poster"] else "")) if src else ""
    mine = con.execute(
        "select e.*, (select count(*) from reminders r where r.event_id=e.id) as reminders, "
        "(select count(*) from rsvps r where r.event_id=e.id and r.waiting=0) as going from events e "
        "where e.club_id=? and e.starts_at>=? order by e.starts_at",
        (club["id"], datetime.now().strftime("%Y-%m-%dT%H:%M"))).fetchall()
    rows = []
    for e in mine:
        cl = find_clashes(con, e["starts_at"], e["ends_at"], e["venue"], exclude_id=e["id"], include_club=club["id"])
        mark = '<span class="tag hard">cancelled</span>' if e["cancelled"] else ""
        if cl and not mark:
            hard = [c for c in cl if c["same_venue"]]
            mark = (f'<span class="tag hard">venue clash: {esc(hard[0]["title"])}</span>' if hard
                    else f'<span class="tag">overlaps {len(cl)} event{"s" if len(cl) != 1 else ""}</span>')
        rows.append(f'<tr><td><a href="/e/{e["id"]}">{esc(e["title"])}</a> {mark}</td><td>{event_tools(token, e)}</td><td class="mono">{fmt_dt(e["starts_at"])}</td>'
                    f'<td>{esc(e["venue"])}</td><td class="mono">{"on your page" if signup_of(e)["mode"] == "link" else e["going"]}</td><td class="mono">{e["reminders"]}</td></tr>')
    own = ('<div class="tablewrap"><table><thead><tr><th>Event</th><th></th><th>When</th><th>Venue</th><th>Signed up</th><th>Reminders</th></tr></thead><tbody>'
           + "".join(rows) + "</tbody></table></div>") if rows else '<p class="muted">No upcoming events yet.</p>'
    posters = "" if club["role"] == "events" else (
        f'<details class="card poster-edit" id="club-poster"><summary>{"Change your" if club["poster"] else "Add your own"} club poster</summary>'
        f'<form class="form" method="post" action="{base_url(token)}/poster" enctype="multipart/form-data">'
        + poster_field(club["poster"], "Club poster (any shape)", "Replaces the poster we draw for you on your page, the Clubs page and Club registrations. Shown whole, never cropped.")
        + '<button class="btn" type="submit">Save club poster</button></form></details>')
    ev_posters = "".join(
        f'<details class="card poster-edit"><summary>{"Change the" if e["poster"] else "Add a"} poster: {esc(e["title"])}</summary>'
        f'<form class="form" method="post" action="{base_url(token)}/event/{e["id"]}/poster" enctype="multipart/form-data">'
        + poster_field(e["poster"], "Poster (any shape)", "Shown whole, never cropped.")
        + '<button class="btn" type="submit">Save poster</button></form></details>' for e in mine)
    signups = "".join(
        f'<details class="card poster-edit" id="signup-{e["id"]}"{" open" if d.get("_event") == e["id"] else ""}><summary>Sign-up form: {esc(e["title"])}'
        f'<span class="su-now">{signup_line(signup_of(e))}</span></summary>'
        + (error if d.get("_event") == e["id"] else "") +
        f'<form class="form" method="post" action="{base_url(token)}/event/{e["id"]}/signup#signup-{e["id"]}">'
        + signup_editor(read_signup(d)[0] if d.get("_event") == e["id"] else signup_of(e))
        + '<button class="btn" type="submit">Save sign-up form</button></form></details>' for e in mine)
    past = con.execute("select id,title,starts_at,photos,signup,club_id from events where club_id=? and starts_at<? and cancelled='' order by starts_at desc limit 40",
                       (club["id"], datetime.now().strftime("%Y-%m-%dT%H:%M"))).fetchall()
    hls = con.execute("select * from highlights where club_id=? order by created_at desc", (club["id"],)).fetchall()
    mine_hl = ""
    if hls:
        mine_hl = '<div class="tablewrap"><table><thead><tr><th>Shared</th><th>On home page until</th><th>Photos</th><th></th></tr></thead><tbody>' + "".join(
            f'<tr><td>{esc(h["title"])} <span class="tag">{ {"outside": "outside", "memory": "memory"}.get(h["kind"], "club event") }</span></td>'
            f'<td class="mono">{"club page only" if h["kind"] == "memory" else fmt_dt(h["home_until"], with_time=False)}</td><td class="mono">{len(json.loads(h["photos"] or "[]"))}</td>'
            f'<td><form method="post" action="{base_url(token)}/highlight/{h["id"]}/delete"><button class="btn btn-ghost" type="submit">Delete</button></form></td></tr>'
            for h in hls) + "</tbody></table></div>"
    def photo_form(e):
        have = json.loads(e["photos"] or "[]")
        thumbs = "".join(f'<label class="ph-rm"><img src="{esc(u)}" alt="" loading="lazy"><input type="checkbox" name="rm_{esc(u.rsplit("/", 1)[-1].split(".")[0])}" value="1"> Remove</label>' for u in have)
        return (f'<details class="card poster-edit"><summary>{esc(e["title"])}, {fmt_dt(e["starts_at"], with_time=False)}'
                f'{f" ({len(have)} photo" + ("s" if len(have) != 1 else "") + ")" if have else ""}</summary>'
                f'<form class="form" method="post" action="{base_url(token)}/event/{e["id"]}/photos" enctype="multipart/form-data">'
                + (f'<div class="ph-edit">{thumbs}</div>' if have else "")
                + '<label class="field"><span>Add photos (up to 8 at a time)</span><input name="photos" type="file" accept="image/jpeg,image/png,image/webp" multiple data-shrink></label>'
                f'<button class="btn" type="submit">Save photos</button></form>{event_tools(token, e)}</details>')
    past_photos = "".join(photo_form(e) for e in past) or '<p class="muted">Your events appear here once they have started.</p>'
    solo = club["role"] == "events"
    joining = "" if solo else f"""<section class="section" id="applications">
  <p class="muted small">{"This is the form behind Apply to join on your page." if club["join_open"] else "Applications are closed. Turn on Accept applications under Page to use this."}</p>
  {error if d.get("_club") else ""}
  <form class="form card" data-keep="{club["id"]}-apply" method="post" action="{base_url(token)}/signup">
    {signup_editor(read_signup(d)[0] if d.get("_club") else signup_of(club), club=True)}
    <button class="btn" type="submit" name="go_next" value="1">Save and next</button> <button class="btn btn-ghost" type="submit">Save</button>
  </form>
</section>"""
    if solo:
        profile = f"""<section class="section">
  <form class="form card" data-keep="{club["id"]}-page" method="post" action="{base_url(token)}/profile">
    <div class="grid two">
      <label class="field"><span>Name shown on your events</span><input name="name" value="{esc(club['name'])}" required maxlength="80"></label>
      <label class="field"><span>Email (you log in with this)</span><input name="email" type="email" value="{esc(club['email'])}" required maxlength="120"></label>
    </div>
    <button class="btn" type="submit" name="go_next" value="1">Save and next</button> <button class="btn btn-ghost" type="submit">Save</button>
  </form>
</section>"""
    else:
        profile = f"""<section class="section" id="page">
  <form class="form card" data-keep="{club["id"]}-page" method="post" action="{base_url(token)}/profile" enctype="multipart/form-data">
    <div class="grid two">
      <label class="field"><span>Name</span><input name="name" value="{esc(club['name'])}" required maxlength="80"></label>
      {category_field(con, club["category"])}
    </div>
    <label class="field"><span>Tagline</span><input name="tagline" value="{esc(club['tagline'])}" maxlength="120"></label>
    <label class="field"><span>About</span><textarea name="about" rows="7" maxlength="2000">{esc(club['about'])}</textarea></label>
    <div class="grid two">
      <label class="field"><span>Accent colour</span><input name="accent" type="color" value="{safe_accent(club['accent'])}"></label>
      <label class="field"><span>Page style</span>
        <select name="banner">{''.join(f'<option value="{b}"{" selected" if b == club["banner"] else ""}>{b}</option>' for b in BANNERS)}</select></label>
      <label class="field"><span>Email</span><input name="email" value="{esc(club['email'])}" maxlength="120"></label>
      <label class="field"><span>Instagram</span><input name="instagram" value="{esc(club['instagram'])}" maxlength="60"></label>
      <label class="field"><span>Website</span><input name="website" value="{esc(club['website'])}" maxlength="160"></label>
    </div>
    <label class="field"><span>Club photo, landscape works best (any size; big photos are shrunk before upload)</span><input name="cover" type="file" accept="image/jpeg,image/png,image/webp" data-shrink></label>
    {f'<p class="muted small">Current photo: <a href="{esc(club["cover"])}">view</a>. Upload a new one to replace it.</p>' if club["cover"] else '<p class="muted small">Shown when someone hovers your card, and on your club page.</p>'}
    <label class="check"><input type="checkbox" name="join_open" value="1" {"checked" if club["join_open"] else ""}> Accept applications (lists you on Club registrations)</label>
    <label class="field"><span>Looking for, one per line</span><textarea name="roles" rows="4" maxlength="800" placeholder="First-years who like building things&#10;A design lead&#10;Someone to run our Instagram">{esc(club['roles'])}</textarea></label>
    <label class="field"><span>What members get, one per line</span><textarea name="offers" rows="4" maxlength="800" placeholder="Weekly build nights&#10;Travel to two competitions a year&#10;Mentoring from seniors">{esc(club['offers'])}</textarea></label>
    <label class="field"><span>Applications close on (optional)</span><input name="recruit_until" type="date" value="{esc(club['recruit_until'][:10])}"></label>
    <button class="btn" type="submit" name="go_next" value="1">Save and next</button> <button class="btn btn-ghost" type="submit">Save</button>
  </form>
</section>"""
    confirm = ""
    if clashes:
        confirm = (clash_html(clashes) + '<label class="check"><input type="checkbox" name="confirm_clash" value="1"> '
                   'I have seen the clash and still want to publish</label>'
                   '<p class="muted small">Choose the cover and poster again if you picked them.</p>')
    tab = dash_tab(tab, solo, bool(src))
    base = base_url(token)
    says = notice + error if not (d.get("_event") or d.get("_club")) else notice
    if tab == "events":
        inside = f"""<section class="section">{own}<p><a class="btn btn-ghost" href="{base}?tab=new">+ Add an event</a></p></section>
{f'<section class="section"><h2>Sign-up questions</h2><p class="muted small">What students fill in when they save a seat.</p>{signups}</section>' if signups else ''}
{f'<section class="section"><h2>Event posters</h2><p class="muted small">Your own design for an event.</p>{ev_posters}</section>' if ev_posters else ''}"""
    elif tab == "new":
        keep_new = f' data-keep="{club["id"]}-new"'
        inside = f"""<section class="section" id="add-event">
  <form class="form card"{"" if src else keep_new} method="post" action="{base_url(token)}/event" enctype="multipart/form-data" data-clash-check>
    {copied}
    <div class="grid two">
      <label class="field"><span>Title</span><input name="title" required maxlength="120" value="{v('title')}"></label>
      {picks("Kind", "kind", KINDS, d.get("kind") or "")}
      <label class="field"><span>Starts</span><input name="starts_at" type="datetime-local" required value="{v('starts_at')}"></label>
      <label class="field"><span>Ends</span><input name="ends_at" type="datetime-local" value="{v('ends_at')}"></label>
      <label class="field"><span>Venue</span><input name="venue" maxlength="120" value="{v('venue')}"></label>
      <label class="field"><span>Capacity (0 = unlimited)</span><input name="capacity" type="number" min="0" value="{v('capacity', '0')}"></label>
    </div>
    <div class="clash-live" aria-live="polite"></div>
    {confirm}
    <label class="field"><span>Description</span><textarea name="description" rows="4" maxlength="1500">{v('description')}</textarea></label>
    {signup_editor(d["_signup"] if "_signup" in d else read_signup(d)[0] if d and not (d.get("_event") or d.get("_club")) else {"mode": "site", "link": "", "asks": {}, "own": []})}
    <label class="field"><span>Cover photo, landscape works best (any size; big photos are shrunk before upload)</span><input name="cover" type="file" accept="image/jpeg,image/png,image/webp" data-shrink></label>
    <p class="muted small">The cover is shown at the top of the event page.</p>
    {poster_field("", "Event poster (optional, any shape)", "Your own design, shown whole on the event page, and on the home page when this is the next event. It is never cropped.")}
    <button class="btn" type="submit" name="go_next" value="1">Publish and next</button> <button class="btn btn-ghost" type="submit">Publish</button>
  </form>
</section>"""
    elif tab == "page":
        inside = (f'<section class="section">{posters}</section>' if posters else "") + profile
    elif tab == "apply":
        inside = joining
    elif tab == "photos":
        inside = f"""<section class="section" id="past-photos"><h2>Event photos</h2>
  <p class="muted small">They show under Past on the Events page, and on the page of the event.</p>
  {past_photos}
</section>
<section class="section" id="highlights"><h2>Share moments and winners</h2>
  <form class="form card" method="post" action="{base_url(token)}/highlight" enctype="multipart/form-data">
    <label class="field"><span>Which event?</span>
      <select name="event_id">{''.join(f'<option value="{e["id"]}">{esc(e["title"])} · {fmt_dt(e["starts_at"], with_time=False)}</option>' for e in past)}
        <option value="outside">An outside event (not run by {"us" if solo else "our club"})</option></select></label>
    <label class="field"><span>Outside event name (only for outside events)</span><input name="outside_title" maxlength="120" placeholder="e.g. Inter-college Robo Race 2026"></label>
    <div class="grid two">
      <label class="field"><span>1st place</span><input name="w1" maxlength="120" placeholder="Team or names"></label>
      <label class="field"><span>2nd place</span><input name="w2" maxlength="120"></label>
      <label class="field"><span>3rd place</span><input name="w3" maxlength="120"></label>
      <label class="field"><span>Other mentions</span><input name="w4" maxlength="160" placeholder="e.g. Best design: Team Loop"></label>
    </div>
    <label class="field"><span>Caption</span><textarea name="caption" rows="2" maxlength="300" placeholder="One or two lines about the day"></textarea></label>
    <label class="field"><span>Photos (up to 8; big photos are shrunk before upload)</span><input name="photos" type="file" accept="image/jpeg,image/png,image/webp" multiple data-shrink></label>
    <p class="muted small">Your own events: on the home page for two weeks, then kept on your club page. Outside events: on the home page for one week.</p>
    <button class="btn" type="submit">Share</button>
  </form>
  {mine_hl}
</section>"""
    else:
        inside = f"""<section class="section" id="login">
  <form class="form card" method="post" action="{base_url(token)}/password">
    <p class="muted small">{"Change the password for <strong>" + esc(club["email"]) + "</strong>." if club["pw_hash"] else "Set a password so you can log in at <a href='/login'>Club login</a> with <strong>" + (esc(club["email"]) or "your club email") + "</strong>."}</p>
    {'<label class="field"><span>Current password</span><input name="current" type="password" required autocomplete="current-password"></label>' if club["pw_hash"] and isinstance(token, int) else ''}
    <div class="grid two">
      <label class="field"><span>New password (8+ characters)</span><input name="password" type="password" required minlength="8" autocomplete="new-password"></label>
      <label class="field"><span>Repeat it</span><input name="password2" type="password" required minlength="8" autocomplete="new-password"></label>
    </div>
    <button class="btn" type="submit">Save password</button>
  </form>
  {'<form method="post" action="/logout" data-forget><button class="btn btn-ghost" type="submit">Log out</button></form>' if isinstance(token, int) else ''}
</section>"""
    body = f"""{dash_nav(club, token, tab, says)}
{inside}
{dash_next(club, token, tab)}"""
    return 200, layout(club["name"], body, "club")


# the dashboard, in the order a new club would fill it in: (id, name)
DASH = [("page", "Page"), ("apply", "Applications"), ("new", "Add event"), ("events", "Events"), ("people", "People"), ("photos", "Photos"), ("login", "Password")]


def dash_steps(solo: bool) -> list:
    return [(k, "Details" if solo and k == "page" else name) for k, name in DASH if not (solo and k == "apply")]


def dash_link(base: str, tab: str) -> str:
    return f"{base}/people" if tab == "people" else f"{base}?tab={tab}"


def dash_tab(tab: str, solo: bool, copying: bool) -> str:
    """Which part of the dashboard to show. After a form is sent: the part it belongs to, or the next one."""
    steps = [k for k, _ in dash_steps(solo)]
    path = getattr(REQ, "path", "")
    for end, part in ((r"/event", "new" if getattr(REQ, "bad", False) else "events"), (r"/event/\d+/(poster|signup)", "events"), (r"/event/\d+/photos", "photos"),
                      (r"/highlight(/\d+/delete)?", "photos"), (r"/(profile|poster)", "page"), (r"/signup", "apply"), (r"/password", "login")):
        if re.fullmatch(r"/(club|manage/[A-Za-z0-9_-]+)" + end, path):
            ahead = steps[steps.index(part) + 1:] if getattr(REQ, "next", False) and not REQ.bad and end != "/event" and part in steps else []
            return next((k for k in ahead if k != "people"), part)
    if copying:
        return "new"
    return tab if tab in steps and tab != "people" else "page"


def dash_nav(club, token, tab: str, says: str = "", title: str = "") -> str:
    """The topics along the top of every dashboard page, then the name of the one you are in."""
    base, steps = base_url(token), dash_steps(club["role"] == "events")
    links = "".join(f'<a href="{dash_link(base, k)}"{" aria-current=page" if k == tab else ""}>{name}</a>' for k, name in steps)
    state = "" if club["status"] == "approved" else ". Waiting for approval, so students cannot see it yet"
    return (f'<div class="dash"><p class="dash-who">{esc(club["name"])}{state}</p><nav class="dash-nav" aria-label="Dashboard">{links}</nav>'
            f'<h1 class="dash-h">{esc(title or dict(steps)[tab])}</h1>{says}</div>')


def dash_next(club, token, tab: str) -> str:
    """Back and skip, at the end of each part."""
    base, steps = base_url(token), dash_steps(club["role"] == "events")
    at = [k for k, _ in steps].index(tab)
    back = f'<a href="{dash_link(base, steps[at - 1][0])}">← {steps[at - 1][1]}</a>' if at else "<span></span>"
    word = "Skip to" if tab in ("page", "apply", "new") else "Next:"
    on = f'<a href="{dash_link(base, steps[at + 1][0])}">{word} {steps[at + 1][1]} →</a>' if at + 1 < len(steps) else "<span></span>"
    return f'<nav class="dash-end" aria-label="Previous and next">{back}<span>{at + 1} of {len(steps)}</span>{on}</nav>'


def answer_table(rows: list) -> tuple:
    """(headings, lines) for people who answered; every question asked over time gets a column."""
    heads = list(dict.fromkeys(q for r in rows for q, _ in r["pairs"]))
    lines = [[r["name"], r["email"]] + [dict(map(tuple, r["pairs"])).get(h, "") for h in heads] + ([r["state"]] if r["state"] else []) + [r["created_at"][:10]] for r in rows]
    return ["Name", "Email"] + heads + (["Status"] if rows and rows[0]["state"] else []) + ["Date"], lines


def people_of(con, club, eid=None) -> list:
    """Applications to the club, or the sign-ups of one of its events."""
    if eid is None:
        rows = con.execute("select * from applications where club_id=? order by created_at desc", (club["id"],)).fetchall()
    else:
        rows = con.execute("select * from rsvps where event_id=? order by created_at desc", (eid,)).fetchall()
    out = []
    for r in rows:
        pairs = [["Year", r["year"]]] if eid is None and r["year"] else []
        pairs += json.loads(r["answers"] or "[]")
        if eid is None and r["message"]:
            pairs.append([ASKS["why"][0], r["message"]])
        state = "" if eid is None else f"Came {r['here'][11:16]}" if r["here"] else "Waiting list" if r["waiting"] else "Seat saved"
        out.append({"name": r["name"], "email": r["email"], "pairs": pairs, "created_at": r["created_at"], "state": state})
    return out


def people_csv(con, token, what: str):
    """The same list as a spreadsheet file: (name, text), or None."""
    club = club_by_token(con, token)
    if not club:
        return None
    if what == "applications":
        name, rows = club["slug"] + "-applications", people_of(con, club)
    else:
        ev = con.execute("select * from events where id=? and club_id=?", (int(what), club["id"])).fetchone()
        if not ev:
            return None
        name, rows = slugify(ev["title"]), people_of(con, club, ev["id"])
    heads, lines = answer_table(rows)
    # a spreadsheet would run text that starts like a formula, so mark it as text (phone numbers are fine)
    safe = lambda t: "'" + t if re.match(r"[=@+\-\t\r]", t) and not re.fullmatch(r"\+?[\d ()-]+", t) else t
    buf = io.StringIO()
    csv.writer(buf).writerows([[safe(str(c)) for c in line] for line in [heads] + lines])
    return name, "\ufeff" + buf.getvalue()


def page_people(con, token):
    club = club_by_token(con, token)
    if not club:
        return 404, layout("Not found", '<h1>Invalid manage link</h1>')
    base = base_url(token)

    def block(title, rows, what, empty, sub=""):
        heads, lines = answer_table(rows)
        table = (f'<div class="tablewrap"><table><thead><tr>{"".join(f"<th>{esc(h)}</th>" for h in heads)}</tr></thead><tbody>'
                 + "".join("<tr>" + "".join(f"<td>{esc(c)}</td>" for c in line) + "</tr>" for line in lines) + "</tbody></table></div>") if rows else f'<p class="muted">{empty}</p>'
        get = f'<a class="mono" href="{base}/people/{what}.csv" download>Download as a spreadsheet ↓</a>' if rows else ""
        return f'<section class="section"><div class="section-head"><h2>{esc(title)} <span class="count">{len(rows)}</span></h2>{get}</div>{sub}{table}</section>'

    blocks = "" if club["role"] == "events" else block("Applications", people_of(con, club), "applications", "No applications yet.")
    evs = con.execute("select * from events where club_id=? order by starts_at desc", (club["id"],)).fetchall()
    for e in evs:
        rows, su = people_of(con, club, e["id"]), signup_of(e)
        if not rows and e["starts_at"] < datetime.now().strftime("%Y-%m-%dT%H:%M"):
            continue
        away = f'People sign up for this one on your own page ({esc(link_host(su["link"]))}).' if su["mode"] == "link" else ""
        blocks += block(e["title"], rows, str(e["id"]), away or "Nobody has signed up yet.",
                        f'<p class="muted small">{fmt_dt(e["starts_at"])}</p>')
    body = f"""
{dash_nav(club, token, "people")}
{blocks or '<section class="section"><p class="muted">Add an event and the people who sign up will be listed here.</p></section>'}
{dash_next(club, token, "people")}
"""
    return 200, layout("People", body, "club")


def page_admin_login(error=""):
    return 200, layout("Admin", f"""{page_hero("Admin")}
<section class="sheet open"><form class="form" method="post" action="/admin/login">{error}
  <label class="field"><span>Admin key</span><input name="key" type="password" required maxlength="200" autocomplete="current-password"></label>
  <button class="btn" type="submit">Open admin</button></form>
  <p class="muted small">Whoever runs the server can see the key with: python3 app.py admin-key</p></section>""")


def handle_admin_login(con, form):
    if too_many("admin", 10):
        return 429, page_admin_login('<p class="notice err">Too many tries. Wait ten minutes.</p>')[1], None
    if not hmac.compare_digest(form.get("key", "").strip().encode(), admin_key().encode()):
        count_try("admin")
        return 403, page_admin_login('<p class="notice err">That key is not right.</p>')[1], None
    set_cookie("cb_admin", admin_cookie(), 12 * 3600)
    return 303, "", "/admin"


def page_admin(con, notice=""):
    if not is_admin():
        return page_admin_login()
    clubs = con.execute("select * from clubs order by status='approved', status, name").fetchall()
    n = lambda st: sum(c["status"] == st for c in clubs)

    def act(c, what, label, ask=""):
        ask = f' data-ask="{esc(ask)}"' if ask else ""
        return (f'<form method="post" action="/admin/club/{c["id"]}/{what}"{ask}>'
                f'<button class="btn btn-ghost" type="submit">{label}</button></form>')

    def row(c):
        acts = act(c, "approve", "Approve" if c["status"] == "pending" else "Bring back") if c["status"] != "approved" else act(c, "suspend", "Suspend")
        acts += act(c, "reset", "New login link", f"Log {c['name']} out everywhere and make a new link?")
        if c["status"] == "pending":
            acts += act(c, "delete", "Delete", f"Delete {c['name']} and everything it added?")
        return (f"<tr><td><strong>{esc(c['name'])}</strong><br><span class=muted>{'events only' if c['role'] == 'events' else esc(c['category'])} · {esc(c['email'])}</span></td>"
                f"<td>{esc(c['status'])}</td><td>{esc(c['tagline'])}</td><td class=mono>{esc(c['created_at'][:10])}</td><td><div class='acts'>{acts}</div></td></tr>")

    rows = "".join(row(c) for c in clubs) or '<tr><td colspan="5" class="muted">No clubs yet.</td></tr>'
    shared = "".join(f'<form class="copyline" method="post" action="/admin/highlight/{h["id"]}/delete"><span>{esc(h["title"])} · {esc(h["club_name"])} · {fmt_dt(h["created_at"], with_time=False)}</span>'
                     f'<button class="btn btn-ghost" type="submit">Delete</button></form>' for h in hl_rows(con, "1=1")[:30])
    body = f"""
<p class="eyebrow">Admin</p>
<h1>Clubs</h1>
<p class="lede">{n("pending")} pending · {n("approved")} live{f' · {n("suspended")} suspended' if n("suspended") else ''}.</p>
{notice}
<div class="tablewrap"><table><thead><tr><th>Club</th><th>Status</th><th>Tagline</th><th>Registered</th><th></th></tr></thead>
<tbody>{rows}</tbody></table></div>
<p class="muted small">Suspend hides a club and its events and shuts out its login. Nothing is deleted, and you can bring it back.</p>
<section class="card">
  <h2>Campus code</h2>
  <p class="muted small">Students type it once to save a seat, apply, set reminders or register a club.</p>
  <form class="copyline" method="post" action="/admin/code">
    <input name="code" value="{esc(campus_code())}" maxlength="30" aria-label="Campus code" style="max-width:240px">
    <button class="btn btn-ghost" type="submit">Change code</button>
  </form>
  <p class="muted small">Change it each semester. Everyone who had the old one types the new one once.</p>
</section>
<section class="card">
  <h2>Recent memories</h2>
  <p class="muted small">Delete anything that should not be there.</p>
  {shared or '<p class="muted">Nothing shared yet.</p>'}
</section>
<form method="post" action="/admin/logout"><button class="btn btn-ghost" type="submit">Log out of admin</button></form>
"""
    return 200, layout("Admin", body)


def handle_admin_club(con, cid: int, what: str):
    c = con.execute("select * from clubs where id=?", (cid,)).fetchone()
    if not c:
        return page_admin(con, '<p class="notice err">That club is gone.</p>')
    name = esc(c["name"])
    if what == "approve":
        con.execute("update clubs set status='approved' where id=?", (cid,))
        note = f"{name} is live."
    elif what == "suspend":
        con.execute("update clubs set status='suspended' where id=?", (cid,))
        note = f"{name} is suspended and hidden."
    elif what == "reset":
        token = secrets.token_urlsafe(24)
        con.execute("update clubs set pw_hash='', manage_hash=? where id=?", (token_hash(token), cid))
        note = (f"{name} is logged out everywhere. Send them this link; they set a new password at the bottom of the page. It is shown only once.<br>"
                f"<code>{esc(SITE_URL)}/manage/{token}</code>")
    elif c["status"] != "pending":
        return page_admin(con, '<p class="notice err">Only clubs that were never approved can be deleted. Suspend it instead.</p>')
    else:
        delete_club(con, c)
        note = f"{name} is deleted."
    con.commit()
    return page_admin(con, f'<p class="notice ok">{note}</p>')


def delete_club(con, c) -> None:
    """Remove a club with its events, sign-ups and pictures."""
    cid, gone = c["id"], [c["cover"], c["poster"]]
    for e in con.execute("select id,cover,poster,photos from events where club_id=?", (cid,)).fetchall():
        gone += [e["cover"], e["poster"]] + json.loads(e["photos"] or "[]")
        for table in ("rsvps", "reminders"):
            con.execute(f"delete from {table} where event_id=?", (e["id"],))
    for h in con.execute("select photos from highlights where club_id=?", (cid,)).fetchall():
        gone += json.loads(h["photos"] or "[]")
    for table in ("events", "highlights", "applications"):
        con.execute(f"delete from {table} where club_id=?", (cid,))
    con.execute("delete from clubs where id=?", (cid,))
    con.commit()
    for url in gone:
        drop_upload(url)


# --------------------------------------------------------------------------
# POST handlers
# --------------------------------------------------------------------------
def read_form(handler):
    ctype = handler.headers.get("Content-Type", "")
    length = int(handler.headers.get("Content-Length") or 0)
    raw = handler.rfile.read(length)
    if "multipart/form-data" not in ctype:
        parsed = urllib.parse.parse_qs(raw.decode("utf-8", "replace"), keep_blank_values=True)
        return {k: v[0] for k, v in parsed.items()}, {}
    m = re.search(r'boundary=(?:"([^"]+)"|([^;]+))', ctype)
    if not m:
        return {}, {}
    boundary = (m.group(1) or m.group(2)).strip().encode()
    fields, files = {}, {}
    for part in raw.split(b"--" + boundary):
        # trim exactly the CRLF framing, never bytes that belong to an uploaded file
        if part.startswith(b"\r\n"):
            part = part[2:]
        if part.endswith(b"\r\n"):
            part = part[:-2]
        if not part or part.startswith(b"--") or b"\r\n\r\n" not in part:
            continue
        head, data = part.split(b"\r\n\r\n", 1)
        head_s = head.decode("utf-8", "replace")
        nm = re.search(r'name="([^"]+)"', head_s)
        if not nm:
            continue
        fn = re.search(r'filename="([^"]*)"', head_s)
        if fn and fn.group(1):
            ct = re.search(r"Content-Type:\s*([^\r\n]+)", head_s, re.I)
            item = (fn.group(1), (ct.group(1) if ct else "").strip(), data)
            files.setdefault(nm.group(1), item)
            files.setdefault(nm.group(1) + "[]", []).append(item)
        else:
            fields[nm.group(1)] = data.decode("utf-8", "replace")
    return fields, files


def to_int(value, default=0) -> int:
    try:
        return max(0, int(str(value or default).strip()))
    except ValueError:
        return default


def clean(value: str, limit: int = 500) -> str:
    return re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", (value or "").replace("\r\n", "\n")).strip()[:limit]


def ok_email(value: str) -> bool:
    return bool(re.fullmatch(r"[^\s@<>\"',;:()]+@[^\s@<>\"',;:()]+\.[^\s@<>\"',;:()]+", value or ""))


def handle_register(con, form, files=None):
    if not student_ok(con, form):
        return 403, page_register(con, CODE_ERR)[1]
    name = clean(form.get("name", ""), 80)
    if len(name) < 2:
        return 400, page_register(con, '<p class="notice err">A club name is required.</p>')[1]
    email = clean(form.get("email", ""), 120)
    pw = form.get("password", "")
    if not ok_email(email):
        return 400, page_register(con, '<p class="notice err">A club email is required: it is how you log in.</p>')[1]
    if len(pw) < 8 or pw != form.get("password2", ""):
        return 400, page_register(con, '<p class="notice err">The password must be 8+ characters and both boxes must match.</p>')[1]
    category = read_category(con, form, "technical")
    token = secrets.token_urlsafe(18)
    slug = unique_slug(con, name)
    con.execute(
        "insert into clubs(slug,name,category,tagline,about,accent,banner,email,instagram,website,join_open,status,manage_hash,created_at) "
        "values(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            slug, name, category, clean(form.get("tagline", ""), 120),
            clean(form.get("about", ""), 2000), safe_accent(form.get("accent", "")),
            form.get("banner") if form.get("banner") in BANNERS else "solid",
            clean(form.get("email", ""), 120), re.sub(r"[^A-Za-z0-9._]", "", form.get("instagram", ""))[:30],
            clean_url(form.get("website", "")), 1 if form.get("join_open") else 0,
            "pending", token_hash(token), now(),
        ),
    )
    con.execute("update clubs set pw_hash=?, email=? where slug=?", (hash_password(pw), email.lower(), slug))
    con.execute("update clubs set roles=?, offers=? where slug=?", (clean(form.get("roles", ""), 800), clean(form.get("offers", ""), 800), slug))
    con.commit()
    club = con.execute("select * from clubs where slug=?", (slug,)).fetchone()
    set_poster(con, "clubs", club, form, files)
    login_club(club)
    return page_registered(con, club, token)


def handle_profile(con, token, form, files=None):
    club = club_by_token(con, token)
    if not club:
        return 404, layout("Not found", "<h1>Invalid manage link</h1>")
    if club["role"] == "events":
        name, email = clean(form.get("name", ""), 80), clean(form.get("email", ""), 120).lower()
        if len(name) < 2 or not ok_email(email):
            return 400, page_manage(con, token, error='<p class="notice err">A name and an email are required.</p>')[1]
        con.execute("update clubs set name=?, email=? where id=?", (name, email, club["id"]))
        con.commit()
        return page_manage(con, token, notice='<p class="notice ok">Details saved.</p>')
    con.execute(
        "update clubs set name=?,category=?,tagline=?,about=?,accent=?,banner=?,email=?,instagram=?,website=?,join_open=? where id=?",
        (
            clean(form.get("name", club["name"]), 80), read_category(con, form, club["category"]),
            clean(form.get("tagline", ""), 120), clean(form.get("about", ""), 2000),
            safe_accent(form.get("accent", "")), form.get("banner") if form.get("banner") in BANNERS else club["banner"],
            clean(form.get("email", ""), 120), re.sub(r"[^A-Za-z0-9._]", "", form.get("instagram", ""))[:30],
            clean_url(form.get("website", "")), 1 if form.get("join_open") else 0, club["id"],
        ),
    )
    until = form.get("recruit_until", "")
    con.execute("update clubs set roles=?, offers=?, recruit_until=? where id=?",
                (clean(form.get("roles", ""), 800), clean(form.get("offers", ""), 800),
                 until if re.fullmatch(r"\d{4}-\d{2}-\d{2}", until or "") else "", club["id"]))
    cover = save_upload(files or {})
    if cover:
        con.execute("update clubs set cover=? where id=?", (cover, club["id"]))
    con.commit()
    note = set_poster(con, "clubs", club, form, files)
    return page_manage(con, token, notice='<p class="notice ok">Page saved.</p>' + note)


def handle_signup(con, token, eid, form):
    """Save how people sign up for one event, or how they apply to the club (no event)."""
    club = club_by_token(con, token)
    row = club if eid is None else con.execute("select * from events where id=? and club_id=?", (eid, club["id"])).fetchone() if club else None
    if not row or (eid is None and club["role"] == "events"):
        return 404, layout("Not found", page_hero("Not found"))
    cfg, err = read_signup(form)
    if err:
        mark = {"_club": True} if eid is None else {"_event": eid}
        return 400, page_manage(con, token, error=f'<p class="notice err">Not saved. {esc(err)}</p>', draft={**form, **mark})[1]
    con.execute(f"update {'clubs' if eid is None else 'events'} set signup=? where id=?", (json.dumps(cfg), row["id"]))
    con.commit()
    what = "Application form" if eid is None else f"Sign-up form for {row['title']}"
    return page_manage(con, token, notice=f'<p class="notice ok" id="saved">{esc(what)} saved. {signup_line(cfg)}.</p>')


def handle_club_poster(con, token, form, files):
    club = club_by_token(con, token)
    if not club or club["role"] == "events":
        return 404, layout("Not found", page_hero("Not found"))
    note = set_poster(con, "clubs", club, form, files) or NO_POSTER
    return page_manage(con, token, notice=note)


NO_POSTER = '<p class="notice err">Poster not changed: choose a file first.</p>'


def handle_event_poster(con, token, eid, form, files):
    club = club_by_token(con, token)
    ev = con.execute("select * from events where id=? and club_id=?", (eid, club["id"])).fetchone() if club else None
    if not ev:
        return 404, layout("Not found", page_hero("Not found"))
    note = set_poster(con, "events", ev, form, files) or NO_POSTER
    return page_manage(con, token, notice=note)


MAX_PHOTOS = 24


def handle_event_photos(con, token, eid, form, files):
    """Add photos to an event that has started, or remove some."""
    club = club_by_token(con, token)
    ev = con.execute("select * from events where id=? and club_id=?", (eid, club["id"])).fetchone() if club else None
    if not ev:
        return 404, layout("Not found", page_hero("Not found"))
    if ev["starts_at"] > datetime.now().strftime("%Y-%m-%dT%H:%M"):
        return 400, page_manage(con, token, error='<p class="notice err">That event has not happened yet.</p>')[1]
    have = json.loads(ev["photos"] or "[]")
    gone = [u for u in have if form.get("rm_" + u.rsplit("/", 1)[-1].split(".")[0])]
    keep = [u for u in have if u not in gone]
    sent = len([i for i in (files or {}).get("photos[]", []) if i[2]])
    new = save_uploads(files, "photos", max(0, min(8, MAX_PHOTOS - len(keep))))
    if not gone and not new:
        why = "Choose some photos first." if not sent else f"Those photos could not be used. JPG, PNG or WebP under 5 MB, up to {MAX_PHOTOS} for one event."
        return 400, page_manage(con, token, error=f'<p class="notice err">{why}</p>')[1]
    con.execute("update events set photos=? where id=?", (json.dumps(keep + new), eid))
    con.commit()
    for u in gone:
        drop_upload(u)
    said = [f"{len(new)} photo{'s' if len(new) != 1 else ''} added" if new else "", f"{len(gone)} removed" if gone else "",
            f"{sent - len(new)} could not be used" if sent > len(new) else ""]
    return page_manage(con, token, notice=f'<p class="notice ok">{esc(ev["title"])}: {", ".join(x for x in said if x)}.</p>')


def copy_draft(con, token, eid) -> dict:
    """The add-event form filled in from an earlier event, moved on by whole weeks to a date still to come."""
    _, ev = own_event(con, token, eid)
    if not ev:
        return {}
    a, b = event_span(ev["starts_at"], ev["ends_at"])
    if not a:
        return {}
    move = timedelta(days=7 * max(1, (datetime.now() - a).days // 7 + 1))
    at = lambda t: (t + move).strftime("%Y-%m-%dT%H:%M")
    return {"title": ev["title"], "kind": ev["kind"], "starts_at": at(a), "ends_at": at(b) if ev["ends_at"] not in ("", ev["starts_at"]) else "",
            "venue": ev["venue"], "capacity": str(ev["capacity"] or 0), "description": ev["description"], "_signup": signup_of(ev), "copy_of": str(eid)}


def copy_upload(url: str) -> str:
    """A second copy of a picture, so deleting one event's picture leaves the other alone."""
    f = (UPLOADS / (url or "").rsplit("/", 1)[-1]).resolve()
    if not url or f.parent != UPLOADS.resolve() or not f.is_file():
        return ""
    name = secrets.token_hex(10) + f.suffix
    (UPLOADS / name).write_bytes(f.read_bytes())
    return f"/uploads/{name}"


def handle_event(con, token, form, files=None):
    club = club_by_token(con, token)
    if not club:
        return 404, layout("Not found", "<h1>Invalid manage link</h1>")
    title = clean(form.get("title", ""), 120)
    starts = clean(form.get("starts_at", ""), 20)
    if not title or not starts:
        return 400, page_manage(con, token, error='<p class="notice err">A title and start time are required.</p>')[1]
    kind = form.get("kind") if form.get("kind") in KINDS else "meetup"
    ends = clean(form.get("ends_at", ""), 20) or starts
    if not parse_dt(starts) or (form.get("ends_at") and not parse_dt(ends)):
        return 400, page_manage(con, token, error='<p class="notice err">That date and time could not be read.</p>', draft=form)[1]
    if parse_dt(ends) < parse_dt(starts):
        return 400, page_manage(con, token, error='<p class="notice err">The event ends before it starts.</p>', draft=form)[1]
    cfg, bad = read_signup(form)
    if bad:
        return 400, page_manage(con, token, error=f'<p class="notice err">Not published yet. {esc(bad)}</p>', draft=form)[1]
    venue = clean(form.get("venue", ""), 120)
    clashes = find_clashes(con, starts, ends, venue, include_club=club["id"])
    if clashes and not form.get("confirm_clash"):
        hard = any(c["same_venue"] for c in clashes)
        msg = ('<p class="notice err">Not published yet: the venue is already booked at that time.</p>' if hard
               else '<p class="notice">Not published yet: other events run at the same time.</p>')
        return 409, page_manage(con, token, error=msg, draft=form, clashes=clashes)[1]
    cover = save_upload(files or {})
    cur = con.execute(
        "insert into events(club_id,title,kind,starts_at,ends_at,venue,description,signup,capacity,cover,created_at) values(?,?,?,?,?,?,?,?,?,?,?)",
        (club["id"], title, kind, starts, ends or starts, clean(form.get("venue", ""), 120),
         clean(form.get("description", ""), 1500), json.dumps(cfg),
         to_int(form.get("capacity")), cover, now()),
    )
    con.commit()
    bad = set_poster(con, "events", {"id": cur.lastrowid, "poster": ""}, form, files)
    note = bad if "err" in bad else ""
    _, src = own_event(con, token, to_int(form.get("copy_of")))
    if src:                                          # copied from an earlier event: bring its pictures
        if not cover:
            con.execute("update events set cover=? where id=?", (copy_upload(src["cover"]), cur.lastrowid))
        if not bad:
            con.execute("update events set poster=? where id=?", (copy_upload(src["poster"]), cur.lastrowid))
        con.commit()
    note += f'<p class="notice">Published despite {len(clashes)} overlapping event{"s" if len(clashes) != 1 else ""}.</p>' if clashes else ""
    return page_manage(con, token, notice='<p class="notice ok">Event published.</p>' + note)


def event_tools(token, e, edit: bool = True) -> str:
    at, name = f'{base_url(token)}/event/{e["id"]}', esc(e["title"])
    door = "" if signup_of(e)["mode"] == "link" else f'<a class="btn btn-ghost" href="{at}/door" aria-label="Door list for {name}">Door list</a>'
    return ('<div class="ev-tools">' + (f'<a class="btn btn-ghost" href="{at}/edit" aria-label="Edit {name}">Edit</a>' if edit else "") + door
            + f'<a class="btn btn-ghost" href="{base_url(token)}?copy={e["id"]}" aria-label="Copy {name}">Copy</a></div>')


def own_event(con, token, eid):
    """(club, event) when this event belongs to whoever holds the token, else (None, None)."""
    club = club_by_token(con, token)
    ev = con.execute("select * from events where id=? and club_id=?", (eid, club["id"])).fetchone() if club else None
    return (club, ev) if ev else (None, None)


def page_edit_event(con, token, eid, error="", draft=None, clashes=None):
    club, ev = own_event(con, token, eid)
    if not ev:
        return 404, layout("Not found", page_hero("Not found"))
    d = draft if draft is not None else {**dict(ev), "ends_at": "" if ev["ends_at"] == ev["starts_at"] else ev["ends_at"]}
    v = lambda k: esc(d.get(k) or "")
    base = base_url(token)
    going = rsvp_count(con, eid)
    confirm = (clash_html(clashes) + '<label class="check"><input type="checkbox" name="confirm_clash" value="1"> '
               "I have seen the clash and still want to save</label>") if clashes else ""
    if ev["cancelled"]:
        stop = f"""<section class="section" id="cancel"><h2>This event is cancelled</h2>
  <form class="form card" method="post" action="{base}/event/{eid}/restore"><p class="muted small">Everyone who signed up still has their seat.</p><button class="btn btn-ghost" type="submit">It is happening after all</button></form></section>"""
    else:
        stop = "" if is_over(ev) else f"""<section class="section" id="cancel"><h2>Cancel this event</h2>
  <details class="card poster-edit"><summary>It is not happening</summary>
  <form class="form" method="post" action="{base}/event/{eid}/cancel">
    <label class="field"><span>Why? (optional, students see this)</span><input name="cancel_note" maxlength="200" placeholder="The hall is flooded. New date soon."></label>
    <p class="muted small">The event stays up with Cancelled across it, so nobody turns up by mistake. Sign-up closes{" and everyone who signed up gets an email" if EMAIL_ON else ""}. You can undo this.</p>
    <button class="btn btn-ghost" type="submit">Cancel the event</button></form></details></section>"""
    body = f"""
{dash_nav(club, token, "events", error, "Edit " + ev["title"])}
<section class="section">
  <form class="form card" method="post" action="{base}/event/{eid}/edit" enctype="multipart/form-data" data-clash-check data-event="{eid}">
    <div class="grid two">
      <label class="field"><span>Title</span><input name="title" required maxlength="120" value="{v('title')}"></label>
      {picks("Kind", "kind", KINDS, d.get("kind") or "")}
      <label class="field"><span>Starts</span><input name="starts_at" type="datetime-local" required value="{v('starts_at')}"></label>
      <label class="field"><span>Ends</span><input name="ends_at" type="datetime-local" value="{v('ends_at')}"></label>
      <label class="field"><span>Venue</span><input name="venue" maxlength="120" value="{v('venue')}"></label>
      <label class="field"><span>Capacity (0 = unlimited)</span><input name="capacity" type="number" min="0" value="{esc(d.get('capacity') or 0)}"></label>
    </div>
    <div class="clash-live" aria-live="polite"></div>
    {confirm}
    <label class="field"><span>Description</span><textarea name="description" rows="8" maxlength="1500">{v('description')}</textarea></label>
    <label class="field"><span>{"Replace the cover photo" if ev["cover"] else "Cover photo"} (optional, landscape works best)</span><input name="cover" type="file" accept="image/jpeg,image/png,image/webp" data-shrink></label>
    <label class="check"><input type="checkbox" name="tell" value="1"{" checked" if draft is None or d.get("tell") else ""}> If the time or venue changes, show it on the event page{" and email everyone who signed up" if EMAIL_ON else ""}</label>
    {f'<p class="muted small">{going} {"person has" if going == 1 else "people have"} signed up. Email is not set up on this site, so please tell them yourself: their emails are on the <a href="{base}/people">People page</a>.</p>' if going and not EMAIL_ON else ''}
    <button class="btn" type="submit">Save changes</button>
  </form>
  <p class="muted small">The poster and the sign-up questions are changed under <a href="{base}?tab=events">Events</a>. <a href="/e/{eid}">See the event page</a></p>
  {event_tools(token, ev, edit=False)}
</section>
{stop}"""
    return 200, layout("Edit event", body, "club")


def handle_edit_event(con, token, eid, form, files=None):
    club, ev = own_event(con, token, eid)
    if not ev:
        return 404, layout("Not found", page_hero("Not found"))
    no = lambda msg, status=400, **k: (status, page_edit_event(con, token, eid, f'<p class="notice err">Not saved yet. {msg}</p>', form, **k)[1])
    title, starts = clean(form.get("title", ""), 120), clean(form.get("starts_at", ""), 20)
    ends = clean(form.get("ends_at", ""), 20) or starts
    venue, seats = clean(form.get("venue", ""), 120), to_int(form.get("capacity"))
    if not title or not starts:
        return no("A title and start time are required.")
    if not parse_dt(starts) or not parse_dt(ends):
        return no("That date and time could not be read.")
    if parse_dt(ends) < parse_dt(starts):
        return no("The event ends before it starts.")
    nowdt = datetime.now().strftime("%Y-%m-%dT%H:%M")
    if starts != ev["starts_at"] and starts < nowdt <= ev["starts_at"]:
        return no("That start time has already passed.")
    going = rsvp_count(con, eid)
    if seats and seats < going and seats != ev["capacity"]:
        return no(f"{going} people have already signed up, so the capacity cannot be lower than that.")
    moved = (starts, ends) != (ev["starts_at"], ev["ends_at"] or ev["starts_at"])
    if (moved or venue != ev["venue"]) and not form.get("confirm_clash"):
        clashes = find_clashes(con, starts, ends, venue, exclude_id=eid, include_club=club["id"])
        if clashes:
            hard = any(c["same_venue"] for c in clashes)
            return no("The venue is already booked at that time." if hard else "Other events run at the same time.", 409, clashes=clashes)
    cover = save_upload(files or {})
    con.execute("update events set title=?,kind=?,starts_at=?,ends_at=?,venue=?,capacity=?,description=?,cover=? where id=?",
                (title, form.get("kind") if form.get("kind") in KINDS else ev["kind"], starts, ends, venue, seats,
                 clean(form.get("description", ""), 1500), cover or ev["cover"], eid))
    if starts != ev["starts_at"]:                    # a new time means the reminders are due again
        con.execute("update reminders set sent_day=0, sent_hour=0 where event_id=?", (eid,))
    told = 0
    if form.get("tell") and (starts != ev["starts_at"] or venue != ev["venue"]) and not ev["cancelled"]:
        first = {"starts_at": ev["starts_at"], "venue": ev["venue"], **json.loads(ev["changed"] or "{}")}      # what was announced first
        con.execute("update events set changed=? where id=?", (json.dumps(first), eid))
        new = con.execute("select * from events where id=?", (eid,)).fetchone()
        if not is_over(new):
            what = " and ".join(w for w, on in (("time", starts != ev["starts_at"]), ("place", venue != ev["venue"])) if on)
            told = tell_everyone(con, new, f"New {what}: {title}",
                                 f"The {what} of this event changed.\n\nNow:\n{event_lines(new)}\n\nBefore:\n{fmt_dt(ev['starts_at'])} · {ev['venue'] or 'Venue to be announced'}\n")
    lucky = fill_seats(con, eid)
    con.commit()
    if cover:
        drop_upload(ev["cover"])
    note = ('<p class="notice ok">Changes saved.' + (f" {len(lucky)} from the waiting list got a seat." if lucky else "")
            + (f" {told} {'person is' if told == 1 else 'people are'} being emailed." if told and EMAIL_ON else "") + "</p>")
    if (files or {}).get("cover") and files["cover"][2] and not cover:
        note += '<p class="notice err">The photo could not be used. JPG, PNG or WebP under 5 MB.</p>'
    return page_edit_event(con, token, eid, note)


def handle_cancel(con, token, eid, form, off: bool):
    club, ev = own_event(con, token, eid)
    if not ev:
        return 404, layout("Not found", page_hero("Not found"))
    if bool(ev["cancelled"]) == off or is_over(ev):
        return page_edit_event(con, token, eid)
    why = clean(form.get("cancel_note", ""), 200) if off else ""
    con.execute("update events set cancelled=?, cancel_note=? where id=?", (now() if off else "", why, eid))
    told = tell_everyone(con, ev, f"{'Cancelled' if off else 'Back on'}: {ev['title']}",
                         ("This event is cancelled." + (f" {why}" if why else "") if off else "This event is happening after all. Your seat is still yours.") + f"\n\n{event_lines(ev)}\n")
    if not off:
        fill_seats(con, eid)
    con.commit()
    how = "" if not told else f" {told} {'person is' if told == 1 else 'people are'} being emailed." if EMAIL_ON else \
        f' Please tell the {told} who signed up: their emails are on the <a href="{base_url(token)}/people">People page</a>.'
    return page_edit_event(con, token, eid, f'<p class="notice ok">{"The event is cancelled." if off else "The event is back on."}{how}</p>')


def page_door(con, token, eid):
    """Who is coming, with a button to tick each person off at the door."""
    club, ev = own_event(con, token, eid)
    if not ev:
        return 404, layout("Not found", page_hero("Not found"))
    base = base_url(token)
    rows = con.execute("select * from rsvps where event_id=? order by name collate nocase, id", (eid,)).fetchall()
    def person(p):
        does, word = ("out", f"Came {p['here'][11:16]}") if p["here"] else ("in", "Let in" if p["waiting"] else "Check in")
        extra = ", ".join([a for q, a in json.loads(p["answers"] or "[]") if q != ASKS["phone"][0]][:3])
        return (f'<li class="{"is-here" if p["here"] else ""}" data-find="{esc((p["name"] + " " + p["email"]).lower())}"><span><b>{esc(p["name"])}</b>{esc(extra or p["email"])}</span>'
                f'<form method="post" action="{base}/event/{eid}/person/{p["id"]}/{does}"><button class="btn btn-ghost" type="submit" aria-label="{"Undo check-in for" if p["here"] else word} {esc(p["name"])}">{word}</button></form></li>')
    seats, queue = [p for p in rows if not p["waiting"]], sorted((p for p in rows if p["waiting"]), key=lambda p: p["id"])
    came = sum(1 for p in seats if p["here"])
    remove = "" if not rows else f"""<details class="card poster-edit"><summary>Take someone off the list</summary>
  <form class="form" method="post" action="{base}/event/{eid}/person/0/remove"><label class="field"><span>Who?</span><select name="who">{''.join(f'<option value="{p["id"]}">{esc(p["name"])}, {esc(p["email"])}</option>' for p in rows)}</select></label>
  <p class="muted small">Their seat goes to the next person on the waiting list.</p><button class="btn btn-ghost" type="submit">Remove</button></form></details>"""
    none = "People sign up for this event on your own page, so there is no list here." if signup_of(ev)["mode"] == "link" and not rows else "Nobody has signed up yet."
    body = f"""
{dash_nav(club, token, "events", "", "Door list: " + ev["title"])}
<section class="section door-list" id="door" data-door>
  <p class="door-count"><b>{came}</b> of {len(seats)} here</p>
  <p class="muted small">{fmt_dt(ev['starts_at'])}{", " + esc(ev["venue"]) if ev["venue"] else ""}. Tap a name off as people arrive; tap again to undo. Several people can do this at once.</p>
  {f'<ol class="door-names">{"".join(map(person, seats))}</ol>' if seats else f'<p class="muted">{none}</p>'}
  {f'<h2>Waiting list <span class="count">{len(queue)}</span></h2><p class="muted small">Let in gives them a seat even when the event is full.</p><ol class="door-names">{"".join(map(person, queue))}</ol>' if queue else ''}
</section>
{remove}"""
    return 200, layout("Door list", body, "club")


def handle_person(con, token, eid, pid, does, form):
    """Check someone in or out, or take them off the list. Returns where to go next, or None."""
    con.execute("begin immediate")
    _, ev = own_event(con, token, eid)
    who = to_int(form.get("who")) if does == "remove" else pid
    seat = con.execute("select * from rsvps where id=? and event_id=?", (who, eid)).fetchone() if ev else None
    if not ev:
        con.rollback()
        return None
    if seat and does == "in":
        con.execute("update rsvps set here=?, waiting=0 where id=?", (now(), who))
    elif seat and does == "out":
        con.execute("update rsvps set here='' where id=?", (who,))
    elif seat:
        con.execute("delete from rsvps where id=?", (who,))
        con.execute("delete from reminders where event_id=? and email=?", (eid, seat["email"].lower()))
        fill_seats(con, eid)
    con.commit()
    return f"{base_url(token)}/event/{eid}/door"


def handle_apply(con, slug, form):
    club = club_by_slug(con, slug)
    if not club:
        return 404, layout("Not found", "<h1>Club not found</h1>")
    su = signup_of(club)
    if not club["join_open"] or su["mode"] == "link":
        return page_club(con, slug)
    if not student_ok(con, form):
        return 403, page_club(con, slug, CODE_ERR, form=form)[1]
    name, email = clean(form.get("name", ""), 80), clean(form.get("email", ""), 120)
    answers, err = read_answers(su, form)
    if not name or not ok_email(email):
        err = "Name and a valid email are required."
    if err:
        return 400, page_club(con, slug, f'<p class="notice err">{esc(err)}</p>', form=form)[1]
    con.execute(
        "insert into applications(club_id,name,email,answers,created_at) values(?,?,?,?,?)",
        (club["id"], name, email, json.dumps(answers), now()),
    )
    con.commit()
    return page_club(con, slug, '<p class="notice ok">Application sent. The club will reach out by email.</p>', done=True)


def handle_rsvp(con, eid, form):
    ev = event_by_id(con, eid)
    if not ev:
        return 404, layout("Not found", "<h1>Event not found</h1>")
    su = signup_of(ev)
    if su["mode"] == "link":
        return page_event(con, eid)
    if not student_ok(con, form):
        return 403, page_event(con, eid, CODE_ERR, form)[1]
    name, email = clean(form.get("name", ""), 80), clean(form.get("email", ""), 120)
    answers, err = read_answers(su, form)
    if not name or not ok_email(email):
        err = "Name and a valid email are required."
    if err:
        return 400, page_event(con, eid, f'<p class="notice err">{esc(err)}</p>', form)[1]
    con.execute("begin immediate")
    ev = event_by_id(con, eid)                       # again, now that nobody else can change it
    if not ev or ev["cancelled"] or is_over(ev):
        con.rollback()
        return 400, page_event(con, eid, '<p class="notice err">Sign-up for this event has closed.</p>')[1]
    token, waiting = secrets.token_urlsafe(16), int(bool(ev["capacity"] and rsvp_count(con, eid) >= ev["capacity"]))
    try:
        con.execute("insert into rsvps(event_id,name,email,answers,created_at,token,waiting) values(?,?,?,?,?,?,?)",
                    (eid, name, email, json.dumps(answers), now(), token, waiting))
    except sqlite3.IntegrityError:
        con.rollback()
        return page_event(con, eid, '<p class="notice">That email already has a seat, or a place on the waiting list.</p>', done=True)
    if waiting:
        place = con.execute("select count(*) from rsvps where event_id=? and waiting=1", (eid,)).fetchone()[0]
        head, more = f"You are number {place} on the waiting list.", "If a seat opens up it is yours" + (", and we will email you." if EMAIL_ON else ". Check your seat page to see.")
    else:
        add_reminder(con, eid, email)
        head, more = "Your seat is saved.", "We will email a reminder a day and an hour before." if EMAIL_ON else "Add it to your calendar below so you get a reminder."
    queue_mail(con, email, f"{'Waiting list' if waiting else 'Seat saved'}: {ev['title']}",
               f"{head}\n\n{event_lines(ev)}\n\nCheck or give up your seat: {SITE_URL}/seat/{token}\n")
    con.commit()
    msg = (f'<p class="notice ok">{head} {more}</p><p class="seat-link"><a href="/seat/{token}">Your seat page</a> '
           "Save this link. It shows your seat, and lets you give it up if you cannot come.</p>")
    return page_event(con, eid, msg, done=True)


def add_reminder(con, eid, email):
    try:
        con.execute("insert into reminders(event_id,email,token,created_at) values(?,?,?,?)",
                    (eid, email.lower(), secrets.token_urlsafe(16), now()))
        return True
    except sqlite3.IntegrityError:
        return False


def handle_remind(con, eid, form):
    ev = event_by_id(con, eid)
    if not ev:
        return 404, layout("Not found", page_hero("Not found"))
    if not student_ok(con, form):
        return 403, page_event(con, eid, CODE_ERR)[1]
    email = clean(form.get("email", ""), 120)
    if not EMAIL_ON:
        return 400, page_event(con, eid, '<p class="notice">Email reminders are not switched on here. Use a calendar button below.</p>')[1]
    if not ok_email(email):
        return 400, page_event(con, eid, '<p class="notice err">That email does not look right.</p>')[1]
    added = add_reminder(con, eid, email)
    con.commit()
    msg = ('<p class="notice ok">Done. You will get an email a day and an hour before.</p>' if added
           else '<p class="notice">That email already has a reminder for this event.</p>')
    return page_event(con, eid, msg)


def page_stop(con, token):
    r = con.execute("select r.*, e.title from reminders r join events e on e.id=r.event_id where r.token=?", (token,)).fetchone()
    if r:
        con.execute("delete from reminders where id=?", (r["id"],))
        con.commit()
        text = f"No more reminders for “{esc(r['title'])}”."
    else:
        text = "That reminder was already removed."
    return 200, layout("Reminder stopped", page_hero("Stopped") + f'<p class="after mono">{text}</p>')


def handle_highlight(con, token, form, files):
    club = club_by_token(con, token)
    if not club:
        return 404, layout("Not found", page_hero("Not found"))
    choice = form.get("event_id", "")
    if choice == "outside":
        kind, event_id, title = "outside", None, clean(form.get("outside_title", ""), 120)
        if not title:
            return 400, page_manage(con, token, error='<p class="notice err">Give the outside event a name.</p>')[1]
    else:
        ev = con.execute("select * from events where id=? and club_id=?", (to_int(choice), club["id"])).fetchone()
        if not ev:
            return 400, page_manage(con, token, error='<p class="notice err">Pick one of your events.</p>')[1]
        if ev["starts_at"] > datetime.now().strftime("%Y-%m-%dT%H:%M"):
            return 400, page_manage(con, token, error='<p class="notice err">That event has not happened yet.</p>')[1]
        kind, event_id, title = "event", ev["id"], ev["title"]
    winners = [{"place": PLACES[i], "name": clean(form.get(f"w{i+1}", ""), 120)} for i in range(3) if clean(form.get(f"w{i+1}", ""), 120)]
    if clean(form.get("w4", ""), 160):
        winners.append({"place": "Also", "name": clean(form.get("w4", ""), 160)})
    photos = save_uploads(files, "photos", 8)
    caption = clean(form.get("caption", ""), 300)
    if not photos and not winners and not caption:
        return 400, page_manage(con, token, error='<p class="notice err">Add at least a photo, a winner or a caption.</p>')[1]
    until = (datetime.now() + timedelta(days=HOME_DAYS[kind])).replace(microsecond=0).isoformat()
    con.execute("insert into highlights(club_id,event_id,kind,title,caption,winners,photos,created_at,home_until) values(?,?,?,?,?,?,?,?,?)",
                (club["id"], event_id, kind, title, caption, json.dumps(winners), json.dumps(photos), now(), until))
    con.commit()
    where = "on the home page for a week" if kind == "outside" else "on the home page for two weeks and on your club page"
    return page_manage(con, token, notice=f'<p class="notice ok">Shared. It shows {where}.</p>')


def handle_memory(con, club, form, files):
    """A memory added from the club page: a title, a day, and photos or a line of text."""
    fail = lambda msg: (400, page_club(con, club["slug"], mem_error=f'<p class="notice err">{msg}</p>', draft=form)[1], "")
    title, caption, day = clean(form.get("title", ""), 120), clean(form.get("caption", ""), 300), form.get("day", "")
    if club["status"] != "approved" or club["role"] != "club":
        return 404, layout("Not found", page_hero("Not found")), ""
    if not title:
        return fail("Give the memory a name.")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day) or not parse_dt(day) or day > now()[:10]:
        return fail("Pick a day that has already happened.")
    photos = save_uploads(files, "photos", 8)
    if not photos and not caption:
        return fail("Add a photo (JPG, PNG or WebP under 5 MB) or a line about it.")
    stamp = f"{day}T12:00:00"
    con.execute("insert into highlights(club_id,event_id,kind,title,caption,winners,photos,created_at,home_until) values(?,null,'memory',?,?,'[]',?,?,?)",
                (club["id"], title, caption, json.dumps(photos), stamp, stamp))
    con.commit()
    return 303, "", f"/c/{club['slug']}#memories"


def delete_highlight(con, hid, club_id=None):
    h = con.execute("select * from highlights where id=?", (hid,)).fetchone()
    if not h or (club_id is not None and h["club_id"] != club_id):
        return False
    for url in json.loads(h["photos"] or "[]"):
        f = (UPLOADS / url.rsplit("/", 1)[-1]).resolve()
        if UPLOADS.resolve() in f.parents and f.is_file():
            f.unlink()
    con.execute("delete from highlights where id=?", (hid,))
    con.commit()
    return True


def page_login(con, error="", email=""):
    body = f"""
{page_hero("Login", "", "clubs and events")}
<section class="sheet open" data-reveal data-branch data-label="Login">
  {error}
  <form class="form" method="post" action="/login">
    <label class="field"><span>Email</span><input name="email" type="email" required maxlength="120" autocomplete="username" value="{esc(email)}"></label>
    <label class="field"><span>Password</span><input name="password" type="password" required autocomplete="current-password"></label>
    <button class="btn" type="submit">Log in</button>
  </form>
  <p class="muted small">Forgot the password? Open your backup link and set a new one, or ask the admin.<br>New here? <a href="/register" data-bloom>Register</a></p>
</section>"""
    return 200, layout("Login", body, "login")


NO_HASH = "pbkdf2$%d$%s$%s" % (HASH_ROUNDS, "00" * 16, "00" * 32)


def handle_login(con, form):
    email = clean(form.get("email", ""), 120).lower()
    pw = form.get("password", "")[:200]
    if too_many("login", 60) or too_many("login-email", 10, email):
        return 429, page_login(con, '<p class="notice err">Too many tries. Wait ten minutes.</p>')[1], None
    found = con.execute("select * from clubs where lower(email)=? and pw_hash!='' and status!='suspended' limit 5", (email,)).fetchall()
    if not found:
        check_password(pw, NO_HASH)                       # take as long as a real one, so it does not give away who has an account
    for club in found:
        if check_password(pw, club["pw_hash"]):
            if int(club["pw_hash"].split("$")[1]) < HASH_ROUNDS:
                con.execute("update clubs set pw_hash=? where id=?", (hash_password(pw), club["id"]))
                con.commit()
                club = con.execute("select * from clubs where id=?", (club["id"],)).fetchone()
            login_club(club)
            return 303, "", "/club"
    count_try("login")
    count_try("login-email", email)
    return 401, page_login(con, '<p class="notice err">That email and password do not match an account.</p>', email)[1], None


def handle_password(con, token, form):
    club = club_by_token(con, token)
    if not club:
        return 404, layout("Not found", page_hero("Not found"))
    if isinstance(token, int) and too_many("pw", 10, str(club["id"])):
        return 429, page_manage(con, token, error='<p class="notice err">Too many tries. Wait ten minutes.</p>')[1]
    if isinstance(token, int) and club["pw_hash"] and not check_password(form.get("current", "")[:200], club["pw_hash"]):
        count_try("pw", str(club["id"]))
        return 403, page_manage(con, token, error='<p class="notice err">The current password is not right.</p>')[1]
    pw = form.get("password", "")
    if len(pw) < 8 or pw != form.get("password2", ""):
        return 400, page_manage(con, token, error='<p class="notice err">The password must be 8+ characters and both boxes must match.</p>')[1]
    con.execute("update clubs set pw_hash=? where id=?", (hash_password(pw), club["id"]))
    con.commit()
    login_club(con.execute("select * from clubs where id=?", (club["id"],)).fetchone())
    return page_manage(con, token, notice='<p class="notice ok">Password saved. You are logged in on this device.</p>')


def handle_code(con, form):
    code = re.sub(r"[^A-Za-z0-9-]", "", form.get("code", ""))[:30]
    if os.environ.get("CAMPUS_CODE"):
        return page_admin(con, '<p class="notice">The code is set by the CAMPUS_CODE setting; change it there.</p>')
    if len(code) < 4:
        return page_admin(con, '<p class="notice err">Use at least 4 letters or numbers.</p>')
    set_campus_code(code)
    return page_admin(con, f'<p class="notice ok">Campus code is now {esc(code)}. Everyone types it again once.</p>')


# --------------------------------------------------------------------------
# ICS
# --------------------------------------------------------------------------
def ics_escape(text: str) -> str:
    return (text or "").replace("\\", "\\\\").replace(",", "\\,").replace(";", "\\;").replace("\r", "").replace("\n", "\\n")


def ics_events(events, name="Clubbb") -> str:
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Clubbb//EN", "CALSCALE:GREGORIAN",
             f"X-WR-CALNAME:{ics_escape(name)}"]
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    for ev in events:
        a, b = event_span(ev["starts_at"], ev["ends_at"])
        if not a:
            continue
        lines += [
            "BEGIN:VEVENT", f"UID:event-{ev['id']}@clubbb", f"DTSTAMP:{stamp}",
            f"DTSTART:{ics_stamp(a)}", f"DTEND:{ics_stamp(b)}",
            f"SUMMARY:{'Cancelled: ' if ev['cancelled'] else ''}{ics_escape(ev['title'])}", f"STATUS:{'CANCELLED' if ev['cancelled'] else 'CONFIRMED'}", f"LOCATION:{ics_escape(ev['venue'])}",
            f"DESCRIPTION:{ics_escape((ev['club_name'] or '') + ' - ' + (ev['description'] or ''))}",
            f"URL:{SITE_URL}/e/{ev['id']}",
        ]
        lines += [] if ev["cancelled"] else [             # reminders a day and an hour before
            "BEGIN:VALARM", "ACTION:DISPLAY", f"DESCRIPTION:{ics_escape(ev['title'])} is tomorrow", "TRIGGER:-P1D", "END:VALARM",
            "BEGIN:VALARM", "ACTION:DISPLAY", f"DESCRIPTION:{ics_escape(ev['title'])} starts in an hour", "TRIGGER:-PT1H", "END:VALARM",
        ]
        lines.append("END:VEVENT")
    lines.append("END:VCALENDAR")
    return "\r\n".join(lines)


def ics_calendar(con) -> str:
    return ics_events(upcoming_events(con, 200), "Clubbb events")


# --------------------------------------------------------------------------
# email reminders (optional: set SMTP_HOST and friends)
# --------------------------------------------------------------------------
def send_mail(to: str, subject: str, body: str) -> None:
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = SMTP_FROM, " ".join(to.split()), " ".join(subject.split())
    msg.set_content(body)
    with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=20) as s:
        s.starttls(context=ssl.create_default_context())
        if SMTP_USER:
            s.login(SMTP_USER, SMTP_PASS)
        s.send_message(msg)


def reminder_pass() -> int:
    """Send whatever reminders are due. Day reminder: 1-24 h before. Hour reminder: 0-60 min before."""
    con = connect()
    sent = 0
    try:
        nowdt = datetime.now()
        rows = con.execute(
            "select r.*, e.title, e.starts_at, e.ends_at, e.venue, c.name as club_name from reminders r "
            "join events e on e.id=r.event_id join clubs c on c.id=e.club_id "
            "where (r.sent_day=0 or r.sent_hour=0) and e.cancelled='' and e.starts_at >= ? and e.starts_at <= ?",
            (nowdt.strftime("%Y-%m-%dT%H:%M"), (nowdt + timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M"))).fetchall()
        for r in rows:
            start = parse_dt(r["starts_at"])
            left = (start - nowdt).total_seconds() / 3600
            kind = "hour" if left <= 1 and not r["sent_hour"] else "day" if left > 1 and not r["sent_day"] else None
            if not kind:
                continue
            mins = max(1, round(left * 60))
            when = (f"in {mins} minutes" if mins < 55 else "in an hour") if kind == "hour" else \
                "tomorrow" if start.date() != nowdt.date() else "later today"
            body = (f"{r['title']} starts {when}.\n\n{fmt_dt(r['starts_at'])} · {r['venue'] or 'Venue to be announced'}\n"
                    f"Run by {r['club_name']}.\n\nDetails: {SITE_URL}/e/{r['event_id']}\n\n"
                    f"Stop reminders for this event: {SITE_URL}/r/{r['token']}/stop\n")
            try:
                send_mail(r["email"], f"Reminder: {r['title']} {when}", body)
            except Exception as exc:  # keep going; try again next pass
                print("reminder email failed:", exc)
                continue
            col = "sent_hour" if kind == "hour" else "sent_day"
            con.execute(f"update reminders set {col}=1{', sent_day=1' if kind == 'hour' else ''} where id=?", (r["id"],))
            con.commit()
            sent += 1
    finally:
        con.close()
    return sent


def outbox_pass() -> int:
    """Send waiting email. One that keeps failing is dropped after five tries."""
    con = connect()
    sent = 0
    try:
        for m in con.execute("select * from outbox order by tries, id limit 60").fetchall():
            try:
                send_mail(m["email"], m["subject"], m["body"])
                con.execute("delete from outbox where id=?", (m["id"],))
                sent += 1
            except Exception as exc:
                print("email failed:", exc, flush=True)
                con.execute("update outbox set tries=tries+1 where id=?", (m["id"],))
                con.execute("delete from outbox where tries>=5")
            con.commit()
    finally:
        con.close()
    return sent


def reminder_loop() -> None:
    while True:
        for job in (outbox_pass, reminder_pass):
            try:
                job()
            except Exception:
                traceback.print_exc()
        time.sleep(60)


# --------------------------------------------------------------------------
# server
# --------------------------------------------------------------------------
_gz = {}      # compressed copies of scripts and styles, by name


# Only this site's own scripts run, nothing can frame it, and forms can only post back here.
CSP = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; font-src 'self'; "
       "connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'")
MAX_FORM, MAX_POSTER, MAX_UPLOAD = 256 * 1024, 6 * 1024 * 1024, 45 * 1024 * 1024


class App(BaseHTTPRequestHandler):
    server_version, sys_version = "Clubbb", ""
    timeout = 30                                          # drop visitors that stall, so they cannot tie the site up

    def log_message(self, fmt, *args):
        # private links and typed-in values stay out of the log
        line = re.sub(r"/(manage|r|seat)/[A-Za-z0-9_-]+", r"/\1/***", fmt % args)
        line = re.sub(r"\?\S*", "?***", line)
        print("%s - %s" % (getattr(REQ, "ip", "") or self.address_string(), re.sub(r"[\x00-\x1f\x7f]", "", line)), flush=True)

    def send(self, status, body, ctype="text/html; charset=utf-8", extra=None):
        data = body.encode("utf-8", "replace") if isinstance(body, str) else body
        head = {"Content-Type": ctype, "Content-Length": str(len(data)), "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "same-origin", "X-Frame-Options": "DENY", "Content-Security-Policy": CSP,
                "Cross-Origin-Opener-Policy": "same-origin", "Permissions-Policy": "camera=(), microphone=(), geolocation=()"}
        if getattr(REQ, "https", False):
            head["Strict-Transport-Security"] = "max-age=31536000"
        if ctype.startswith("text/html"):
            head["Cache-Control"] = "no-store" if getattr(REQ, "private", False) else "no-cache"
        head.update(extra or {})
        self.send_response(status)
        for k, v in head.items():
            self.send_header(k, v)
        for c in getattr(REQ, "out", []):
            self.send_header("Set-Cookie", c)
        REQ.out = []
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def redirect(self, location):
        self.send(303, "", extra={"Location": location})

    def start_request(self):
        REQ.cookies = SimpleCookie()
        try:
            REQ.cookies.load(self.headers.get("Cookie", ""))
        except Exception:
            pass
        REQ.out = []
        REQ.student_now, REQ.me = False, None
        REQ.next = False
        REQ.path = urllib.parse.urlsplit(self.path).path if self.command == "POST" else ""
        REQ.ip, REQ.https = self.client_address[0], False
        if TRUST_PROXY:                                   # the last address is the one our own proxy saw
            REQ.ip = self.headers.get("X-Forwarded-For", "").split(",")[-1].strip()[:60] or REQ.ip
            REQ.https = self.headers.get("X-Forwarded-Proto", "").strip().lower() == "https"
        REQ.private = bool(re.match(r"/(club|manage|admin|login|seat)(/|\?|$)", self.path))

    def from_here(self) -> bool:
        """Was this form sent from our own pages? Another site must not act as someone who is logged in here."""
        origin = self.headers.get("Origin")
        if not origin:
            return self.headers.get("Sec-Fetch-Site", "same-origin") in ("same-origin", "none")
        host = urllib.parse.urlsplit(origin).netloc.lower()
        return host in (self.headers.get("Host", "").lower(), urllib.parse.urlsplit(SITE_URL).netloc.lower())

    def skip_body(self, length: int):
        """Let a refused form finish sending (and throw it away), so the browser shows our answer, not an error."""
        left = min(length, 2 * MAX_UPLOAD)
        while left > 0:
            got = self.rfile.read(min(left, 65536))
            if not got:
                break
            left -= len(got)

    def failed(self):
        """Something went wrong while answering: log it, and say so without giving details away."""
        traceback.print_exc()
        self.close_connection = True
        try:
            self.send(500, layout("Error", page_hero("Something broke") + '<p class="after mono">Try again in a minute.</p>'))
        except OSError:
            pass

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        self.start_request()
        try:
            parts = urllib.parse.urlsplit(self.path)
            path, query = parts.path, urllib.parse.parse_qs(parts.query, keep_blank_values=True)
            con = connect()
            try:
                if path.startswith("/static/"):
                    return self.serve_static(path)
                if path.startswith("/uploads/"):
                    name = path[len("/uploads/"):]
                    target = (UPLOADS / name).resolve()
                    if UPLOADS.resolve() in target.parents and target.is_file():
                        ext = target.suffix.lower()
                        return self.send(200, target.read_bytes(), {".jpg": "image/jpeg", ".png": "image/png", ".gif": "image/gif", ".webp": "image/webp"}.get(ext, "application/octet-stream"))
                    return self.send(404, "not found", "text/plain")
                REQ.me = session_club(con)
                if path == "/healthz":                    # for uptime checks: the site answers and the database opens
                    con.execute("select count(*) from clubs").fetchone()
                    return self.send(200, "ok", "text/plain")
                if path == "/":
                    return self.send(*page_home(con))
                if path == "/clubs":
                    return self.send(*page_clubs(con, query))
                if path == "/events":
                    return self.send(*page_events(con, query))
                if path == "/calendar":
                    return self.send(*page_calendar(con, query))
                if path == "/register":
                    return self.send(*page_register(con))
                if path == "/organise":
                    return self.send(*page_organise(con))
                if path == "/registrations":
                    return self.send(*page_registrations(con, query))
                if path == "/contact":
                    return self.send(*page_contact(con))
                if path == "/login":
                    return self.send(*page_login(con))
                if path in ("/club", "/club/people"):
                    club = session_club(con)
                    if not club:
                        return self.redirect("/login")
                    return self.send(*(page_people(con, club["id"]) if path.endswith("people") else page_manage(con, club["id"], draft=copy_draft(con, club["id"], to_int((query.get("copy") or [""])[0])), tab=(query.get("tab") or [""])[0])))
                m = re.fullmatch(r"/(?:club|manage/([A-Za-z0-9_-]+))/event/(\d+)/(edit|door)", path)
                if m:
                    club = None if m.group(1) else session_club(con)
                    if not m.group(1) and not club:
                        return self.redirect("/login")
                    page = page_door if m.group(3) == "door" else page_edit_event
                    return self.send(*page(con, m.group(1) or club["id"], int(m.group(2))))
                if path == "/admin":
                    return self.send(*page_admin(con))
                if path == "/calendar.ics":
                    return self.send(200, ics_calendar(con), "text/calendar; charset=utf-8")
                if path == "/api/clashes":
                    g = lambda k: (query.get(k, [""])[0] or "").strip()
                    club = club_by_token(con, g("token")) if g("token") else session_club(con)
                    data = find_clashes(con, g("starts")[:20], g("ends")[:20], g("venue")[:120], exclude_id=to_int(g("event")),
                                        include_club=club["id"] if club else None)
                    return self.send(200, json.dumps({"clashes": data}), "application/json")
                m = re.fullmatch(r"/e/(\d+)\.ics", path)
                if m:
                    ev = event_by_id(con, int(m.group(1)))
                    if not ev:
                        return self.send(404, "not found", "text/plain")
                    return self.send(200, ics_events([ev], ev["title"]), "text/calendar; charset=utf-8",
                                     {"Content-Disposition": f'attachment; filename="event-{ev["id"]}.ics"'})
                m = re.fullmatch(r"/c/([a-z0-9-]+)/calendar\.ics", path)
                if m:
                    club = club_by_slug(con, m.group(1))
                    if not club:
                        return self.send(404, "not found", "text/plain")
                    evs = [e for e in upcoming_events(con, 200) if e["club_slug"] == club["slug"]]
                    return self.send(200, ics_events(evs, club["name"]), "text/calendar; charset=utf-8")
                m = re.fullmatch(r"/seat/([A-Za-z0-9_-]+)", path)
                if m:
                    return self.send(*page_seat(con, m.group(1)))
                if path == "/api/events":                 # keeps reminders saved in a browser up to date
                    out = {}
                    for i in (query.get("ids") or [""])[0].split(",")[:40]:
                        ev = event_by_id(con, int(i)) if re.fullmatch(r"\d{1,9}", i) else None
                        if ev:
                            out[i] = {"title": ev["title"], "start": ev["starts_at"], "venue": ev["venue"], "off": bool(ev["cancelled"])}
                    return self.send(200, json.dumps(out), "application/json")
                m = re.fullmatch(r"/r/([A-Za-z0-9_-]+)/stop", path)
                if m:
                    return self.send(*page_stop(con, m.group(1)))
                m = re.fullmatch(r"/c/([a-z0-9-]+)", path)
                if m:
                    return self.send(*page_club(con, m.group(1)))
                m = re.fullmatch(r"/e/(\d+)", path)
                if m:
                    return self.send(*page_event(con, int(m.group(1))))
                m = re.fullmatch(r"/(?:club|manage/([A-Za-z0-9_-]+))/people/(applications|\d+)\.csv", path)
                if m:
                    club = None if m.group(1) else session_club(con)
                    if not m.group(1) and not club:
                        return self.redirect("/login")
                    got = people_csv(con, m.group(1) or club["id"], m.group(2))
                    if not got:
                        return self.send(404, layout("Not found", page_hero("Not found")))
                    return self.send(200, got[1], "text/csv; charset=utf-8",
                                     {"Content-Disposition": f'attachment; filename="{got[0]}.csv"', "Cache-Control": "no-store"})
                m = re.fullmatch(r"/manage/([A-Za-z0-9_-]+)", path)
                if m:
                    return self.send(*page_manage(con, m.group(1), draft=copy_draft(con, m.group(1), to_int((query.get("copy") or [""])[0])), tab=(query.get("tab") or [""])[0]))
                m = re.fullmatch(r"/manage/([A-Za-z0-9_-]+)/people", path)
                if m:
                    return self.send(*page_people(con, m.group(1)))
                return self.send(404, layout("Not found", page_hero("Not found")))
            finally:
                con.close()
        except (ConnectionError, TimeoutError):
            self.close_connection = True                  # the visitor left; nothing to do
        except Exception:
            self.failed()

    def do_POST(self):
        self.start_request()
        self.close_connection = True
        try:
            path = urllib.parse.urlsplit(self.path).path
            length = self.headers.get("Content-Length") or "0"
            if not length.isdigit() or self.headers.get("Transfer-Encoding"):
                return self.send(400, "bad request", "text/plain")
            if not self.from_here():
                self.skip_body(int(length))
                return self.send(403, layout("Not sent", page_hero("Not sent") + '<p class="after mono">That form came from another website. Open the page here and try again.</p>'))
            con = connect()
            try:
                # only people who are logged in (or hold a manage link) may send big files
                m = re.match(r"/manage/([A-Za-z0-9_-]+)/", path)
                known = club_by_token(con, m.group(1)) if m else session_club(con) if path.startswith("/club/") else None
                most = MAX_UPLOAD if known else MAX_POSTER if path == "/register" else MAX_FORM
                if int(length) > most:
                    self.skip_body(int(length))
                    return self.send(413, layout("Too large", page_hero("Too large") + '<p class="after mono">That upload is too big. Try fewer or smaller photos.</p>'))
                if too_many("post", 600):
                    self.skip_body(int(length))
                    return self.send(429, layout("Slow down", page_hero("Slow down") + '<p class="after mono">Too many forms from here. Wait a few minutes.</p>'))
                count_try("post")
                REQ.me = session_club(con)
                form, files = read_form(self)
                REQ.next = bool(form.pop("go_next", ""))
                if path == "/register":
                    status, body = handle_register(con, form, files)
                    return self.send(status, body)
                if path == "/organise":
                    return self.send(*handle_organise(con, form))
                if path == "/login":
                    status, body, loc = handle_login(con, form)
                    return self.redirect(loc) if loc else self.send(status, body)
                if path == "/logout":
                    set_cookie("cb_club", "", 0)
                    return self.redirect("/")
                if path == "/admin/login":
                    status, body, loc = handle_admin_login(con, form)
                    return self.redirect(loc) if loc else self.send(status, body)
                if path.startswith("/admin/"):
                    if not is_admin():
                        return self.redirect("/admin")
                    if path == "/admin/logout":
                        set_cookie("cb_admin", "", 0)
                        return self.redirect("/")
                    if path == "/admin/code":
                        return self.send(*handle_code(con, form))
                    m = re.fullmatch(r"/admin/highlight/(\d+)/delete", path)
                    if m:
                        delete_highlight(con, int(m.group(1)))
                        return self.send(*page_admin(con, '<p class="notice ok">Deleted.</p>'))
                    m = re.fullmatch(r"/admin/club/(\d+)/(approve|suspend|reset|delete)", path)
                    if m:
                        return self.send(*handle_admin_club(con, int(m.group(1)), m.group(2)))
                    return self.send(404, layout("Not found", page_hero("Not found")))
                m = re.fullmatch(r"/(?:club|manage/([A-Za-z0-9_-]+))/highlight(?:/(\d+)/(delete))?", path)
                if m:
                    token = m.group(1)
                    if token is None:
                        club = session_club(con)
                        if not club:
                            return self.redirect("/login")
                        token = club["id"]
                    club = club_by_token(con, token)
                    if not club:
                        return self.send(404, layout("Not found", page_hero("Not found")))
                    if m.group(3):
                        ok = delete_highlight(con, int(m.group(2)), club["id"])
                        return self.send(*page_manage(con, token, notice='<p class="notice ok">Deleted.</p>' if ok else ""))
                    return self.send(*handle_highlight(con, token, form, files))
                m = re.fullmatch(r"/(?:club|manage/([A-Za-z0-9_-]+))/poster", path)
                if m:
                    club = None if m.group(1) else session_club(con)
                    if not m.group(1) and not club:
                        return self.redirect("/login")
                    return self.send(*handle_club_poster(con, m.group(1) or club["id"], form, files))
                m = re.fullmatch(r"/(?:club|manage/([A-Za-z0-9_-]+))/event/(\d+)/poster", path)
                if m:
                    club = None if m.group(1) else session_club(con)
                    if not m.group(1) and not club:
                        return self.redirect("/login")
                    return self.send(*handle_event_poster(con, m.group(1) or club["id"], int(m.group(2)), form, files))
                m = re.fullmatch(r"/(?:club|manage/([A-Za-z0-9_-]+))/event/(\d+)/(cancel|restore)", path)
                if m:
                    club = None if m.group(1) else session_club(con)
                    if not m.group(1) and not club:
                        return self.redirect("/login")
                    return self.send(*handle_cancel(con, m.group(1) or club["id"], int(m.group(2)), form, m.group(3) == "cancel"))
                m = re.fullmatch(r"/(?:club|manage/([A-Za-z0-9_-]+))/event/(\d+)/person/(\d+)/(in|out|remove)", path)
                if m:
                    club = None if m.group(1) else session_club(con)
                    if not m.group(1) and not club:
                        return self.redirect("/login")
                    to = handle_person(con, m.group(1) or club["id"], int(m.group(2)), int(m.group(3)), m.group(4), form)
                    return self.redirect(to) if to else self.send(404, layout("Not found", page_hero("Not found")))
                m = re.fullmatch(r"/(?:club|manage/([A-Za-z0-9_-]+))/event/(\d+)/edit", path)
                if m:
                    club = None if m.group(1) else session_club(con)
                    if not m.group(1) and not club:
                        return self.redirect("/login")
                    return self.send(*handle_edit_event(con, m.group(1) or club["id"], int(m.group(2)), form, files))
                m = re.fullmatch(r"/(?:club|manage/([A-Za-z0-9_-]+))/event/(\d+)/photos", path)
                if m:
                    club = None if m.group(1) else session_club(con)
                    if not m.group(1) and not club:
                        return self.redirect("/login")
                    return self.send(*handle_event_photos(con, m.group(1) or club["id"], int(m.group(2)), form, files))
                m = re.fullmatch(r"/(?:club|manage/([A-Za-z0-9_-]+))(?:/event/(\d+))?/signup", path)
                if m:
                    club = None if m.group(1) else session_club(con)
                    if not m.group(1) and not club:
                        return self.redirect("/login")
                    return self.send(*handle_signup(con, m.group(1) or club["id"], int(m.group(2)) if m.group(2) else None, form))
                if path == "/club/memory":
                    club = session_club(con)
                    if not club:
                        return self.redirect("/login")
                    status, body, loc = handle_memory(con, club, form, files)
                    return self.redirect(loc) if loc else self.send(status, body)
                m = re.fullmatch(r"/club/(profile|event|password)", path)
                if m:
                    club = session_club(con)
                    if not club:
                        return self.redirect("/login")
                    fn = {"profile": lambda: handle_profile(con, club["id"], form, files),
                          "event": lambda: handle_event(con, club["id"], form, files),
                          "password": lambda: handle_password(con, club["id"], form)}[m.group(1)]
                    return self.send(*fn())
                m = re.fullmatch(r"/manage/([A-Za-z0-9_-]+)/password", path)
                if m:
                    return self.send(*handle_password(con, m.group(1), form))
                m = re.fullmatch(r"/manage/([A-Za-z0-9_-]+)/profile", path)
                if m:
                    return self.send(*handle_profile(con, m.group(1), form, files))
                m = re.fullmatch(r"/manage/([A-Za-z0-9_-]+)/event", path)
                if m:
                    return self.send(*handle_event(con, m.group(1), form, files))
                m = re.fullmatch(r"/c/([a-z0-9-]+)/apply", path)
                if m:
                    return self.send(*handle_apply(con, m.group(1), form))
                m = re.fullmatch(r"/seat/([A-Za-z0-9_-]+)/leave", path)
                if m:
                    return self.send(*handle_leave(con, m.group(1)))
                m = re.fullmatch(r"/e/(\d+)/rsvp", path)
                if m:
                    return self.send(*handle_rsvp(con, int(m.group(1)), form))
                m = re.fullmatch(r"/e/(\d+)/remind", path)
                if m:
                    return self.send(*handle_remind(con, int(m.group(1)), form))
                return self.send(404, layout("Not found", page_hero("Not found")))
            finally:
                con.close()
        except (ConnectionError, TimeoutError):
            self.close_connection = True
        except Exception:
            self.failed()

    def serve_static(self, path):
        name = path[len("/static/"):]
        target = (STATIC / name).resolve()
        if STATIC.resolve() not in target.parents or not target.is_file():
            return self.send(404, "not found", "text/plain")
        types = {".css": "text/css; charset=utf-8", ".js": "application/javascript; charset=utf-8", ".svg": "image/svg+xml",
                 ".png": "image/png", ".jpg": "image/jpeg", ".webp": "image/webp", ".webm": "video/webm",
                 ".woff2": "font/woff2", ".json": "application/json"}
        # unchanged files are not sent again, so fonts and backgrounds do not flash on every page
        st = target.stat()
        tag = f'"{st.st_mtime_ns:x}-{st.st_size:x}"'
        fixed = target.suffix.lower() in (".woff2", ".webp", ".png", ".jpg")
        head = {"ETag": tag, "Cache-Control": "public, max-age=86400" if fixed else "no-cache"}
        ctype = types.get(target.suffix.lower(), "application/octet-stream")
        if path.startswith("/static/vendor/"):
            head["Cache-Control"] = "public, max-age=604800"
        if self.headers.get("If-None-Match") == tag:
            return self.send(304, "", ctype, head)
        data = target.read_bytes()
        if target.suffix.lower() in (".js", ".css", ".svg") and "gzip" in self.headers.get("Accept-Encoding", ""):
            if _gz.get(name, ("",))[0] != tag:
                _gz[name] = (tag, gzip.compress(data, 6))
            data, head = _gz[name][1], {**head, "Content-Encoding": "gzip", "Vary": "Accept-Encoding"}
        return self.send(200, data, ctype, head)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 128
    _room = threading.BoundedSemaphore(200)               # at most this many visitors at the same moment

    def process_request(self, request, client_address):
        if not self._room.acquire(timeout=5):
            return self.shutdown_request(request)
        super().process_request(request, client_address)

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._room.release()

    def handle_error(self, request, client_address):
        if not isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError)):
            super().handle_error(request, client_address)


# --------------------------------------------------------------------------
# backups: one zip a day with the database and every picture
# --------------------------------------------------------------------------
def make_backup(folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    out, tmp = folder / f"clubbb-{datetime.now():%Y-%m-%d-%H%M%S}.zip", folder / f".copy-{secrets.token_hex(4)}.db"
    try:
        src, dst = connect(), sqlite3.connect(tmp)
        src.backup(dst)                                   # a clean copy, even while people use the site
        dst.close(); src.close()
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
            z.write(tmp, "portal.db")
            for f in sorted(UPLOADS.iterdir()):
                if f.is_file():
                    z.write(f, f"uploads/{f.name}", zipfile.ZIP_STORED)
    finally:
        if tmp.exists():
            tmp.unlink()
    return out


def backup_loop() -> None:
    folder = DATA / "backups"
    while True:
        try:
            have = sorted(folder.glob("clubbb-*.zip"))
            if not have or time.time() - have[-1].stat().st_mtime > 86000:
                make_backup(folder)
                for old in sorted(folder.glob("clubbb-*.zip"))[:-KEEP_BACKUPS]:
                    old.unlink()
        except Exception:
            traceback.print_exc()
        time.sleep(1800)


def main() -> int:
    os.umask(0o077)                                       # the database, pictures and backups are only for this account
    what = sys.argv[1] if len(sys.argv) > 1 else "run"
    if what == "admin-key":
        print(admin_key())
        return 0
    init_db()
    if what == "backup":
        print("Saved", make_backup(Path(sys.argv[2]) if len(sys.argv) > 2 else DATA / "backups"))
        return 0
    if what != "run":
        print("Use: python3 app.py [run | admin-key | backup [folder]]")
        return 2
    print(f"Clubbb on http://{HOST}:{PORT}")
    print(f"Admin page: {SITE_URL}/admin  (see the key with: python3 app.py admin-key)")
    print(f"Email reminders: {'on, via ' + SMTP_HOST if EMAIL_ON else 'off (set SMTP_HOST to switch on)'}", flush=True)
    if EMAIL_ON:
        threading.Thread(target=reminder_loop, daemon=True).start()
    if KEEP_BACKUPS > 0:
        threading.Thread(target=backup_loop, daemon=True).start()
    server = Server((HOST, PORT), App)
    signal.signal(signal.SIGTERM, lambda *_: threading.Thread(target=server.shutdown).start())
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
