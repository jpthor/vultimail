"""One owner approval pairs one browser with one device. No Proton login forms."""

import base64
import contextlib
import hashlib
import hmac
import re
import secrets
import sqlite3
import time
from html import escape
from http.cookies import SimpleCookie
from urllib.parse import parse_qs, urlsplit

import segno

COOKIE = "__Host-vultidav"
LIFETIME = 900
CODE = re.compile("[A-Z2-7]{16}")


def reference(token):
    return base64.b32encode(hashlib.sha256(token.encode()).digest()[:10]).decode()


def grouped(code):
    return " ".join(code[i : i + 4] for i in range(0, 16, 4))


class Approvals:
    """Private SQLite exchange. Public requests cannot create approvals."""

    def __init__(self, root, origin):
        self.path = root / ".approvals.sqlite"
        self.origin = origin
        with contextlib.closing(sqlite3.connect(self.path)) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS approvals (
                code TEXT PRIMARY KEY, host TEXT, account TEXT, binding TEXT,
                expires INTEGER, used INTEGER DEFAULT 0)""")

    def approve(self, code, account, binding):
        code = "".join(code.split()).upper()
        if not CODE.fullmatch(code):
            raise ValueError("Invalid browser reference")
        with contextlib.closing(sqlite3.connect(self.path)) as db, db:
            now = int(time.time())
            db.execute("DELETE FROM approvals WHERE expires <= ?", (now,))
            db.execute(
                "INSERT INTO approvals(code,host,account,binding,expires) VALUES(?,?,?,?,?)",
                (code, self.origin, account, binding, now + LIFETIME),
            )

    def lookup(self, code, consume=False):
        with contextlib.closing(sqlite3.connect(self.path)) as db, db:
            if consume:
                db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT account,binding FROM approvals WHERE code=? AND host=? "
                "AND expires>? AND used=0",
                (code, self.origin, time.time()),
            ).fetchone()
            if row and consume:
                db.execute("UPDATE approvals SET used=1 WHERE code=?", (code,))
            return row


STYLE = """
*{box-sizing:border-box}
:root{color-scheme:light;font:16px/1.5 system-ui,sans-serif;color:#133835;background:#f3f6f1}
body{margin:0;padding:0 18px 36px}
main{max-width:530px;margin:auto}
header,footer,.row,.choice{display:flex;align-items:center;gap:12px}
header{padding:clamp(24px,7vh,72px) 4px 26px;font-size:20px;letter-spacing:-.5px}
header b{font-weight:680}
.mark{background:#125b4e;border-radius:12px;width:38px;height:38px;padding:8px}
.small,footer{color:#506a64;font-size:13px}
header .small{margin-left:auto;letter-spacing:0}
article{background:white;padding:clamp(22px,5vw,38px);border:1px solid #dbe4db;
border-radius:24px;box-shadow:0 14px 40px #173c3510}
h1{font:normal clamp(32px,7vw,42px)/1.1 Georgia,serif;letter-spacing:-1.2px;margin:10px 0 14px}
h2,legend{font-weight:650;font-size:16px;margin:0 0 5px;padding:0}
p{margin:0 0 18px;color:#45635d}
.step{font-size:11px;letter-spacing:1.6px;font-weight:750;color:#146553;text-transform:uppercase}
.row{align-items:start;margin:22px 0}
.row p{margin:0;font-size:15px}
.num{display:grid;place-items:center;border-radius:50%;min-width:30px;height:30px;
background:#e1f4e7;color:#105c48;font-size:14px;font-weight:650}
button,a.button{display:block;background:#105d4d;color:white;border:none;border-radius:12px;
padding:15px 16px;width:100%;cursor:pointer;text-align:center;text-decoration:none;
font:650 16px system-ui;margin:18px 0 0}
button:hover,a.button:hover{background:#073e34}
:focus-visible{outline:3px solid #dc9b26;outline-offset:3px}
a{color:#125b4e}
footer{padding:20px 4px;justify-content:center;flex-wrap:wrap}
code,.box{font-family:ui-monospace,monospace;overflow-wrap:anywhere}
.box{background:#edf6ef;padding:14px;border-radius:12px;margin:8px 0 18px}
.ref{font-size:clamp(15px,4.3vw,22px);font-weight:600;text-align:center}
.choice{border:1px solid #d0ded6;padding:13px 12px;border-radius:12px;margin-top:9px;cursor:pointer}
.choice:has(:checked){border-color:#20866a;background:#f2faf5}
input{accent-color:#166751;height:19px;width:19px;flex-shrink:0}
fieldset{border:none;padding:0;margin:22px 0;min-width:0}
input[type=text]{font-size:16px;border:1px solid #bccdc3;padding:12px;border-radius:10px;width:100%;height:auto;margin:7px 0}
img{display:block;max-width:100%;width:270px;margin:0 auto;image-rendering:pixelated}
hr{border:0;border-top:1px solid #e2e9e4;margin:22px 0}
.subtle{background:#e7f2ed;color:#125b4e}
.subtle:hover{background:#d6e8df}
"""

LOGO = """<svg class="mark" viewBox="0 0 24 24" aria-hidden="true">
<path d="M2 4l10 16L22 4" fill="none" stroke="white" stroke-width="3.4" stroke-linejoin="round"/>
<circle cx="12" cy="6" r="3" fill="#bde88d"/></svg>"""


def page(start, title, body, *, status="200 OK", cookie=None):
    nonce = secrets.token_urlsafe(18)
    headers = [
        ("Content-Type", "text/html; charset=utf-8"),
        ("Cache-Control", "no-store"),
        ("Referrer-Policy", "same-origin"),
        ("X-Content-Type-Options", "nosniff"),
        ("X-Frame-Options", "DENY"),
        ("Permissions-Policy", "camera=(), microphone=(), geolocation=()"),
        (
            "Content-Security-Policy",
            (
                f"default-src 'none'; img-src data:; style-src 'nonce-{nonce}'; "
                f"script-src 'nonce-{nonce}'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
            ),
        ),
    ]
    if cookie is not None:
        headers.append(
            (
                "Set-Cookie",
                (
                    f"{COOKIE}={cookie}; Max-Age={LIFETIME if cookie else 0}; "
                    "Path=/; Secure; HttpOnly; SameSite=Strict"
                ),
            )
        )
    start(status, headers)
    return [
        f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title} · VultiDAV</title><style nonce="{nonce}">{STYLE}</style></head>
<body><main><header>{LOGO}<b>VultiDAV</b><span class="small">Family sync</span></header>
<article><div class="step">Device setup</div><h1>{title}</h1>{body}</article>
<footer>Use a private browser on a device you trust.</footer></main>
<script nonce="{nonce}">const copy=document.getElementById('copy');
if(copy)copy.onclick=async()=>{{try{{await navigator.clipboard.writeText(document.getElementById('secret').textContent);
copy.textContent='Copied';}}catch{{copy.textContent='Select the password above to copy it';}}}};
if(document.getElementById('waiting'))setTimeout(()=>location.replace('/setup'),5000);
</script></body></html>""".encode()
    ]


def intro(start, dav_origin):
    return page(
        start,
        "Connect your phone",
        f"""
<p>Use your contacts and calendars in the apps on your iPhone or Android.</p>
<div class="row"><span class="num">1</span><div><h2>Accept your invitation</h2>
<p>Reply to the family invitation from your own address. Any reply accepts. Already a member? Continue below.</p></div></div>
<div class="row"><span class="num">2</span><div><h2>Approve this browser</h2>
<p>Confirm the reference in your private owner terminal. Never enter a Proton password on this site.</p></div></div>
<div class="row"><span class="num">3</span><div><h2>Choose what to sync</h2>
<p>Get an iPhone password or a DAVx⁵ QR code for <strong>{escape(urlsplit(dav_origin).netloc)}</strong>.</p></div></div>
<form method="post" action="/begin"><button>Start setup &nbsp; →</button></form>""",
    )


def waiting(start, token):
    return page(
        start,
        "Approve this browser",
        f"""
<p id="waiting">In your private owner terminal, enter this reference when VultiDAV asks. Check the address and device before approving.</p>
<div class="box ref">{grouped(reference(token))}</div>
<p>Keep this page open. It checks for approval automatically for up to 15 minutes.</p>
<p class="small">Never share this reference in chat or approve one sent to you. If your Proton account is not connected yet, complete private enrollment first.</p>
<a href="/setup">Check again</a>""",
    )


def options(start, account):
    boxes = "".join(
        f'<label class="choice"><input type="checkbox" name="cal" '
        f'value="{alias}" checked>{escape(name)}</label>'
        for alias, (_, name) in account.profiles.items()
    )
    return page(
        start,
        "Choose your device",
        f"""
<p>Pairing <b>{escape(account.address)}</b>. Each phone gets a separate password.</p>
<form method="post" action="/device">
<fieldset><legend>Phone</legend>
<label class="choice"><input type="radio" name="phone" value="iphone" required>iPhone</label>
<label class="choice"><input type="radio" name="phone" value="pixel">Android · DAVx⁵</label></fieldset>
<label for="label">Device name</label>
<input id="label" type="text" name="label" maxlength="32" required pattern="[a-z][a-z0-9_]{{0,31}}" placeholder="pixel or iphone">
<div class="small">Use a new name with lowercase letters, numbers or underscores.</div>
<fieldset><legend>Sync on this phone</legend>
<div class="choice">Proton Contacts · included</div>{boxes}</fieldset>
<button>Pair this device &nbsp; →</button></form>""",
    )


def paired(start, account, device, secret, uri):
    url = escape(account.origin)
    if uri:
        qr = segno.make_qr(uri, error="m").png_data_uri(scale=6)
        title = "Connect DAVx⁵"
        content = f"""<p>On your Pixel, open DAVx⁵ and scan this QR code using the add account button. Or open it directly on this phone.</p>
<img alt="One-use DAVx⁵ pairing QR" src="{qr}">
<a class="button" href="{escape(uri)}">Open in DAVx⁵</a>
<hr><p>Scan once within five minutes, then sign in promptly. Select Proton Contacts and the calendars you want.</p>"""
    else:
        title = "Connect your iPhone"
        content = f"""<p>In Settings, add a CardDAV account under Contacts. For calendars, also add a CalDAV account under Calendar. Use the same details for both.</p>
<h2>Server</h2><div class="box">{url}</div><h2>Username</h2><div class="box">vultimail</div>
<h2>Device password</h2><div class="box" id="secret">{escape(secret)}</div>
<button id="copy" class="subtle">Copy password</button>
<hr><p>Use within five minutes to activate. This password is shown only once.</p>"""
    return page(
        start,
        title,
        content
        + f"""<p class="small">Device · {escape(device)}. Keep these details private.</p>
<a class="button" href="/">Finish setup</a>""",
        cookie="",
    )


def unavailable(start):
    return page(
        start,
        "Start a new setup",
        "<p>This setup is invalid, expired or already used.</p>"
        '<a class="button" href="/">Return to setup</a>',
        status="403 Forbidden",
        cookie="",
    )


def gateway(auth_origin, dav_origin, sync, approvals, resolve, issue, join=None):
    auth_host = urlsplit(auth_origin).netloc.lower()
    dav_host = urlsplit(dav_origin).netloc.lower()

    def route(env, start):
        host = env.get("HTTP_HOST", "").lower()
        path, method = env["PATH_INFO"], env["REQUEST_METHOD"]
        if host == dav_host:
            if path != "/family/join":
                return sync(env, start)
        elif host == auth_host:
            if path == "/family/join" and join:
                return join(env, start)
            if path == "/" and method == "GET":
                return intro(start, dav_origin)
            if path in ("/begin", "/device") and method == "POST":
                if (
                    env.get("HTTP_ORIGIN") != auth_origin
                    or env.get("CONTENT_TYPE") != "application/x-www-form-urlencoded"
                ):
                    return unavailable(start)
                if path == "/begin":
                    token = secrets.token_urlsafe(32)
                    start(
                        "303 See Other",
                        [
                            ("Location", "/setup"),
                            ("Cache-Control", "no-store"),
                            (
                                "Set-Cookie",
                                f"{COOKIE}={token}; Max-Age={LIFETIME}; Secure; HttpOnly; Path=/; SameSite=Strict",
                            ),
                        ],
                    )
                    return [b""]
            elif not (path == "/setup" and method == "GET"):
                start("404 Not Found", [("Cache-Control", "no-store")])
                return [b""]
            try:
                cookies = SimpleCookie(env.get("HTTP_COOKIE", ""))
                token = cookies[COOKIE].value
                if not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
                    return unavailable(start)
                code = reference(token)
                record = approvals.lookup(code)
                if record is None:
                    return (
                        waiting(start, token)
                        if path == "/setup"
                        else unavailable(start)
                    )
                key, bound = record
                account, current = resolve(key)
                if not hmac.compare_digest(current, bound):
                    return unavailable(start)
                if path == "/setup":
                    return options(start, account)
                length = int(env.get("CONTENT_LENGTH") or 0)
                if not 1 <= length <= 2048:
                    raise ValueError()
                form = parse_qs(
                    env["wsgi.input"].read(length).decode("ascii"),
                    strict_parsing=True,
                    max_num_fields=10,
                )
                (phone,) = form.pop("phone")
                (device,) = form.pop("label")
                aliases = form.pop("cal", [])
                if (
                    form
                    or phone not in ("iphone", "pixel")
                    or not re.fullmatch("[a-z][a-z0-9_]{0,31}", device)
                    or len(set(aliases)) != len(aliases)
                    or not set(aliases) <= account.profiles.keys()
                ):
                    raise ValueError()
                if approvals.lookup(code, consume=True) != record:
                    return unavailable(start)
                secret, uri = issue(account, device, phone, aliases)
                return paired(start, account, device, secret, uri)
            except FileExistsError:
                return page(
                    start,
                    "Name already in use",
                    '<p>Your existing device is unchanged. Start again with another name.</p><a href="/">Start again</a>',
                    status="409 Conflict",
                    cookie="",
                )
            except Exception:  # noqa: BLE001 - sanitize errors before they reach HTTP logs
                return unavailable(start)
        start("404 Not Found", [("Cache-Control", "no-store")])
        return [b""]

    return route
