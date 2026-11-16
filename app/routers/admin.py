"""Admin console API: users, roles, plans, subscriptions, payments, audit, settings."""
import re
import secrets
import shutil
from datetime import timedelta
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from .. import config, security as sec
from ..db import (AuditLog, Payment, Plan, Project, Role, Subscription, UsageEvent,
                  User, get_db, utcnow)
from .auth import next_invoice_no, payment_json, plan_json, user_json

router = APIRouter(prefix="/api/admin")


# ------------------------------------------------------------------ models --
class UserCreate(BaseModel):
    email: str
    name: str = Field(min_length=1, max_length=120)
    company: str = Field(default="", max_length=160)
    role: str = "user"
    password: str = ""            # empty -> generate a temporary one
    plan_id: Optional[int] = None
    days: Optional[int] = Field(default=None, ge=0, le=3650)


class UserPatch(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=120)
    company: Optional[str] = Field(default=None, max_length=160)
    role: Optional[str] = None
    status: Optional[str] = None


class RoleIn(BaseModel):
    name: str = Field(default="", max_length=40)
    label: str = Field(min_length=1, max_length=80)
    permissions: list[str] = []


class PlanIn(BaseModel):
    code: str = Field(min_length=2, max_length=40)
    name: str = Field(min_length=1, max_length=80)
    description: str = ""
    price: float = Field(ge=0)
    currency: str = Field(default="USD", min_length=3, max_length=8)
    interval_days: int = Field(ge=0, le=3650)
    features: list[str] = []
    limits: dict = {}
    is_active: bool = True
    is_default: bool = False
    sort: int = 0


class SubAssign(BaseModel):
    user_id: int
    plan_id: int
    days: Optional[int] = Field(default=None, ge=0, le=3650)   # None -> plan interval, 0 -> never expires
    note: str = Field(default="", max_length=300)


class ExtendIn(BaseModel):
    days: int = Field(ge=-3650, le=3650)


class PaymentCreate(BaseModel):
    user_id: int
    plan_id: int
    periods: int = Field(default=1, ge=1, le=24)
    amount: Optional[float] = Field(default=None, ge=0)
    method: str = Field(default="bank_transfer", max_length=40)
    reference: str = Field(default="", max_length=120)
    note: str = Field(default="", max_length=300)
    mark_paid: bool = True


class NoteIn(BaseModel):
    note: str = Field(default="", max_length=300)


def sub_json(s: Subscription) -> dict:
    now = utcnow()
    return {"id": s.id, "user_id": s.user_id, "user_email": s.user.email, "user_name": s.user.name,
            "plan": s.plan.name, "plan_id": s.plan_id, "status": s.status, "is_trial": s.is_trial,
            "starts_at": s.starts_at.isoformat(),
            "expires_at": s.expires_at.isoformat() if s.expires_at else None,
            "days_left": max(0, (s.expires_at - now).days) if s.expires_at and s.status == "active" else None,
            "note": s.note}


def _sweep_expired(db: Session):
    """Flip overdue subscriptions to 'expired' so admin lists are always truthful."""
    for s in db.scalars(select(Subscription).where(
            Subscription.status == "active", Subscription.expires_at.is_not(None),
            Subscription.expires_at < utcnow())):
        s.status = "expired"
        sec.audit(db, "system", "subscription.expired", s.user.email, s.plan.name)
    db.commit()


def _active_admins(db: Session) -> int:
    return db.scalar(select(func.count(User.id)).where(User.role == "admin", User.status == "active")) or 0


def _get_user(db, uid) -> User:
    u = db.get(User, uid)
    if not u:
        raise HTTPException(404, "User not found.")
    return u


