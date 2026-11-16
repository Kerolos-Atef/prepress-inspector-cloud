"""Runtime configuration - everything is overridable through environment variables."""
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.getenv("PPI_DATA_DIR", BASE_DIR / "data")).resolve()
STORAGE_DIR = DATA_DIR / "storage"
DATABASE_URL = os.getenv("DATABASE_URL", f"sqlite:///{DATA_DIR / 'app.db'}")
# Hosting platforms hand out postgres:// or postgresql:// URLs; SQLAlchemy would then look
# for psycopg2, which is not installed. Point them at the psycopg (v3) driver instead.
for _prefix in ("postgres://", "postgresql://"):
    if DATABASE_URL.startswith(_prefix):
        DATABASE_URL = "postgresql+psycopg://" + DATABASE_URL[len(_prefix):]
        break

APP_NAME = os.getenv("PPI_APP_NAME", "Prepress Inspector Cloud")
SESSION_HOURS = int(os.getenv("PPI_SESSION_HOURS", "12"))
COOKIE_NAME = "ppi_session"
COOKIE_SECURE = os.getenv("PPI_COOKIE_SECURE", "0") == "1"   # set to 1 behind HTTPS

# First-run administrator. If no password is supplied a random one is generated
# and printed ONCE to the server log; the admin must change it at first sign-in.
ADMIN_EMAIL = os.getenv("PPI_ADMIN_EMAIL", "admin@example.com").lower()
ADMIN_PASSWORD = os.getenv("PPI_ADMIN_PASSWORD", "")

MAX_LOGIN_ATTEMPTS = 5
LOCKOUT_MINUTES = 15
PDF_MAX_PAGES = int(os.getenv("PPI_PDF_MAX_PAGES", "40"))

DATA_DIR.mkdir(parents=True, exist_ok=True)
STORAGE_DIR.mkdir(parents=True, exist_ok=True)
