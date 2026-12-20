"""Ecomr Phase 2 FastAPI app: AI Studio, Credit Ledger, Assistant Confirmation, Admin Panel, and Compliance."""

from __future__ import annotations

import html
import json
import os
import shutil
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastapi import FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from sqlalchemy.orm import Session

from ai_studio_stage1.config import DEFAULT_INPUT_DIR, DEFAULT_STUDIO_PROMPT
from ai_studio_stage1.cost_log import usd_to_inr_and_paise

from .auth import (
    can_access_drive_path,
    check_login_rate_limit,
    clear_session_cookie,
    create_session,
    get_current_user,
    hash_password,
    record_failed_login,
    require_admin,
    require_same_origin,
    require_user,
    revoke_session,
    set_session_cookie,
    verify_password,
)
from .db import Base, create_db_engine, ensure_schema_upgrades, get_storage_dir, make_session_factory
from .ledger import (
    LedgerError,
    get_credit_balance,
    get_monthly_spend_inr,
    get_plan_cap_inr,
    grant_trial_credits,
    release_reserved_credits,
    reserve_credits,
    topup_test_credits,
)
from .models import (
    AIJob,
    AIModel,
    AbuseReport,
    AuditLog,
    CreditLedgerEntry,
    PolicyAcceptance,
    SavedPrompt,
    StudioSetting,
    User,
)
from .moderation import moderate_job_request
from .seed import get_setting, get_setting_decimal, get_setting_int, seed_defaults
from .selfie_cleanup import purge_expired_selfies
from .worker import enqueue_ai_job

MAX_UPLOAD_BYTES = 20 * 1024 * 1024  # 20 MB cap per upload
UPLOAD_CHUNK_BYTES = 64 * 1024

DECIMAL_SETTING_KEYS = {
    "usd_inr_rate",
    "margin_floor_multiplier",
    "daily_trial_budget_inr",
    "plan_free_cap_inr",
    "plan_plus_cap_inr",
    "plan_business_cap_inr",
}
INT_SETTING_KEYS = {
    "trial_credits",
    "assistant_spend_cap_credits",
}

EDITABLE_SETTING_KEYS = (
    "usd_inr_rate",
    "margin_floor_multiplier",
    "trial_credits",
    "daily_trial_budget_inr",
    "assistant_spend_cap_credits",
    "plan_free_cap_inr",
    "plan_plus_cap_inr",
    "plan_business_cap_inr",
    "grievance_officer_name",
    "grievance_officer_email",
)