# --------------------------------------------------------------- dashboard --
@router.get("/stats")
def stats(admin: User = Depends(sec.perm("admin.dashboard")), db: Session = Depends(get_db)):
    _sweep_expired(db)
    now = utcnow()
    warn = int(sec.get_settings(db)["expiry_warning_days"] or 7)
    month0 = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    count = lambda q: db.scalar(q) or 0     # noqa: E731
    by_status = dict(db.execute(select(User.status, func.count(User.id)).group_by(User.status)).all())
    plan_rows = db.execute(
        select(Plan.name, func.count(Subscription.id)).join(Subscription, Subscription.plan_id == Plan.id)
        .where(Subscription.status == "active").group_by(Plan.name)).all()
    revenue = []
    for i in range(5, -1, -1):
        y, m = now.year, now.month - i
        while m <= 0:
            y, m = y - 1, m + 12
        start = now.replace(year=y, month=m, day=1, hour=0, minute=0, second=0, microsecond=0)
        end = start.replace(year=y + (m == 12), month=m % 12 + 1)
        revenue.append({"month": start.strftime("%b %Y"), "total": round(count(
            select(func.sum(Payment.amount)).where(Payment.status == "paid", Payment.processed_at >= start,
                                                   Payment.processed_at < end)), 2)})
    expiring = db.scalars(select(Subscription).where(
        Subscription.status == "active", Subscription.expires_at.is_not(None),
        Subscription.expires_at < now + timedelta(days=warn)).order_by(Subscription.expires_at).limit(10))
    return {
        "users": {"total": sum(by_status.values()), **{k: by_status.get(k, 0) for k in ("active", "pending", "suspended")}},
        "new_users_month": count(select(func.count(User.id)).where(User.created_at >= month0)),
        "active_subscriptions": count(select(func.count(Subscription.id)).where(Subscription.status == "active")),
        "trials": count(select(func.count(Subscription.id)).where(Subscription.status == "active", Subscription.is_trial.is_(True))),
        "pending_payments": count(select(func.count(Payment.id)).where(Payment.status == "pending")),
        "revenue_month": round(count(select(func.sum(Payment.amount)).where(
            Payment.status == "paid", Payment.processed_at >= month0)), 2),
        "revenue_total": round(count(select(func.sum(Payment.amount)).where(Payment.status == "paid")), 2),
        "inspections_month": count(select(func.count(UsageEvent.id)).where(UsageEvent.at >= month0)),
        "projects": count(select(func.count(Project.id))),
        "plan_distribution": [{"plan": n, "count": c} for n, c in plan_rows],
        "revenue_by_month": revenue,
        "expiring": [sub_json(s) for s in expiring], "expiry_warning_days": warn,
    }


# ------------------------------------------------------------------- users --
@router.get("/users")
def list_users(q: str = "", status: str = "", role: str = "",
               admin: User = Depends(sec.perm("admin.users")), db: Session = Depends(get_db)):
    _sweep_expired(db)
    stmt = select(User).order_by(User.id.desc())
    if q:
        like = f"%{q.strip().lower()}%"
        stmt = stmt.where(or_(func.lower(User.email).like(like), func.lower(User.name).like(like),
                              func.lower(User.company).like(like)))
    if status:
        stmt = stmt.where(User.status == status)
    if role:
        stmt = stmt.where(User.role == role)
    out = []
    for u in db.scalars(stmt.limit(500)):
        d = user_json(u)
        sub = db.scalar(select(Subscription).where(Subscription.user_id == u.id, Subscription.status == "active")
                        .order_by(Subscription.id.desc()))
        d["subscription"] = sub_json(sub) if sub else None
        out.append(d)
    return out


@router.post("/users")
def create_user(body: UserCreate, request: Request, admin: User = Depends(sec.perm("admin.users")),
                db: Session = Depends(get_db)):
    email = sec.clean_email(body.email)
    if db.scalar(select(User).where(User.email == email)):
        raise HTTPException(400, "An account with this email already exists.")
    if not db.get(Role, body.role):
        raise HTTPException(400, "Unknown role.")
    if body.role != "user" and "admin.roles" not in sec.role_permissions(db, admin):
        raise HTTPException(403, "Only role administrators can assign elevated roles.")
    temp = None
    if body.password:
        sec.check_password_policy(body.password)
        pw = body.password
    else:
        pw = temp = secrets.token_urlsafe(10) + "4x"
    user = User(email=email, name=body.name.strip(), company=body.company.strip(), role=body.role,
                password_hash=sec.hash_password(pw), must_change_password=True)
    db.add(user)
    db.flush()
    if body.plan_id:
        plan = db.get(Plan, body.plan_id)
        if plan:
            sec.activate_subscription(db, user, plan, days=body.days, note=f"Assigned by {admin.email}")
    sec.audit(db, admin, "user.create", email, f"role={body.role}", sec.client_ip(request))
    db.commit()
    return {"user": user_json(user), "temporary_password": temp}


