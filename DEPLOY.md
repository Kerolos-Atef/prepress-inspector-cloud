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
4. When it asks for env values:
   - `PPI_ADMIN_EMAIL`: your admin email
   - `PPI_ADMIN_PASSWORD`: **leave blank**
5. **Deploy.** The first build takes about 5 to 8 minutes (OpenCV and system libraries).
6. **Get the admin password:** open the service → **Logs**, find the `FIRST-RUN ADMIN ACCOUNT`
   block and copy the password. It's shown only once. You'll have to change it at first sign-in.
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
nano .env                       # set PPI_ADMIN_EMAIL; keep PPI_COOKIE_SECURE=1

# 2. Set your domain
nano deploy/Caddyfile           # replace inspector.yourcompany.com

# 3. Start the app + HTTPS proxy
docker compose -f deploy/docker-compose.vps.yml up -d --build

# 4. Get the one-time admin password
docker compose -f deploy/docker-compose.vps.yml logs app | grep -A3 "FIRST-RUN"
```

Caddy gets and renews the Let's Encrypt certificate automatically. Ports 80 and 443 must be open.

**Updates:** `git pull && docker compose -f deploy/docker-compose.vps.yml up -d --build`

---

## Before you invite real users

- [ ] Changed the admin password at first sign-in
- [ ] Check `https://<your-url>/api/health` returns `{"ok":true}`
- [ ] Upload a test PDF and run one full inspection (this confirms Ghostscript, zbar and ffmpeg work in the image)
- [ ] **Licences:** PyMuPDF and Ghostscript are AGPL / commercial. Running the app internally is
      usually fine. **Selling subscriptions to outside customers** likely needs a commercial
      licence, so confirm with whoever handles licensing first
- [ ] Payments are manual: an admin confirms each payment request. No card gateway is connected
- [ ] No email: password resets are temporary passwords issued by an admin

## Scaling later

- **More users at once:** set `DATABASE_URL` to a PostgreSQL database (Render → New →
  PostgreSQL, then copy its *Internal URL*), then raise `WEB_CONCURRENCY` to 2 to 4.
  Keep the `/data` disk, because uploaded files still live there.
- Heavy alignment jobs run inside the web request. If inspections start timing out under
  load, the next step is moving `align` / `scan` into a background job queue.
