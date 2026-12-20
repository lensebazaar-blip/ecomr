"""Stage 1 CLI runner: send LensBazaar SKU photos through 2-3 WaveSpeed models side by side.

Logs every call's exact cost (USD, INR, and paise) to cost_log.csv and saves AI-labelled outputs
to local storage so WaveSpeed URLs are never shown to sellers.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Sequence

from .config import (
    DEFAULT_INPUT_DIR,
    DEFAULT_OUTPUT_DIR,
    DEFAULT_STUDIO_PROMPT,
    ModelSpec,
    RateLimitConfig,
    get_wavespeed_api_key,
    load_models,
)
from .cost_log import CallRecord, CostLogger, usd_to_inr_and_paise, write_summary_csv
from .labeling import apply_ai_label, make_dry_run_preview
from .wavespeed_client import WaveSpeedClient, WaveSpeedError

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}


def discover_skus(input_dir: Path, limit: int) -> list[Path]:
    files = sorted(
        p for p in input_dir.iterdir()
        if p.is_file() and p.suffix.lower() in IMAGE_EXTENSIONS
    )
    return files[:limit]


def assign_sku_ids(skus: Sequence[Path]) -> list[tuple[str, Path]]:
    """Assign a unique sku_id per file; disambiguate same-stem photos by extension."""
    stem_counts: dict[str, int] = {}
    for p in skus:
        stem_counts[p.stem] = stem_counts.get(p.stem, 0) + 1
    result: list[tuple[str, Path]] = []
    seen: set[str] = set()
    for p in skus:
        base = p.stem if stem_counts[p.stem] == 1 else f"{p.stem}__{p.suffix.lstrip('.').lower()}"
        candidate = base
        idx = 2
        while candidate in seen:
            candidate = f"{base}_{idx}"
            idx += 1
        seen.add(candidate)
        result.append((candidate, p))
    return result


def estimate_run_cost(
    sku_count: int,
    models: Sequence[ModelSpec],
    usd_inr_rate: Decimal,
) -> tuple[Decimal, Decimal, int]:
    total_usd = sum((m.unit_price_usd * sku_count for m in models), Decimal("0"))
    total_inr, total_paise = usd_to_inr_and_paise(total_usd, usd_inr_rate)
    return total_usd, total_inr, total_paise


def _process_one_sku_model(
    *,
    run_id: str,
    mode: str,
    sku_id: str,
    sku_path: Path,
    model: ModelSpec,
    prompt: str,
    usd_inr_rate: Decimal,
    output_dir: Path,
    logger: CostLogger,
    rate_limits: RateLimitConfig,
    client: WaveSpeedClient | None,
    uploaded_url: str | None,
    visible_badge: bool,
) -> dict[str, str]:
    dest_path = output_dir / "images" / sku_id / f"{model.slug}.jpg"
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    rel_dest = str(dest_path.relative_to(output_dir))

    if mode == "dry-run":
        t0 = time.monotonic()
        preview_bytes = make_dry_run_preview(sku_path, model.slug, model.model_id)
        dest_path.write_bytes(preview_bytes)
        elapsed = time.monotonic() - t0
        return logger.log(
            CallRecord(
                run_id=run_id,
                mode="dry-run",
                sku_id=sku_id,
                source_file=sku_path.name,
                provider=model.provider,
                model_slug=model.slug,
                model_id=model.model_id,
                attempt=1,
                status="dry_run_ok",
                units=1,
                cost_usd=model.unit_price_usd,
                usd_inr_rate=usd_inr_rate,
                elapsed_sec=elapsed,
                inference_ms=int(elapsed * 1000),
                task_id=f"dry-{sku_id}-{model.slug}",
                local_output_path=rel_dest,
            )
        )

    assert client is not None and uploaded_url is not None
    last_row: dict[str, str] = {}
    for attempt in range(1, rate_limits.max_retries + 1):
        t0 = time.monotonic()
        task_id = ""
        try:
            task_id = client.submit_prediction(model, image_url=uploaded_url, prompt=prompt)
            pred = client.poll_result(task_id)
        except Exception as exc:
            elapsed = time.monotonic() - t0
            retryable = isinstance(exc, WaveSpeedError) and exc.retryable
            last_row = logger.log(
                CallRecord(
                    run_id=run_id,
                    mode="live",
                    sku_id=sku_id,
                    source_file=sku_path.name,
                    provider=model.provider,
                    model_slug=model.slug,
                    model_id=model.model_id,
                    attempt=attempt,
                    status="failed",
                    units=0,
                    cost_usd=Decimal("0"),
                    usd_inr_rate=usd_inr_rate,
                    elapsed_sec=elapsed,
                    task_id=task_id,
                    error=str(exc)[:500],
                )
            )
            if not retryable or attempt >= rate_limits.max_retries:
                break
            time.sleep(min(2.0 ** attempt, 10.0))
            continue

        # Prediction completed and is billed by WaveSpeed; never re-submit on download error.
        try:
            if not pred.output_urls:
                raise WaveSpeedError(f"Task {task_id} completed with no output URLs", retryable=False)

            raw_bytes: bytes | None = None
            last_dl_err: Exception | None = None
            for dl_attempt in range(1, 4):
                try:
                    raw_bytes = client.download_output(pred.output_urls[0])
                    break
                except Exception as dl_exc:
                    last_dl_err = dl_exc
                    dl_retryable = isinstance(dl_exc, WaveSpeedError) and dl_exc.retryable
                    if not dl_retryable or dl_attempt >= 3:
                        raise
                    time.sleep(min(2.0 ** dl_attempt, 8.0))
            assert raw_bytes is not None

            labelled_bytes = apply_ai_label(
                raw_bytes,
                model_id=model.model_id,
                task_id=task_id,
                visible_badge=visible_badge,
            )
            dest_path.write_bytes(labelled_bytes)
            elapsed = time.monotonic() - t0
            return logger.log(
                CallRecord(
                    run_id=run_id,
                    mode="live",
                    sku_id=sku_id,
                    source_file=sku_path.name,
                    provider=model.provider,
                    model_slug=model.slug,
                    model_id=model.model_id,
                    attempt=attempt,
                    status="completed",
                    units=1,
                    cost_usd=model.unit_price_usd,
                    usd_inr_rate=usd_inr_rate,
                    elapsed_sec=elapsed,
                    inference_ms=pred.inference_ms,
                    task_id=task_id,
                    local_output_path=rel_dest,
                )
            )
        except Exception as dl_exc:
            elapsed = time.monotonic() - t0
            return logger.log(
                CallRecord(
                    run_id=run_id,
                    mode="live",
                    sku_id=sku_id,
                    source_file=sku_path.name,
                    provider=model.provider,
                    model_slug=model.slug,
                    model_id=model.model_id,
                    attempt=attempt,
                    status="download_failed",
                    units=0,
                    cost_usd=model.unit_price_usd,
                    usd_inr_rate=usd_inr_rate,
                    elapsed_sec=elapsed,
                    inference_ms=pred.inference_ms,
                    task_id=task_id,
                    error=str(dl_exc)[:500],
                )
            )

    return last_row


def run_batch(
    *,
    input_dir: Path,
    output_root: Path,
    limit: int,
    model_slugs: Sequence[str],
    prompt: str,
    usd_inr_rate: Decimal,
    rate_limits: RateLimitConfig,
    live: bool,
    visible_badge: bool = True,
    client: WaveSpeedClient | None = None,
) -> Path:
    _, catalogue = load_models()
    selected_models: list[ModelSpec] = []
    for slug in model_slugs:
        if slug not in catalogue:
            raise ValueError(f"Unknown model slug '{slug}'. Available: {list(catalogue.keys())}")
        spec = catalogue[slug]
        if not spec.commercial_use_allowed:
            raise ValueError(f"Model '{slug}' is marked commercial_use_allowed=false")
        selected_models.append(spec)

    skus = discover_skus(input_dir, limit=limit)
    if not skus:
        raise FileNotFoundError(f"No SKU images found in {input_dir}")
    sku_entries = assign_sku_ids(skus)

    mode = "live" if live else "dry-run"
    ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    run_id = f"{ts}-{mode}-{uuid.uuid4().hex[:6]}"
    run_dir = output_root / run_id
    (run_dir / "originals").mkdir(parents=True, exist_ok=True)
    (run_dir / "images").mkdir(parents=True, exist_ok=True)

    for sku in skus:
        shutil.copy2(sku, run_dir / "originals" / sku.name)

    cost_csv = run_dir / "cost_log.csv"
    summary_csv = run_dir / "summary_by_model.csv"
    logger = CostLogger(cost_csv)

    owns_client = False
    active_client = client
    if live and active_client is None:
        active_client = WaveSpeedClient(get_wavespeed_api_key(), rate_limits=rate_limits)
        owns_client = True

    try:
        uploaded_urls: dict[str, str] = {}
        if live:
            assert active_client is not None
            for sku_id, sku in sku_entries:
                uploaded_urls[sku_id] = active_client.upload_file(sku)

        jobs = [(sku_id, sku, model) for sku_id, sku in sku_entries for model in selected_models]
        with ThreadPoolExecutor(max_workers=rate_limits.max_concurrency) as pool:
            futures = [
                pool.submit(
                    _process_one_sku_model,
                    run_id=run_id,
                    mode=mode,
                    sku_id=sku_id,
                    sku_path=sku,
                    model=model,
                    prompt=prompt,
                    usd_inr_rate=usd_inr_rate,
                    output_dir=run_dir,
                    logger=logger,
                    rate_limits=rate_limits,
                    client=active_client,
                    uploaded_url=uploaded_urls.get(sku_id),
                    visible_badge=visible_badge,
                )
                for sku_id, sku, model in jobs
            ]
            for fut in as_completed(futures):
                fut.result()
    finally:
        if owns_client and active_client is not None:
            active_client.close()

    summary = write_summary_csv(cost_csv, summary_csv)
    manifest = {
        "run_id": run_id,
        "mode": mode,
        "created_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "sku_count": len(sku_entries),
        "skus": [{"sku_id": sku_id, "filename": p.name} for sku_id, p in sku_entries],
        "models": [
            {
                "slug": m.slug,
                "model_id": m.model_id,
                "display_name": m.display_name,
                "unit_price_usd": str(m.unit_price_usd),
                "docs_url": m.docs_url,
                "licence": m.licence,
            }
            for m in selected_models
        ],
        "prompt": prompt,
        "usd_inr_rate": f"{usd_inr_rate:.2f}",
        "summary": summary,
    }
    (run_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return run_dir


def _print_summary(run_dir: Path) -> None:
    manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    print(f"\nRun complete: {manifest['run_id']} ({manifest['mode']})")
    print(f"SKUs: {manifest['sku_count']} | USD/INR: ₹{manifest['usd_inr_rate']}")
    print(f"Cost CSV: {run_dir / 'cost_log.csv'}")
    print("-" * 88)
    print(f"{'Model':<24} {'OK/Tot':<8} {'Cost/Img USD':<14} {'Cost/Img INR':<14} {'Paise':<8} {'Avg s':<6}")
    print("-" * 88)
    for row in manifest["summary"]:
        ok_tot = f"{row['succeeded']}/{row['total_calls']}"
        print(
            f"{row['model_slug']:<24} {ok_tot:<8} ${row['cost_per_image_usd']:<13} "
            f"₹{row['cost_per_image_inr']:<13} {row['cost_per_image_paise']:<8} {row['avg_elapsed_sec']:<6}"
        )
    print("-" * 88)


def main(argv: Sequence[str] | None = None) -> int:
    default_rate, catalogue = load_models()
    parser = argparse.ArgumentParser(
        description="Ecomr AI Studio Stage 1: WaveSpeed side-by-side SKU batch runner & cost logger."
    )
    parser.add_argument("--input-dir", type=Path, default=DEFAULT_INPUT_DIR)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    parser.add_argument("--limit", type=int, default=20, help="Number of SKUs to process (20 or 50)")
    parser.add_argument(
        "--models",
        type=str,
        default=",".join(catalogue.keys()),
        help=f"Comma-separated model slugs (available: {', '.join(catalogue.keys())})",
    )
    parser.add_argument("--prompt", type=str, default=DEFAULT_STUDIO_PROMPT)
    parser.add_argument("--usd-inr", type=Decimal, default=default_rate)
    parser.add_argument("--max-rpm", type=int, default=20)
    parser.add_argument("--max-concurrency", type=int, default=3)
    parser.add_argument("--max-retries", type=int, default=3)
    parser.add_argument("--no-visible-badge", action="store_true", help="Keep EXIF AI label only")
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument("--dry-run", action="store_true", help="Simulate locally with zero spend (default)")
    mode_group.add_argument("--live", action="store_true", help="Call live WaveSpeed API (spends credits)")
    parser.add_argument("--yes", action="store_true", help="Skip interactive cost confirmation in --live mode")
    args = parser.parse_args(argv)

    model_slugs = [s.strip() for s in args.models.split(",") if s.strip()]
    selected = [catalogue[s] for s in model_slugs]
    skus = discover_skus(args.input_dir, limit=args.limit)

    if args.live:
        est_usd, est_inr, est_paise = estimate_run_cost(len(skus), selected, args.usd_inr)
        print(
            f"LIVE RUN ESTIMATE: {len(skus)} SKUs x {len(selected)} models = "
            f"{len(skus) * len(selected)} images | "
            f"Est. cost: ${est_usd:.4f} (₹{est_inr:.2f} / {est_paise} paise @ ₹{args.usd_inr}/USD)"
        )
        if not args.yes:
            ans = input("Proceed and spend WaveSpeed credits? [y/N]: ").strip().lower()
            if ans != "y":
                print("Cancelled. No API calls made.")
                return 0

    rate_limits = RateLimitConfig(
        max_rpm=args.max_rpm,
        max_concurrency=args.max_concurrency,
        max_retries=args.max_retries,
    )
    run_dir = run_batch(
        input_dir=args.input_dir,
        output_root=args.output_dir,
        limit=args.limit,
        model_slugs=model_slugs,
        prompt=args.prompt,
        usd_inr_rate=args.usd_inr,
        rate_limits=rate_limits,
        live=args.live,
        visible_badge=not args.no_visible_badge,
    )
    _print_summary(run_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