@router.patch("/users/{uid}")
def update_user(uid: int, body: UserPatch, request: Request,
                admin: User = Depends(sec.perm("admin.users")), db: Session = Depends(get_db)):
    u = _get_user(db, uid)
    if u.role == "admin" and admin.role != "admin":
        raise HTTPException(403, "Only administrators can modify an administrator account.")
    changes = []
    demoting = (body.role and body.role != u.role and u.role == "admin") or \
               (body.status and body.status != "active" and u.role == "admin" and u.status == "active")
    if demoting and _active_admins(db) <= 1:
        raise HTTPException(400, "This is the last active administrator - it cannot be demoted or suspended.")
    if body.status and body.status != "active" and u.id == admin.id:
        raise HTTPException(400, "You cannot suspend your own account.")
    if body.role is not None and body.role != u.role:
        if "admin.roles" not in sec.role_permissions(db, admin):
            raise HTTPException(403, "Only role administrators can change roles.")
        if not db.get(Role, body.role):
            raise HTTPException(400, "Unknown role.")
        changes.append(f"role {u.role}->{body.role}")
        u.role = body.role
    if body.status is not None and body.status != u.status:
        if body.status not in ("active", "pending", "suspended"):
            raise HTTPException(400, "Invalid status.")
        changes.append(f"status {u.status}->{body.status}")
        u.status = body.status
        if body.status != "active":
            sec.revoke_sessions(db, u.id)          # suspension takes effect immediately
        else:
            u.failed_attempts, u.locked_until = 0, None
    if body.name is not None:
        u.name = body.name.strip()
    if body.company is not None:
        u.company = body.company.strip()
    sec.audit(db, admin, "user.update", u.email, ", ".join(changes) or "profile", sec.client_ip(request))
    db.commit()
    return user_json(u)


@router.post("/users/{uid}/reset-password")
def reset_password(uid: int, request: Request, admin: User = Depends(sec.perm("admin.users")),
                   db: Session = Depends(get_db)):
    u = _get_user(db, uid)
    if u.role == "admin" and admin.role != "admin":
        raise HTTPException(403, "Only administrators can reset an administrator's password.")
    temp = secrets.token_urlsafe(10) + "4x"
    u.password_hash, u.must_change_password = sec.hash_password(temp), True
    u.failed_attempts, u.locked_until = 0, None
    sec.revoke_sessions(db, u.id)
    sec.audit(db, admin, "user.reset_password", u.email, ip=sec.client_ip(request))
    db.commit()
    return {"temporary_password": temp}


@router.delete("/users/{uid}")
def delete_user(uid: int, request: Request, admin: User = Depends(sec.perm("admin.users")),
                db: Session = Depends(get_db)):
    u = _get_user(db, uid)
    if u.id == admin.id:
        raise HTTPException(400, "You cannot delete your own account.")
    if u.role == "admin" and (admin.role != "admin" or (u.status == "active" and _active_admins(db) <= 1)):
        raise HTTPException(400, "This administrator account cannot be deleted.")
    for p in db.scalars(select(Project).where(Project.user_id == u.id)):
        db.delete(p)
    db.flush()
    shutil.rmtree(config.STORAGE_DIR / str(u.id), ignore_errors=True)
    sec.audit(db, admin, "user.delete", u.email, ip=sec.client_ip(request))
    db.delete(u)
    db.commit()
    return {"ok": True}


# ------------------------------------------------------------------- roles --
@router.get("/roles")
def list_roles(admin: User = Depends(sec.perm("admin.users")), db: Session = Depends(get_db)):
    counts = dict(db.execute(select(User.role, func.count(User.id)).group_by(User.role)).all())
    return [{"name": r.name, "label": r.label, "permissions": r.permissions, "system": r.system,
             "users": counts.get(r.name, 0)} for r in db.scalars(select(Role).order_by(Role.name))]


