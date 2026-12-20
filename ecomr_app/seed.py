"""Seed initial AI models (from Stage 1 models.json), settings, prompts, and demo user."""

from __future__ import annotations

import json
import os
from decimal import Decimal
from sqlalchemy.orm import Session

from ai_studio_stage1.config import DEFAULT_STUDIO_PROMPT, load_models

from .auth import hash_password, verify_password
from .models import AIModel, PolicyAcceptance, SavedPrompt, StudioSetting, User, UserSession

DEFAULT_DEMO_PASSWORD = "pilot-dev-pass"
DEFAULT_ADMIN_PASSWORD = "admin-dev-pass"

DEFAULT_SETTINGS: dict[str, str] = {
    "usd_inr_rate": "85.00",
    "margin_floor_multiplier": "2.00",
    "trial_credits": "30",
    "daily_trial_budget_inr": "500.00",
    "assistant_spend_cap_credits": "200",
    "plan_free_cap_inr": "100.00",
    "plan_plus_cap_inr": "1500.00",
    "plan_business_cap_inr": "10000.00",
    "grievance_officer_name": "Grievance Officer (KET / Ecomr)",
    "grievance_officer_email": "grievance@ecomr.com",
    "takedown_deadline_hours": "36",
    "credit_packs_json": json.dumps(
        [
            {"id": "pack_starter", "label": "Starter Pack (Proposal)", "price_inr": 999, "credits": 250},
            {"id": "pack_growth", "label": "Growth Pack (Proposal)", "price_inr": 4999, "credits": 1400},
            {"id": "pack_scale", "label": "Scale Pack (Proposal)", "price_inr": 19999, "credits": 6000},
        ]
    ),
}

MODEL_CREDITS = {
    "flux-kontext-dev": 10,
    "qwen-image-2.1-edit": 12,
    "flux-kontext-max": 30,
}


def seed_defaults(db: Session) -> None:
    _, catalogue = load_models()
    cheapest_slug = min(catalogue.values(), key=lambda m: m.unit_price_usd).slug

    for slug, spec in catalogue.items():
        if db.get(AIModel, slug) is None:
            db.add(
                AIModel(
                    slug=slug,
                    provider=spec.provider,
                    model_id=spec.model_id,
                    display_name=spec.display_name,
                    docs_url=spec.docs_url,
                    unit_price_usd=spec.unit_price_usd,
                    credits_per_unit=MODEL_CREDITS.get(slug, 10),
                    licence=spec.licence,
                    commercial_use_allowed=spec.commercial_use_allowed,
                    is_trial_allowed=(slug == cheapest_slug),
                    active=True,
                )
            )

    for key, val in DEFAULT_SETTINGS.items():
        if db.get(StudioSetting, key) is None:
            db.add(StudioSetting(key=key, value=val))

    if db.query(SavedPrompt).count() == 0:
        db.add_all(
            [
                SavedPrompt(
                    title="Amazon / Flipkart White Background",
                    prompt=DEFAULT_STUDIO_PROMPT,
                    category="catalogue",
                ),
                SavedPrompt(
                    title="Indian Lifestyle Tabletop",
                    prompt=(
                        "Keep the exact product box, text, and proportions unchanged. Place it on a warm "
                        "minimalist wooden vanity tabletop with soft morning sunlight and subtle depth of field."
                    ),
                    category="lifestyle",
                ),
            ]
        )

    is_local_sqlite = db.bind is not None and db.bind.dialect.name == "sqlite"
    allow_default_dev_pw = is_local_sqlite or os.environ.get("ECOMR_SEED_DEV_PASSWORDS", "").lower() == "true"

    env_demo_pw = os.environ.get("ECOMR_DEMO_USER_PASSWORD", "").strip()
    env_admin_pw = os.environ.get("ECOMR_ADMIN_PASSWORD", "").strip()
    demo_password = env_demo_pw or (DEFAULT_DEMO_PASSWORD if allow_default_dev_pw else "")
    admin_password = env_admin_pw or (DEFAULT_ADMIN_PASSWORD if allow_default_dev_pw else "")

    demo_user = db.query(User).filter_by(email="pilot@lensbazaar.com").first()
    if demo_user is None and demo_password:
        demo_phone = "+919999000001"
        if db.query(User).filter_by(phone=demo_phone).first() is not None:
            demo_phone = "seed-pilot-lensbazaar"
        demo_user = User(
            email="pilot@lensbazaar.com",
            phone=demo_phone,
            device_id="demo-device-001",
            full_name="LensBazaar Pilot Store",
            role="user",
            password_hash=hash_password(demo_password),
            plan_tier="plus",
            trial_granted=False,
        )
        db.add(demo_user)
        db.flush()
        for doc_type in ("terms", "privacy", "aup", "dpa"):
            db.add(
                PolicyAcceptance(
                    user_id=demo_user.id,
                    doc_type=doc_type,
                    version="2026-12-v1",
                    ip_address="127.0.0.1",
                )
            )
    elif demo_user is not None and (
        (env_demo_pw and not verify_password(env_demo_pw, demo_user.password_hash))
        or (not demo_user.password_hash and demo_password)
    ):
        demo_user.password_hash = hash_password(env_demo_pw or demo_password)
        db.query(UserSession).filter_by(user_id=demo_user.id).delete()

    admin_user = db.query(User).filter_by(email="admin@ecomr.com").first()
    if admin_user is None and admin_password:
        admin_phone = "+919999000000"
        if db.query(User).filter_by(phone=admin_phone).first() is not None:
            admin_phone = "seed-admin-ecomr"
        admin_user = User(
            email="admin@ecomr.com",
            phone=admin_phone,
            device_id="admin-device-001",
            full_name="Ecomr Platform Admin",
            role="admin",
            password_hash=hash_password(admin_password),
            plan_tier="business",
            trial_granted=True,
        )
        db.add(admin_user)
        db.flush()
        for doc_type in ("terms", "privacy", "aup", "dpa"):
            db.add(
                PolicyAcceptance(
                    user_id=admin_user.id,
                    doc_type=doc_type,
                    version="2026-12-v1",
                    ip_address="127.0.0.1",
                )
            )
    elif admin_user is not None:
        if env_admin_pw:
            admin_user.role = "admin"
        if (env_admin_pw and not verify_password(env_admin_pw, admin_user.password_hash)) or (
            not admin_user.password_hash and admin_password
        ):
            admin_user.password_hash = hash_password(env_admin_pw or admin_password)
            db.query(UserSession).filter_by(user_id=admin_user.id).delete()

    db.commit()


def get_setting(db: Session, key: str) -> str:
    row = db.get(StudioSetting, key)
    if row is not None:
        return row.value
    return DEFAULT_SETTINGS[key]


def get_setting_decimal(db: Session, key: str) -> Decimal:
    return Decimal(get_setting(db, key))


def get_setting_int(db: Session, key: str) -> int:
    return int(get_setting(db, key))
