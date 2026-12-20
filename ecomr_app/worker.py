"""Redis + RQ job dispatcher and AI Studio worker (with inline fallback when Redis is absent)."""

from __future__ import annotations

import os
import time
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from sqlalchemy.orm import Session, sessionmaker

from ai_studio_stage1.config import RateLimitConfig, load_models
from ai_studio_stage1.cost_log import usd_to_inr_and_paise
from ai_studio_stage1.labeling import apply_ai_label, make_dry_run_preview
from ai_studio_stage1.wavespeed_client import WaveSpeedClient

from .db import create_db_engine, get_storage_dir, make_session_factory
from .ledger import charge_reserved_credits, release_reserved_credits
from .models import AIJob, AIJobAttempt, AIModel
from .seed import get_setting_decimal


def enqueue_ai_job(job_id: int, *, session_factory: sessionmaker[Session], storage_dir: Path) -> str:
    """Enqueue on Redis+RQ when REDIS_URL is configured and reachable; else run inline."""
    redis_url = os.environ.get("REDIS_URL", "").strip()
    if redis_url:
        try:
            from redis import Redis
            from rq import Queue

            conn = Redis.from_url(redis_url, socket_connect_timeout=1.0)
            conn.ping()
            q = Queue("ai_studio", connection=conn)
            rq_job = q.enqueue("ecomr_app.worker.run_ai_job_from_env", job_id)
            return f"rq:{rq_job.id}"
        except Exception:
            pass

    execute_ai_job(job_id, session_factory=session_factory, storage_dir=storage_dir)
    return "inline"


def run_ai_job_from_env(job_id: int) -> None:
    """RQ worker entrypoint: opens DB session from DATABASE_URL and processes job_id."""
    engine = create_db_engine()
    factory = make_session_factory(engine)
    execute_ai_job(job_id, session_factory=factory, storage_dir=get_storage_dir())