@router.post("/roles")
def create_role(body: RoleIn, admin: User = Depends(sec.perm("admin.roles")), db: Session = Depends(get_db)):
    name = re.sub(r"[^a-z0-9_]+", "_", body.name.strip().lower()).strip("_")
    if not name or db.get(Role, name):
        raise HTTPException(400, "Role name is missing or already exists.")
    db.add(Role(name=name, label=body.label.strip(),
                permissions=[p for p in body.permissions if p in sec.PERMISSIONS]))
    sec.audit(db, admin, "role.create", name)
    db.commit()
    return {"ok": True}


@router.put("/roles/{name}")
def update_role(name: str, body: RoleIn, admin: User = Depends(sec.perm("admin.roles")),
                db: Session = Depends(get_db)):
    r = db.get(Role, name)
    if not r:
        raise HTTPException(404, "Role not found.")
    if name == "admin":
        raise HTTPException(400, "The Administrator role always holds every permission (lock-out protection).")
    r.label = body.label.strip()
    r.permissions = [p for p in body.permissions if p in sec.PERMISSIONS]
    sec.audit(db, admin, "role.update", name, ", ".join(r.permissions))
    db.commit()
    return {"ok": True}


@router.delete("/roles/{name}")
def delete_role(name: str, admin: User = Depends(sec.perm("admin.roles")), db: Session = Depends(get_db)):
    r = db.get(Role, name)
    if not r or r.system:
        raise HTTPException(400, "System roles cannot be deleted.")
    if db.scalar(select(func.count(User.id)).where(User.role == name)):
        raise HTTPException(400, "Reassign the users holding this role first.")
    db.delete(r)
    sec.audit(db, admin, "role.delete", name)
    db.commit()
    return {"ok": True}


# ------------------------------------------------------------------- plans --
def _apply_plan(db, p: Plan, body: PlanIn):
    for k in ("name", "description", "price", "interval_days", "is_active", "sort"):
        setattr(p, k, getattr(body, k))
    p.currency = body.currency.upper()
    p.features = [f for f in body.features if f in sec.FEATURES]
    lim = {}
    for k in sec.LIMITS:
        try:
            lim[k] = int(body.limits.get(k, -1))
        except (TypeError, ValueError):
            lim[k] = -1
    p.limits = lim
    if body.is_default:
        for other in db.scalars(select(Plan).where(Plan.is_default.is_(True))):
            other.is_default = False
        p.is_default, p.is_active = True, True


@router.get("/plans")
def list_plans(admin: User = Depends(sec.perm("admin.plans")), db: Session = Depends(get_db)):
    counts = dict(db.execute(select(Subscription.plan_id, func.count(Subscription.id))
                             .where(Subscription.status == "active").group_by(Subscription.plan_id)).all())
    return [{**plan_json(p), "subscribers": counts.get(p.id, 0)}
            for p in db.scalars(select(Plan).order_by(Plan.sort, Plan.price))]


@router.post("/plans")
def create_plan(body: PlanIn, admin: User = Depends(sec.perm("admin.plans")), db: Session = Depends(get_db)):
    code = re.sub(r"[^a-z0-9_]+", "_", body.code.strip().lower()).strip("_")
    if not code or db.scalar(select(Plan).where(Plan.code == code)):
        raise HTTPException(400, "Plan code is missing or already in use.")
    p = Plan(code=code)
    _apply_plan(db, p, body)
    db.add(p)
    sec.audit(db, admin, "plan.create", code)
    db.commit()
    return plan_json(p)


@router.put("/plans/{pid}")
def update_plan(pid: int, body: PlanIn, admin: User = Depends(sec.perm("admin.plans")),
                db: Session = Depends(get_db)):
    p = db.get(Plan, pid)
    if not p:
        raise HTTPException(404, "Plan not found.")
    if p.is_default and (not body.is_active or not body.is_default):
        raise HTTPException(400, "The fallback plan must stay active. Mark another plan as fallback first.")
    _apply_plan(db, p, body)
    sec.audit(db, admin, "plan.update", p.code, f"price={p.price} features={len(p.features)}")
    db.commit()
    return plan_json(p)


