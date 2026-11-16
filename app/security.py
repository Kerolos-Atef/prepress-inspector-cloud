"""Authentication, sessions, permissions, plan entitlements and first-run seeding."""
import hashlib
import hmac
import re
import secrets
import time
from collections import defaultdict, deque
from datetime import timedelta

from fastapi import Depends, HTTPException, Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import config
from .db import (AuditLog, AuthSession, EmailToken, Plan, Role, Setting, Subscription,
                 UsageEvent, User, get_db, utcnow)

# --------------------------------------------------------------------------
# Catalogues (drive the admin plan/role editors and the user dashboard)
# --------------------------------------------------------------------------
FEATURES = {
    "barcode_scan": "Barcode scanning & quality grading",
    "barcode_insights": "Check-digit validation & cross-revision barcode consistency",
    "align_auto": "Automatic alignment (ORB feature matching)",
    "align_sift": "SIFT precision alignment",
    "align_ecc": "Edge / ECC registration",
    "align_manual": "Manual point alignment",
    "diff_regions": "Smart difference regions & heatmap",
    "overprint": "Overprint preview for PDFs",
    "export_gif": "Export comparison as GIF",
    "export_mp4": "Export comparison as MP4",
    "export_png": "Export PNG sequence / aligned stack",
    "report_html": "HTML inspection report",
    "report_pdf": "PDF inspection report",
}
LIMITS = {   # -1 = unlimited
    "max_projects": "Projects",
    "max_files_per_project": "Files per project",
    "max_file_mb": "Max upload size (MB)",
    "monthly_inspections": "Inspections per month",
    "pdf_dpi": "PDF render resolution (DPI)",
}
PERMISSIONS = {
    "app.use": "Use the inspection workspace",
    "app.unlimited": "Bypass plan limits (all features, no quotas)",
    "admin.dashboard": "View admin dashboard",
    "admin.users": "Manage users (create, edit, suspend, delete)",
    "admin.roles": "Manage roles & permissions",
    "admin.plans": "Manage subscription plans",
    "admin.subscriptions": "Manage subscriptions (assign, extend, cancel)",
    "admin.payments": "Manage payments (record, confirm, refund)",
    "admin.audit": "View audit log",
    "admin.settings": "Change application settings",
}
DEFAULT_SETTINGS = {
    "allow_registration": True,
    "require_approval": False,
    "trial_days": 14,
    "trial_plan": "pro",
    "payment_instructions": ("Transfer the amount to the company bank account and enter the "
                             "transfer reference below. Your plan is activated as soon as an "
                             "administrator confirms the payment."),
    "expiry_warning_days": 7,
}

# --------------------------------------------------------------------------
# Passwords
# --------------------------------------------------------------------------
_SCRYPT = dict(n=2 ** 14, r=8, p=1, dklen=32)


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, **_SCRYPT)
    return f"scrypt${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, salt, dk = stored.split("$")
        calc = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), **_SCRYPT)
        return hmac.compare_digest(calc.hex(), dk)
    except Exception:
        return False


def check_password_policy(pw: str):
    if len(pw) < 10 or not re.search(r"[A-Za-z]", pw) or not re.search(r"\d", pw):
        raise HTTPException(400, "Password must be at least 10 characters and contain letters and digits.")
    if len(pw) > 200:
        raise HTTPException(400, "Password is too long.")


EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def clean_email(email: str) -> str:
    email = (email or "").strip().lower()
    if not EMAIL_RE.match(email) or len(email) > 254:
        raise HTTPException(400, "Enter a valid email address.")
    return email


# --------------------------------------------------------------------------
# Tiny in-memory rate limiter (per process). Put a reverse-proxy limiter in
# front for multi-instance deployments.
# --------------------------------------------------------------------------
_hits = defaultdict(deque)


