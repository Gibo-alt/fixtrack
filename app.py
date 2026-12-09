"""FixTrack maintenance portal: WSGI, SQLite, and no external dependencies."""
import argparse
from contextlib import closing
from datetime import datetime, timezone
from getpass import getpass
from hashlib import pbkdf2_hmac, sha256
from hmac import compare_digest
from html import escape
from http.cookies import SimpleCookie, CookieError
import os
from pathlib import Path
import re
import secrets
import sqlite3
import time
from urllib.parse import parse_qs
from wsgiref.simple_server import make_server

ROOT = Path(__file__).parent
SESSION = "fixtrack_session"
LIFETIME = 8 * 3600
TRANSITIONS = {"open": "in progress", "in progress": "resolved"}
CATEGORIES = ("Plumbing", "Electrical", "Heating", "General")


def connect(path):
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    return db


def initialize(path):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with closing(connect(path)) as db, db:
        db.executescript((ROOT / "schema.sql").read_text())


def password_hash(password, salt):
    return pbkdf2_hmac("sha256", password.encode(), salt, 600_000).hex()


def create_user(db, username, password, role):
    salt = secrets.token_bytes(16)
    db.execute("INSERT INTO users(username, salt, password_hash, role) VALUES (?, ?, ?, ?)",
               (username, salt, password_hash(password, salt), role))


def now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def seed(path):
    with closing(connect(path)) as db, db:
        accounts = (("tenant.alex", "tenant-demo-2026", "tenant"),
                    ("tenant.sam", "tenant-demo-2026", "tenant"),
                    ("staff.jo", "staff-demo-2026", "staff"))
        for username, password, role in accounts:
            if not db.execute("SELECT 1 FROM users WHERE username = ?", (username,)).fetchone():
                create_user(db, username, password, role)
        for username, title, category, details in (
            ("tenant.alex", "Kitchen tap drips", "Plumbing", "Water keeps dripping after the tap is closed."),
            ("tenant.alex", "Hallway light flickers", "Electrical", "The light above the entrance flickers."),
            ("tenant.sam", "Bedroom window sticks", "General", "The latch is stiff and the window will not open fully."),
        ):
            user = db.execute("SELECT id FROM users WHERE username = ?", (username,)).fetchone()
            db.execute("""INSERT INTO tickets(tenant_id,title,category,details,created_at,updated_at)
                          SELECT ?,?,?,?,?,? WHERE NOT EXISTS
                          (SELECT 1 FROM tickets WHERE tenant_id=? AND title=?)""",
                       (user["id"], title, category, details, now(), now(), user["id"], title))


