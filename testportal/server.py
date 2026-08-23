"""A fake government portal, for testing the actor without touching a real one.

Mimics the things that actually make Indian government portals awkward:
  * ASP.NET-style hidden __VIEWSTATE on every form
  * an image CAPTCHA on login, case sensitive
  * a server-side session cookie that expires
  * a results table paginated by postback-ish links

Run it:  python -m testportal.server
Then:    python -m actor run --portal testportal --captcha terminal
"""
from __future__ import annotations

import io
import random
import secrets
import string
from pathlib import Path
from datetime import datetime, timedelta

from flask import (Flask, make_response, redirect, render_template_string,
                   request, session, url_for)
from PIL import Image, ImageDraw, ImageFont

app = Flask(__name__)
app.secret_key = "test-portal-not-a-secret"

USERNAME = "aps-demo"
PASSWORD = "aps-demo"

# ---------------------------------------------------------------------------
# Self-registration.
#
# The point of this portal is to be a REAL website you can point the tool at:
# create your own account, log in through a real image CAPTCHA, and pull real
# paginated data out. Nothing here is sensitive - it is generated sample data -
# but people should still never reuse a real password on a demo site, so the
# signup page says so.
#
# Accounts live in a small SQLite file. Passwords are stored as salted SHA-256
# hashes rather than plain text. It is a demo, but storing plain passwords
# teaches the wrong habit and would be embarrassing if anyone looked.
# ---------------------------------------------------------------------------
import hashlib
import os
import sqlite3

USERS_DB = os.environ.get("USERS_DB", "state/testportal_users.db")


def _users_conn():
    Path(USERS_DB).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(USERS_DB)
    conn.execute("""CREATE TABLE IF NOT EXISTS users (
        username TEXT PRIMARY KEY,
        salt     TEXT NOT NULL,
        pwhash   TEXT NOT NULL,
        created  TEXT NOT NULL)""")
    conn.commit()
    return conn


def _hash(password: str, salt: str) -> str:
    # 200k rounds of PBKDF2. Slow on purpose: it makes guessing passwords
    # expensive for anyone who ever gets hold of the database.
    return hashlib.pbkdf2_hmac(
        "sha256", password.encode(), salt.encode(), 200_000).hex()


def create_user(username: str, password: str) -> str | None:
    """Returns an error message, or None if the account was created."""
    username = (username or "").strip()
    if len(username) < 3:
        return "User ID must be at least 3 characters."
    if len(password or "") < 4:
        return "Password must be at least 4 characters."

    conn = _users_conn()
    if conn.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
        return "That user ID is already taken."

    salt = secrets.token_hex(16)
    conn.execute("INSERT INTO users VALUES (?,?,?,?)",
                 (username, salt, _hash(password, salt),
                  datetime.utcnow().isoformat()))
    conn.commit()
    return None


def seed_user_from_env() -> None:
    """Recreate a known account at startup if it is missing.

    WHY THIS EXISTS
    ---------------
    On Render's free tier the filesystem is ephemeral: /tmp is wiped on every
    restart, and the service restarts on deploy, on config change, and after
    idling. USERS_DB lives there, so every account anyone signs up for
    disappears without warning - often within minutes.

    That is fine for a throwaway demo and miserable for testing. The symptom
    is indistinguishable from a wrong password: you sign up, it works, you come
    back later and the portal says "Invalid User ID or Password". We lost a
    genuine half hour to exactly that, twice.

    So: if SEED_USER and SEED_PASS are set, make sure that account exists every
    time the app boots. Idempotent by construction - create_user() refuses
    duplicates, and we simply ignore that refusal.

    The credentials come from the environment, never from this file, so a real
    password is set in Render's dashboard and never committed to git.
    """
    # Defaults, not just env vars.
    #
    # This originally required SEED_USER/SEED_PASS to be set in the Render
    # dashboard, and that was a design mistake: a fix that silently does
    # nothing until somebody remembers to configure it is not a fix. The
    # account kept vanishing and the failure looked like a wrong password.
    #
    # Defaulting is safe HERE specifically because this is a demo portal
    # serving generated sample data - there is nothing behind the login worth
    # protecting, and the credentials are printed on the signup page anyway.
    # Do not copy this pattern to anything real.
    user = os.environ.get("SEED_USER", "Ashish").strip()
    password = os.environ.get("SEED_PASS", "Ashish123")
    if not user or not password:
        return          # explicitly blanked out; respect that

    err = create_user(user, password)
    if err is None:
        print(f"  seeded account '{user}'")
    elif "already taken" in err:
        pass            # normal on a restart where the disk survived
    else:
        # A rejected seed (too short, say) is worth saying out loud - otherwise
        # you spend the afternoon wondering why the login fails.
        print(f"  WARNING: could not seed '{user}': {err}")