def create_app(
    *,
    database_url: str | None = None,
    storage_dir: Path | None = None,
) -> FastAPI:
    engine = create_db_engine(database_url)
    Base.metadata.create_all(bind=engine)
    ensure_schema_upgrades(engine)
    session_factory = make_session_factory(engine)
    drive_root = (storage_dir or get_storage_dir()).resolve()
    drive_root.mkdir(parents=True, exist_ok=True)

    with session_factory() as db:
        seed_defaults(db)
        purge_expired_selfies(db, storage_dir=drive_root)

    app = FastAPI(title="Ecomr — Phase 2 AI Studio & Compliance")
    app.state.session_factory = session_factory
    app.state.storage_dir = drive_root

    def _sample_skus() -> list[str]:
        if not DEFAULT_INPUT_DIR.exists():
            return []
        return sorted(p.name for p in DEFAULT_INPUT_DIR.iterdir() if p.is_file() and p.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp"})

    # ---------- Auth & Session APIs ----------

    @app.post("/api/auth/signup")
    def api_signup(
        request: Request,
        email: str = Form(...),
        phone: str = Form(...),
        password: str = Form(...),
        full_name: str = Form(default=""),
        device_id: str = Form(default=""),
        accept_policies: bool = Form(default=False),
    ) -> JSONResponse:
        clean_email = email.strip().lower()
        clean_phone = phone.strip()
        if not clean_email or "@" not in clean_email:
            raise HTTPException(status_code=400, detail="Valid email is required")
        if clean_email == "admin@ecomr.com":
            raise HTTPException(status_code=409, detail="Email is reserved")
        if not clean_phone:
            raise HTTPException(status_code=400, detail="Phone number is required")
        if not accept_policies:
            raise HTTPException(
                status_code=400,
                detail="You must accept the Terms, Privacy Policy, Acceptable Use Policy, and DPA to create an account",
            )
        try:
            pw_hash = hash_password(password)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        with session_factory() as db:
            if db.query(User).filter_by(email=clean_email).first() is not None:
                raise HTTPException(status_code=409, detail="Email already registered")
            if db.query(User).filter_by(phone=clean_phone).first() is not None:
                raise HTTPException(status_code=409, detail="Phone number already registered")
            user = User(
                email=clean_email,
                phone=clean_phone,
                device_id=device_id.strip(),
                full_name=full_name.strip() or clean_email.split("@")[0],
                role="user",
                password_hash=pw_hash,
                plan_tier="free",
                trial_granted=False,
            )
            db.add(user)
            db.flush()
            ip_addr = request.client.host if request.client else ""
            for doc_type in ("terms", "privacy", "aup", "dpa"):
                db.add(PolicyAcceptance(user_id=user.id, doc_type=doc_type, version="2026-12-v1", ip_address=ip_addr))
            db.add(AuditLog(actor=user.email, action="user_signup", detail=f"role=user plan={user.plan_tier}"))
            db.commit()
            token = create_session(db, user)
            resp = JSONResponse(
                {
                    "status": "ok",
                    "user": {
                        "id": user.id,
                        "email": user.email,
                        "full_name": user.full_name,
                        "role": user.role,
                        "plan_tier": user.plan_tier,
                    },
                    "session_token": token,
                },
                status_code=201,
            )
            set_session_cookie(resp, token, request)
            return resp

    @app.post("/api/auth/login")
    def api_login(
        request: Request,
        email: str = Form(...),
        password: str = Form(...),
    ) -> JSONResponse:
        clean_email = email.strip().lower()
        client_ip = request.client.host if request.client else ""
        with session_factory() as db:
            check_login_rate_limit(db, clean_email, client_ip)
            user = db.query(User).filter_by(email=clean_email).first()
            if user is None or not verify_password(password, user.password_hash):
                record_failed_login(db, clean_email, client_ip)
                raise HTTPException(status_code=401, detail="Invalid email or password")
            token = create_session(db, user)
            db.add(AuditLog(actor=user.email, action="user_login", detail=f"role={user.role}"))
            db.commit()
            resp = JSONResponse(
                {
                    "status": "ok",
                    "user": {
                        "id": user.id,
                        "email": user.email,
                        "full_name": user.full_name,
                        "role": user.role,
                        "plan_tier": user.plan_tier,
                    },
                    "session_token": token,
                }
            )
            set_session_cookie(resp, token, request)
            return resp

    @app.post("/api/auth/logout")
    def api_logout(request: Request) -> JSONResponse:
        with session_factory() as db:
            revoke_session(db, request)
        resp = JSONResponse({"status": "ok"})
        clear_session_cookie(resp)
        return resp

    @app.get("/api/auth/me")
    def api_me(request: Request) -> dict[str, Any]:
        with session_factory() as db:
            user = require_user(db, request)
            return {
                "id": user.id,
                "email": user.email,
                "full_name": user.full_name,
                "role": user.role,
                "plan_tier": user.plan_tier,
            }

    @app.post("/ui/login")
    def ui_login(
        request: Request,
        email: str = Form(...),
        password: str = Form(...),
    ) -> Response:
        require_same_origin(request)
        clean_email = email.strip().lower()
        client_ip = request.client.host if request.client else ""
        with session_factory() as db:
            try:
                check_login_rate_limit(db, clean_email, client_ip)
            except HTTPException as exc:
                return RedirectResponse(url=f"/login?err={quote(str(exc.detail))}", status_code=303)
            user = db.query(User).filter_by(email=clean_email).first()
            if user is None or not verify_password(password, user.password_hash):
                record_failed_login(db, clean_email, client_ip)
                return RedirectResponse(url="/login?err=Invalid+email+or+password", status_code=303)
            token = create_session(db, user)
            db.add(AuditLog(actor=user.email, action="user_login", detail=f"role={user.role}"))
            db.commit()
            dest = "/admin" if user.role == "admin" else "/"
            resp = RedirectResponse(url=dest, status_code=303)
            set_session_cookie(resp, token, request)
            return resp

    @app.post("/ui/signup")
    def ui_signup(
        request: Request,
        email: str = Form(...),
        phone: str = Form(...),
        password: str = Form(...),
        full_name: str = Form(default=""),
        accept_policies: bool = Form(default=False),
    ) -> Response:
        require_same_origin(request)
        try:
            api_resp = api_signup(
                request=request,
                email=email,
                phone=phone,
                password=password,
                full_name=full_name,
                device_id="",
                accept_policies=accept_policies,
            )
        except HTTPException as exc:
            return RedirectResponse(url=f"/login?err={quote(str(exc.detail))}", status_code=303)
        payload = json.loads(api_resp.body.decode("utf-8"))
        resp = RedirectResponse(url="/?msg=Account+created", status_code=303)
        set_session_cookie(resp, payload["session_token"], request)
        return resp

    @app.post("/ui/logout")
    def ui_logout(request: Request) -> RedirectResponse:
        require_same_origin(request)
        with session_factory() as db:
            revoke_session(db, request)
        resp = RedirectResponse(url="/login?msg=Signed+out", status_code=303)
        clear_session_cookie(resp)
        return resp

    @app.get("/health")
    def health() -> dict[str, Any]:
        with session_factory() as db:
            return {
                "status": "ok",
                "models": db.query(AIModel).count(),
                "jobs": db.query(AIJob).count(),
            }

    @app.get("/drive/{rel_path:path}")
    def serve_drive_file(rel_path: str, request: Request) -> FileResponse:
        target = (drive_root / rel_path).resolve()
        try:
            canonical_rel = target.relative_to(drive_root).as_posix()
        except ValueError as exc:
            raise HTTPException(status_code=403, detail="Invalid drive path") from exc
        with session_factory() as db:
            user = require_user(db, request)
            if not can_access_drive_path(user, canonical_rel):
                raise HTTPException(status_code=403, detail="Access denied")
            purge_expired_selfies(db, storage_dir=drive_root)
        if not target.is_file():
            raise HTTPException(status_code=404, detail="File not found")
        return FileResponse(target)

    # ---------- Credit & Trial APIs ----------

    @app.post("/api/studio/trial")
    def api_claim_trial(request: Request) -> dict[str, Any]:
        with session_factory() as db:
            user = require_user(db, request)
            try:
                entry = grant_trial_credits(db, user)
            except LedgerError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            return {
                "status": "ok",
                "credits_added": entry.credits_delta,
                "balance": get_credit_balance(db, user.id),
            }

    @app.post("/api/studio/topup-test")
    def api_topup_test(
        request: Request,
        pack_id: str = Form(default="pack_starter"),
    ) -> dict[str, Any]:
        if os.environ.get("WAVESPEED_API_KEY", "").strip() and os.environ.get("ECOMR_ALLOW_TEST_TOPUPS", "").lower() != "true":
            raise HTTPException(
                status_code=403,
                detail="Test credit top-ups are disabled when WAVESPEED_API_KEY is configured (set ECOMR_ALLOW_TEST_TOPUPS=true to override).",
            )
        with session_factory() as db:
            user = require_user(db, request)
            packs = json.loads(get_setting(db, "credit_packs_json"))
            chosen = next((p for p in packs if p["id"] == pack_id), None)
            if chosen is None:
                raise HTTPException(status_code=404, detail=f"Unknown pack_id '{pack_id}'")
            entry = topup_test_credits(
                db,
                user,
                credits=int(chosen["credits"]),
                amount_inr=Decimal(str(chosen["price_inr"])),
                pack_label=str(chosen["label"]),
            )
            return {
                "status": "ok",
                "pack_id": pack_id,
                "credits_added": entry.credits_delta,
                "balance": get_credit_balance(db, user.id),
            }

    @app.post("/ui/topup-test")
    def ui_topup_test(request: Request, pack_id: str = Form(default="pack_starter")) -> RedirectResponse:
        try:
            api_topup_test(request=request, pack_id=pack_id)
            return RedirectResponse(url="/?msg=Test+payment+credits+added", status_code=303)
        except HTTPException as exc:
            if exc.status_code == 401:
                return RedirectResponse(url="/login", status_code=303)
            return RedirectResponse(url=f"/?err={quote(str(exc.detail))}", status_code=303)

    @app.post("/ui/trial")
    def ui_claim_trial(request: Request) -> RedirectResponse:
        try:
            api_claim_trial(request)
            return RedirectResponse(url="/?msg=Trial+credits+granted", status_code=303)
        except HTTPException as exc:
            if exc.status_code == 401:
                return RedirectResponse(url="/login", status_code=303)
            return RedirectResponse(url=f"/?err={quote(str(exc.detail))}", status_code=303)

    # ---------- AI Studio Job Submission ----------

    @app.post("/api/studio/jobs")
    async def api_create_job(
        request: Request,
        model_slug: str = Form(...),
        prompt: str = Form(...),
        sample_sku: str = Form(default=""),
        rights_confirmed: bool = Form(default=False),
        is_selfie: bool = Form(default=False),
        selfie_consent: bool = Form(default=False),
        simulate_failure: bool = Form(default=False),
        upload: UploadFile | None = File(default=None),
    ) -> dict[str, Any]:
        verdict = moderate_job_request(
            prompt=prompt,
            rights_confirmed=rights_confirmed,
            is_selfie=is_selfie,
            selfie_consent=selfie_consent,
        )
        if not verdict.allowed:
            raise HTTPException(status_code=400, detail=verdict.reason)

        with session_factory() as db:
            user = require_user(db, request)
            model = db.get(AIModel, model_slug)
            if model is None or not model.active:
                raise HTTPException(status_code=404, detail=f"Model '{model_slug}' not found")
            if not model.commercial_use_allowed:
                raise HTTPException(status_code=400, detail="Model licence does not allow commercial use")
            if user.plan_tier == "free" and not model.is_trial_allowed:
                raise HTTPException(status_code=400, detail="Free/trial tier can only use the cheapest model")

            usd_inr_rate = get_setting_decimal(db, "usd_inr_rate")
            est_inr, _ = usd_to_inr_and_paise(Decimal(str(model.unit_price_usd)), usd_inr_rate)

            now = datetime.now(timezone.utc)
            job = AIJob(
                user_id=user.id,
                model_slug=model.slug,
                prompt=prompt.strip(),
                status="queued",
                credits_reserved=model.credits_per_unit,
                rights_confirmed=rights_confirmed,
                is_selfie=is_selfie,
                selfie_consent=selfie_consent,
                selfie_expires_at=(now + timedelta(hours=24)) if is_selfie else None,
                simulate_failure=simulate_failure,
            )
            db.add(job)
            db.flush()

            input_rel = f"users/{user.id}/jobs/{job.id}/input.jpg"
            input_full = drive_root / input_rel
            input_full.parent.mkdir(parents=True, exist_ok=True)

            if upload is not None and upload.filename:
                total = 0
                with input_full.open("wb") as fh:
                    while True:
                        chunk = await upload.read(UPLOAD_CHUNK_BYTES)
                        if not chunk:
                            break
                        total += len(chunk)
                        if total > MAX_UPLOAD_BYTES:
                            fh.close()
                            input_full.unlink(missing_ok=True)
                            db.rollback()
                            raise HTTPException(
                                status_code=413,
                                detail=f"Uploaded file exceeds maximum size of {MAX_UPLOAD_BYTES // (1024 * 1024)} MB",
                            )
                        fh.write(chunk)
                if total == 0:
                    input_full.unlink(missing_ok=True)
                    db.rollback()
                    raise HTTPException(status_code=400, detail="Uploaded file is empty")
            elif sample_sku:
                src = (DEFAULT_INPUT_DIR / Path(sample_sku).name).resolve()
                if not src.is_file() or src.parent != DEFAULT_INPUT_DIR.resolve():
                    db.rollback()
                    raise HTTPException(status_code=404, detail="Sample SKU image not found")
                shutil.copy2(src, input_full)
            else:
                db.rollback()
                raise HTTPException(status_code=400, detail="Provide either an uploaded image or a sample_sku")

            job.input_path = input_rel
            db.commit()

            try:
                reserve_credits(
                    db,
                    user,
                    job_id=job.id,
                    credits=model.credits_per_unit,
                    estimated_cost_inr=est_inr,
                )
            except LedgerError as exc:
                job.status = "blocked"
                job.error = str(exc)
                db.commit()
                raise HTTPException(status_code=402, detail=str(exc)) from exc

            dispatch_mode = enqueue_ai_job(job.id, session_factory=session_factory, storage_dir=drive_root)
            db.expire_all()
            refreshed = db.get(AIJob, job.id)
            assert refreshed is not None
            return {
                "job_id": refreshed.id,
                "status": refreshed.status,
                "dispatch_mode": dispatch_mode,
                "credits_reserved": refreshed.credits_reserved,
                "cost_inr": f"{refreshed.cost_inr:.2f}",
                "cost_paise": refreshed.cost_paise,
                "balance": get_credit_balance(db, user.id),
                "output_url": f"/drive/{quote(refreshed.output_path, safe='/')}" if refreshed.output_path else "",
                "error": refreshed.error,
            }

    @app.post("/ui/jobs")
    async def ui_create_job(
        request: Request,
        model_slug: str = Form(...),
        prompt: str = Form(...),
        sample_sku: str = Form(default=""),
        rights_confirmed: bool = Form(default=False),
        is_selfie: bool = Form(default=False),
        selfie_consent: bool = Form(default=False),
        simulate_failure: bool = Form(default=False),
        upload: UploadFile | None = File(default=None),
    ) -> RedirectResponse:
        try:
            res = await api_create_job(
                request=request,
                model_slug=model_slug,
                prompt=prompt,
                sample_sku=sample_sku,
                rights_confirmed=rights_confirmed,
                is_selfie=is_selfie,
                selfie_consent=selfie_consent,
                simulate_failure=simulate_failure,
                upload=upload,
            )
            if res["status"] == "failed":
                note = f"Job #{res['job_id']} failed as simulated — {res['credits_reserved']} credits refunded"
                return RedirectResponse(url=f"/?msg={quote(note)}", status_code=303)
            note = f"Job #{res['job_id']} {res['status']} (balance: {res['balance']} credits)"
            return RedirectResponse(url=f"/?msg={quote(note)}", status_code=303)
        except HTTPException as exc:
            if exc.status_code == 401:
                return RedirectResponse(url="/login", status_code=303)
            return RedirectResponse(url=f"/?err={quote(str(exc.detail))}", status_code=303)

    @app.get("/api/studio/jobs/{job_id}")
    def api_get_job(job_id: int, request: Request) -> dict[str, Any]:
        with session_factory() as db:
            user = require_user(db, request)
            job = db.get(AIJob, job_id)
            if job is None:
                raise HTTPException(status_code=404, detail="Job not found")
            if job.user_id != user.id and user.role != "admin":
                raise HTTPException(status_code=403, detail="Access denied")
            return {
                "job_id": job.id,
                "status": job.status,
                "model_slug": job.model_slug,
                "cost_usd": f"{job.cost_usd:.6f}",
                "cost_inr": f"{job.cost_inr:.2f}",
                "cost_paise": job.cost_paise,
                "is_selfie": job.is_selfie,
                "selfie_purged_at": job.selfie_purged_at.isoformat() if job.selfie_purged_at else None,
                "output_url": f"/drive/{quote(job.output_path, safe='/')}" if job.output_path else "",
                "error": job.error,
            }

    # ---------- Assistant Spend-Confirmation Action ----------

    @app.post("/api/assistant/plan")
    def api_assistant_plan(
        request: Request,
        model_slug: str = Form(default="flux-kontext-dev"),
        item_count: int = Form(default=10),
    ) -> dict[str, Any]:
        if item_count < 1 or item_count > 500:
            raise HTTPException(status_code=400, detail="item_count must be between 1 and 500")
        with session_factory() as db:
            user = require_user(db, request)
            model = db.get(AIModel, model_slug)
            if model is None:
                raise HTTPException(status_code=404, detail="Unknown model")
            credits_needed = model.credits_per_unit * item_count
            cap = get_setting_int(db, "assistant_spend_cap_credits")
            balance = get_credit_balance(db, user.id)
            within_cap = credits_needed <= cap
            plan_allowed = not (user.plan_tier == "free" and not model.is_trial_allowed)
            if not plan_allowed:
                prompt_msg = f"Blocked: {model.display_name} is not available on the Free / Trial plan. Upgrade to Plus or Business."
            elif not within_cap:
                prompt_msg = f"Blocked: {credits_needed} credits exceeds admin assistant cap of {cap} credits per request."
            else:
                prompt_msg = f"This will use {credits_needed} credits for {item_count} images on {model.display_name}. Go ahead?"
            return {
                "model_slug": model_slug,
                "item_count": item_count,
                "credits_needed": credits_needed,
                "assistant_spend_cap_credits": cap,
                "balance": balance,
                "within_cap": within_cap,
                "plan_allowed": plan_allowed,
                "can_proceed": plan_allowed and within_cap and balance >= credits_needed,
                "confirmation_prompt": prompt_msg,
            }

    # ---------- Compliance APIs ----------

    @app.post("/api/compliance/accept-policy")
    def api_accept_policy(
        request: Request,
        doc_type: str = Form(...),
        version: str = Form(default="2026-12-v1"),
    ) -> dict[str, Any]:
        if doc_type not in {"terms", "privacy", "aup", "dpa"}:
            raise HTTPException(status_code=400, detail="doc_type must be terms, privacy, aup, or dpa")
        with session_factory() as db:
            user = require_user(db, request)
            rec = PolicyAcceptance(
                user_id=user.id,
                doc_type=doc_type,
                version=version,
                ip_address=request.client.host if request.client else "",
            )
            db.add(rec)
            db.commit()
            return {"status": "recorded", "id": rec.id, "doc_type": doc_type, "version": version}

    @app.post("/api/compliance/abuse-report")
    def api_abuse_report(
        reporter_email: str = Form(...),
        target_type: str = Form(default="ai_output"),
        target_id: str = Form(...),
        reason: str = Form(...),
    ) -> dict[str, Any]:
        with session_factory() as db:
            hours = get_setting_int(db, "takedown_deadline_hours")
            deadline = datetime.now(timezone.utc) + timedelta(hours=hours)
            report = AbuseReport(
                reporter_email=reporter_email.strip(),
                target_type=target_type.strip(),
                target_id=target_id.strip(),
                reason=reason.strip(),
                status="open",
                deadline_at=deadline,
            )
            db.add(report)
            db.add(AuditLog(actor=reporter_email.strip(), action="abuse_report", detail=f"{target_type}:{target_id}"))
            db.commit()
            return {"status": "open", "report_id": report.id, "deadline_at": deadline.isoformat()}

    @app.post("/ui/abuse-report")
    def ui_abuse_report(
        request: Request,
        target_type: str = Form(default="ai_output"),
        target_id: str = Form(...),
        reason: str = Form(...),
    ) -> RedirectResponse:
        with session_factory() as db:
            user = get_current_user(db, request)
            if user is None:
                return RedirectResponse(url="/login", status_code=303)
            reporter_email = user.email
        res = api_abuse_report(reporter_email=reporter_email, target_type=target_type, target_id=target_id, reason=reason)
        note = f"Abuse report #{res['report_id']} logged in takedown queue"
        return RedirectResponse(url=f"/?msg={quote(note)}", status_code=303)

    @app.post("/api/compliance/delete-request")
    def api_delete_request(
        request: Request,
        reason: str = Form(default="DPDP user deletion request"),
    ) -> dict[str, Any]:
        with session_factory() as db:
            user = require_user(db, request)
            db.add(AuditLog(actor=user.email, action="dpdp_deletion_request", detail=reason[:300]))
            db.commit()
            return {"status": "queued", "user": user.email}

    # ---------- Admin APIs (RBAC-Protected) ----------

    @app.post("/api/admin/settings")
    def api_update_settings(
        request: Request,
        key: str = Form(...),
        value: str = Form(...),
    ) -> dict[str, Any]:
        with session_factory() as db:
            admin = require_admin(db, request)
            if key not in EDITABLE_SETTING_KEYS:
                raise HTTPException(status_code=400, detail=f"Setting '{key}' is not editable")
            clean_value = value.strip()
            if not clean_value:
                raise HTTPException(status_code=400, detail=f"Setting '{key}' cannot be empty")
            if key in DECIMAL_SETTING_KEYS:
                try:
                    parsed_dec = Decimal(clean_value)
                except InvalidOperation as exc:
                    raise HTTPException(status_code=400, detail=f"Setting '{key}' must be a valid decimal number") from exc
                if not parsed_dec.is_finite() or parsed_dec <= 0:
                    raise HTTPException(status_code=400, detail=f"Setting '{key}' must be a positive number")
                clean_value = str(parsed_dec)
            elif key in INT_SETTING_KEYS:
                try:
                    parsed_int = int(clean_value)
                except ValueError as exc:
                    raise HTTPException(status_code=400, detail=f"Setting '{key}' must be a whole integer") from exc
                if parsed_int < 0:
                    raise HTTPException(status_code=400, detail=f"Setting '{key}' cannot be negative")
                clean_value = str(parsed_int)
            row = db.get(StudioSetting, key)
            if row is None:
                db.add(StudioSetting(key=key, value=clean_value))
            else:
                row.value = clean_value
                row.updated_at = datetime.now(timezone.utc)
            db.add(AuditLog(actor=admin.email, action="setting_update", detail=f"{key}={clean_value}"))
            db.commit()
            return {"status": "ok", "key": key, "value": clean_value}

    @app.post("/ui/admin/settings")
    def ui_update_settings(request: Request, key: str = Form(...), value: str = Form(...)) -> RedirectResponse:
        try:
            api_update_settings(request=request, key=key, value=value)
            return RedirectResponse(url="/admin?msg=Setting+updated", status_code=303)
        except HTTPException as exc:
            if exc.status_code == 401:
                return RedirectResponse(url="/login", status_code=303)
            if exc.status_code == 403:
                raise
            return RedirectResponse(url=f"/admin?err={quote(str(exc.detail))}", status_code=303)

    @app.post("/api/admin/abuse-reports/{report_id}")
    def api_resolve_abuse_report(report_id: int, request: Request, status: str = Form(...)) -> dict[str, Any]:
        with session_factory() as db:
            admin = require_admin(db, request)
            if status not in {"under_review", "taken_down", "dismissed"}:
                raise HTTPException(status_code=400, detail="Invalid status")
            report = db.get(AbuseReport, report_id)
            if report is None:
                raise HTTPException(status_code=404, detail="Report not found")
            report.status = status
            unpublished_job_id: int | None = None
            if status == "taken_down" and report.target_type == "ai_output":
                raw_target = report.target_id.strip()
                job: AIJob | None = None
                digits = (
                    raw_target.lower()
                    .removeprefix("job:")
                    .removeprefix("job-")
                    .removeprefix("job#")
                    .removeprefix("#")
                )
                if digits.isdigit():
                    job = db.get(AIJob, int(digits))
                if job is None and raw_target:
                    clean_rel = raw_target.removeprefix("/drive/").lstrip("/")
                    job = db.query(AIJob).filter(AIJob.output_path == clean_rel).first()
                if job is not None:
                    if job.output_path:
                        out_file = (drive_root / job.output_path).resolve()
                        try:
                            out_file.relative_to(drive_root)
                            if out_file.is_file():
                                out_file.unlink()
                        except ValueError:
                            pass
                    job.output_path = ""
                    job.status = "taken_down"
                    unpublished_job_id = job.id
            db.add(
                AuditLog(
                    actor=admin.email,
                    action="abuse_triage",
                    detail=f"report #{report_id} -> {status}"
                    + (f" (unpublished job #{unpublished_job_id})" if unpublished_job_id else ""),
                )
            )
            db.commit()
            return {"status": report.status, "report_id": report.id, "unpublished_job_id": unpublished_job_id}

    @app.post("/ui/admin/abuse-reports/{report_id}")
    def ui_resolve_abuse_report(report_id: int, request: Request, status: str = Form(...)) -> RedirectResponse:
        try:
            api_resolve_abuse_report(report_id=report_id, request=request, status=status)
            return RedirectResponse(url="/admin?msg=Takedown+queue+updated", status_code=303)
        except HTTPException as exc:
            if exc.status_code == 401:
                return RedirectResponse(url="/login", status_code=303)
            raise

    @app.post("/api/admin/purge-selfies")
    def api_purge_selfies(request: Request) -> dict[str, Any]:
        with session_factory() as db:
            require_admin(db, request)
            purged = purge_expired_selfies(db, storage_dir=drive_root)
            return {"status": "ok", "purged_count": purged}

    @app.post("/ui/admin/purge-selfies")
    def ui_purge_selfies(request: Request) -> RedirectResponse:
        try:
            res = api_purge_selfies(request=request)
            return RedirectResponse(url=f"/admin?msg=Purged+{res['purged_count']}+expired+selfie+jobs", status_code=303)
        except HTTPException as exc:
            if exc.status_code == 401:
                return RedirectResponse(url="/login", status_code=303)
            raise

    # ---------- HTML Views ----------

    @app.get("/login", response_class=HTMLResponse)
    def login_page(msg: str = "", err: str = "") -> HTMLResponse:
        banner = ""
        if msg:
            banner = f"<div class='banner ok'>{html.escape(msg)}</div>"
        elif err:
            banner = f"<div class='banner err'>{html.escape(err)}</div>"
        page = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
  <title>Sign In — Ecomr AI Studio</title>
  <style>
    body {{ margin:0; font-family:system-ui,-apple-system,sans-serif; background:#f8fafc; color:#0f172a; }}
    header {{ background:#0f172a; color:#fff; padding:14px 24px; }}
    main {{ max-width:880px; margin:32px auto; padding:0 20px; }}
    .grid {{ display:grid; grid-template-columns:1fr 1fr; gap:18px; }}
    @media (max-width:760px) {{ .grid {{ grid-template-columns:1fr; }} }}
    .card {{ background:#fff; border:1px solid #e2e8f0; border-radius:10px; padding:18px; }}
    .banner {{ padding:10px 14px; border-radius:8px; margin-bottom:14px; font-size:13px; }}
    .banner.ok {{ background:#dcfce7; color:#166534; }}
    .banner.err {{ background:#fee2e2; color:#991b1b; }}
    label {{ display:block; font-size:13px; font-weight:600; margin:10px 0 4px; }}
    input {{ width:100%; padding:8px; border:1px solid #cbd5e1; border-radius:6px; font:inherit; font-size:13px; box-sizing:border-box; }}
    .btn {{ margin-top:12px; padding:8px 14px; border-radius:6px; border:1px solid #2563eb; background:#2563eb; color:#fff; font:inherit; font-size:13px; cursor:pointer; }}
    .muted {{ color:#64748b; font-size:12px; }}
  </style>
</head>
<body>
  <header><strong>Ecomr AI Studio — Sign In</strong></header>
  <main>
    {banner}
    <div class="grid">
      <div class="card">
        <h2 style="margin:0 0 8px;font-size:16px">Sign In</h2>
        <form method="post" action="/ui/login">
          <label>Email</label>
          <input type="email" name="email" placeholder="you@store.com" required>
          <label>Password</label>
          <input type="password" name="password" required>
          <button class="btn" type="submit">Sign In</button>
        </form>
      </div>
      <div class="card">
        <h2 style="margin:0 0 8px;font-size:16px">Create Store Account</h2>
        <form method="post" action="/ui/signup">
          <label>Store / Full Name</label>
          <input type="text" name="full_name" placeholder="My Store" required>
          <label>Email</label>
          <input type="email" name="email" placeholder="owner@store.com" required>
          <label>Phone (OTP / trial identity)</label>
          <input type="text" name="phone" placeholder="+919876543210" required>
          <label>Password (min 8 chars)</label>
          <input type="password" name="password" minlength="8" required>
          <label style="display:flex;gap:8px;align-items:flex-start;margin:10px 0 12px;font-weight:normal">
            <input type="checkbox" name="accept_policies" value="true" required style="width:auto;margin-top:3px">
            <span>I accept the Ecomr Terms of Service, Privacy Policy, Acceptable Use Policy, and Data Processing Addendum (v2026-12-v1).</span>
          </label>
          <button class="btn" type="submit">Create Account</button>
        </form>
      </div>
    </div>
  </main>
</body>
</html>"""
        return HTMLResponse(page)

    @app.get("/", response_class=HTMLResponse)
    def studio_home(request: Request, msg: str = "", err: str = "") -> Response:
        with session_factory() as db:
            purge_expired_selfies(db, storage_dir=drive_root)
            user = get_current_user(db, request)
            if user is None:
                return RedirectResponse(url="/login", status_code=303)
            balance = get_credit_balance(db, user.id)
            monthly_inr = get_monthly_spend_inr(db, user.id)
            plan_cap = get_plan_cap_inr(db, user.plan_tier)
            models = db.query(AIModel).filter_by(active=True).all()
            packs = json.loads(get_setting(db, "credit_packs_json"))
            usd_inr = get_setting_decimal(db, "usd_inr_rate")
            grievance_email = get_setting(db, "grievance_officer_email")
            jobs = db.query(AIJob).filter_by(user_id=user.id).order_by(AIJob.id.desc()).limit(20).all()
            ledger = (
                db.query(CreditLedgerEntry)
                .filter_by(user_id=user.id)
                .order_by(CreditLedgerEntry.id.desc())
                .limit(15)
                .all()
            )
            skus = _sample_skus()

        banner = ""
        if msg:
            banner = f"<div class='banner ok'>{html.escape(msg)}</div>"
        elif err:
            banner = f"<div class='banner err'>{html.escape(err)}</div>"

        model_opts = "".join(
            f"<option value='{html.escape(m.slug)}'>{html.escape(m.display_name)} "
            f"({m.credits_per_unit} credits · raw ₹{usd_to_inr_and_paise(Decimal(str(m.unit_price_usd)), usd_inr)[0]:.2f})</option>"
            for m in models
        )
        sku_opts = "<option value=''>-- Upload my own image --</option>" + "".join(
            f"<option value='{html.escape(s)}'>{html.escape(s)}</option>" for s in skus
        )
        pack_btns = "".join(
            f"<form method='post' action='/ui/topup-test' style='display:inline'>"
            f"<input type='hidden' name='pack_id' value='{html.escape(p['id'])}'>"
            f"<button class='btn' type='submit'>+ {p['credits']} cr (₹{p['price_inr']} test)</button></form> "
            for p in packs
        )

        jobs_html = ""
        for j in jobs:
            in_img = (
                f"<img src='/drive/{html.escape(quote(j.input_path, safe='/'))}' alt='input'>"
                if j.input_path
                else "<span class='muted'>Purged (24h DPDP)</span>"
            )
            out_img = (
                f"<img src='/drive/{html.escape(quote(j.output_path, safe='/'))}' alt='output'>"
                if j.output_path
                else f"<span class='muted'>{html.escape(j.error or j.status)}</span>"
            )
            selfie_tag = " · <span class='pill warn'>Selfie (24h auto-delete)</span>" if j.is_selfie else ""
            jobs_html += (
                "<tr>"
                f"<td><strong>#{j.id}</strong><br><span class='muted'>{html.escape(j.model_slug)}</span>{selfie_tag}</td>"
                f"<td><span class='pill {html.escape(j.status)}'>{html.escape(j.status)}</span><br>"
                f"<span class='muted'>₹{j.cost_inr:.2f} ({j.cost_paise}p)</span></td>"
                f"<td>{in_img}</td>"
                f"<td>{out_img}</td>"
                f"<td><form method='post' action='/ui/abuse-report'>"
                f"<input type='hidden' name='target_id' value='job:{j.id}'>"
                f"<input type='text' name='reason' placeholder='Report abuse reason' required style='width:140px'>"
                f"<button class='btn sm' type='submit'>Report</button></form></td>"
                "</tr>"
            )

        ledger_html = "".join(
            f"<tr><td>#{e.id}</td><td>{html.escape(e.entry_type)}</td>"
            f"<td>{'+' if e.credits_delta > 0 else ''}{e.credits_delta}</td>"
            f"<td>₹{e.amount_inr:.2f}</td><td>{html.escape(e.note)}</td></tr>"
            for e in ledger
        )

        admin_link = "<a href='/admin'>Admin AI Studio &amp; Compliance</a>" if user.role == "admin" else ""
        page = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
  <title>Ecomr AI Studio — Phase 2</title>
  <style>
    :root {{ --bg:#f8fafc; --card:#fff; --ink:#0f172a; --muted:#64748b; --line:#e2e8f0; --accent:#2563eb; }}
    * {{ box-sizing:border-box; }}
    body {{ margin:0; font-family:system-ui,-apple-system,sans-serif; background:var(--bg); color:var(--ink); }}
    header {{ background:#0f172a; color:#fff; padding:14px 24px; display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:10px; }}
    header a {{ color:#93c5fd; text-decoration:none; font-size:13px; margin-left:14px; }}
    main {{ max-width:1320px; margin:0 auto; padding:20px 24px 48px; }}
    .grid {{ display:grid; grid-template-columns:1.2fr 1fr; gap:16px; margin-bottom:18px; }}
    @media (max-width:900px) {{ .grid {{ grid-template-columns:1fr; }} }}
    .card {{ background:var(--card); border:1px solid var(--line); border-radius:10px; padding:16px; margin-bottom:16px; overflow-x:auto; }}
    .banner {{ padding:10px 14px; border-radius:8px; margin-bottom:14px; font-size:13px; font-weight:500; }}
    .banner.ok {{ background:#dcfce7; color:#166534; }}
    .banner.err {{ background:#fee2e2; color:#991b1b; }}
    label {{ display:block; font-size:13px; font-weight:600; margin:10px 0 4px; }}
    select, input[type=text], input[type=number], textarea {{ width:100%; padding:8px; border:1px solid var(--line); border-radius:6px; font:inherit; font-size:13px; }}
    .chk {{ display:flex; align-items:center; gap:8px; font-weight:400; margin:8px 0; }}
    .btn {{ font:inherit; font-size:13px; padding:7px 12px; border-radius:6px; border:1px solid var(--line); background:#fff; cursor:pointer; }}
    .btn.primary {{ background:var(--accent); color:#fff; border-color:var(--accent); }}
    .btn.sm {{ padding:4px 8px; font-size:12px; }}
    table {{ width:100%; border-collapse:collapse; font-size:13px; }}
    th, td {{ text-align:left; padding:8px; border-bottom:1px solid var(--line); vertical-align:top; }}
    th {{ background:#f1f5f9; }}
    td img {{ width:110px; height:110px; object-fit:contain; border:1px solid var(--line); border-radius:6px; background:#fff; }}
    .muted {{ color:var(--muted); font-size:12px; }}
    .pill {{ display:inline-block; padding:2px 8px; border-radius:999px; font-size:11px; font-weight:600; background:#e2e8f0; }}
    .pill.completed {{ background:#dcfce7; color:#166534; }}
    .pill.failed {{ background:#fee2e2; color:#991b1b; }}
    .pill.warn {{ background:#fef3c7; color:#92400e; }}
  </style>
</head>
<body>
  <header>
    <div><strong>Ecomr AI Studio — Phase 2</strong> <span class="muted" style="color:#cbd5e1">Credit Ledger · Redis/RQ · IT Rules 2026 &amp; DPDP</span></div>
    <nav><a href="/">Customer Studio</a>{admin_link}<a href="/health">Health JSON</a><form method="post" action="/ui/logout" style="display:inline;margin-left:14px"><button class="btn sm" type="submit">Sign Out ({html.escape(user.email)})</button></form></nav>
  </header>
  <main>
    {banner}
    <div class="card">
      <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:12px">
        <div>
          <strong>Account:</strong> {html.escape(user.full_name)} ({html.escape(user.plan_tier.upper())} plan) ·
          <strong>Balance:</strong> {balance} credits ·
          <strong>Month Spend:</strong> ₹{monthly_inr:.2f} / ₹{plan_cap:.2f} cap
        </div>
        <div>
          <form method="post" action="/ui/trial" style="display:inline"><button class="btn" type="submit">Claim Trial</button></form>
          {pack_btns}
        </div>
      </div>
    </div>

    <div class="grid">
      <div class="card">
        <h2 style="margin:0 0 8px;font-size:16px">Generate Product Photo (AI Studio)</h2>
        <form method="post" action="/ui/jobs" enctype="multipart/form-data">
          <label>Model</label>
          <select name="model_slug">{model_opts}</select>
          <label>LensBazaar Sample SKU (or upload below)</label>
          <select name="sample_sku">{sku_opts}</select>
          <label>Or Upload Image</label>
          <input type="file" name="upload" accept="image/*">
          <label>Prompt</label>
          <textarea name="prompt" rows="3">{html.escape(DEFAULT_STUDIO_PROMPT)}</textarea>
          <label class="chk"><input type="checkbox" name="rights_confirmed" value="true" required> I own or have rights to this uploaded photo (required)</label>
          <label class="chk"><input type="checkbox" name="is_selfie" value="true"> This is a selfie / virtual try-on (auto-deleted in 24h under DPDP)</label>
          <label class="chk"><input type="checkbox" name="selfie_consent" value="true"> Explicit selfie consent given (required if selfie checked)</label>
          <label class="chk"><input type="checkbox" name="simulate_failure" value="true"> Simulate provider failure (verify automatic credit refund)</label>
          <button class="btn primary" type="submit" style="margin-top:8px">Reserve Credits &amp; Run Job</button>
        </form>
      </div>

      <div class="card">
        <h2 style="margin:0 0 8px;font-size:16px">Assistant Action — Spend Confirmation</h2>
        <p class="muted">Per roadmap: the assistant always states credit cost and checks the admin spending cap before running.</p>
        <form id="assistForm" onsubmit="return checkAssist(event)">
          <label>Model</label>
          <select id="aModel">{model_opts}</select>
          <label>Number of products</label>
          <input id="aCount" type="number" min="1" max="500" value="10">
          <button class="btn primary" type="submit" style="margin-top:10px">Ask Assistant to Estimate</button>
        </form>
        <div id="assistOut" style="margin-top:12px;font-size:13px"></div>
        <hr style="border:none;border-top:1px solid var(--line);margin:16px 0">
        <div class="muted"><strong>Grievance Officer:</strong> {html.escape(grievance_email)} · Every output is labelled "AI-generated" (EXIF + badge).</div>
      </div>
    </div>

    <div class="card">
      <h2 style="margin:0 0 10px;font-size:16px">Studio Jobs (Local Drive Storage Only)</h2>
      <table>
        <thead><tr><th>Job / Model</th><th>Status &amp; Cost</th><th>Input</th><th>AI Output</th><th>Report Abuse</th></tr></thead>
        <tbody>{jobs_html or "<tr><td colspan='5' class='muted'>No jobs yet. Top up test credits above and run your first job.</td></tr>"}</tbody>
      </table>
    </div>

    <div class="card">
      <h2 style="margin:0 0 10px;font-size:16px">Credit Ledger (Reserve · Charge · Release)</h2>
      <table>
        <thead><tr><th>ID</th><th>Type</th><th>Credits Δ</th><th>INR</th><th>Note</th></tr></thead>
        <tbody>{ledger_html or "<tr><td colspan='5' class='muted'>No ledger entries yet.</td></tr>"}</tbody>
      </table>
    </div>
  </main>
  <script>
    async function checkAssist(ev) {{
      ev.preventDefault();
      const fd = new FormData();
      fd.append('model_slug', document.getElementById('aModel').value);
      fd.append('item_count', document.getElementById('aCount').value);
      const r = await fetch('/api/assistant/plan', {{ method: 'POST', body: fd }});
      const d = await r.json();
      const box = document.createElement('div');
      box.className = 'banner ' + (d.can_proceed ? 'ok' : 'err');
      box.textContent = `${{d.confirmation_prompt}} (Balance: ${{d.balance}} cr, Cap: ${{d.assistant_spend_cap_credits}} cr)`;
      const out = document.getElementById('assistOut');
      out.replaceChildren(box);
      return false;
    }}
  </script>
</body>
</html>"""
        return HTMLResponse(page)

    @app.get("/admin", response_class=HTMLResponse)
    def admin_panel(request: Request, msg: str = "", err: str = "") -> Response:
        with session_factory() as db:
            user = get_current_user(db, request)
            if user is None:
                return RedirectResponse(url="/login", status_code=303)
            if user.role != "admin":
                raise HTTPException(status_code=403, detail="Administrator access required")
            models = db.query(AIModel).all()
            usd_inr = get_setting_decimal(db, "usd_inr_rate")
            floor_mult = get_setting_decimal(db, "margin_floor_multiplier")
            settings = [(k, get_setting(db, k)) for k in EDITABLE_SETTING_KEYS]
            reports = db.query(AbuseReport).order_by(AbuseReport.id.desc()).limit(25).all()
            audits = db.query(AuditLog).order_by(AuditLog.id.desc()).limit(20).all()

        banner = ""
        if msg:
            banner = f"<div class='banner ok'>{html.escape(msg)}</div>"
        elif err:
            banner = f"<div class='banner err'>{html.escape(err)}</div>"
        model_rows = ""
        for m in models:
            raw_inr, raw_paise = usd_to_inr_and_paise(Decimal(str(m.unit_price_usd)), usd_inr)
            floor_inr = (raw_inr * floor_mult).quantize(Decimal("0.01"))
            model_rows += (
                f"<tr><td><strong>{html.escape(m.display_name)}</strong><br><span class='muted'>{html.escape(m.model_id)}</span></td>"
                f"<td>${m.unit_price_usd:.4f} / ₹{raw_inr:.2f} ({raw_paise}p)</td>"
                f"<td><strong>₹{floor_inr:.2f}</strong> ({floor_mult}x floor)</td>"
                f"<td>{m.credits_per_unit}</td>"
                f"<td>{'Yes' if m.is_trial_allowed else 'No'}</td>"
                f"<td class='muted'>{html.escape(m.licence)}</td></tr>"
            )

        settings_rows = "".join(
            f"<tr><td><code>{html.escape(k)}</code></td>"
            f"<td><form method='post' action='/ui/admin/settings' style='display:flex;gap:6px'>"
            f"<input type='hidden' name='key' value='{html.escape(k)}'>"
            f"<input type='text' name='value' value='{html.escape(v)}'>"
            f"<button class='btn' type='submit'>Save</button></form></td></tr>"
            for k, v in settings
        )

        report_rows = "".join(
            f"<tr><td>#{r.id}</td><td>{html.escape(r.target_type)}:{html.escape(r.target_id)}</td>"
            f"<td>{html.escape(r.reason)}</td><td>{html.escape(r.status)}</td>"
            f"<td>{r.deadline_at.strftime('%Y-%m-%d %H:%M UTC')}</td>"
            f"<td><form method='post' action='/ui/admin/abuse-reports/{r.id}' style='display:inline'>"
            f"<input type='hidden' name='status' value='taken_down'><button class='btn sm'>Take Down</button></form> "
            f"<form method='post' action='/ui/admin/abuse-reports/{r.id}' style='display:inline'>"
            f"<input type='hidden' name='status' value='dismissed'><button class='btn sm'>Dismiss</button></form></td></tr>"
            for r in reports
        )

        audit_rows = "".join(
            f"<tr><td>{a.created_at.strftime('%Y-%m-%d %H:%M:%S')}</td><td>{html.escape(a.actor)}</td>"
            f"<td>{html.escape(a.action)}</td><td>{html.escape(a.detail)}</td></tr>"
            for a in audits
        )

        page = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
  <title>Ecomr Admin — AI Studio &amp; Compliance</title>
  <style>
    body {{ margin:0; font-family:system-ui,-apple-system,sans-serif; background:#f8fafc; color:#0f172a; }}
    header {{ background:#0f172a; color:#fff; padding:14px 24px; display:flex; justify-content:space-between; align-items:center; }}
    header a {{ color:#93c5fd; text-decoration:none; font-size:13px; margin-left:14px; }}
    main {{ max-width:1320px; margin:0 auto; padding:20px 24px 48px; }}
    .card {{ background:#fff; border:1px solid #e2e8f0; border-radius:10px; padding:16px; margin-bottom:16px; overflow-x:auto; }}
    .banner.ok {{ background:#dcfce7; color:#166534; padding:10px 14px; border-radius:8px; margin-bottom:14px; font-size:13px; }}
    .banner.err {{ background:#fee2e2; color:#991b1b; padding:10px 14px; border-radius:8px; margin-bottom:14px; font-size:13px; }}
    table {{ width:100%; border-collapse:collapse; font-size:13px; }}
    th, td {{ text-align:left; padding:8px; border-bottom:1px solid #e2e8f0; }}
    th {{ background:#f1f5f9; }}
    input[type=text] {{ padding:6px 8px; border:1px solid #cbd5e1; border-radius:6px; width:260px; font:inherit; }}
    .btn {{ padding:6px 10px; border-radius:6px; border:1px solid #cbd5e1; background:#fff; cursor:pointer; font:inherit; font-size:12px; }}
    .muted {{ color:#64748b; font-size:12px; }}
  </style>
</head>
<body>
  <header>
    <div><strong>Ecomr Admin — AI Studio &amp; Compliance</strong></div>
    <nav><a href="/">Customer Studio</a><a href="/admin">Admin Panel</a><form method="post" action="/ui/logout" style="display:inline;margin-left:14px"><button class="btn" type="submit">Sign Out ({html.escape(user.email)})</button></form></nav>
  </header>
  <main>
    {banner}
    <div class="card">
      <h2 style="margin:0 0 10px;font-size:16px">Model Catalogue &amp; Management Pricing Floor</h2>
      <table>
        <thead><tr><th>Model</th><th>Raw API Cost</th><th>Margin Floor</th><th>Credits</th><th>Trial Allowed</th><th>Licence</th></tr></thead>
        <tbody>{model_rows}</tbody>
      </table>
    </div>

    <div class="card">
      <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:10px">
        <h2 style="margin:0;font-size:16px">Management Settings &amp; Caps (Config-Driven)</h2>
        <form method="post" action="/ui/admin/purge-selfies"><button class="btn" type="submit">Run 24h Selfie Purge Now</button></form>
      </div>
      <table><thead><tr><th>Setting Key</th><th>Value</th></tr></thead><tbody>{settings_rows}</tbody></table>
    </div>

    <div class="card">
      <h2 style="margin:0 0 10px;font-size:16px">IT Rules Abuse &amp; Takedown Queue</h2>
      <table>
        <thead><tr><th>ID</th><th>Target</th><th>Reason</th><th>Status</th><th>Deadline</th><th>Action</th></tr></thead>
        <tbody>{report_rows or "<tr><td colspan='6' class='muted'>No abuse reports open.</td></tr>"}</tbody>
      </table>
    </div>

    <div class="card">
      <h2 style="margin:0 0 10px;font-size:16px">Recent Audit Log (CERT-In / DPDP)</h2>
      <table><thead><tr><th>UTC Time</th><th>Actor</th><th>Action</th><th>Detail</th></tr></thead><tbody>{audit_rows}</tbody></table>
    </div>
  </main>
</body>
</html>"""
        return HTMLResponse(page)

    return app


app = create_app()