def rate_limit(request: Request, bucket: str, limit: int = 20, window: int = 60):
    key = f"{bucket}:{client_ip(request)}"
    now = time.time()
    q = _hits[key]
    while q and q[0] < now - window:
        q.popleft()
    if len(q) >= limit:
        raise HTTPException(429, "Too many attempts. Please wait a minute and try again.")
    q.append(now)


def client_ip(request: Request) -> str:
    return request.client.host if request.client else ""


# --------------------------------------------------------------------------
# Sessions (opaque random token; only its SHA-256 is stored, so it is revocable
# and a database leak does not expose live sessions)
# --------------------------------------------------------------------------
def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def create_session(db: Session, user: User, request: Request) -> str:
    token = secrets.token_urlsafe(32)
    db.add(AuthSession(user_id=user.id, token_hash=_hash_token(token),
                       expires_at=utcnow() + timedelta(hours=config.SESSION_HOURS),
                       ip=client_ip(request),
                       user_agent=(request.headers.get("user-agent") or "")[:300]))
    return token


def revoke_sessions(db: Session, user_id: int, keep_token: str = ""):
    keep = _hash_token(keep_token) if keep_token else ""
    for s in db.scalars(select(AuthSession).where(AuthSession.user_id == user_id)):
        if s.token_hash != keep:
            db.delete(s)


# --------------------------------------------------------------------------
# E-mail links (address confirmation and password reset): single-use, expiring,
# and stored hashed exactly like sessions
# --------------------------------------------------------------------------
def is_admin_email(email: str) -> bool:
    return bool(config.ADMIN_EMAIL) and (email or "").strip().lower() == config.ADMIN_EMAIL


def issue_email_token(db: Session, user: User, kind: str) -> str:
    """Create a fresh link token; any earlier link of the same kind stops working."""
    for t in db.scalars(select(EmailToken).where(EmailToken.user_id == user.id, EmailToken.kind == kind)):
        db.delete(t)
    life = (timedelta(hours=config.VERIFY_LINK_HOURS) if kind == "verify"
            else timedelta(minutes=config.RESET_LINK_MINUTES))
    token = secrets.token_urlsafe(32)
    db.add(EmailToken(user_id=user.id, kind=kind, token_hash=_hash_token(token),
                      expires_at=utcnow() + life))
    return token


def recent_email_token(db: Session, user: User, kind: str, seconds: int = 60) -> bool:
    """True when a link of this kind was issued moments ago (stops e-mail flooding)."""
    return db.scalar(select(EmailToken).where(
        EmailToken.user_id == user.id, EmailToken.kind == kind,
        EmailToken.created_at > utcnow() - timedelta(seconds=seconds))) is not None


def find_email_token(db: Session, token: str, kind: str):
    """Return (token row, user) for a valid link, otherwise raise HTTP 400."""
    row = db.scalar(select(EmailToken).where(
        EmailToken.token_hash == _hash_token(token or ""), EmailToken.kind == kind))
    user = db.get(User, row.user_id) if row else None
    if not row or not user or row.expires_at < utcnow():
        if row:
            db.delete(row)
            db.commit()
        raise HTTPException(400, "This link is invalid or has expired. Request a new one.")
    return row, user


def clear_email_tokens(db: Session, user: User):
    for t in db.scalars(select(EmailToken).where(EmailToken.user_id == user.id)):
        db.delete(t)


def set_cookie(response, token: str):
    response.set_cookie(config.COOKIE_NAME, token, httponly=True, samesite="strict",
                        secure=config.COOKIE_SECURE, max_age=config.SESSION_HOURS * 3600, path="/")


def audit(db: Session, actor, action: str, target: str = "", detail: str = "", ip: str = ""):
    email = actor.email if isinstance(actor, User) else (actor or "system")
    db.add(AuditLog(actor_email=email, action=action, target=str(target)[:200],
                    detail=str(detail)[:2000], ip=ip))


def role_permissions(db: Session, user: User) -> list:
    role = db.get(Role, user.role)
    return list(role.permissions) if role else []