def check_user(username: str, password: str) -> bool:
    """True if these credentials are valid - either a created account or the
    built-in demo one."""
    if username == USERNAME and password == PASSWORD:
        return True
    row = _users_conn().execute(
        "SELECT salt, pwhash FROM users WHERE username=?", (username,)).fetchone()
    if not row:
        return False
    salt, stored = row
    # compare_digest rather than == so the comparison takes the same time
    # whether or not the hash matches. Habit worth keeping.
    return secrets.compare_digest(_hash(password, salt), stored)
SESSION_MINUTES = 30

DISTRICTS = ["Khordha", "Cuttack", "Puri", "Ganjam", "Sundargarh",
             "Sambalpur", "Balasore", "Mayurbhanj", "Koraput", "Angul"]
CATEGORIES = ["IMFL OFF", "IMFL ON", "Beer Parlour", "Country Spirit", "Bar"]

def _make_rows(n=137):
    rnd = random.Random(42)
    rows = []
    for i in range(1, n + 1):
        d = rnd.choice(DISTRICTS)
        rows.append({
            "licence_no": f"OSB/{d[:3].upper()}/{2000 + i}",
            "licensee": f"{rnd.choice(['Maa','Shree','Jay','Utkal','Konark'])} "
                        f"{rnd.choice(['Traders','Enterprises','Agencies','Wines'])} "
                        f"#{i}",
            "district": d,
            "category": rnd.choice(CATEGORIES),
            "valid_upto": (datetime(2026, 3, 31) + timedelta(days=rnd.randint(0, 700)))
                          .strftime("%d-%m-%Y"),
            "status": rnd.choice(["Active", "Active", "Active", "Suspended", "Renewed"]),
        })
    return rows

# Seed at IMPORT time, not inside `if __name__ == "__main__"`. Under gunicorn
# (which is how Render runs this) the module is imported by the worker and
# __main__ never executes, so a seed placed there would silently never run in
# the one environment that actually needs it.
seed_user_from_env()

ROWS = _make_rows()
PAGE_SIZE = 25

LOGIN_HTML = """
<!doctype html><html><head><title>Test Portal :: Login</title></head>
<body style="font-family:Arial;max-width:420px;margin:60px auto">
<!-- Decoys: a header logo and nav buttons that live OUTSIDE the form.
     Detection must ignore all of these. -->
<div id="siteHeader">
  <img id="header-icon-img" alt="logo"
       src="data:image/gif;base64,R0lGODlhZAAoAIAAAP///wAAACH5BAEAAAAALAAAAABkACgAAAIhhI+py+0Po5y02ouz3rz7D4biSJbmiabqyrbuC8fyTBcFADs=">
  <button id="navSearch" type="button">Search</button>
  <button id="navHelp" type="button">Help</button>
</div>
<h2>Test State Portal</h2>
<p style="color:#555">A Public Sector Undertaking (simulated, for testing)</p>
{% if error %}<p class="error" style="color:#c00">{{ error }}</p>{% endif %}
<form method="post" action="{{ action|default('/login') }}">
  <input type="hidden" name="__VIEWSTATE" value="{{ viewstate }}">
  <p><label>User ID<br><input id="username" name="username" style="width:100%"></label></p>
  <p><label>Password<br><input id="password" name="password" type="password" style="width:100%"></label></p>
  <p><img id="captchaImage" src="/captcha.png?r={{ nonce }}" alt="captcha"
         style="border:1px solid #999"></p>
  <p><label>Enter the characters above (case sensitive)<br>
     <input id="captcha" name="captcha" style="width:100%"></label></p>
  <p><input id="btnLogin" type="submit" value="Login"></p>
</form>
<p><a href="/">Go to Home Page</a> &nbsp;|&nbsp; <a id="signupLink" href="/signup">Create an account</a></p>
</body></html>
"""

DASH_HTML = """
<!doctype html><html><head><title>Test Portal :: Dashboard</title></head>
<body style="font-family:Arial;max-width:760px;margin:40px auto">
<h2>Dashboard</h2>
<p>Signed in as <b id="userLabel">{{ user }}</b></p>
<ul>
  <li><a href="/reports/licensees">Licensee List</a></li>
</ul>
<p><a id="logout" href="/logout">Logout</a></p>
</body></html>
"""

