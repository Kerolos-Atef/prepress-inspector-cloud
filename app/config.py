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

# Administrator. Whoever signs up with this address and confirms it by e-mail becomes
# the administrator - there is no default password. PPI_ADMIN_PASSWORD is optional and
# only for offline / test setups: when set, the admin account is created at first start
# with that password (which must be changed at first sign-in).
ADMIN_EMAIL = os.getenv("PPI_ADMIN_EMAIL", "kerolos_atef@aucegypt.edu").strip().lower()
ADMIN_PASSWORD = os.getenv("PPI_ADMIN_PASSWORD", "")

# Public address of the site, used in e-mailed links (https://inspector.example.com).
# Render sets RENDER_EXTERNAL_URL by itself; set PPI_BASE_URL when you use your own domain.
BASE_URL = (os.getenv("PPI_BASE_URL") or os.getenv("RENDER_EXTERNAL_URL") or "").strip().rstrip("/")

# Outgoing e-mail (sign-up confirmation and password reset). Configure ONE of:
#   RESEND_API_KEY                      -> Resend (HTTPS API)
#   BREVO_API_KEY                       -> Brevo (HTTPS API)
#   PPI_SMTP_HOST (+ PORT/USER/PASSWORD) -> any SMTP server
# With none of them set, messages are written to the server log instead of being sent.
MAIL_BACKEND = os.getenv("PPI_MAIL_BACKEND", "").strip().lower()   # resend|brevo|smtp|console|memory
MAIL_FROM = os.getenv("PPI_MAIL_FROM", "").strip()   # "Prepress Inspector <no-reply@yourdomain.com>"
RESEND_API_KEY = os.getenv("RESEND_API_KEY", "").strip()
BREVO_API_KEY = os.getenv("BREVO_API_KEY", "").strip()
SMTP_HOST = os.getenv("PPI_SMTP_HOST", "").strip()
SMTP_PORT = int(os.getenv("PPI_SMTP_PORT", "587"))
SMTP_USER = os.getenv("PPI_SMTP_USER", "").strip()
SMTP_PASSWORD = os.getenv("PPI_SMTP_PASSWORD", "")
VERIFY_LINK_HOURS = int(os.getenv("PPI_VERIFY_LINK_HOURS", "48"))
RESET_LINK_MINUTES = int(os.getenv("PPI_RESET_LINK_MINUTES", "60"))

MAX_LOGIN_ATTEMPTS = 5
LOCKOUT_MINUTES = 15
PDF_MAX_PAGES = int(os.getenv("PPI_PDF_MAX_PAGES", "40"))

DATA_DIR.mkdir(parents=True, exist_ok=True)
STORAGE_DIR.mkdir(parents=True, exist_ok=True)
