"""Authentication, profile, plans and self-service billing."""
from datetime import timedelta

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import config, engine, mailer, security as sec
from ..db import Payment, Plan, Project, Role, User, get_db, utcnow

router = APIRouter(prefix="/api")


class RegisterIn(BaseModel):
    email: str
    name: str = Field(min_length=1, max_length=120)
    company: str = Field(default="", max_length=160)
    password: str


class LoginIn(BaseModel):
    email: str
    password: str


class EmailIn(BaseModel):
    email: str


class TokenIn(BaseModel):
    token: str = Field(min_length=10, max_length=200)
    password: str


class PasswordIn(BaseModel):
    current: str
    new: str


class ProfileIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    company: str = Field(default="", max_length=160)


class CheckoutIn(BaseModel):
    plan_id: int
    periods: int = Field(default=1, ge=1, le=24)
    method: str = Field(default="bank_transfer", max_length=40)
    reference: str = Field(default="", max_length=120)


def user_json(u: User) -> dict:
    return {"id": u.id, "email": u.email, "name": u.name, "company": u.company, "role": u.role,
            "status": u.status, "must_change_password": u.must_change_password,
            "created_at": u.created_at.isoformat(),
            "last_login_at": u.last_login_at.isoformat() if u.last_login_at else None}


def plan_json(p: Plan) -> dict:
    return {"id": p.id, "code": p.code, "name": p.name, "description": p.description,
            "price": p.price, "currency": p.currency, "interval_days": p.interval_days,
            "features": p.features, "limits": p.limits, "is_active": p.is_active,
            "is_default": p.is_default, "sort": p.sort}


def payment_json(p: Payment) -> dict:
    return {"id": p.id, "invoice_no": p.invoice_no, "user_id": p.user_id, "user_email": p.user.email,
            "user_name": p.user.name, "plan": p.plan.name, "plan_id": p.plan_id, "periods": p.periods,
            "amount": p.amount, "currency": p.currency, "method": p.method, "reference": p.reference,
            "status": p.status, "note": p.note, "created_at": p.created_at.isoformat(),
            "processed_at": p.processed_at.isoformat() if p.processed_at else None,
            "processed_by": p.processed_by}


def next_invoice_no(db: Session) -> str:
    n = (db.scalar(select(func.max(Payment.id))) or 0) + 1
    return f"INV-{utcnow().year}-{n:05d}"


@router.get("/public/config")
def public_config(db: Session = Depends(get_db)):
    s = sec.get_settings(db)
    return {"app_name": config.APP_NAME, "allow_registration": s["allow_registration"],
            "trial_days": s["trial_days"]}


def _link(request: Request, kind: str, token: str) -> str:
    """Address e-mailed to the user. The token sits after '#', so it never reaches server logs."""
    base = config.BASE_URL or str(request.base_url).rstrip("/")
    return f"{base}/#/{kind}/{token}"


def _mark_verified(db: Session, user: User, request: Request):
    """The user proved they own the address: move the account out of 'unverified'."""
    if user.status != "unverified":
        return
    s = sec.get_settings(db)
    if sec.is_admin_email(user.email):
        user.role, user.status = "admin", "active"      # PPI_ADMIN_EMAIL is the administrator
    else:
        user.status = "pending" if s["require_approval"] else "active"
        trial = db.scalar(select(Plan).where(Plan.code == s["trial_plan"], Plan.is_active.is_(True)))
        if trial and int(s["trial_days"] or 0) > 0:
            sec.activate_subscription(db, user, trial, is_trial=True, days=int(s["trial_days"]),
                                      note="Free trial")
    sec.audit(db, user, "user.verify_email", user.email, f"role={user.role}", sec.client_ip(request))


def _sign_in(db: Session, user: User, request: Request, response: Response):
    user.failed_attempts, user.locked_until, user.last_login_at = 0, None, utcnow()
    sec.set_cookie(response, sec.create_session(db, user, request))


@router.post("/auth/register")
def register(body: RegisterIn, request: Request, background: BackgroundTasks,
             db: Session = Depends(get_db)):
    """Create the account as 'unverified' and e-mail a confirmation link. Nobody is signed
    in until the link is opened and the password entered again (see /auth/verify)."""
    sec.rate_limit(request, "register", limit=8, window=300)
    s = sec.get_settings(db)
    email = sec.clean_email(body.email)
    if not s["allow_registration"] and not sec.is_admin_email(email):
        raise HTTPException(403, "Self-registration is disabled. Ask an administrator for an account.")
    sec.check_password_policy(body.password)
    if db.scalar(select(User).where(User.email == email)):
        raise HTTPException(400, "An account with this email already exists. Sign in, or use "
                                 "\"Forgot password\" to set a new password.")
    user = User(email=email, name=body.name.strip(), company=body.company.strip(),
                password_hash=sec.hash_password(body.password), role="user", status="unverified")
    db.add(user)
    db.flush()
    token = sec.issue_email_token(db, user, "verify")
    sec.audit(db, user, "user.register", email, ip=sec.client_ip(request))
    db.commit()
    background.add_task(mailer.send_verification, user.email, user.name, _link(request, "verify", token))
    return {"status": "verify"}