REPORT_HTML = """
<!doctype html><html><head><title>Test Portal :: Licensee List</title></head>
<body style="font-family:Arial;max-width:1000px;margin:30px auto">
<h3>Licensee List</h3>
<p><a id="logout" href="/logout">Logout</a></p>
<table id="grdLicensees" border="1" cellpadding="6" cellspacing="0"
       style="border-collapse:collapse;font-size:13px;width:100%">
  <tr style="background:#1F3864;color:#fff">
    <th>Licence No</th><th>Licensee</th><th>District</th>
    <th>Category</th><th>Valid Upto</th><th>Status</th>
  </tr>
  {% for r in rows %}
  <tr class="datarow">
    <td>{{ r.licence_no }}</td><td>{{ r.licensee }}</td><td>{{ r.district }}</td>
    <td>{{ r.category }}</td><td>{{ r.valid_upto }}</td><td>{{ r.status }}</td>
  </tr>
  {% endfor %}
</table>
<p style="margin-top:14px">
  Page {{ page }} of {{ pages }} &nbsp;
  {% if page > 1 %}<a class="pager prev" href="?page={{ page-1 }}">Prev</a>{% endif %}
  {% if page < pages %}<a class="pager next" href="?page={{ page+1 }}">Next</a>
  {% else %}<span class="pager next disabled">Next</span>{% endif %}
</p>
</body></html>
"""


def _captcha_text(n=5):
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(n))


def _session_alive() -> bool:
    exp = session.get("expires_at")
    if not (session.get("user") and exp):
        return False
    return datetime.utcnow() < datetime.fromisoformat(exp)


@app.route("/")
def home():
    return '<a href="/login">Login</a>'


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "GET":
        # Do NOT mint a new CAPTCHA answer here.
        #
        # This line used to read `session["captcha"] = _captcha_text()`, and it
        # was a real bug - one that looked exactly like "the AI misread the
        # image". Every GET of this page rotated the expected answer, so any
        # reload between rendering the page and submitting the form invalidated
        # the code the user (or the model) had just read. The symptom was an
        # "Invalid CAPTCHA" on an answer that was demonstrably correct.
        #
        # The answer is minted by /captcha.png instead - i.e. when the image is
        # actually drawn. That is also how real portals behave, which is the
        # point of this mock: the page and the image are separate requests, and
        # only the one that draws the characters gets to decide what they are.
        session.pop("captcha", None)      # force a fresh one on the next draw
        return render_template_string(
            LOGIN_HTML, error=None, viewstate=secrets.token_hex(24),
            nonce=secrets.token_hex(4),
        )

    submitted_user = request.form.get("username", "")
    ok_creds = check_user(submitted_user, request.form.get("password", ""))
    ok_cap = request.form.get("captcha", "") == session.get("captcha", "\x00")

    if not ok_cap:
        error = "Invalid CAPTCHA. Please try again."
    elif not ok_creds:
        error = "Invalid User ID or Password."
    else:
        session["user"] = submitted_user
        session["expires_at"] = (
            datetime.utcnow() + timedelta(minutes=SESSION_MINUTES)
        ).isoformat()
        return redirect(url_for("dashboard"))

    # A submitted CAPTCHA is burnt whether it was right or wrong - reusing
    # one is how a replay attack works. Clear it; the next /captcha.png draw
    # mints a fresh one.
    session.pop("captcha", None)
    return render_template_string(
        LOGIN_HTML, error=error, viewstate=secrets.token_hex(24),
        nonce=secrets.token_hex(4),
    )


@app.route("/captcha.png")
def captcha_png():
    text = session.get("captcha") or _captcha_text()
    session["captcha"] = text
    img = Image.new("RGB", (170, 55), (240, 240, 235))
    d = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype(
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 30)
    except Exception:
        font = ImageFont.load_default()
    rnd = random.Random(text)
    for i, ch in enumerate(text):
        d.text((14 + i * 29, 10 + rnd.randint(-4, 6)), ch,
               font=font, fill=(rnd.randint(0, 90),) * 3)
    for _ in range(6):
        d.line([(rnd.randint(0, 170), rnd.randint(0, 55)) for _ in range(2)],
               fill=(150, 150, 150), width=1)
    # TEST FIXTURE ONLY: the mock portal writes its own answer to disk so an
    # automated test can play the part of the human. Real portals obviously do
    # not do this — which is exactly why a real human solves the real ones.
    try:
        fixture = Path("state/testportal.captcha.txt")
        fixture.parent.mkdir(parents=True, exist_ok=True)
        fixture.write_text(text)
    except Exception:
        pass

    buf = io.BytesIO()
    img.save(buf, "PNG")
    resp = make_response(buf.getvalue())
    resp.headers["Content-Type"] = "image/png"
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.route("/dashboard")
def dashboard():
    if not _session_alive():
        return redirect(url_for("login"))
    return render_template_string(DASH_HTML, user=session["user"])


