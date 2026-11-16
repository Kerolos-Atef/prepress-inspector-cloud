"""End-to-end smoke test:  python tests/test_flow.py   (uses a throw-away data dir)"""
import io, os, re, sys, tempfile, zipfile
os.environ["PPI_DATA_DIR"] = tempfile.mkdtemp(prefix="ppi_test_")
os.environ["PPI_ADMIN_EMAIL"] = "admin@example.com"
os.environ["PPI_ADMIN_PASSWORD"] = "BootstrapPass123"   # test-only bootstrap admin
os.environ["PPI_MAIL_BACKEND"] = "memory"                # e-mails are collected in mailer.outbox
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import cv2, numpy as np
from fastapi.testclient import TestClient
from app import mailer
from app.main import app

H = {"X-Requested-With": "ppi"}


def art(shift=0, change=False):
    img = np.full((900, 700, 3), 255, np.uint8)
    cv2.rectangle(img, (60, 60), (640, 200), (180, 90, 20), -1)
    cv2.putText(img, "FRESH JUICE 330ml", (80, 150), cv2.FONT_HERSHEY_SIMPLEX, 1.5, (255, 255, 255), 4)
    for i in range(12):
        cv2.circle(img, (100 + i * 45, 320 + (i % 3) * 40), 14, (30, 30, 200 - i * 10), -1)
    cv2.putText(img, "Ingredients: water, sugar, orange", (60, 520), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 0, 0), 2)
    if change:
        cv2.putText(img, "NEW!", (430, 420), cv2.FONT_HERSHEY_SIMPLEX, 2, (0, 0, 220), 5)
    qr = cv2.QRCodeEncoder.create().encode("https://example.com/sku/12345")
    qr = cv2.resize(qr, (180, 180), interpolation=cv2.INTER_NEAREST)
    img[640:820, 440:620] = cv2.cvtColor(qr, cv2.COLOR_GRAY2BGR) if qr.ndim == 2 else qr
    if shift:
        M = cv2.getRotationMatrix2D((350, 450), 1.5, 1.0); M[:, 2] += shift
        img = cv2.warpAffine(img, M, (700, 900), borderValue=(255, 255, 255))
    return cv2.imencode(".png", img)[1].tobytes()


def ok(r, code=200):
    assert r.status_code == code, (r.status_code, r.text[:400])
    return r


