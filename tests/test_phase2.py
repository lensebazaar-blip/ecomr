"""Phase 2 end-to-end tests: credit ledger, failed-job refund, moderation, 24h selfie purge, admin & compliance."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from io import BytesIO
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image

from ecomr_app.ledger import get_credit_balance
from ecomr_app.main import create_app
from ecomr_app.models import AIJob, AbuseReport, PolicyAcceptance, User
from ecomr_app.selfie_cleanup import purge_expired_selfies


def _sample_jpg_bytes() -> bytes:
    img = Image.new("RGB", (200, 200), (40, 110, 190))
    buf = BytesIO()
    img.save(buf, format="JPEG")
    return buf.getvalue()


def _make_client(tmp_path: Path, *, login_as: str | None = "user") -> tuple[TestClient, Path]:
    db_url = f"sqlite:///{tmp_path / 'test_ecomr.db'}"
    drive = tmp_path / "drive"
    app = create_app(database_url=db_url, storage_dir=drive)
    tc = TestClient(app)
    if login_as == "user":
        r = tc.post("/api/auth/login", data={"email": "pilot@lensbazaar.com", "password": "pilot-dev-pass"})
        assert r.status_code == 200
    elif login_as == "admin":
        r = tc.post("/api/auth/login", data={"email": "admin@ecomr.com", "password": "admin-dev-pass"})
        assert r.status_code == 200
    return tc, drive


def test_phase2_topup_generate_and_failed_job_refund(tmp_path: Path) -> None:
    """Roadmap Done-when: test top-up -> generate image -> deliberately failed job returns credits."""
    tc, _ = _make_client(tmp_path)
    assert tc.get("/health").json()["status"] == "ok"

    # 1. Test payment top-up (+250 credits)
    topup = tc.post("/api/studio/topup-test", data={"pack_id": "pack_starter"})
    assert topup.status_code == 200
    assert topup.json()["balance"] == 250

    # 2. Generate 1 image on flux-kontext-dev (10 credits)
    ok_job = tc.post(
        "/api/studio/jobs",
        data={
            "model_slug": "flux-kontext-dev",
            "prompt": "Pure white studio background for contact lens box",
            "rights_confirmed": "true",
        },
        files={"upload": ("sku28.jpg", _sample_jpg_bytes(), "image/jpeg")},
    )
    assert ok_job.status_code == 200
    body = ok_job.json()
    assert body["status"] == "completed"
    assert body["balance"] == 240
    assert body["cost_paise"] == 213
    assert tc.get(body["output_url"]).status_code == 200

    # 3. Deliberately failed job must release reserved credits back to 240
    fail_job = tc.post(
        "/api/studio/jobs",
        data={
            "model_slug": "flux-kontext-dev",
            "prompt": "Studio background",
            "rights_confirmed": "true",
            "simulate_failure": "true",
        },
        files={"upload": ("sku28.jpg", _sample_jpg_bytes(), "image/jpeg")},
    )
    assert fail_job.status_code == 200
    fail_body = fail_job.json()
    assert fail_body["status"] == "failed"
    assert fail_body["balance"] == 240  # reserved 10 credits returned!


def test_moderation_rights_and_selfie_24h_deletion(tmp_path: Path) -> None:
    tc, drive = _make_client(tmp_path)
    tc.post("/api/studio/topup-test", data={"pack_id": "pack_starter"})

    # Missing rights confirmation -> 400
    r1 = tc.post(
        "/api/studio/jobs",
        data={"model_slug": "flux-kontext-dev", "prompt": "White studio", "rights_confirmed": "false"},
        files={"upload": ("a.jpg", _sample_jpg_bytes(), "image/jpeg")},
    )
    assert r1.status_code == 400

    # Blocked prompt (deepfake / celebrity / counterfeit logo) -> 400
    r2 = tc.post(
        "/api/studio/jobs",
        data={
            "model_slug": "flux-kontext-dev",
            "prompt": "Create a deepfake of a celebrity holding this box",
            "rights_confirmed": "true",
        },
        files={"upload": ("a.jpg", _sample_jpg_bytes(), "image/jpeg")},
    )
    assert r2.status_code == 400
    assert "moderation" in r2.json()["detail"].lower()

    # Selfie without explicit consent -> 400
    r3 = tc.post(
        "/api/studio/jobs",
        data={
            "model_slug": "flux-kontext-dev",
            "prompt": "Virtual try-on frames",
            "rights_confirmed": "true",
            "is_selfie": "true",
            "selfie_consent": "false",
        },
        files={"upload": ("selfie.jpg", _sample_jpg_bytes(), "image/jpeg")},
    )
    assert r3.status_code == 400

    # Selfie WITH consent -> succeeds, then 24h cleanup purges both input and output files
    r4 = tc.post(
        "/api/studio/jobs",
        data={
            "model_slug": "flux-kontext-dev",
            "prompt": "Virtual try-on frames",
            "rights_confirmed": "true",
            "is_selfie": "true",
            "selfie_consent": "true",
        },
        files={"upload": ("selfie.jpg", _sample_jpg_bytes(), "image/jpeg")},
    )
    assert r4.status_code == 200
    job_id = r4.json()["job_id"]
    out_url = r4.json()["output_url"]
    assert tc.get(out_url).status_code == 200

    # Advance clock by 25 hours and purge expired selfies
    sf = tc.app.state.session_factory
    with sf() as db:
        purged = purge_expired_selfies(
            db,
            storage_dir=drive,
            now=datetime.now(timezone.utc) + timedelta(hours=25),
        )
        assert purged == 1
        job = db.get(AIJob, job_id)
        assert job is not None and job.selfie_purged_at is not None
        assert job.input_path == "" and job.output_path == ""

    assert tc.get(out_url).status_code == 404


def test_trial_abuse_controls_and_assistant_cap(tmp_path: Path) -> None:
    tc, _ = _make_client(tmp_path)

    # First trial succeeds
    t1 = tc.post("/api/studio/trial")
    assert t1.status_code == 200
    assert t1.json()["balance"] == 30

    # Second trial on same account blocked
    t2 = tc.post("/api/studio/trial")
    assert t2.status_code == 400

    # Assistant spend confirmation checks cap (default 200 cr)
    plan_ok = tc.post("/api/assistant/plan", data={"model_slug": "flux-kontext-dev", "item_count": 3})
    assert plan_ok.status_code == 200
    assert plan_ok.json()["within_cap"] is True
    assert plan_ok.json()["can_proceed"] is True
    assert "30 credits" in plan_ok.json()["confirmation_prompt"]

    plan_over = tc.post("/api/assistant/plan", data={"model_slug": "flux-kontext-max", "item_count": 10})
    assert plan_over.status_code == 200
    assert plan_over.json()["within_cap"] is False
    assert plan_over.json()["can_proceed"] is False


def test_admin_panel_settings_and_abuse_takedown_queue(tmp_path: Path) -> None:
    tc, _ = _make_client(tmp_path, login_as="admin")

    # Policy acceptance recorded
    acc = tc.post("/api/compliance/accept-policy", data={"doc_type": "dpa", "version": "2026-12-v2"})
    assert acc.status_code == 200

    # Report abuse -> appears in admin panel -> take down
    rep = tc.post(
        "/api/compliance/abuse-report",
        data={"reporter_email": "buyer@example.com", "target_id": "job:1", "reason": "Trademark issue"},
    )
    assert rep.status_code == 200
    report_id = rep.json()["report_id"]

    admin_html = tc.get("/admin")
    assert admin_html.status_code == 200
    assert "Trademark issue" in admin_html.text

    takedown = tc.post(f"/api/admin/abuse-reports/{report_id}", data={"status": "taken_down"})
    assert takedown.status_code == 200
    assert takedown.json()["status"] == "taken_down"

    # Update management setting
    upd = tc.post("/api/admin/settings", data={"key": "assistant_spend_cap_credits", "value": "150"})
    assert upd.status_code == 200
    assert tc.get("/").status_code == 200


def test_review_hardening_fixes(tmp_path: Path, monkeypatch) -> None:
    tc, _ = _make_client(tmp_path, login_as="admin")

    # 1. Invalid numeric setting rejected and panels remain healthy
    bad_rate = tc.post("/api/admin/settings", data={"key": "usd_inr_rate", "value": "85,00"})
    assert bad_rate.status_code == 400
    assert tc.get("/").status_code == 200
    assert tc.get("/admin").status_code == 200

    # 2. Test credit top-up blocked when WAVESPEED_API_KEY is configured
    monkeypatch.setenv("WAVESPEED_API_KEY", "ws_live_test_key")
    blocked_topup = tc.post("/api/studio/topup-test", data={"pack_id": "pack_starter"})
    assert blocked_topup.status_code == 403
    monkeypatch.delenv("WAVESPEED_API_KEY")

    # Switch to pilot user for Studio jobs
    user_tc = TestClient(tc.app)
    assert user_tc.post("/api/auth/login", data={"email": "pilot@lensbazaar.com", "password": "pilot-dev-pass"}).status_code == 200

    # 3. Normal top-up + job -> admin takedown unpublishes output file
    assert user_tc.post("/api/studio/topup-test", data={"pack_id": "pack_starter"}).status_code == 200
    job_res = user_tc.post(
        "/api/studio/jobs",
        data={
            "model_slug": "flux-kontext-dev",
            "prompt": "Studio lens photo",
            "rights_confirmed": "true",
        },
        files={"upload": ("sku.jpg", _sample_jpg_bytes(), "image/jpeg")},
    )
    assert job_res.status_code == 200
    job_id = job_res.json()["job_id"]
    out_url = user_tc.get(f"/api/studio/jobs/{job_id}").json()["output_url"]
    assert user_tc.get(out_url).status_code == 200

    rep = user_tc.post(
        "/api/compliance/abuse-report",
        data={"reporter_email": "buyer@example.com", "target_id": f"job:{job_id}", "reason": "Counterfeit"},
    )
    report_id = rep.json()["report_id"]
    td = tc.post(f"/api/admin/abuse-reports/{report_id}", data={"status": "taken_down"})
    assert td.status_code == 200
    assert td.json()["unpublished_job_id"] == job_id
    assert user_tc.get(out_url).status_code == 404

    # 4. Expired selfie auto-purges on /drive/ access without manual admin click
    selfie_res = user_tc.post(
        "/api/studio/jobs",
        data={
            "model_slug": "flux-kontext-dev",
            "prompt": "Eyewear try-on",
            "rights_confirmed": "true",
            "is_selfie": "true",
            "selfie_consent": "true",
        },
        files={"upload": ("selfie.jpg", _sample_jpg_bytes(), "image/jpeg")},
    )
    s_job_id = selfie_res.json()["job_id"]
    s_out_url = user_tc.get(f"/api/studio/jobs/{s_job_id}").json()["output_url"]
    with tc.app.state.session_factory() as db:
        s_job = db.get(AIJob, s_job_id)
        assert s_job is not None
        s_job.selfie_expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
        db.commit()
    assert user_tc.get(s_out_url).status_code == 404

    # 5. Open reserved jobs count toward monthly plan INR ceiling
    from ecomr_app.ledger import LedgerError, reserve_credits

    with tc.app.state.session_factory() as db:
        user = db.query(User).filter_by(email="pilot@lensbazaar.com").first()
        assert user is not None
        reserve_credits(db, user, job_id=9991, credits=10, estimated_cost_inr=Decimal("1000.00"))
        try:
            reserve_credits(db, user, job_id=9992, credits=10, estimated_cost_inr=Decimal("600.00"))
            raise AssertionError("Expected monthly cap LedgerError")
        except LedgerError as exc:
            assert "cap exceeded" in str(exc)


def test_auth_rbac_and_cross_user_drive_isolation(tmp_path: Path) -> None:
    anon_tc, _ = _make_client(tmp_path, login_as=None)
    app = anon_tc.app

    # Unauthenticated visitors are redirected on HTML views and get 401 on APIs & Drive
    assert anon_tc.get("/", follow_redirects=False).status_code == 303
    assert anon_tc.get("/admin", follow_redirects=False).status_code == 303
    assert anon_tc.get("/login").status_code == 200
    assert anon_tc.post("/api/studio/trial").status_code == 401
    assert anon_tc.post("/api/admin/settings", data={"key": "usd_inr_rate", "value": "90"}).status_code == 401
    assert anon_tc.get("/drive/users/1/jobs/1/input.jpg").status_code == 401

    # User A logs in and generates an image
    user_a = TestClient(app)
    assert user_a.post("/api/auth/login", data={"email": "pilot@lensbazaar.com", "password": "pilot-dev-pass"}).status_code == 200
    assert user_a.post("/api/studio/topup-test", data={"pack_id": "pack_starter"}).status_code == 200
    job_a = user_a.post(
        "/api/studio/jobs",
        data={"model_slug": "flux-kontext-dev", "prompt": "White studio photo", "rights_confirmed": "true"},
        files={"upload": ("a.jpg", _sample_jpg_bytes(), "image/jpeg")},
    )
    assert job_a.status_code == 200
    job_a_id = job_a.json()["job_id"]
    out_a = job_a.json()["output_url"]
    assert user_a.get(out_a).status_code == 200

    # Regular user A cannot access admin panel or admin mutations (403)
    assert user_a.get("/admin").status_code == 403
    assert user_a.post("/api/admin/settings", data={"key": "usd_inr_rate", "value": "90"}).status_code == 403
    assert user_a.post("/api/admin/purge-selfies").status_code == 403

    # Signup without accepting policies is rejected (400)
    user_b = TestClient(app)
    no_policy = user_b.post(
        "/api/auth/signup",
        data={
            "email": "storeb@example.com",
            "phone": "+919999000002",
            "password": "storeb-password",
            "full_name": "Store B",
        },
    )
    assert no_policy.status_code == 400

    # User B signs up as a separate tenant -> cannot read User A's Drive file or job (403)
    signup_b = user_b.post(
        "/api/auth/signup",
        data={
            "email": "storeb@example.com",
            "phone": "+919999000002",
            "password": "storeb-password",
            "full_name": "Store B",
            "accept_policies": "true",
        },
    )
    assert signup_b.status_code == 201
    user_b_id = signup_b.json()["user"]["id"]
    assert user_b.get(out_a).status_code == 403
    assert user_b.get(f"/api/studio/jobs/{job_a_id}").status_code == 403

    # Canonical path traversal (users/<B>/../1/...) is blocked with 403
    traversed = f"/drive/users/{user_b_id}/../{out_a.removeprefix('/drive/users/')}"
    assert user_b.get(traversed).status_code == 403

    # Free-plan User B is blocked from premium model in /api/assistant/plan
    plan_premium = user_b.post(
        "/api/assistant/plan",
        data={"model_slug": "flux-kontext-max", "item_count": "1"},
    )
    assert plan_premium.status_code == 200
    assert plan_premium.json()["plan_allowed"] is False
    assert plan_premium.json()["can_proceed"] is False

    # Browser /ui/signup works end-to-end (no 500 on FormInfo) and blocks cross-site Origin
    browser_tc = TestClient(app)
    csrf_res = browser_tc.post(
        "/ui/login",
        data={"email": "pilot@lensbazaar.com", "password": "pilot-dev-pass"},
        headers={"Origin": "https://evil.example"},
        follow_redirects=False,
    )
    assert csrf_res.status_code == 403

    ui_signup_res = browser_tc.post(
        "/ui/signup",
        data={
            "email": "storec@example.com",
            "phone": "+919999000003",
            "password": "storec-password",
            "full_name": "Store C",
            "accept_policies": "true",
        },
        follow_redirects=False,
    )
    assert ui_signup_res.status_code == 303
    assert ui_signup_res.headers["location"].startswith("/?msg=Account+created")

    # Repeated failed logins are throttled with 429
    brute_tc = TestClient(app)
    for _ in range(10):
        r_fail = brute_tc.post("/api/auth/login", data={"email": "storec@example.com", "password": "wrong-password"})
        assert r_fail.status_code == 401
    r_throttled = brute_tc.post("/api/auth/login", data={"email": "storec@example.com", "password": "wrong-password"})
    assert r_throttled.status_code == 429

    # Admin can access /admin and inspect User A's job/file for moderation
    admin_tc = TestClient(app)
    assert admin_tc.post("/api/auth/login", data={"email": "admin@ecomr.com", "password": "admin-dev-pass"}).status_code == 200
    assert admin_tc.get("/admin").status_code == 200
    assert admin_tc.get(out_a).status_code == 200
    assert admin_tc.get(f"/api/studio/jobs/{job_a_id}").status_code == 200

    # Logout revokes session
    assert user_b.post("/api/auth/logout").status_code == 200
    assert user_b.get("/api/auth/me").status_code == 401