def get_user(request: Request, db: Session = Depends(get_db)) -> User:
    token = request.cookies.get(config.COOKIE_NAME)
    if not token:
        raise HTTPException(401, "Not signed in.")
    sess = db.scalar(select(AuthSession).where(AuthSession.token_hash == _hash_token(token)))
    if not sess or sess.expires_at < utcnow():
        if sess:
            db.delete(sess)
            db.commit()
        raise HTTPException(401, "Session expired. Please sign in again.")
    user = db.get(User, sess.user_id)
    if not user or user.status != "active":
        raise HTTPException(401, "Account is not active.")
    if user.must_change_password and not request.url.path.startswith("/api/auth/"):
        raise HTTPException(403, "Password change required.")
    request.state.token = token
    return user


def perm(name: str):
    def dep(user: User = Depends(get_user), db: Session = Depends(get_db)) -> User:
        if name not in role_permissions(db, user):
            raise HTTPException(403, "You do not have permission to do this.")
        return user
    return dep


# --------------------------------------------------------------------------
# Settings
# --------------------------------------------------------------------------
def get_settings(db: Session) -> dict:
    out = dict(DEFAULT_SETTINGS)
    for s in db.scalars(select(Setting)):
        if s.key in out:
            out[s.key] = s.value.get("v")
    return out


def save_settings(db: Session, values: dict):
    for k, v in values.items():
        if k not in DEFAULT_SETTINGS:
            continue
        row = db.get(Setting, k)
        if row:
            row.value = {"v": v}
        else:
            db.add(Setting(key=k, value={"v": v}))


# --------------------------------------------------------------------------
# Subscriptions & entitlements
# --------------------------------------------------------------------------
def default_plan(db: Session) -> Plan:
    p = db.scalar(select(Plan).where(Plan.is_default.is_(True)))
    return p or db.scalar(select(Plan).order_by(Plan.price))


def current_subscription(db: Session, user: User):
    """Latest active subscription; lazily flips it to 'expired' once past its date."""
    sub = db.scalar(select(Subscription).where(
        Subscription.user_id == user.id, Subscription.status == "active"
    ).order_by(Subscription.id.desc()))
    if sub and sub.expires_at and sub.expires_at < utcnow():
        sub.status = "expired"
        audit(db, "system", "subscription.expired", user.email, sub.plan.name)
        db.commit()
        return None
    return sub


def activate_subscription(db: Session, user: User, plan: Plan, periods: int = 1,
                          note: str = "", is_trial: bool = False, days: int = None) -> Subscription:
    """Start a plan, or extend it when the user already holds the same plan (renewal)."""
    now = utcnow()
    span = days if days is not None else plan.interval_days * max(1, periods)
    cur = current_subscription(db, user)
    if cur and cur.plan_id == plan.id and not cur.is_trial and cur.expires_at and span:
        cur.expires_at = max(cur.expires_at, now) + timedelta(days=span)
        if note:
            cur.note = note
        return cur
    if cur:
        cur.status = "cancelled"
    sub = Subscription(user_id=user.id, plan_id=plan.id, status="active", is_trial=is_trial,
                       starts_at=now, expires_at=(now + timedelta(days=span)) if span else None,
                       note=note)
    db.add(sub)
    db.flush()
    return sub


def month_usage(db: Session, user: User) -> int:
    start = utcnow().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    return db.scalar(select(func.count(UsageEvent.id)).where(
        UsageEvent.user_id == user.id, UsageEvent.at >= start)) or 0