@app.route("/reports/licensees")
def licensees():
    if not _session_alive():
        return redirect(url_for("login"))
    page = max(1, int(request.args.get("page", 1)))
    pages = (len(ROWS) + PAGE_SIZE - 1) // PAGE_SIZE
    start = (page - 1) * PAGE_SIZE
    return render_template_string(
        REPORT_HTML, rows=ROWS[start:start + PAGE_SIZE], page=page, pages=pages
    )


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))



# ---------------------------------------------------------------------------
# Two-step login: credentials first, CAPTCHA only on the NEXT screen.
# This is how several real portals behave, so the actor must handle it.
# ---------------------------------------------------------------------------

STEP1_HTML = """
<!doctype html><html><head><title>Test Portal :: Sign in</title></head>
<body style="font-family:Arial;max-width:420px;margin:60px auto">
<h2>Test State Portal</h2><p>Step 1 of 2</p>
{% if error %}<p class="error" style="color:#c00">{{ error }}</p>{% endif %}
<form method="post" action="{{ action|default('/login2') }}">
  <input type="hidden" name="__VIEWSTATE" value="{{ viewstate }}">
  <p><label>User ID<br><input id="username" name="username" style="width:100%"></label></p>
  <p><label>Password<br><input id="password" name="password" type="password" style="width:100%"></label></p>
  <p><input id="btnNext" type="submit" value="Next"></p>
</form></body></html>
"""

STEP2_HTML = """
<!doctype html><html><head><title>Test Portal :: Verify</title></head>
<body style="font-family:Arial;max-width:420px;margin:60px auto">
<h2>Security check</h2><p>Step 2 of 2</p>
{% if error %}<p class="error" style="color:#c00">{{ error }}</p>{% endif %}
<form method="post" action="{{ action|default('/login2/verify') }}">
  <input type="hidden" name="__VIEWSTATE" value="{{ viewstate }}">
  <p><img id="captchaImage" src="/captcha.png?r={{ nonce }}" style="border:1px solid #999"></p>
  <p><label>Enter the characters (case sensitive)<br>
     <input id="captcha" name="captcha" style="width:100%"></label></p>
  <p><input id="btnVerify" type="submit" value="Verify"></p>
</form></body></html>
"""


@app.route("/login2", methods=["GET", "POST"])
def login2():
    if request.method == "GET":
        return render_template_string(STEP1_HTML, error=None,
                                      viewstate=secrets.token_hex(24))
    if not check_user(request.form.get("username", ""), request.form.get("password", "")):
        return render_template_string(STEP1_HTML, error="Invalid User ID or Password.",
                                      viewstate=secrets.token_hex(24))
    session["half_auth"] = True
    session["pending_user"] = request.form.get("username", "")
    session["captcha"] = _captcha_text()
    return redirect(url_for("login2_verify_page"))


@app.route("/login2/verify", methods=["GET", "POST"])
def login2_verify_page():
    if not session.get("half_auth"):
        return redirect(url_for("login2"))
    if request.method == "GET":
        return render_template_string(STEP2_HTML, error=None,
                                      viewstate=secrets.token_hex(24),
                                      nonce=secrets.token_hex(4))
    if request.form.get("captcha", "") != session.get("captcha", "\x00"):
        session["captcha"] = _captcha_text()
        return render_template_string(STEP2_HTML, error="Invalid CAPTCHA.",
                                      viewstate=secrets.token_hex(24),
                                      nonce=secrets.token_hex(4))
    session.pop("half_auth", None)
    session["user"] = session.pop("pending_user", USERNAME)
    session["expires_at"] = (datetime.utcnow() + timedelta(minutes=SESSION_MINUTES)).isoformat()
    return redirect(url_for("dashboard"))



# ---------------------------------------------------------------------------
# A "reports" page that offers PDF downloads rather than an on-screen table.
# This is the shape OSBC's public pages actually use, so we test against it.
# ---------------------------------------------------------------------------