with TestClient(app) as admin, TestClient(app) as u:
    # --- security basics
    ok(admin.post("/api/auth/login", json={"email": "admin@example.com", "password": "x"}), 403)  # no CSRF header
    ok(admin.post("/api/auth/login", json={"email": "admin@example.com", "password": "wrong"}, headers=H), 401)
    ok(admin.post("/api/auth/login", json={"email": "admin@example.com", "password": "BootstrapPass123"}, headers=H))
    ok(admin.get("/api/admin/stats"), 403)                              # must change password first
    ok(admin.post("/api/auth/change-password", json={"current": "BootstrapPass123", "new": "short"}, headers=H), 400)
    ok(admin.post("/api/auth/change-password", json={"current": "BootstrapPass123", "new": "NewAdminPass2026"}, headers=H))
    ok(admin.get("/api/admin/stats"))

    # --- registration: confirm the e-mailed link (with the password), then a trial of the Professional plan
    assert ok(u.post("/api/auth/register", json={"email": "op@test.io", "name": "Operator", "password": "OperatorPass1"}, headers=H)).json() == {"status": "verify"}
    ok(u.get("/api/auth/me"), 401)                                         # not signed in until confirmed
    token = re.search(r"#/verify/([\w-]+)", mailer.outbox[-1]["text"]).group(1)
    ok(u.post("/api/auth/verify", json={"token": token, "password": "OperatorPass1"}, headers=H))
    me = ok(u.get("/api/auth/me")).json()
    assert me["entitlements"]["plan"]["code"] == "pro" and me["entitlements"]["subscription"]["is_trial"]
    ok(u.get("/api/admin/users"), 403)                                  # RBAC

    # --- workspace
    pid = ok(u.post("/api/projects", json={"name": "Juice label v2"}, headers=H)).json()["id"]
    files = [("files", ("ref.png", art(), "image/png")), ("files", ("rev.png", art(6, True), "image/png")),
             ("files", ("bad.png", b"not an image", "image/png")), ("files", ("x.exe", b"MZ", "application/octet-stream"))]
    pr = ok(u.post(f"/api/projects/{pid}/files", files=files, headers=H)).json()["project"]
    assert [a["valid"] for a in pr["assets"]] == [True, True, False, False]
    ok(u.get(f"/api/projects/{pid}/files/{pr['assets'][0]['id']}/image?thumb=1"))
    ok(admin.get(f"/api/projects/{pid}"), 404)                          # tenant isolation

    sc = ok(u.post(f"/api/projects/{pid}/scan", json={}, headers=H)).json()
    assert sc["found"] >= 2, sc["found"]
    b = sc["project"]["assets"][0]["barcodes"][0]
    print("barcode:", b["type"], b["data"], "quality", b["quality"], b["metrics"])

    for method in ("auto", "sift", "ecc"):
        pr = ok(u.post(f"/api/projects/{pid}/align", json={"method": method}, headers=H)).json()
        fr = pr["alignment"]["frames"][1]
        print(f"{method:5s} -> {fr['method']:32s} score={fr['score']:.2f} changed={fr['changed_pct']}% regions={fr['region_count']}")
        assert fr["score"] < 12, "alignment should beat the raw overlay"
    aid = pr["assets"][1]["id"]
    ok(u.get(f"/api/projects/{pid}/cands/{aid}/0"))
    ok(u.post(f"/api/projects/{pid}/align/select", json={"selection": {str(aid): 1}}, headers=H))
    pts = [[60, 60], [640, 60], [640, 820], [60, 820]]
    pr = ok(u.post(f"/api/projects/{pid}/align/manual", json={"asset_id": aid, "ref_points": pts, "sample_points": pts}, headers=H)).json()
    assert pr["alignment"]["frames"][1]["method"] == "Manual points"
    pr = ok(u.post(f"/api/projects/{pid}/align", json={"method": "auto"}, headers=H)).json()
    assert pr["alignment"]["frames"][1]["region_count"] >= 1 and pr["insights"]["verdict"] in ("review", "attention")
    print("verdict:", pr["insights"]["verdict"], "|", pr["insights"]["items"][0]["title"])
    for mode in ("aligned", "diff", "heat"):
        ok(u.get(f"/api/projects/{pid}/frames/1/{mode}"))
    ok(u.put(f"/api/projects/{pid}/annotations", json={"annotations": [{"x": 400, "y": 360, "w": 200, "h": 90, "color": "#ff0000", "width": 4}]}, headers=H))
    for fmt, magic in (("gif", b"GIF8"), ("mp4", None), ("png", b"PK")):
        r = ok(u.post(f"/api/projects/{pid}/export", json={"format": fmt, "fps": 1, "max_res": 800}, headers=H))
        assert len(r.content) > 500 and (magic is None or r.content.startswith(magic)), fmt
    assert zipfile.ZipFile(io.BytesIO(ok(u.get(f"/api/projects/{pid}/stack.zip")).content)).namelist()[0] == "reference.png"
    assert "Juice label v2" in ok(u.get(f"/api/projects/{pid}/report")).text
    assert ok(u.get(f"/api/projects/{pid}/report?format=pdf")).content.startswith(b"%PDF")

    # --- billing: request -> admin confirms -> renewal extends
    plans = {p["code"]: p for p in ok(u.get("/api/plans")).json()}
    pay = ok(u.post("/api/account/checkout", json={"plan_id": plans["enterprise"]["id"], "reference": "TRX-1"}, headers=H)).json()["payment"]
    ok(u.post("/api/account/checkout", json={"plan_id": plans["enterprise"]["id"]}, headers=H), 400)   # one pending at a time
    ok(u.post(f"/api/admin/payments/{pay['id']}/confirm", json={}, headers=H), 403)
    ok(admin.post(f"/api/admin/payments/{pay['id']}/confirm", json={}, headers=H))
    ent = ok(u.get("/api/auth/me")).json()["entitlements"]
    assert ent["plan"]["code"] == "enterprise" and "overprint" in ent["features"] and ent["subscription"]["days_left"] >= 29
    uid = me["user"]["id"]
    ok(admin.post("/api/admin/payments", json={"user_id": uid, "plan_id": plans["enterprise"]["id"], "periods": 2}, headers=H))
    assert ok(u.get("/api/auth/me")).json()["entitlements"]["subscription"]["days_left"] >= 88
    # refund the first payment -> term revoked -> falls back to Free and gated features lock
    ok(admin.post(f"/api/admin/payments/{pay['id']}/refund", json={"note": "test"}, headers=H))
    ent = ok(u.get("/api/auth/me")).json()["entitlements"]
    assert ent["plan"]["code"] == "free", ent["plan"]
    ok(u.post(f"/api/projects/{pid}/align", json={"method": "sift"}, headers=H), 402)
    ok(u.get(f"/api/projects/{pid}/report?format=pdf"), 402)
    # expiry: admin shortens a subscription into the past
    sub = ok(admin.post("/api/admin/subscriptions", json={"user_id": uid, "plan_id": plans["pro"]["id"], "days": 5}, headers=H)).json()
    assert ok(admin.post(f"/api/admin/subscriptions/{sub['id']}/extend", json={"days": -10}, headers=H)).json()["status"] == "expired"
    assert ok(u.get("/api/auth/me")).json()["entitlements"]["plan"]["code"] == "free"

    # --- admin: plans, roles, users, suspension
    newp = ok(admin.post("/api/admin/plans", json={"code": "Team", "name": "Team", "price": 59, "interval_days": 30,
              "features": ["barcode_scan", "bogus"], "limits": {"max_projects": 10}}, headers=H)).json()
    assert newp["features"] == ["barcode_scan"]
    ok(admin.put("/api/admin/roles/admin", json={"label": "x", "permissions": []}, headers=H), 400)
    ok(admin.post("/api/admin/roles", json={"name": "Auditor", "label": "Auditor", "permissions": ["admin.audit"]}, headers=H))
    cu = ok(admin.post("/api/admin/users", json={"email": "mgr@test.io", "name": "Mgr", "role": "manager"}, headers=H)).json()
    assert cu["temporary_password"]
    admin_id = ok(admin.get("/api/auth/me")).json()["user"]["id"]
    ok(admin.patch(f"/api/admin/users/{admin_id}", json={"role": "user"}, headers=H), 400)   # last admin protected
    ok(admin.patch(f"/api/admin/users/{uid}", json={"status": "suspended"}, headers=H))
    ok(u.get("/api/auth/me"), 401)                                      # sessions revoked immediately
    ok(u.post("/api/auth/login", json={"email": "op@test.io", "password": "OperatorPass1"}, headers=H), 403)
    ok(admin.put("/api/admin/settings", json={"allow_registration": False, "trial_days": 7}, headers=H))
    ok(u.post("/api/auth/register", json={"email": "z@test.io", "name": "Z", "password": "OperatorPass1"}, headers=H), 403)
    assert len(ok(admin.get("/api/admin/audit")).json()) > 10
    st = ok(admin.get("/api/admin/stats")).json()
    print("stats:", {k: st[k] for k in ("users", "revenue_total", "pending_payments", "inspections_month")})
    ok(admin.delete(f"/api/admin/users/{uid}", headers=H))
print("\nALL CHECKS PASSED")
