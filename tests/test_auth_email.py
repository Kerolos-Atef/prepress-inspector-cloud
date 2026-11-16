"""E-mail sign-up, confirmation and password reset: python tests/test_auth_email.py
(throw-away data dir; e-mails are captured in memory instead of being sent)"""
import os, re, sys, tempfile
os.environ["PPI_DATA_DIR"] = tempfile.mkdtemp(prefix="ppi_test_")
os.environ["PPI_ADMIN_EMAIL"] = "Boss@Test.io"          # mixed case on purpose
os.environ["PPI_ADMIN_PASSWORD"] = ""                   # no bootstrap account: the admin signs up
os.environ["PPI_MAIL_BACKEND"] = "memory"
os.environ["PPI_BASE_URL"] = "https://inspector.test"
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from datetime import timedelta
from fastapi.testclient import TestClient
from app import mailer, security
from app.db import EmailToken, SessionLocal, User, utcnow
from app.main import app

H = {"X-Requested-With": "ppi"}
PW, PW2 = "OperatorPass1", "BrandNewPass22"


def ok(r, code=200):
    assert r.status_code == code, (r.status_code, r.text[:400])
    return r


def post(c, path, body, code=200):
    return ok(c.post("/api/auth/" + path, json=body, headers=H), code)


def last_link(to, kind):
    """Token from the newest e-mail sent to `to`."""
    msg = [m for m in mailer.outbox if m["to"] == to][-1]
    m = re.search(r"https://inspector\.test/#/%s/([\w-]+)" % kind, msg["text"])
    assert m and m.group(0) in msg["html"], msg["text"]
    return m.group(1)


