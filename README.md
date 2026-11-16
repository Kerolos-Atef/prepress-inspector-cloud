# Prepress Inspector Cloud

Web version of the desktop Prepress Inspector: barcode grading, artwork alignment,
blink comparison, annotation, export and reporting - with accounts, subscription
plans and an admin console.

## Run it

```bash
pip install -r requirements.txt          # system libs: zbar, (optional) ghostscript, ffmpeg
uvicorn app.main:app --port 8000
```
Open http://localhost:8000, choose **Create account** and sign up with the admin address
(`PPI_ADMIN_EMAIL`). Confirming the e-mailed link makes that account the administrator - there
is no default password. Without a mail service configured the link is printed in the server log.

Docker: `cp .env.example .env && docker compose up --build` (includes zbar, Ghostscript, ffmpeg).

Test: `pip install httpx && python tests/test_flow.py && python tests/test_auth_email.py`

## What is inside

| Area | Details |
|---|---|
| Inspection | Upload images / PDFs, barcode scan + heuristic quality, ORB / SIFT / ECC / manual-point alignment with candidate review, blink playback, difference + heatmap layers, rectangle marks, GIF / MP4 / PNG export, HTML / PDF report |
| New vs desktop | One-click full inspection, auto-selected best alignment, ranked "changed regions" (misregistration-tolerant), check-digit validation, barcode consistency across revisions, pass / review / attention verdict, per-project history |
| Accounts | scrypt password hashes, revocable server-side sessions (httpOnly, SameSite=Strict cookie), lockout after 5 failed sign-ins, e-mail confirmation at sign-up, self-service password reset by e-mail (single-use, expiring links), forced change of temporary passwords, CSP + CSRF header, audit log, per-user data isolation |
| Admin | Users (create, approve, suspend, reset password, delete), roles and permissions, plans (price, interval, features, limits), subscriptions (assign, extend, shorten, cancel), payments (confirm, reject, record, refund), settings, audit log |
| Plans | Feature flags and limits are enforced on the server (HTTP 402), not just hidden in the UI. Expired subscriptions fall back to the plan marked "Fallback" |

## Layout

```
app/main.py            app + security headers        app/routers/auth.py      sign-in, profile, checkout
app/db.py              models                        app/routers/projects.py  workspace API
app/security.py        auth, RBAC, entitlements      app/routers/admin.py     admin API
app/engine.py          image / barcode / alignment   app/static/              single-page UI (no build step)
app/reports.py         insights + reports            tests/test_flow.py       end-to-end test
app/mailer.py          sign-up / reset e-mails       app/static/auth.js       sign-in screens
```

## Before going live

1. **Payments are an offline flow.** Users submit a payment request; an admin confirms it,
   which activates or extends the plan. No card gateway is wired in. To add one, create the
   `Payment` row as today and call `_settle()` (routers/admin.py) from the gateway's webhook.
2. **Licences.** PyMuPDF and Ghostscript are AGPL / commercial dual-licensed. Check this
   with whoever handles licensing before selling subscriptions.
3. **HTTPS.** Put it behind a TLS reverse proxy and set `PPI_COOKIE_SECURE=1`.
4. **Scale.** SQLite is the default; set `DATABASE_URL` for PostgreSQL. Inspections run
   inside the request (fine for a team); move `align` / `scan` to a job queue for heavy
   concurrency. The login rate limiter is per process. Files live under `PPI_DATA_DIR`.
5. **E-mail.** Sign-up confirmation and password-reset links need a mail service: set
   `BREVO_API_KEY`, `RESEND_API_KEY` or `PPI_SMTP_HOST`, plus `PPI_MAIL_FROM` (see `.env.example`
   and DEPLOY.md). Until then the links are only written to the server log. Expiry warnings
   show in-app only.
6. Barcode quality values are screening heuristics, not ISO/IEC 15415/15416 grades.