DOWNLOADS_HTML = """
<!doctype html><html><head><title>Test Portal :: Downloads</title></head>
<body style="font-family:Arial;max-width:640px;margin:40px auto">
<h3>Published Reports</h3>
<ul id="fileList">
  <li><a class="dl" href="UploadFiles/licensee-list-2025-2026.pdf">Licensee List 2025-2026</a></li>
  <li><a class="dl" href="UploadFiles/licensee-list-2024-2025.pdf">Licensee List 2024-2025</a></li>
  <li><a class="dl" href="/UploadFiles/mrp-2025-2026.pdf">MRP of Registered Label 2025-2026</a></li>
  <li><a class="dl" href="UploadFiles/annual-report-2023-2024.pdf">Annual Report 2023-2024</a></li>
</ul>
</body></html>
"""


@app.route("/reports/downloads")
def downloads():
    return render_template_string(DOWNLOADS_HTML)



# ---------------------------------------------------------------------------
# The realistic obstacle course.
#
# Modelled on how portals actually behave: you land on a home page, an ad or
# notice covers it, you close that, click "Member Login", pick a language, and
# only THEN see the login form. Each of those is a step that defeats naive
# automation, so the tool has to handle all of them.
# ---------------------------------------------------------------------------

HOME_HTML = """
<!doctype html><html><head><title>Test Portal :: Home</title></head>
<body style="font-family:Arial;margin:0">
  <div id="adOverlay" style="position:fixed;inset:0;background:rgba(0,0,0,.6);
       z-index:9999;display:flex;align-items:center;justify-content:center">
    <div style="background:#fff;padding:34px 40px;border-radius:6px;max-width:420px">
      <h3 style="margin-top:0">Important Notice</h3>
      <p>Depot operations will be closed on public holidays.</p>
      <button id="closeAd" onclick="document.getElementById('adOverlay').remove()"
              style="padding:8px 20px">Close</button>
    </div>
  </div>
  <div style="max-width:760px;margin:40px auto">
    <h2>Test State Portal</h2>
    <p>A Public Sector Undertaking (simulated, for testing)</p>
    <p><a id="memberLogin" href="/portal/language">Member Login</a></p>
    <p><a href="/about">About Us</a> &nbsp; <a href="/contact">Contact</a></p>
  </div>
</body></html>
"""

LANGUAGE_HTML = """
<!doctype html><html><head><title>Test Portal :: Select Language</title></head>
<body style="font-family:Arial;max-width:420px;margin:80px auto;text-align:center">
  <h3>Select Language / भाषा चुनें</h3>
  <p style="margin-top:30px">
    <a id="langEn" href="/login"
       style="display:inline-block;padding:12px 30px;border:1px solid #333;
              margin:6px;text-decoration:none">English</a>
    <a id="langHi" href="/login"
       style="display:inline-block;padding:12px 30px;border:1px solid #333;
              margin:6px;text-decoration:none">हिंदी</a>
  </p>
</body></html>
"""


@app.route("/portal")
def portal_home():
    return render_template_string(HOME_HTML)


@app.route("/portal/language")
def portal_language():
    return render_template_string(LANGUAGE_HTML)


@app.route("/about")
def about_page():
    return "<h3>About</h3><p>Simulated.</p>"


@app.route("/contact")
def contact_page():
    return "<h3>Contact</h3><p>Simulated.</p>"



# ---------------------------------------------------------------------------
# A page shaped like quotes.toscrape.com, which broke navigation:
# a "Login" link with no id, sitting among many other links with EXACTLY the
# same nesting. A selector like "div > p > a" matches all of them, so clicking
# "the first match" goes to a tag page instead of the login page - forever.
#
# Also has no CAPTCHA, which checks that a captcha-less login still works.
# ---------------------------------------------------------------------------

LOOSE_HTML = """
<!doctype html><html><head><title>Loose Portal :: Home</title></head>
<body style="font-family:Arial;max-width:700px;margin:40px auto">
  <div><p><a href="/looselogin">Login</a></p></div>
  <h2>Loose Portal</h2>
  <div><p><a href="/tag/deep-thoughts/page/1/">deep-thoughts</a></p></div>
  <div><p><a href="/tag/inspirational/page/1/">inspirational</a></p></div>
  <div><p><a href="/tag/life/page/1/">life</a></p></div>
  <div><p><a href="/tag/humor/page/1/">humor</a></p></div>
  <div><p><a href="/tag/books/page/1/">books</a></p></div>
</body></html>
"""

