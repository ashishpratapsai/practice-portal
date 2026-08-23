# Practice Portal

A deliberately awkward website, for testing login automation against
something you are allowed to break.

Live: https://portal-actor-practice.onrender.com

Demo account: **Ashish / Ashish123** (re-created on every restart, so it is
always there)

---

## Why this exists

Automating a login is easy to demo against a page you wrote five minutes ago
and hard to get right against a real portal. Real ones do awkward things:
hidden form state, a CAPTCHA that expires, an OTP on a second screen, a
session that times out, results split across twenty pages.

This portal does all of those on purpose, so the automation can be tested
without pointing it at somebody's live system — where a mistake means a
locked account or a blocked IP.

---

## The login shapes

Five routes, because real portals do not agree on how a login should work,
and code that handles one often breaks on the next.

| Route | What it asks for |
|---|---|
| `/login` | username + password + CAPTCHA, all on one screen |
| `/login2` | username + password, **then** CAPTCHA on a second screen |
| `/login3` | username + password + CAPTCHA, **then** an OTP |
| `/login4` | username + password → CAPTCHA → OTP, three separate screens |
| `/signup` | create an account (also CAPTCHA-guarded) |

Having shapes both with and without an OTP is the point: automation must not
hang waiting for a code that never comes, nor sail past a screen that is
asking for one. Those are different bugs and both are easy to write.

---

## Other awkwardness, on purpose

- **`__VIEWSTATE`** hidden fields, the way ASP.NET portals do
- **Decoy elements** — a header logo that looks like a CAPTCHA image, navbar
  buttons that look like the submit button. Naive detection picks the wrong one.
- **A popup and a language chooser** at `/portal`, so the login form is two
  clicks from the landing page
- **A login link with no id** at `/looselogin`, among many identical links
- **137 rows across paginated pages**, so extraction has to follow "next"
- **Sessions expire** after 30 minutes
- **The OTP expires** after 120 seconds and works exactly once
- **PDF downloads** at `/reports/downloads`

---

## Running it locally

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m testportal.server
```

Then http://127.0.0.1:5055

For testing, the current CAPTCHA and OTP are written to
`state/testportal.captcha.txt` and `state/testportal.otp.txt` — so an
automated test can play the part of a human reading them. A real portal
obviously does not do this; that file is exactly why a real one needs a human
or a vision model.

---

## Deploying

`render.yaml` is a Render blueprint: point Render at this repo and it reads
the file.

Two settings in there are load-bearing, both learned the hard way:

**`--workers 1`.** Two gunicorn workers are two processes with separate
session state, so a CAPTCHA issued by one can be submitted to the other,
which has never seen it. The symptom is intermittent "Invalid CAPTCHA" on a
correct answer — indistinguishable from a bad reading.

**`SEED_USER` / `SEED_PASS`.** Render's free tier wipes the disk on restart,
so accounts vanish. The app re-creates this one at every boot. Without it the
demo login stops working within hours and the failure looks exactly like a
wrong password.

Self-signups still disappear on restart. If that matters, attach a persistent
disk and point `USERS_DB` at it.

**Do not deploy this to a serverless host** (Vercel, Netlify Functions,
Lambda). The CAPTCHA and OTP live in a server-side session between two
requests, and serverless gives each request a fresh instance with no shared
memory. It would fail intermittently in a way that is very hard to debug.

---

## Related

The automation this exists to test:
https://github.com/ashishpratapsai/portal-actor
