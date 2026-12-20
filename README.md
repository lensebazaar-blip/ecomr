# Ecomr — Phase 1 AI Studio Stage 1

Standalone WaveSpeedAI batch runner, cost-to-the-paisa CSV logger, IT Rules 2026 AI-generated labeller, and side-by-side comparison viewer for LensBazaar SKUs.

## Files

- `ai_studio_stage1/models.json` — Exact WaveSpeed model IDs (from WaveSpeed docs), USD unit prices, payload schemas, and licence notes.
- `ai_studio_stage1/config.py` — Config loader, rate-limit rules, and `WAVESPEED_API_KEY` env reader (never hardcoded).
- `ai_studio_stage1/wavespeed_client.py` — WaveSpeed v3 direct media upload, prediction submit, polling with backoff, and local download.
- `ai_studio_stage1/labeling.py` — Embeds EXIF `AI-generated` metadata and a visible corner label on every output.
- `ai_studio_stage1/cost_log.py` — Exact `Decimal` USD → INR → paise math and append-only `cost_log.csv` + `summary_by_model.csv`.
- `ai_studio_stage1/run_stage1.py` — CLI runner (`--dry-run` default, `--live` requires `WAVESPEED_API_KEY` + cost confirmation).
- `ai_studio_stage1/viewer.py` — Local FastAPI side-by-side comparison and CSV download dashboard.
- `ai_studio_stage1/prepare_skus.py` — Stages 20 or 50 LensBazaar SKU photos into `ai_studio_stage1/sample_skus/`.

## Quick Start

```bash
# 1. Run tests
.venv/bin/python -m pytest -q

# 2. Dry-run on 20 LensBazaar SKUs across all 3 models (zero spend)
.venv/bin/python -m ai_studio_stage1.run_stage1 --limit 20 --dry-run

# 3. Launch side-by-side comparison viewer (localhost only)
.venv/bin/uvicorn ai_studio_stage1.viewer:app --host 127.0.0.1 --port 8000

# 4. Run live against WaveSpeed (20 SKUs x 3 models = 60 images ≈ $2.70 / ₹229.50)
export WAVESPEED_API_KEY="..."
.venv/bin/python -m ai_studio_stage1.run_stage1 --limit 20 --live
```

## Phase 2: AI Studio, Credit Ledger, Redis+RQ & Compliance

- `COMPLIANCE.md` — Every `Build` item (status + code path) and `Confirm` item (open questions for lawyer/CA).
- `docker-compose.yml` — Runs `app` (FastAPI), `worker` (RQ), `postgres` (PostgreSQL 16), and `redis` (Redis 7).
- `ecomr_app/` — Customer AI Studio (`/`), Admin AI Studio & Takedown Queue (`/admin`), reserve/charge/release credit ledger, trial caps, moderation, assistant spend confirmation, and 24-hour DPDP selfie purge.

```bash
# Local dev (SQLite + inline worker fallback, localhost only)
.venv/bin/uvicorn ecomr_app.main:app --host 127.0.0.1 --port 8001

# Full stack (PostgreSQL + Redis + RQ worker)
docker compose up --build
```