def entitlements(db: Session, user: User) -> dict:
    sub = current_subscription(db, user)
    plan = sub.plan if sub else default_plan(db)
    unlimited = "app.unlimited" in role_permissions(db, user)
    features = list(FEATURES) if unlimited else [f for f in (plan.features or []) if f in FEATURES]
    limits = {k: -1 for k in LIMITS} if unlimited else {k: (plan.limits or {}).get(k, -1) for k in LIMITS}
    if limits["pdf_dpi"] in (-1, 0, None):
        limits["pdf_dpi"] = 300
    days_left = None
    if sub and sub.expires_at:
        days_left = max(0, (sub.expires_at - utcnow()).days)
    return {
        "plan": {"id": plan.id, "code": plan.code, "name": plan.name},
        "features": features, "limits": limits, "unlimited": unlimited,
        "subscription": None if not sub else {
            "id": sub.id, "status": sub.status, "is_trial": sub.is_trial,
            "starts_at": sub.starts_at.isoformat(),
            "expires_at": sub.expires_at.isoformat() if sub.expires_at else None,
            "days_left": days_left},
        "usage": {"monthly_inspections": month_usage(db, user)},
    }


def need(ent: dict, feature: str):
    if feature not in ent["features"]:
        raise HTTPException(402, f"'{FEATURES.get(feature, feature)}' is not included in your "
                                 f"{ent['plan']['name']} plan. Upgrade to unlock it.")


def consume(db: Session, user: User, ent: dict, kind: str = "inspection"):
    lim = ent["limits"].get("monthly_inspections", -1)
    if lim != -1 and ent["usage"]["monthly_inspections"] >= lim:
        raise HTTPException(402, f"Monthly inspection quota reached ({lim}). Upgrade your plan "
                                 f"or wait until next month.")
    db.add(UsageEvent(user_id=user.id, kind=kind))


# --------------------------------------------------------------------------
# First-run seed
# --------------------------------------------------------------------------
def seed(db: Session):
    if not db.get(Role, "admin"):
        db.add_all([
            Role(name="admin", label="Administrator", system=True, permissions=list(PERMISSIONS)),
            Role(name="manager", label="Account manager", system=False, permissions=[
                "app.use", "admin.dashboard", "admin.users", "admin.subscriptions",
                "admin.payments", "admin.audit"]),
            Role(name="user", label="User", system=True, permissions=["app.use"]),
        ])
    if not db.scalar(select(Plan)):
        allf = list(FEATURES)
        db.add_all([
            Plan(code="free", name="Free", sort=1, price=0, interval_days=0, is_default=True,
                 description="Try the essentials: barcode grading and basic blink comparison.",
                 features=["barcode_scan", "align_auto", "export_gif", "report_html"],
                 limits={"max_projects": 3, "max_files_per_project": 4, "max_file_mb": 10,
                         "monthly_inspections": 25, "pdf_dpi": 120}),
            Plan(code="pro", name="Professional", sort=2, price=29, interval_days=30,
                 description="Full inspection toolkit for prepress operators and QA teams.",
                 features=[f for f in allf if f not in ("overprint",)],
                 limits={"max_projects": 50, "max_files_per_project": 12, "max_file_mb": 40,
                         "monthly_inspections": 500, "pdf_dpi": 200}),
            Plan(code="enterprise", name="Enterprise", sort=3, price=99, interval_days=30,
                 description="Everything, unlimited, with overprint preview and 300 DPI rendering.",
                 features=allf,
                 limits={"max_projects": -1, "max_files_per_project": 30, "max_file_mb": 150,
                         "monthly_inspections": -1, "pdf_dpi": 300}),
        ])
    db.flush()
    # The administrator normally signs up with PPI_ADMIN_EMAIL and confirms it by e-mail
    # (see routers/auth.py). A password-based bootstrap account is only created when
    # PPI_ADMIN_PASSWORD is set explicitly (offline installs, automated tests).
    if config.ADMIN_PASSWORD and not db.scalar(select(User).where(User.role == "admin")) \
            and not db.scalar(select(User).where(User.email == config.ADMIN_EMAIL)):
        db.add(User(email=config.ADMIN_EMAIL, name="Administrator", role="admin",
                    password_hash=hash_password(config.ADMIN_PASSWORD), must_change_password=True))
        audit(db, "system", "admin.bootstrap", config.ADMIN_EMAIL)
    db.commit()