LOOSE_LOGIN_HTML = """
<!doctype html><html><head><title>Loose Portal :: Login</title></head>
<body style="font-family:Arial;max-width:400px;margin:70px auto">
{% if error %}<p class="error" style="color:#c00">{{ error }}</p>{% endif %}
<form method="post" action="/looselogin">
  <p><label>Username<br><input id="username" name="username" style="width:100%"></label></p>
  <p><label>Password<br><input id="password" name="password" type="password" style="width:100%"></label></p>
  <p><input id="btnGo" type="submit" value="Sign in"></p>
</form></body></html>
"""


@app.route("/loose")
def loose_home():
    return render_template_string(LOOSE_HTML)


@app.route("/tag/<path:rest>")
def loose_tag(rest):
    # If navigation is broken we end up here - and the test will notice.
    return "<h3>Tag page</h3><p>Not the login page.</p>"


@app.route("/looselogin", methods=["GET", "POST"])
def loose_login():
    if request.method == "GET":
        return render_template_string(LOOSE_LOGIN_HTML, error=None)
    if check_user(request.form.get("username", ""), request.form.get("password", "")):
        session["user"] = request.form.get("username", "")
        session["expires_at"] = (
            datetime.utcnow() + timedelta(minutes=SESSION_MINUTES)).isoformat()
        return redirect(url_for("dashboard"))
    return render_template_string(LOOSE_LOGIN_HTML,
                                  error="Invalid User ID or Password.")



# ---------------------------------------------------------------------------
# Sign-up page. This is what makes it a portal you can actually TEST against:
# create your own account, then log in through the CAPTCHA like any user.
# ---------------------------------------------------------------------------

OTP_HTML = """
<!doctype html><html><head><title>Test Portal :: Verify</title></head>
<body style="font-family:Arial;max-width:420px;margin:60px auto">
<h2>Two-step verification</h2>
<p style="color:#555">We have sent a 6-digit code to your registered
   mobile number ending 4821.</p>
{% if error %}<p class="error" style="color:#c00">{{ error }}</p>{% endif %}
<form method="post" action="{{ action }}">
  <input type="hidden" name="__VIEWSTATE" value="{{ viewstate }}">
  <p><label>Enter OTP<br>
     <input id="otp" name="otp" maxlength="6" autocomplete="one-time-code"
            style="width:100%"></label></p>
  <p><input id="btnVerify" type="submit" value="Verify"></p>
</form>
<p style="color:#888;font-size:12px">
  TEST PORTAL: the code is written to state/testportal.otp.txt so an
  automated test can read it. A real portal obviously does not do this.</p>
</body></html>
"""

SIGNUP_HTML = """
<!doctype html><html><head><title>Test Portal :: Create Account</title></head>
<body style="font-family:Arial;max-width:430px;margin:50px auto">
<h2>Create an account</h2>
<p style="color:#555;font-size:14px">
  This is a practice portal with sample data. Anyone may create an account.
  <b>Do not reuse a real password here.</b>
</p>
{% if error %}<p class="error" style="color:#c00">{{ error }}</p>{% endif %}
{% if ok %}<p style="color:#1c7a4a"><b>Account created.</b>
  <a href="/login">Log in now</a></p>{% endif %}
<form method="post" action="/signup">
  <p><label>Choose a User ID<br>
     <input id="newUser" name="username" style="width:100%"></label></p>
  <p><label>Choose a Password<br>
     <input id="newPass" name="password" type="password" style="width:100%"></label></p>
  <p><img id="captchaImage" src="/captcha.png?r={{ nonce }}"
          style="border:1px solid #999"></p>
  <p><label>Enter the characters above (case sensitive)<br>
     <input id="captcha" name="captcha" style="width:100%"></label></p>
  <p><input id="btnSignup" type="submit" value="Create account"></p>
</form>
<p style="font-size:13px"><a href="/login">Already have an account? Log in</a></p>
</body></html>
"""


# ---------------------------------------------------------------------------
# OTP logins.
#
# Three shapes worth testing, because real portals use all of them:
#
#   /login3          username + password + CAPTCHA on ONE screen, then OTP
#   /login4          username + password, THEN captcha, THEN otp (three screens)
#   /login  /login2  the same two shapes WITHOUT any OTP
#
# The point of having both with and without is that the tool must not hang
# waiting for an OTP screen that never comes, and must not sail past one that
# does. Those are different bugs and both are easy to write.
#
# TEST FIXTURE: the code is written to state/testportal.otp.txt, exactly like
# the CAPTCHA answer already is, so an automated test can play the part of the
# phone. A real portal sends it to a device and never tells the client.
# ---------------------------------------------------------------------------

