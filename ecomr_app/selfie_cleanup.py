"""DPDP 24-hour selfie deletion job (purges expired selfie inputs and outputs from Drive)."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy.orm import Session

from .db import get_storage_dir
from .models import AIJob, AuditLog


def purge_expired_selfies(
    db: Session,
    *,
    storage_dir: Path | None = None,
    now: datetime | None = None,
) -> int:
    """Delete all expired selfie inputs and outputs on disk and stamp selfie_purged_at."""
    root = (storage_dir or get_storage_dir()).resolve()
    cutoff = now or datetime.now(timezone.utc)

    expired_jobs = (
        db.query(AIJob)
        .filter(
            AIJob.is_selfie.is_(True),
            AIJob.selfie_purged_at.is_(None),
            AIJob.selfie_expires_at.is_not(None),
            AIJob.selfie_expires_at <= cutoff,
        )
        .all()
    )

    purged = 0
    for job in expired_jobs:
        for rel in (job.input_path, job.output_path):
            if not rel:
                continue
            target = (root / rel).resolve()
            try:
                target.relative_to(root)
            except ValueError:
                continue
            if target.is_file():
                target.unlink()
        job.input_path = ""
        job.output_path = ""
        job.selfie_purged_at = cutoff
        db.add(
            AuditLog(
                actor="system:selfie_cleanup",
                action="selfie_purged_24h",
                detail=f"Purged selfie files for job #{job.id}",
            )
        )
        purged += 1

    if purged:
        db.commit()
    return purged