with TestClient(app) as u, TestClient(app) as boss, TestClient(app) as other:
    # --- no default admin account and no password in the log any more
    post(boss, "login", {"email": "boss@test.io", "password": "x"}, 401)

    # --- sign-up: account is unverified, nobody is signed in, a link is e-mailed
    assert post(u, "register", {"email": "Op@Test.io", "name": "Operator", "password": PW}).json() == {"status": "verify"}
    ok(u.get("/api/auth/me"), 401)
    assert len(mailer.outbox) == 1 and mailer.outbox[0]["to"] == "op@test.io"
    post(u, "login", {"email": "op@test.io", "password": PW}, 403)            # must confirm first
    post(u, "register", {"email": "op@test.io", "name": "Again", "password": PW}, 400)   # no overwrite
    tok = last_link("op@test.io", "verify")

    # --- the link alone is not enough: wrong password / wrong kind / garbage are refused
    post(other, "verify", {"token": tok, "password": "WrongPass123"}, 400)
    post(other, "reset-password", {"token": tok, "password": PW2}, 400)       # verify token is not a reset token
    post(other, "verify", {"token": "x" * 43, "password": PW}, 400)
    assert post(u, "verify", {"token": tok, "password": PW}).json() == {"status": "active"}
    me = ok(u.get("/api/auth/me")).json()                                     # signed in by confirming
    assert me["user"]["role"] == "user" and me["user"]["status"] == "active"
    assert me["entitlements"]["plan"]["code"] == "pro" and me["entitlements"]["subscription"]["is_trial"]
    post(other, "verify", {"token": tok, "password": PW}, 400)                # single use

    # --- resend: only for unverified accounts, the older link stops working, no address probing
    post(u, "register", {"email": "late@test.io", "name": "Late", "password": PW})
    t1 = last_link("late@test.io", "verify")
    n = len(mailer.outbox)
    post(other, "resend-verification", {"email": "late@test.io"})             # throttled: one was just sent
    post(other, "resend-verification", {"email": "nobody@test.io"})
    post(other, "resend-verification", {"email": "op@test.io"})               # already confirmed
    assert len(mailer.outbox) == n
    with SessionLocal() as db:                                                # age the token past the throttle
        for t in db.query(EmailToken):
            t.created_at = utcnow() - timedelta(minutes=5)
        db.commit()
    post(other, "resend-verification", {"email": "late@test.io"})
    t2 = last_link("late@test.io", "verify")
    assert len(mailer.outbox) == n + 1 and t2 != t1
    post(other, "verify", {"token": t1, "password": PW}, 400)                 # superseded
    assert post(other, "verify", {"token": t2, "password": PW}).json()["status"] == "active"

    # --- forgot / reset password (requests for e-mail are rate limited per address)
    for _ in range(6):
        r = other.post("/api/auth/forgot-password", json={"email": "nobody@test.io"}, headers=H)
    assert r.status_code == 429
    security._hits.clear()
    n = len(mailer.outbox)
    post(other, "forgot-password", {"email": "nobody@test.io"})               # same answer, no mail
    assert len(mailer.outbox) == n
    post(other, "forgot-password", {"email": "OP@test.io"})
    rt = last_link("op@test.io", "reset")
    assert len(mailer.outbox) == n + 1 and "Reset your password" in mailer.outbox[-1]["subject"]
    post(other, "forgot-password", {"email": "op@test.io"})                   # throttled
    assert len(mailer.outbox) == n + 1
    post(other, "verify", {"token": rt, "password": PW}, 400)                 # reset token is not a verify token
    post(other, "reset-password", {"token": rt, "password": "short"}, 400)    # policy still applies
    ok(u.get("/api/auth/me"))                                                 # old session still alive...
    assert post(other, "reset-password", {"token": rt, "password": PW2}).json() == {"status": "active"}
    ok(u.get("/api/auth/me"), 401)                                            # ...until the reset signs it out
    assert ok(other.get("/api/auth/me")).json()["user"]["email"] == "op@test.io"
    post(u, "reset-password", {"token": rt, "password": "AnotherPass33"}, 400)   # single use
    post(u, "login", {"email": "op@test.io", "password": PW}, 401)
    post(u, "login", {"email": "op@test.io", "password": PW2})

    # --- expired links are refused
    security._hits.clear()
    with SessionLocal() as db:
        for t in db.query(EmailToken):
            db.delete(t)
        db.commit()
    post(other, "forgot-password", {"email": "late@test.io"})
    rt = last_link("late@test.io", "reset")
    with SessionLocal() as db:
        for t in db.query(EmailToken):
            t.expires_at = utcnow() - timedelta(seconds=1)
        db.commit()
    post(other, "reset-password", {"token": rt, "password": PW2}, 400)

    # --- the administrator: sign up with PPI_ADMIN_EMAIL, confirm, done
    # someone else gets there first with their own password ...
    post(other, "register", {"email": "boss@test.io", "name": "Mallory", "password": "MalloryPass99"})
    squat = last_link("boss@test.io", "verify")
    post(boss, "register", {"email": "Boss@Test.io", "name": "Boss", "password": PW}, 400)
    # ... the real owner cannot activate that account by clicking the link (no password) ...
    post(boss, "verify", {"token": squat, "password": PW}, 400)
    # ... and takes it over with a reset link, which only reaches the real inbox
    with SessionLocal() as db:
        assert db.query(User).filter_by(email="boss@test.io").one().role == "user"
    post(boss, "forgot-password", {"email": "boss@test.io"})
    assert post(boss, "reset-password", {"token": last_link("boss@test.io", "reset"), "password": PW}).json() == {"status": "active"}
    me = ok(boss.get("/api/auth/me")).json()
    assert me["user"]["role"] == "admin" and "admin.users" in me["permissions"] and me["entitlements"]["unlimited"]
    post(other, "verify", {"token": squat, "password": "MalloryPass99"}, 400)   # the squatter's link is dead
    post(other, "login", {"email": "boss@test.io", "password": "MalloryPass99"}, 401)

    security._hits.clear()
    # --- registration switched off: only the admin address may still sign up
    with SessionLocal() as db:
        security.save_settings(db, {"allow_registration": False, "require_approval": True})
        db.commit()
    post(other, "register", {"email": "z@test.io", "name": "Z", "password": PW}, 403)
    # approval required: confirming leaves the account pending and does not sign in
    with SessionLocal() as db:
        security.save_settings(db, {"allow_registration": True})
        db.commit()
    post(other, "logout", {})
    post(other, "register", {"email": "wait@test.io", "name": "Wait", "password": PW})
    assert post(other, "verify", {"token": last_link("wait@test.io", "verify"), "password": PW}).json() == {"status": "pending"}
    ok(other.get("/api/auth/me"), 401)
    post(other, "login", {"email": "wait@test.io", "password": PW}, 403)

    # --- e-mails look right
    m = mailer.outbox[0]
    assert "Confirm your email" in m["subject"] and "Hi Operator" in m["text"] and "<a href=" in m["html"]
print("\nALL E-MAIL AUTH CHECKS PASSED")