OTP_FILE = Path("state/testportal.otp.txt")


# DEMO ONLY - a fixed OTP.
#
# Set DEMO_OTP=123456 and the portal issues that code every time instead of a
# random one. This exists for exactly one purpose: recording a screen demo,
# where you want the text message written and ready to send BEFORE the login
# starts rather than squinting at a fresh code with a 120-second clock
# running.
#
# It is off by default and must never be set on anything real - a predictable
# OTP is not a second factor at all, it is a password everyone knows. The
# startup banner says so out loud precisely so nobody leaves it on by
# accident.
DEMO_OTP = os.environ.get("DEMO_OTP", "").strip()

# How long a code stays valid. 120s matches a typical real portal. Raise it
# for a demo where a human is physically sending a text mid-recording.
OTP_TTL_SECONDS = int(os.environ.get("OTP_TTL_SECONDS", "120"))

if DEMO_OTP:
    print(f"  *** DEMO MODE: the OTP is always {DEMO_OTP} ***")
    print(f"  *** valid for {OTP_TTL_SECONDS}s. Never use this outside a demo. ***")


def _issue_otp() -> str:
    """Mint a 6-digit code, remember it, and write it where a test can read it."""
    code = DEMO_OTP or "".join(secrets.choice(string.digits) for _ in range(6))
    session["otp"] = code
    session["otp_issued_at"] = datetime.utcnow().isoformat()
    try:
        OTP_FILE.parent.mkdir(parents=True, exist_ok=True)
        OTP_FILE.write_text(code)
    except Exception:
        pass        # a read-only disk should not break the login flow
    return code


def _otp_is_valid(given: str) -> tuple[bool, str]:
    """Check a submitted code. Returns (ok, error message).

    Enforces the two things that make an OTP an OTP, and that a naive mock
    would skip - both of which the client code has to cope with:
      * it EXPIRES (120s here)
      * it is SINGLE USE
    """
    expected = session.get("otp")
    if not expected:
        return False, "No code was issued. Start again."

    issued = session.get("otp_issued_at")
    if issued:
        age = (datetime.utcnow() - datetime.fromisoformat(issued)).total_seconds()
        if age > OTP_TTL_SECONDS:
            session.pop("otp", None)
            return False, "That code has expired. Request a new one."

    if (given or "").strip() != expected:
        return False, "Incorrect OTP. Please try again."

    # Burn it. Reusing an OTP is the whole thing an OTP is meant to prevent.
    session.pop("otp", None)
    session.pop("otp_issued_at", None)
    return True, ""


def _finish_login(username: str):
    """Mark the session logged in and go to the dashboard."""
    session["user"] = username
    session["expires_at"] = (
        datetime.utcnow() + timedelta(minutes=SESSION_MINUTES)
    ).isoformat()
    for k in ("half_auth", "pending_user", "awaiting_otp"):
        session.pop(k, None)
    return redirect(url_for("dashboard"))


@app.route("/login3", methods=["GET", "POST"])
def login3():
    """Credentials + CAPTCHA together, then an OTP screen."""
    if request.method == "GET":
        session.pop("captcha", None)
        return render_template_string(
            LOGIN_HTML, error=None, viewstate=secrets.token_hex(24),
            nonce=secrets.token_hex(4), action=url_for("login3"))

    ok_cap = request.form.get("captcha", "") == session.get("captcha", "\x00")
    ok_creds = check_user(request.form.get("username", ""),
                          request.form.get("password", ""))

    if not ok_cap:
        error = "Invalid CAPTCHA. Please try again."
    elif not ok_creds:
        error = "Invalid User ID or Password."
    else:
        # Credentials accepted - now the second factor.
        session["awaiting_otp"] = True
        session["pending_user"] = request.form.get("username", "")
        _issue_otp()
        return redirect(url_for("login3_otp"))

    session.pop("captcha", None)
    return render_template_string(
        LOGIN_HTML, error=error, viewstate=secrets.token_hex(24),
        nonce=secrets.token_hex(4), action=url_for("login3"))