@router.delete("/plans/{pid}")
def delete_plan(pid: int, admin: User = Depends(sec.perm("admin.plans")), db: Session = Depends(get_db)):
    p = db.get(Plan, pid)
    if not p:
        raise HTTPException(404, "Plan not found.")
    if p.is_default:
        raise HTTPException(400, "The fallback plan cannot be deleted.")
    used = db.scalar(select(func.count(Subscription.id)).where(Subscription.plan_id == pid)) or \
        db.scalar(select(func.count(Payment.id)).where(Payment.plan_id == pid))
    if used:
        p.is_active = False                       # keep history intact - archive instead
        sec.audit(db, admin, "plan.archive", p.code)
        db.commit()
        return {"archived": True}
    db.delete(p)
    sec.audit(db, admin, "plan.delete", p.code)
    db.commit()
    return {"archived": False}


# ----------------------------------------------------------- subscriptions --
@router.get("/subscriptions")
def list_subs(status: str = "", admin: User = Depends(sec.perm("admin.subscriptions")),
              db: Session = Depends(get_db)):
    _sweep_expired(db)
    stmt = select(Subscription).order_by(Subscription.id.desc())
    if status:
        stmt = stmt.where(Subscription.status == status)
    return [sub_json(s) for s in db.scalars(stmt.limit(500))]


@router.post("/subscriptions")
def assign_sub(body: SubAssign, request: Request, admin: User = Depends(sec.perm("admin.subscriptions")),
               db: Session = Depends(get_db)):
    u, plan = _get_user(db, body.user_id), db.get(Plan, body.plan_id)
    if not plan:
        raise HTTPException(404, "Plan not found.")
    cur = sec.current_subscription(db, u)
    if cur:
        cur.status = "cancelled"                  # explicit assignment always starts a fresh term
        db.flush()
    s = sec.activate_subscription(db, u, plan, days=body.days, note=body.note or f"Assigned by {admin.email}")
    sec.audit(db, admin, "subscription.assign", u.email, f"{plan.name} until {s.expires_at or 'never'}",
              sec.client_ip(request))
    db.commit()
    return sub_json(s)


@router.post("/subscriptions/{sid}/extend")
def extend_sub(sid: int, body: ExtendIn, admin: User = Depends(sec.perm("admin.subscriptions")),
               db: Session = Depends(get_db)):
    s = db.get(Subscription, sid)
    if not s:
        raise HTTPException(404, "Subscription not found.")
    base = max(s.expires_at or utcnow(), utcnow()) if body.days > 0 else (s.expires_at or utcnow())
    s.expires_at = base + timedelta(days=body.days)
    s.status = "active" if s.expires_at > utcnow() else "expired"
    if s.status == "active":                      # reactivating: make sure it is the only active one
        for other in db.scalars(select(Subscription).where(
                Subscription.user_id == s.user_id, Subscription.status == "active", Subscription.id != s.id)):
            other.status = "cancelled"
    sec.audit(db, admin, "subscription.extend", s.user.email, f"{body.days:+d} days -> {s.expires_at:%Y-%m-%d}")
    db.commit()
    return sub_json(s)


@router.post("/subscriptions/{sid}/cancel")
def cancel_sub(sid: int, admin: User = Depends(sec.perm("admin.subscriptions")), db: Session = Depends(get_db)):
    s = db.get(Subscription, sid)
    if not s:
        raise HTTPException(404, "Subscription not found.")
    s.status = "cancelled"
    sec.audit(db, admin, "subscription.cancel", s.user.email, s.plan.name)
    db.commit()
    return sub_json(s)


# ---------------------------------------------------------------- payments --
@router.get("/payments")
def list_payments(status: str = "", admin: User = Depends(sec.perm("admin.payments")),
                  db: Session = Depends(get_db)):
    stmt = select(Payment).order_by(Payment.id.desc())
    if status:
        stmt = stmt.where(Payment.status == status)
    return [payment_json(p) for p in db.scalars(stmt.limit(500))]