@router.post("/auth/verify")
def verify_email(body: TokenIn, request: Request, response: Response, db: Session = Depends(get_db)):
    """Confirm the e-mail address. The link alone is not enough: the password chosen at
    sign-up is required too, so an account that someone else registered with your address
    can never be activated by you clicking the link."""
    sec.rate_limit(request, "verify", limit=20, window=300)
    row, user = sec.find_email_token(db, body.token, "verify")
    if not sec.verify_password(body.password, user.password_hash):
        raise HTTPException(400, "Incorrect password. Enter the password you chose when you signed up.")
    db.delete(row)
    _mark_verified(db, user, request)
    if user.status == "active":
        _sign_in(db, user, request, response)
    db.commit()
    return {"status": user.status}


@router.post("/auth/resend-verification")
def resend_verification(body: EmailIn, request: Request, background: BackgroundTasks,
                        db: Session = Depends(get_db)):
    sec.rate_limit(request, "mail", limit=6, window=300)
    user = db.scalar(select(User).where(User.email == (body.email or "").strip().lower()))
    if user and user.status == "unverified" and not sec.recent_email_token(db, user, "verify"):
        token = sec.issue_email_token(db, user, "verify")
        db.commit()
        background.add_task(mailer.send_verification, user.email, user.name, _link(request, "verify", token))
    return {"ok": True}     # same answer whether or not the address is known


@router.post("/auth/forgot-password")
def forgot_password(body: EmailIn, request: Request, background: BackgroundTasks,
                    db: Session = Depends(get_db)):
    sec.rate_limit(request, "mail", limit=6, window=300)
    user = db.scalar(select(User).where(User.email == (body.email or "").strip().lower()))
    if user and user.status != "suspended" and not sec.recent_email_token(db, user, "reset"):
        token = sec.issue_email_token(db, user, "reset")
        sec.audit(db, user, "auth.reset_request", user.email, ip=sec.client_ip(request))
        db.commit()
        background.add_task(mailer.send_reset, user.email, user.name, _link(request, "reset", token))
    return {"ok": True}     # same answer whether or not the address is known


@router.post("/auth/reset-password")
def reset_password(body: TokenIn, request: Request, response: Response, db: Session = Depends(get_db)):
    """Set a new password from an e-mailed link. Opening the link proves ownership of the
    address, so it also confirms an account that was still unverified."""
    sec.rate_limit(request, "verify", limit=20, window=300)
    row, user = sec.find_email_token(db, body.token, "reset")
    if user.status == "suspended":
        raise HTTPException(403, "This account is suspended. Contact your administrator.")
    sec.check_password_policy(body.password)
    user.password_hash = sec.hash_password(body.password)
    user.must_change_password = False
    sec.clear_email_tokens(db, user)
    sec.revoke_sessions(db, user.id)        # sign out everywhere
    _mark_verified(db, user, request)
    sec.audit(db, user, "auth.password_reset", user.email, ip=sec.client_ip(request))
    if user.status == "active":
        _sign_in(db, user, request, response)
    db.commit()
    return {"status": user.status}


@router.post("/auth/login")
def login(body: LoginIn, request: Request, response: Response, db: Session = Depends(get_db)):
    sec.rate_limit(request, "login", limit=20, window=60)
    email = (body.email or "").strip().lower()
    user = db.scalar(select(User).where(User.email == email))
    bad = HTTPException(401, "Incorrect email or password.")
    if not user:
        sec.hash_password(body.password)        # equalise timing for unknown accounts
        raise bad
    if user.locked_until and user.locked_until > utcnow():
        raise HTTPException(429, "Account temporarily locked after repeated failed sign-ins. Try again later.")
    if not sec.verify_password(body.password, user.password_hash):
        user.failed_attempts += 1
        if user.failed_attempts >= config.MAX_LOGIN_ATTEMPTS:
            user.locked_until = utcnow() + timedelta(minutes=config.LOCKOUT_MINUTES)
            user.failed_attempts = 0
            sec.audit(db, user, "auth.lockout", email, ip=sec.client_ip(request))
        db.commit()
        raise bad
    if user.status == "suspended":
        raise HTTPException(403, "This account is suspended. Contact your administrator.")
    if user.status == "unverified":
        raise HTTPException(403, "Confirm your email address first: open the link we sent you when you signed up.")
    if user.status == "pending":
        raise HTTPException(403, "This account is awaiting administrator approval.")
    user.failed_attempts, user.locked_until, user.last_login_at = 0, None, utcnow()
    sec.set_cookie(response, sec.create_session(db, user, request))
    sec.audit(db, user, "auth.login", ip=sec.client_ip(request))
    db.commit()
    return {"ok": True}


