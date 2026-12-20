"""Credit ledger (reserve / charge / release), trial abuse controls, and plan ₹ ceilings."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import func
from sqlalchemy.orm import Session

from .models import AuditLog, CreditLedgerEntry, User
from .seed import get_setting_decimal, get_setting_int


class LedgerError(ValueError):
    """Raised when a credit or budget constraint blocks an operation."""


def get_credit_balance(db: Session, user_id: int) -> int:
    total = (
        db.query(func.coalesce(func.sum(CreditLedgerEntry.credits_delta), 0))
        .filter(CreditLedgerEntry.user_id == user_id)
        .scalar()
    )
    return int(total or 0)


def get_monthly_spend_inr(db: Session, user_id: int, now: datetime | None = None) -> Decimal:
    now = now or datetime.now(timezone.utc)
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    total = (
        db.query(func.coalesce(func.sum(CreditLedgerEntry.amount_inr), Decimal("0.00")))
        .filter(
            CreditLedgerEntry.user_id == user_id,
            CreditLedgerEntry.entry_type.in_(("charge", "release")),
            CreditLedgerEntry.created_at >= month_start,
        )
        .scalar()
    )
    return Decimal(str(total or "0.00"))


def get_open_reserved_inr(db: Session, user_id: int, now: datetime | None = None) -> Decimal:
    """Sum estimated INR for this month's reserved jobs not yet charged or released."""
    now = now or datetime.now(timezone.utc)
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    settled_job_ids = (
        db.query(CreditLedgerEntry.job_id)
        .filter(
            CreditLedgerEntry.user_id == user_id,
            CreditLedgerEntry.entry_type.in_(("charge", "release")),
            CreditLedgerEntry.job_id.isnot(None),
        )
        .subquery()
    )
    total = (
        db.query(func.coalesce(func.sum(CreditLedgerEntry.amount_inr), Decimal("0.00")))
        .filter(
            CreditLedgerEntry.user_id == user_id,
            CreditLedgerEntry.entry_type == "reserve",
            CreditLedgerEntry.created_at >= month_start,
            ~CreditLedgerEntry.job_id.in_(db.query(settled_job_ids.c.job_id)),
        )
        .scalar()
    )
    return Decimal(str(total or "0.00"))


def get_daily_trial_spend_inr(db: Session, now: datetime | None = None) -> Decimal:
    now = now or datetime.now(timezone.utc)
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    total = (
        db.query(func.coalesce(func.sum(CreditLedgerEntry.amount_inr), Decimal("0.00")))
        .filter(
            CreditLedgerEntry.entry_type == "trial_grant",
            CreditLedgerEntry.created_at >= day_start,
        )
        .scalar()
    )
    return Decimal(str(total or "0.00"))


def get_plan_cap_inr(db: Session, plan_tier: str) -> Decimal:
    key = {
        "free": "plan_free_cap_inr",
        "plus": "plan_plus_cap_inr",
        "business": "plan_business_cap_inr",
    }.get(plan_tier.lower(), "plan_free_cap_inr")
    return get_setting_decimal(db, key)


def grant_trial_credits(db: Session, user: User, estimated_trial_cost_inr: Decimal = Decimal("10.00")) -> CreditLedgerEntry:
    """One trial per phone number and device, bounded by a global daily trial budget in INR."""
    if user.trial_granted:
        raise LedgerError("Trial credits were already granted to this account.")

    if user.device_id:
        prior_device = (
            db.query(User)
            .filter(User.device_id == user.device_id, User.trial_granted.is_(True), User.id != user.id)
            .first()
        )
        if prior_device is not None:
            raise LedgerError("Trial already claimed on this device.")

    daily_budget = get_setting_decimal(db, "daily_trial_budget_inr")
    used_today = get_daily_trial_spend_inr(db)
    if used_today + estimated_trial_cost_inr > daily_budget:
        raise LedgerError("Daily platform trial budget reached. Please try again tomorrow.")

    trial_credits = get_setting_int(db, "trial_credits")
    user.trial_granted = True
    entry = CreditLedgerEntry(
        user_id=user.id,
        entry_type="trial_grant",
        credits_delta=trial_credits,
        amount_inr=estimated_trial_cost_inr,
        note=f"Phone OTP trial grant ({trial_credits} credits)",
    )
    db.add(entry)
    db.add(AuditLog(actor=user.email, action="trial_grant", detail=f"Granted {trial_credits} trial credits"))
    db.commit()
    db.refresh(entry)
    return entry