def page(title, content, user=None, csrf=""):
    e = escape
    nav = ""
    if user:
        nav = f'<a href="/">Requests</a><span class="who">{e(user["username"])}</span><form method="post" action="/logout">{hidden(csrf)}<button class="quiet">Sign out</button></form>'
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
      <meta name="viewport" content="width=device-width,initial-scale=1">
      <title>{e(title)} · FixTrack</title><link rel="stylesheet" href="/static/app.css"></head>
      <body><a class="skip" href="#main">Skip to content</a><header><div class="bar"><a class="brand" href="/"><b aria-hidden="true">FT</b><span>FixTrack<small>MAINTENANCE PORTAL</small></span></a><nav aria-label="Main">{nav}</nav></div></header>
      <main id="main" tabindex="-1">{content}</main><footer><span>FixTrack</span><span>Maintenance request portal</span></footer></body></html>"""


def hidden(csrf):
    return f'<input type="hidden" name="csrf" value="{escape(csrf)}">'


def login(csrf, error=""):
    msg = f'<p class="error" role="alert">{escape(error)}</p>' if error else ""
    return page("Sign in", f"""<div class="entry"><section class="intro login"><p class="eyebrow">RESIDENT SERVICES</p>
      <h1>Repair requests, without the guesswork.</h1><p>Report an issue and see where things stand from submission to resolution.</p><div class="entry-steps" aria-label="Request lifecycle"><span>01. Report</span><span>02. Track</span><span>03. Resolve</span></div></section>
      <section class="card login"><h2>Sign in</h2>{msg}<form class="stack" method="post" action="/login">
      {hidden(csrf)}<label>Username<input name="username" autocomplete="username" maxlength="80" required></label>
      <label>Password<input name="password" type="password" autocomplete="current-password" maxlength="128" required></label>
      <button>Sign in</button></form></section></div>""")


def listing(db, user, csrf, filter_key="all"):
    staff = user["role"] == "staff"
    scope, args = ("", ()) if staff else ("WHERE t.tenant_id = ?", (user["id"],))
    rows = db.execute(f"""SELECT t.*, u.username FROM tickets t JOIN users u ON t.tenant_id=u.id
                          {scope} ORDER BY CASE t.status WHEN 'open' THEN 0 WHEN 'in progress' THEN 1 ELSE 2 END,
                          t.id DESC""", args).fetchall()
    counts = {key: sum(row["status"] == key for row in rows) for key in ("open", "in progress", "resolved")}
    filters = {"all": "All requests", "open": "Open", "in-progress": "In progress", "resolved": "Resolved"}
    stat_notes = {"open": "Awaiting action", "in progress": "Work is underway", "resolved": "Work completed"}
    stats = "".join(f'<div class="stat"><div class="stat-head"><span class="dot {label.replace(" ", "-")}" aria-hidden="true"></span><b>{label.title()}</b></div><strong>{n}</strong><span>{stat_notes[label]}</span></div>' for label, n in counts.items())
    tabs = "".join(f'<a href="/?status={key}"' + (' aria-current="true"' if key == filter_key else '') + f'>{label}</a>' for key, label in filters.items())
    visible = [r for r in rows if filter_key == "all" or r["status"].replace(" ", "-") == filter_key]
    tickets = "".join(
        f'<li><div><span class="meta">#{r["id"]:04d} · {escape(r["category"])}'
        f'{(" · " + escape(r["username"])) if staff else ""}</span>'
        f'<a href="/tickets/{r["id"]}">{escape(r["title"])}</a></div>{badge(r["status"])}</li>'
        for r in visible)
    if not tickets:
        tickets = '<li class="empty">No requests match this view.</li>'
    form = "" if staff else f"""<section class="card"><h2>Report an issue</h2><p class="subtle">A short description helps staff find and fix the problem faster.</p><form class="stack" method="post" action="/tickets">
      {hidden(csrf)}<label>Short title<input name="title" maxlength="100" required></label>
      <label>Category<select name="category">{''.join(f'<option>{c}</option>' for c in CATEGORIES)}</select></label>
      <label>What happened?<textarea name="details" maxlength="2000" rows="4" required></textarea></label>
      <button>Submit request</button></form></section>"""
    title = "Maintenance queue" if staff else "Your requests"
    summary = "Assign requests to yourself, track progress, and mark work resolved." if staff else "See updates and report maintenance issues in one place."
    return page(title, f"""<section class="intro"><p class="eyebrow">{'STAFF WORKSPACE' if staff else 'TENANT WORKSPACE'}</p>
      <h1>{title}</h1><p>{summary}</p></section><div class="stats">{stats}</div>
      <div class="layout"><section class="card"><div class="section-head"><h2>Requests</h2><span class="result-count" aria-label="{len(visible)} results">{len(visible)}</span></div><nav class="filters" aria-label="Filter requests">{tabs}</nav><ul class="tickets">{tickets}</ul></section>{form}</div>""", user, csrf)


def badge(status):
    return f'<span class="badge {escape(status.replace(" ", "-"))}">{escape(status.title())}</span>'


def detail(ticket, events, user, csrf):
    staff = user["role"] == "staff"
    assigned = escape(ticket["assignee"] or "Unassigned")
    buttons = ""
    if staff and ticket["status"] in TRANSITIONS:
        if not ticket["assignee_id"]:
            buttons = f'<form method="post" action="/tickets/{ticket["id"]}/assign">{hidden(csrf)}<button>Assign to me</button></form>'
        elif ticket["assignee_id"] == user["id"]:
            label = "Start work" if ticket["status"] == "open" else "Mark resolved"
            buttons = f'<form method="post" action="/tickets/{ticket["id"]}/advance">{hidden(csrf)}<button>{label}</button></form>'
    history = "".join(f'<li>{escape(r["event"])} <span class="meta">{escape(r["created_at"])}</span></li>' for r in events)
    return page(ticket["title"], f"""<a href="/">← All requests</a><section class="intro">
      <p class="eyebrow">REQUEST #{ticket['id']:04d} · {escape(ticket['category'])}</p>
      <h1>{escape(ticket['title'])}</h1>{badge(ticket['status'])}</section>
      <div class="layout"><section class="card"><h2>Details</h2><p class="details">{escape(ticket['details'])}</p>
      <p class="meta">Submitted {escape(ticket['created_at'])}</p><p>Assigned to: {assigned}</p>{buttons}</section>
      <section class="card"><h2>Timeline</h2><ul class="timeline"><li>Request submitted <span class="meta">{escape(ticket['created_at'])}</span></li>{history}</ul></section></div>""", user, csrf)


def read_cookie(environ, name):
    jar = SimpleCookie()
    try:
        jar.load(environ.get("HTTP_COOKIE", ""))
    except CookieError:
        return ""
    value = jar[name].value if name in jar else ""
    return value if re.fullmatch(r"[A-Za-z0-9_-]{32,100}", value) else ""


def digest(token):
    return sha256(token.encode()).hexdigest()


def cookie(name, token, age, secure):
    return ("Set-Cookie", f"{name}={token}; Path=/; Max-Age={age}; HttpOnly; SameSite=Lax" + ("; Secure" if secure else ""))


def form_data(environ):
    try:
        length = int(environ.get("CONTENT_LENGTH") or 0)
        if not 0 <= length <= 16_384 or environ.get("CONTENT_TYPE", "").split(";")[0] != "application/x-www-form-urlencoded":
            return None
        parsed = parse_qs(environ["wsgi.input"].read(length).decode("utf-8"), max_num_fields=8, keep_blank_values=True)
        if any(len(values) != 1 for values in parsed.values()):
            return None
        return {name: values[0] for name, values in parsed.items()}
    except (ValueError, UnicodeError):
        return None


def create_app(db_path, secure=False):
    initialize(db_path)

    def app(env, start):
        def send(status, body="", headers=(), content_type="text/html; charset=utf-8"):
            body = body.encode("utf-8")
            start(status, [("Content-Type", content_type), ("Content-Length", str(len(body))),
                           ("Cache-Control", "no-store"), ("X-Content-Type-Options", "nosniff"),
                           ("Content-Security-Policy", "default-src 'none'; style-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'"),
                           *headers])
            return [body]

        def redirect(location, *headers):
            return send("303 See Other", headers=(("Location", location), *headers))

        def problem(status, message):
            return send(status, page("Request not completed", f'<h1>{escape(message)}</h1><p><a href="/">Back to requests</a></p>'))

        method, route = env["REQUEST_METHOD"], env["PATH_INFO"]
        if route == "/static/app.css" and method == "GET":
            return send("200 OK", (ROOT / "static/app.css").read_text(), content_type="text/css; charset=utf-8")
        if method not in ("GET", "POST"):
            return problem("405 Method Not Allowed", "Method not allowed.")
        raw = read_cookie(env, SESSION)
        with closing(connect(db_path)) as db, db:
            user = db.execute("""SELECT u.*, s.csrf FROM sessions s JOIN users u ON s.user_id=u.id
                                 WHERE s.token_hash=? AND expires>?""", (digest(raw), int(time.time()))).fetchone() if raw else None
            if route == "/login":
                if user:
                    return redirect("/")
                nonce = read_cookie(env, "fixtrack_login")
                if method == "GET":
                    nonce = secrets.token_urlsafe(32)
                    return send("200 OK", login(nonce), (cookie("fixtrack_login", nonce, 900, secure),))
                form = form_data(env)
                if not form or not nonce or not form.get("csrf", "").isascii() or not compare_digest(form.get("csrf", ""), nonce):
                    return problem("403 Forbidden", "Sign-in form expired. Open sign-in again.")
                name, password = form.get("username", "").strip(), form.get("password", "")
                result = db.execute("SELECT * FROM users WHERE username=?", (name,)).fetchone()
                valid_length = len(password) <= 128
                value = password_hash(password if valid_length else "", result["salt"] if result else b"fixtrack-invalid")
                if not result or not valid_length or not compare_digest(value, result["password_hash"]):
                    return send("401 Unauthorized", login(nonce, "Username or password not recognised."))
                token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
                db.execute("DELETE FROM sessions WHERE expires <= ?", (int(time.time()),))
                db.execute("INSERT INTO sessions VALUES (?, ?, ?, ?)", (digest(token), result["id"], csrf, int(time.time()) + LIFETIME))
                return redirect("/", cookie(SESSION, token, LIFETIME, secure), cookie("fixtrack_login", "deleted", 0, secure))

            if not user:
                return redirect("/login")
            csrf = user["csrf"]
            if method == "POST":
                form = form_data(env)
                supplied = form.get("csrf", "") if form else ""
                if not supplied.isascii() or not compare_digest(supplied, csrf):
                    return problem("403 Forbidden", "Form verification failed. Reload and try again.")
            if route == "/logout" and method == "POST":
                db.execute("DELETE FROM sessions WHERE token_hash=?", (digest(raw),))
                return redirect("/login", cookie(SESSION, "deleted", 0, secure))
            if route == "/" and method == "GET":
                query = parse_qs(env.get("QUERY_STRING", ""), max_num_fields=8) if len(env.get("QUERY_STRING", "")) <= 150 and env.get("QUERY_STRING", "").count("&") < 8 else {}
                selected = query.get("status", ["all"])[0]
                if selected not in ("all", "open", "in-progress", "resolved"):
                    selected = "all"
                return send("200 OK", listing(db, user, csrf, selected))
            if route == "/tickets" and method == "POST":
                if user["role"] != "tenant":
                    return problem("403 Forbidden", "Only tenants can report an issue.")
                title, category, details = (form.get(k, "").strip() for k in ("title", "category", "details"))
                if not 1 <= len(title) <= 100 or category not in CATEGORIES or not 1 <= len(details) <= 2000:
                    return problem("400 Bad Request", "Enter a title, category and issue description within the limits.")
                created = now()
                row = db.execute("INSERT INTO tickets(tenant_id,title,category,details,created_at,updated_at) VALUES (?,?,?,?,?,?)",
                                 (user["id"], title, category, details, created, created))
                return redirect(f"/tickets/{row.lastrowid}")
            matched = re.fullmatch(r"/tickets/([1-9][0-9]{0,17})(?:/(assign|advance))?", route)
            if not matched:
                return problem("404 Not Found", "Page not found.")
            ident, action = matched.groups()
            ticket = db.execute("""SELECT t.*, u.username AS assignee FROM tickets t
                                   LEFT JOIN users u ON u.id=t.assignee_id WHERE t.id=?""", (int(ident),)).fetchone()
            staff = user["role"] == "staff"
            if not ticket or (not staff and ticket["tenant_id"] != user["id"]):
                return problem("404 Not Found", "Request not found.")
            if method == "GET" and not action:
                events = db.execute("SELECT * FROM events WHERE ticket_id=? ORDER BY id", (ticket["id"],)).fetchall()
                return send("200 OK", detail(ticket, events, user, csrf))
            if method == "POST" and action:
                if not staff:
                    return problem("403 Forbidden", "Only staff can update a request.")
                timestamp = now()
                ticket_id = ticket["id"]
                if action == "assign":
                    result = db.execute("""UPDATE tickets SET assignee_id=?, updated_at=?
                                           WHERE id=? AND assignee_id IS NULL AND status<>'resolved'""", (user["id"], timestamp, ticket_id))
                    event = "Staff member assigned"
                else:
                    step = TRANSITIONS.get(ticket["status"])
                    if step is None:
                        return problem("409 Conflict", "This request is already resolved.")
                    result = db.execute("""UPDATE tickets SET status=?, updated_at=?
                                           WHERE id=? AND assignee_id=? AND status=?""",
                                        (step, timestamp, ticket_id, user["id"], ticket["status"]))
                    event = f"Status updated to {step}"
                if result.rowcount != 1:
                    return problem("409 Conflict", "Request changed or is not assigned to you. Reload and try again.")
                db.execute("INSERT INTO events(ticket_id,event,created_at) VALUES (?,?,?)", (ticket_id, event, timestamp))
                return redirect(f"/tickets/{ticket_id}")
            return problem("405 Method Not Allowed", "Method not allowed.")
    return app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default=os.environ.get("FIXTRACK_DB", "data/fixtrack.sqlite3"))
    sub = parser.add_subparsers(dest="command", required=True)
    serve = sub.add_parser("serve")
    serve.add_argument("--port", type=int, default=8080)
    serve.add_argument("--secure-cookies", action="store_true")
    sub.add_parser("demo")
    provision = sub.add_parser("add-user")
    provision.add_argument("username")
    provision.add_argument("role", choices=("tenant", "staff"))
    args = parser.parse_args()
    if args.command == "serve":
        with make_server("127.0.0.1", args.port, create_app(args.db, args.secure_cookies)) as server:
            print(f"FixTrack: http://127.0.0.1:{args.port}", flush=True)
            server.serve_forever()
    else:
        initialize(args.db)
        if args.command == "demo":
            seed(args.db)
            print("Fictional demo accounts and requests are ready.")
        else:
            password = getpass("Password (12–128 characters): ")
            if not 12 <= len(password) <= 128 or not re.fullmatch(r"[a-z0-9._-]{3,80}", args.username):
                parser.error("Use a valid username and password.")
            if password != getpass("Confirm password: "):
                parser.error("Passwords do not match.")
            with closing(connect(args.db)) as db, db:
                create_user(db, args.username, password, args.role)


if __name__ == "__main__":
    main()