def _settle(db, pay: Payment, admin: User):
    sub = sec.activate_subscription(db, pay.user, pay.plan, periods=pay.periods,
                                    note=f"Paid - {pay.invoice_no}")
    pay.status, pay.processed_at, pay.processed_by, pay.subscription_id = "paid", utcnow(), admin.email, sub.id


@router.post("/payments")
def record_payment(body: PaymentCreate, admin: User = Depends(sec.perm("admin.payments")),
                   db: Session = Depends(get_db)):
    u, plan = _get_user(db, body.user_id), db.get(Plan, body.plan_id)
    if not plan:
        raise HTTPException(404, "Plan not found.")
    pay = Payment(invoice_no=next_invoice_no(db), user_id=u.id, plan_id=plan.id, periods=body.periods,
                  amount=body.amount if body.amount is not None else round(plan.price * body.periods, 2),
                  currency=plan.currency, method=body.method, reference=body.reference, note=body.note)
    db.add(pay)
    db.flush()
    if body.mark_paid:
        _settle(db, pay, admin)
    sec.audit(db, admin, "payment.record", pay.invoice_no, f"{u.email} {pay.amount} {pay.currency} [{pay.status}]")
    db.commit()
    return payment_json(pay)


@router.post("/payments/{pid}/{action}")
def process_payment(pid: int, action: str, body: NoteIn, admin: User = Depends(sec.perm("admin.payments")),
                    db: Session = Depends(get_db)):
    pay = db.get(Payment, pid)
    if not pay:
        raise HTTPException(404, "Payment not found.")
    if action == "confirm" and pay.status == "pending":
        _settle(db, pay, admin)
    elif action == "reject" and pay.status == "pending":
        pay.status, pay.processed_at, pay.processed_by = "rejected", utcnow(), admin.email
    elif action == "refund" and pay.status == "paid":
        pay.status, pay.processed_at, pay.processed_by = "refunded", utcnow(), admin.email
        sub = db.get(Subscription, pay.subscription_id) if pay.subscription_id else None
        if sub and sub.status == "active":
            sub.status = "cancelled"              # refunded term no longer grants access
    else:
        raise HTTPException(400, f"Cannot {action} a payment that is {pay.status}.")
    if body.note:
        pay.note = body.note
    sec.audit(db, admin, f"payment.{action}", pay.invoice_no, f"{pay.user.email} {pay.amount} {pay.currency}")
    db.commit()
    return payment_json(pay)


# ---------------------------------------------------------- audit/settings --
@router.get("/audit")
def audit_log(q: str = "", offset: int = 0, admin: User = Depends(sec.perm("admin.audit")),
              db: Session = Depends(get_db)):
    stmt = select(AuditLog).order_by(AuditLog.id.desc())
    if q:
        like = f"%{q.strip().lower()}%"
        stmt = stmt.where(or_(func.lower(AuditLog.actor_email).like(like), func.lower(AuditLog.action).like(like),
                              func.lower(AuditLog.target).like(like)))
    rows = db.scalars(stmt.offset(max(0, offset)).limit(100))
    return [{"id": r.id, "at": r.at.isoformat(), "actor": r.actor_email, "action": r.action,
             "target": r.target, "detail": r.detail, "ip": r.ip} for r in rows]


@router.get("/settings")
def read_settings(admin: User = Depends(sec.perm("admin.settings")), db: Session = Depends(get_db)):
    return sec.get_settings(db)


@router.put("/settings")
def write_settings(body: dict, admin: User = Depends(sec.perm("admin.settings")), db: Session = Depends(get_db)):
    clean = {}
    for k, default in sec.DEFAULT_SETTINGS.items():
        if k not in body:
            continue
        v = body[k]
        if isinstance(default, bool):
            clean[k] = bool(v)
        elif isinstance(default, int):
            try:
                clean[k] = max(0, min(3650, int(v)))
            except (TypeError, ValueError):
                raise HTTPException(400, f"{k} must be a number.")
        else:
            clean[k] = str(v)[:2000]
    sec.save_settings(db, clean)
    sec.audit(db, admin, "settings.update", detail=", ".join(clean))
    db.commit()
    return sec.get_settings(db)