@router.post("/auth/logout")
def logout(request: Request, response: Response, db: Session = Depends(get_db)):
    token = request.cookies.get(config.COOKIE_NAME)
    if token:
        from ..db import AuthSession
        s = db.scalar(select(AuthSession).where(AuthSession.token_hash == sec._hash_token(token)))
        if s:
            db.delete(s)
            db.commit()
    response.delete_cookie(config.COOKIE_NAME, path="/")
    return {"ok": True}


@router.get("/auth/me")
def me(user: User = Depends(sec.get_user), db: Session = Depends(get_db)):
    ent = sec.entitlements(db, user)
    ent["usage"]["projects"] = db.scalar(
        select(func.count(Project.id)).where(Project.user_id == user.id)) or 0
    role = db.get(Role, user.role)
    return {"user": user_json(user), "permissions": sec.role_permissions(db, user),
            "role_label": role.label if role else user.role, "entitlements": ent,
            "catalog": {"features": sec.FEATURES, "limits": sec.LIMITS, "permissions": sec.PERMISSIONS},
            "capabilities": engine.capabilities(), "app_name": config.APP_NAME,
            "expiry_warning_days": sec.get_settings(db)["expiry_warning_days"]}


@router.post("/auth/change-password")
def change_password(body: PasswordIn, request: Request, user: User = Depends(sec.get_user),
                    db: Session = Depends(get_db)):
    if not sec.verify_password(body.current, user.password_hash):
        raise HTTPException(400, "Current password is incorrect.")
    sec.check_password_policy(body.new)
    if body.new == body.current:
        raise HTTPException(400, "Choose a password different from the current one.")
    user.password_hash = sec.hash_password(body.new)
    user.must_change_password = False
    sec.revoke_sessions(db, user.id, keep_token=request.state.token)   # sign out other devices
    sec.audit(db, user, "auth.password_change", ip=sec.client_ip(request))
    db.commit()
    return {"ok": True}


@router.patch("/auth/profile")
def profile(body: ProfileIn, user: User = Depends(sec.get_user), db: Session = Depends(get_db)):
    user.name, user.company = body.name.strip(), body.company.strip()
    db.commit()
    return user_json(user)


# ---------------------------------------------------------------- billing --
@router.get("/plans")
def plans(user: User = Depends(sec.get_user), db: Session = Depends(get_db)):
    return [plan_json(p) for p in db.scalars(
        select(Plan).where(Plan.is_active.is_(True)).order_by(Plan.sort, Plan.price))]


@router.get("/account/billing")
def billing(user: User = Depends(sec.get_user), db: Session = Depends(get_db)):
    pays = db.scalars(select(Payment).where(Payment.user_id == user.id).order_by(Payment.id.desc()))
    return {"payments": [payment_json(p) for p in pays],
            "payment_instructions": sec.get_settings(db)["payment_instructions"]}


@router.post("/account/checkout")
def checkout(body: CheckoutIn, request: Request, user: User = Depends(sec.get_user),
             db: Session = Depends(get_db)):
    """Free plans switch instantly. Paid plans create a pending invoice that an
    administrator confirms once the money is received (offline / bank transfer flow)."""
    plan = db.get(Plan, body.plan_id)
    if not plan or not plan.is_active:
        raise HTTPException(404, "Plan not found.")
    if plan.price <= 0:
        sec.activate_subscription(db, user, plan, note="Self-service switch")
        sec.audit(db, user, "subscription.switch", user.email, plan.name, sec.client_ip(request))
        db.commit()
        return {"activated": True}
    if db.scalar(select(Payment).where(Payment.user_id == user.id, Payment.status == "pending")):
        raise HTTPException(400, "You already have a payment awaiting confirmation. Cancel it first to start a new one.")
    pay = Payment(invoice_no=next_invoice_no(db), user_id=user.id, plan_id=plan.id, periods=body.periods,
                  amount=round(plan.price * body.periods, 2), currency=plan.currency,
                  method=body.method, reference=body.reference.strip())
    db.add(pay)
    sec.audit(db, user, "payment.request", pay.invoice_no, f"{plan.name} x{body.periods}", sec.client_ip(request))
    db.commit()
    return {"activated": False, "payment": payment_json(pay)}


@router.post("/account/payments/{pid}/cancel")
def cancel_payment(pid: int, user: User = Depends(sec.get_user), db: Session = Depends(get_db)):
    pay = db.get(Payment, pid)
    if not pay or pay.user_id != user.id or pay.status != "pending":
        raise HTTPException(404, "Pending payment not found.")
    pay.status, pay.processed_at, pay.processed_by = "cancelled", utcnow(), user.email
    sec.audit(db, user, "payment.cancel", pay.invoice_no)
    db.commit()
    return {"ok": True}
