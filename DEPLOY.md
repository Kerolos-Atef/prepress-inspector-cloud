# Deploying Prepress Inspector Cloud

This is a Python server app (FastAPI + OpenCV + zbar + a database), so it needs a host that
runs Docker. It can't run as a static page. Two options are below. **Option A is the fastest.**

## What changed for hosting

| File | Change | Why |
|---|---|---|
| `Dockerfile` | Listens on `$PORT`, 1 worker by default, trusts proxy headers, has a health check | Platforms assign the port. With 2 workers on SQLite, the first-run admin seed could race. Without trusted proxy headers, every visitor showed up with the proxy's IP, so the login rate limit (20/min) applied to **all users together** and the audit log recorded the wrong IPs |
| `app/config.py` | Converts `postgres://` URLs to `postgresql+psycopg://` | Platform Postgres URLs otherwise make SQLAlchemy look for `psycopg2`, which isn't installed, and the app crashes on start |
| `requirements.txt` | Adds `psycopg[binary]` | The driver used for PostgreSQL |
| `render.yaml` | New | One-click Render Blueprint with a persistent disk |
| `deploy/` | New | VPS setup with automatic HTTPS (Caddy) |
| `.dockerignore`, `.gitignore` | New | Keeps `.env` and local data out of the image and the repo |

The end-to-end test (`tests/test_flow.py`) still passes after these changes.

---

## Option A: Render (about 15 minutes, no server to manage)

1. **Put the code on GitHub.** Create a **private** repo (for example `prepress-inspector-cloud`)
   and push this folder:
   ```bash
   cd prepress-inspector-cloud
   git init && git add . && git commit -m "Initial deploy"
   git branch -M main
   git remote add origin https://github.com/<you>/prepress-inspector-cloud.git
   git push -u origin main
   ```
2. **Create a Render account** at render.com and connect your GitHub account.
3. **New → Blueprint** → pick the repo. Render reads `render.yaml` and sets up:
   - a Docker web service on the **Starter** instance (a persistent disk needs a paid instance)
   - a 5 GB disk at `/data` for the SQLite database and uploaded files
4. Render asks for nothing: the admin address (`PPI_ADMIN_EMAIL`) is already in `render.yaml`.
   Once the service exists, open its **Environment** tab and add the mail settings
   (`PPI_MAIL_FROM` and one mail service key - see "E-mail" below).
5. **Deploy.** The first build takes about 5 to 8 minutes (OpenCV and system libraries).
6. **Create the admin account:** open the site, choose **Create account** and sign up with the
   `PPI_ADMIN_EMAIL` address. Open the confirmation link that is e-mailed to you and enter your
   password: that account is now the administrator. (No mail service yet? The link is in the
   service **Logs**, inside the `E-MAIL NOT SENT` block.)
7. Open `https://prepress-inspector.onrender.com` (Render shows the exact URL) and sign in.
8. *(Optional)* **Custom domain:** Settings → Custom Domains → add `inspector.yourcompany.com`,
   then create the CNAME record Render shows you. HTTPS is issued automatically.

**Updates:** push to `main` and Render redeploys. The database and files on the disk are kept.

**Backups:** Render takes daily disk snapshots. For your own copy, use the service Shell:
`sqlite3 /data/app.db ".backup /data/backup.db"`.

---

## Option B: Your own VPS (Hetzner, DigitalOcean, Azure VM, or a company server)

You need Ubuntu 22.04 or newer, 2 GB RAM or more, Docker installed, and a domain whose
DNS **A record** points at the server.

```bash
# 1. Copy the folder to the server, then:
cd prepress-inspector-cloud
cp .env.example .env
nano .env                       # set PPI_ADMIN_EMAIL, PPI_BASE_URL and the mail settings; keep PPI_COOKIE_SECURE=1

# 2. Set your domain
nano deploy/Caddyfile           # replace inspector.yourcompany.com

# 3. Start the app + HTTPS proxy
docker compose -f deploy/docker-compose.vps.yml up -d --build

# 4. Open the site, choose "Create account" and sign up with PPI_ADMIN_EMAIL.
#    Without a mail service, the confirmation link is printed in the log:
docker compose -f deploy/docker-compose.vps.yml logs app | grep -A12 "E-MAIL NOT SENT"
```

Caddy gets and renews the Let's Encrypt certificate automatically. Ports 80 and 443 must be open.

**Updates:** `git pull && docker compose -f deploy/docker-compose.vps.yml up -d --build`

---

## E-mail (sign-up confirmation and password reset)

New accounts confirm their address through an e-mailed link, and **Forgot password** sends a
reset link. Pick one mail service and set its variables (Render: **Environment** tab, VPS: `.env`):

| Service | Variables |
|---|---|
| Brevo | `BREVO_API_KEY`, `PPI_MAIL_FROM` |
| Resend (needs a verified domain to send to other people) | `RESEND_API_KEY`, `PPI_MAIL_FROM` |
| Any SMTP server | `PPI_SMTP_HOST`, `PPI_SMTP_PORT` (587 or 465), `PPI_SMTP_USER`, `PPI_SMTP_PASSWORD`, `PPI_MAIL_FROM` |

- `PPI_MAIL_FROM` looks like `Prepress Inspector <no-reply@yourcompany.com>` and must be an
  address the mail service lets you send from.
- `PPI_BASE_URL` is the public address used inside the links, for example
  `https://inspector.yourcompany.com`. On Render it is detected automatically; set it yourself
  on a VPS or after adding a custom domain.
- With no mail service set, nothing is sent: each message (with its link) is written to the
  server log instead. Fine for a first test, not for real users.
- The administrator is whoever confirms the `PPI_ADMIN_EMAIL` address. An administrator account
  that already exists keeps working; if it uses the same address, **Forgot password** sets a
  new password for it.

---

## Before you invite real users

- [ ] Signed up with the admin address and confirmed it by e-mail
- [ ] Check `https://<your-url>/api/health` returns `{"ok":true}`
- [ ] Upload a test PDF and run one full inspection (this confirms Ghostscript, zbar and ffmpeg work in the image)
- [ ] **Licences:** PyMuPDF and Ghostscript are AGPL / commercial. Running the app internally is
      usually fine. **Selling subscriptions to outside customers** likely needs a commercial
      licence, so confirm with whoever handles licensing first
- [ ] Payments are manual: an admin confirms each payment request. No card gateway is connected
- [ ] E-mail works: sign up with a second address and check that the confirmation message arrives

## Scaling later

- **More users at once:** set `DATABASE_URL` to a PostgreSQL database (Render → New →
  PostgreSQL, then copy its *Internal URL*), then raise `WEB_CONCURRENCY` to 2 to 4.
  Keep the `/data` disk, because uploaded files still live there.
- Heavy alignment jobs run inside the web request. If inspections start timing out under
  load, the next step is moving `align` / `scan` into a background job queue.