def topup_test_credits(
    db: Session,
    user: User,
    *,
    credits: int,
    amount_inr: Decimal,
    pack_label: str,
) -> CreditLedgerEntry:
    if credits <= 0 or amount_inr <= 0:
        raise LedgerError("Top-up credits and amount must be positive.")
    entry = CreditLedgerEntry(
        user_id=user.id,
        entry_type="topup_test",
        credits_delta=credits,
        amount_inr=amount_inr,
        note=f"Test payment top-up: {pack_label} (₹{amount_inr:.2f})",
    )
    db.add(entry)
    db.add(AuditLog(actor=user.email, action="topup_test", detail=f"+{credits} credits (₹{amount_inr:.2f})"))
    db.commit()
    db.refresh(entry)
    return entry


def reserve_credits(
    db: Session,
    user: User,
    *,
    job_id: int,
    credits: int,
    estimated_cost_inr: Decimal,
) -> CreditLedgerEntry:
    """Reserve credits before dispatching a job; enforces both credit balance and plan ₹ ceiling."""
    balance = get_credit_balance(db, user.id)
    if balance < credits:
        raise LedgerError(f"Insufficient credits: need {credits}, available {balance}.")

    plan_cap = get_plan_cap_inr(db, user.plan_tier)
    monthly_spend = get_monthly_spend_inr(db, user.id)
    open_reserved = get_open_reserved_inr(db, user.id)
    committed_spend = monthly_spend + open_reserved
    if committed_spend + estimated_cost_inr > plan_cap:
        raise LedgerError(
            f"Monthly ₹ cap exceeded for {user.plan_tier} plan "
            f"(committed ₹{committed_spend:.2f} + ₹{estimated_cost_inr:.2f} > cap ₹{plan_cap:.2f})."
        )

    entry = CreditLedgerEntry(
        user_id=user.id,
        job_id=job_id,
        entry_type="reserve",
        credits_delta=-credits,
        amount_inr=estimated_cost_inr,
        note=f"Reserved {credits} credits for job #{job_id}",
    )
    db.add(entry)
    db.commit()
    db.refresh(entry)
    return entry


def charge_reserved_credits(
    db: Session,
    *,
    user_id: int,
    job_id: int,
    actual_cost_inr: Decimal,
) -> CreditLedgerEntry:
    """Confirm a reserved hold on job success and record actual INR cost."""
    existing = (
        db.query(CreditLedgerEntry)
        .filter_by(job_id=job_id, entry_type="charge")
        .first()
    )
    if existing is not None:
        return existing

    entry = CreditLedgerEntry(
        user_id=user_id,
        job_id=job_id,
        entry_type="charge",
        credits_delta=0,
        amount_inr=actual_cost_inr,
        note=f"Charged reserved credits for job #{job_id} (actual cost ₹{actual_cost_inr:.2f})",
    )
    db.add(entry)
    db.commit()
    db.refresh(entry)
    return entry


def release_reserved_credits(
    db: Session,
    *,
    user_id: int,
    job_id: int,
    credits: int,
    reason: str,
    billed_cost_inr: Decimal = Decimal("0.00"),
) -> CreditLedgerEntry:
    """Idempotently release reserved credits back to the user when a job finally fails."""
    existing = (
        db.query(CreditLedgerEntry)
        .filter_by(job_id=job_id, entry_type="release")
        .first()
    )
    if existing is not None:
        return existing

    entry = CreditLedgerEntry(
        user_id=user_id,
        job_id=job_id,
        entry_type="release",
        credits_delta=credits,
        amount_inr=billed_cost_inr,
        note=f"Released {credits} credits for failed job #{job_id}: {reason[:200]}",
    )
    db.add(entry)
    db.commit()
    db.refresh(entry)
    return entry