def execute_ai_job(
    job_id: int,
    *,
    session_factory: sessionmaker[Session],
    storage_dir: Path,
    max_attempts: int = 3,
) -> None:
    """Execute one AI Studio job with up to 3 attempts, logging every attempt and settling credits."""
    with session_factory() as db:
        job = db.get(AIJob, job_id)
        if job is None:
            return
        if job.status == "taken_down":
            release_reserved_credits(
                db, user_id=job.user_id, job_id=job.id, credits=job.credits_reserved, reason="Job taken down before execution"
            )
            return
        model = db.get(AIModel, job.model_slug)
        if model is None:
            job.status = "failed"
            job.error = f"Unknown model {job.model_slug}"
            db.commit()
            release_reserved_credits(
                db, user_id=job.user_id, job_id=job.id, credits=job.credits_reserved, reason=job.error
            )
            return

        job.status = "running"
        db.commit()

        usd_inr_rate = get_setting_decimal(db, "usd_inr_rate")
        wavespeed_key = os.environ.get("WAVESPEED_API_KEY", "").strip()
        _, stage1_specs = load_models()
        spec = stage1_specs.get(model.slug)

        input_full = (storage_dir / job.input_path).resolve()
        out_rel = f"users/{job.user_id}/jobs/{job.id}/{model.slug}.jpg"
        out_full = storage_dir / out_rel
        out_full.parent.mkdir(parents=True, exist_ok=True)

        last_err = ""
        completed_task_id = ""
        completed_output_url = ""
        for attempt_num in range(1, max_attempts + 1):
            t0 = time.monotonic()
            task_id = completed_task_id
            try:
                if job.simulate_failure:
                    raise RuntimeError("Simulated provider failure (credit-release verification)")

                if wavespeed_key and spec is not None:
                    with WaveSpeedClient(wavespeed_key, rate_limits=RateLimitConfig()) as client:
                        if not completed_output_url:
                            uploaded_url = client.upload_file(input_full)
                            task_id = client.submit_prediction(spec, image_url=uploaded_url, prompt=job.prompt)
                            pred = client.poll_result(task_id)
                            if not pred.output_urls:
                                raise RuntimeError(f"Task {task_id} returned no outputs")
                            completed_task_id = task_id
                            completed_output_url = pred.output_urls[0]
                        raw_bytes = client.download_output(completed_output_url)
                        final_bytes = apply_ai_label(
                            raw_bytes, model_id=model.model_id, task_id=completed_task_id, visible_badge=True
                        )
                else:
                    task_id = f"local-{job.id}-a{attempt_num}"
                    final_bytes = make_dry_run_preview(input_full, model.slug, model.model_id)

                db.refresh(job)
                if job.status == "taken_down":
                    billed = Decimal("0.00")
                    if completed_output_url:
                        cost_usd = Decimal(str(model.unit_price_usd))
                        cost_inr, cost_paise = usd_to_inr_and_paise(cost_usd, usd_inr_rate)
                        job.cost_usd = cost_usd
                        job.cost_inr = cost_inr
                        job.cost_paise = cost_paise
                        job.completed_at = datetime.now(timezone.utc)
                        db.commit()
                        billed = cost_inr
                    release_reserved_credits(
                        db,
                        user_id=job.user_id,
                        job_id=job.id,
                        credits=job.credits_reserved,
                        reason="Job taken down during execution",
                        billed_cost_inr=billed,
                    )
                    return
                out_full.write_bytes(final_bytes)
                elapsed = Decimal(f"{time.monotonic() - t0:.3f}")
                cost_usd = Decimal(str(model.unit_price_usd))
                cost_inr, cost_paise = usd_to_inr_and_paise(cost_usd, usd_inr_rate)

                db.add(
                    AIJobAttempt(
                        job_id=job.id,
                        attempt_number=attempt_num,
                        provider=model.provider,
                        model_id=model.model_id,
                        status="completed",
                        task_id=task_id,
                        cost_usd=cost_usd,
                        cost_inr=cost_inr,
                        cost_paise=cost_paise,
                        elapsed_sec=elapsed,
                    )
                )
                job.status = "completed"
                job.output_path = out_rel
                job.cost_usd = cost_usd
                job.cost_inr = cost_inr
                job.cost_paise = cost_paise
                job.error = ""
                job.completed_at = datetime.now(timezone.utc)
                db.commit()

                charge_reserved_credits(db, user_id=job.user_id, job_id=job.id, actual_cost_inr=cost_inr)
                return

            except Exception as exc:
                elapsed = Decimal(f"{time.monotonic() - t0:.3f}")
                last_err = str(exc)[:500]
                billed_on_final_download = bool(completed_output_url and attempt_num == max_attempts)
                if billed_on_final_download:
                    cost_usd = Decimal(str(model.unit_price_usd))
                    cost_inr, cost_paise = usd_to_inr_and_paise(cost_usd, usd_inr_rate)
                else:
                    cost_usd, cost_inr, cost_paise = Decimal("0"), Decimal("0.00"), 0
                db.add(
                    AIJobAttempt(
                        job_id=job.id,
                        attempt_number=attempt_num,
                        provider=model.provider,
                        model_id=model.model_id,
                        status="failed",
                        task_id=task_id,
                        cost_usd=cost_usd,
                        cost_inr=cost_inr,
                        cost_paise=cost_paise,
                        elapsed_sec=elapsed,
                        error=last_err,
                    )
                )
                db.commit()
                if job.simulate_failure:
                    break

        billed_cost_inr = Decimal("0.00")
        if completed_output_url:
            cost_usd = Decimal(str(model.unit_price_usd))
            cost_inr, cost_paise = usd_to_inr_and_paise(cost_usd, usd_inr_rate)
            job.cost_usd = cost_usd
            job.cost_inr = cost_inr
            job.cost_paise = cost_paise
            billed_cost_inr = cost_inr
        job.status = "failed"
        job.error = last_err
        job.completed_at = datetime.now(timezone.utc)
        db.commit()
        release_reserved_credits(
            db,
            user_id=job.user_id,
            job_id=job.id,
            credits=job.credits_reserved,
            reason=last_err,
            billed_cost_inr=billed_cost_inr,
        )