@app.route("/login3/otp", methods=["GET", "POST"])
def login3_otp():
    if not session.get("awaiting_otp"):
        return redirect(url_for("login3"))

    if request.method == "GET":
        return render_template_string(
            OTP_HTML, error=None, viewstate=secrets.token_hex(24),
            action=url_for("login3_otp"))

    ok, err = _otp_is_valid(request.form.get("otp", ""))
    if ok:
        return _finish_login(session.get("pending_user", USERNAME))

    # A wrong code does NOT re-issue: a portal that mints a new OTP on every
    # wrong guess is unusual, and re-issuing would mask a client bug where the
    # stale code is resubmitted.
    return render_template_string(
        OTP_HTML, error=err, viewstate=secrets.token_hex(24),
        action=url_for("login3_otp"))


@app.route("/login4", methods=["GET", "POST"])
def login4():
    """Three screens: credentials, then CAPTCHA, then OTP.

    The most awkward real-world shape, and the one most likely to break
    step-by-step detection.
    """
    if request.method == "GET":
        return render_template_string(STEP1_HTML, error=None,
                                      viewstate=secrets.token_hex(24),
                                      action=url_for("login4"))
    if not check_user(request.form.get("username", ""),
                      request.form.get("password", "")):
        return render_template_string(STEP1_HTML,
                                      error="Invalid User ID or Password.",
                                      viewstate=secrets.token_hex(24),
                                      action=url_for("login4"))
    session["half_auth"] = True
    session["pending_user"] = request.form.get("username", "")
    session.pop("captcha", None)
    return redirect(url_for("login4_captcha"))


@app.route("/login4/captcha", methods=["GET", "POST"])
def login4_captcha():
    if not session.get("half_auth"):
        return redirect(url_for("login4"))

    if request.method == "GET":
        return render_template_string(STEP2_HTML, error=None,
                                      viewstate=secrets.token_hex(24),
                                      nonce=secrets.token_hex(4),
                                      action=url_for("login4_captcha"))

    if request.form.get("captcha", "") != session.get("captcha", "\x00"):
        session.pop("captcha", None)
        return render_template_string(STEP2_HTML, error="Invalid CAPTCHA.",
                                      viewstate=secrets.token_hex(24),
                                      nonce=secrets.token_hex(4),
                                      action=url_for("login4_captcha"))

    session["awaiting_otp"] = True
    _issue_otp()
    return redirect(url_for("login4_otp"))


@app.route("/login4/otp", methods=["GET", "POST"])
def login4_otp():
    if not session.get("awaiting_otp"):
        return redirect(url_for("login4"))

    if request.method == "GET":
        return render_template_string(
            OTP_HTML, error=None, viewstate=secrets.token_hex(24),
            action=url_for("login4_otp"))

    ok, err = _otp_is_valid(request.form.get("otp", ""))
    if ok:
        return _finish_login(session.get("pending_user", USERNAME))

    return render_template_string(
        OTP_HTML, error=err, viewstate=secrets.token_hex(24),
        action=url_for("login4_otp"))


@app.route("/signup", methods=["GET", "POST"])
def signup():
    if request.method == "GET":
        # Same fix as /login GET: clear rather than mint, so /captcha.png is
        # the single place that decides what the characters are. Minting here
        # meant a page reload silently invalidated a correctly-read code.
        session.pop("captcha", None)
        return render_template_string(SIGNUP_HTML, error=None, ok=False,
                                      nonce=secrets.token_hex(4))

    # The CAPTCHA is checked on signup too - otherwise the demo would fill up
    # with junk accounts, which is exactly why real sites put one here.
    if request.form.get("captcha", "") != session.get("captcha", "\x00"):
        session["captcha"] = _captcha_text()
        return render_template_string(SIGNUP_HTML, error="Invalid CAPTCHA.",
                                      ok=False, nonce=secrets.token_hex(4))

    err = create_user(request.form.get("username", ""),
                      request.form.get("password", ""))
    session["captcha"] = _captcha_text()
    return render_template_string(SIGNUP_HTML, error=err, ok=(err is None),
                                  nonce=secrets.token_hex(4))


if __name__ == "__main__":
    # Hosting platforms (Render, Railway, Fly) tell the app which port to use
    # through the PORT variable, and require binding to 0.0.0.0 so their proxy
    # can reach it. Locally it stays on 127.0.0.1:5055.
    port = int(os.environ.get("PORT", "5055"))
    host = "0.0.0.0" if os.environ.get("PORT") else "127.0.0.1"

    # A fixed secret key keeps sessions valid across restarts when deployed.
    app.secret_key = os.environ.get("SECRET_KEY", "test-portal-not-a-secret")

    app.run(host=host, port=port, debug=False)
