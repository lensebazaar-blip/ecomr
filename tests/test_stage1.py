"""Unit and integration tests for Ecomr AI Studio Stage 1."""

from __future__ import annotations

import csv
import json
from decimal import Decimal
from io import BytesIO
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from ai_studio_stage1.config import RateLimitConfig, load_models
from ai_studio_stage1.cost_log import (
    CallRecord,
    CostLogger,
    summarize_cost_csv,
    usd_to_inr_and_paise,
)
from ai_studio_stage1.labeling import apply_ai_label
from ai_studio_stage1.run_stage1 import estimate_run_cost, run_batch
from ai_studio_stage1.viewer import create_app
from ai_studio_stage1.wavespeed_client import WaveSpeedClient


def _make_sample_jpg(path: Path, color: tuple[int, int, int] = (30, 120, 200)) -> Path:
    img = Image.new("RGB", (200, 200), color)
    img.save(path, format="JPEG")
    return path


def test_models_catalogue_has_exact_ids_and_licences() -> None:
    rate, models = load_models()
    assert rate == Decimal("85.00")
    assert set(models.keys()) == {"flux-kontext-dev", "qwen-image-2.1-edit", "flux-kontext-max"}
    assert models["flux-kontext-dev"].model_id == "wavespeed-ai/flux-kontext-dev"
    assert models["qwen-image-2.1-edit"].model_id == "wavespeed-ai/qwen-image-2.1/edit"
    assert models["flux-kontext-max"].model_id == "wavespeed-ai/flux-kontext-max"
    for spec in models.values():
        assert spec.licence
        assert spec.docs_url.startswith("https://wavespeed.ai/docs/")


def test_usd_to_inr_and_paise_exact_rounding() -> None:
    inr, paise = usd_to_inr_and_paise(Decimal("0.025"), Decimal("85.00"))
    assert inr == Decimal("2.13")
    assert paise == 213

    inr2, paise2 = usd_to_inr_and_paise(Decimal("0.030"), Decimal("85.00"))
    assert inr2 == Decimal("2.55")
    assert paise2 == 255

    inr3, paise3 = usd_to_inr_and_paise(Decimal("0.080"), Decimal("85.00"))
    assert inr3 == Decimal("6.80")
    assert paise3 == 680


def test_apply_ai_label_embeds_exif_metadata(tmp_path: Path) -> None:
    src = _make_sample_jpg(tmp_path / "sku.jpg")
    labelled = apply_ai_label(
        src.read_bytes(),
        model_id="wavespeed-ai/flux-kontext-dev",
        task_id="pred_123",
        visible_badge=True,
    )
    with Image.open(BytesIO(labelled)) as out:
        exif = out.getexif()
        assert "AI-generated" in exif.get(305, "")
        assert "wavespeed-ai/flux-kontext-dev" in exif.get(270, "")
        assert "pred_123" in exif.get(270, "")


def test_cost_logger_and_summary(tmp_path: Path) -> None:
    csv_path = tmp_path / "cost_log.csv"
    logger = CostLogger(csv_path)
    logger.log(
        CallRecord(
            run_id="r1",
            mode="live",
            sku_id="LB-SKU-28",
            source_file="LB-SKU-28.jpg",
            provider="wavespeed",
            model_slug="flux-kontext-dev",
            model_id="wavespeed-ai/flux-kontext-dev",
            attempt=1,
            status="failed",
            units=0,
            cost_usd=Decimal("0"),
            usd_inr_rate=Decimal("85.00"),
            elapsed_sec=1.2,
            error="429 rate limited",
        )
    )
    logger.log(
        CallRecord(
            run_id="r1",
            mode="live",
            sku_id="LB-SKU-28",
            source_file="LB-SKU-28.jpg",
            provider="wavespeed",
            model_slug="flux-kontext-dev",
            model_id="wavespeed-ai/flux-kontext-dev",
            attempt=2,
            status="completed",
            units=1,
            cost_usd=Decimal("0.025"),
            usd_inr_rate=Decimal("85.00"),
            elapsed_sec=4.5,
            inference_ms=3900,
            task_id="pred_ok",
            local_output_path="images/LB-SKU-28/flux-kontext-dev.jpg",
        )
    )

    summary = summarize_cost_csv(csv_path)
    assert len(summary) == 1
    assert summary[0]["total_calls"] == "2"
    assert summary[0]["succeeded"] == "1"
    assert summary[0]["failed"] == "1"
    assert summary[0]["cost_per_image_inr"] == "2.13"
    assert summary[0]["cost_per_image_paise"] == "213"


def test_wavespeed_client_mocked_upload_submit_poll_download(tmp_path: Path) -> None:
    sku = _make_sample_jpg(tmp_path / "LB-SKU-28.jpg")
    out_bytes = sku.read_bytes()
    poll_calls = 0
    put_auth_headers: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal poll_calls
        if request.method == "POST" and request.url.path == "/api/v3/media/uploads":
            assert request.headers["Authorization"] == "Bearer test-key"
            return httpx.Response(
                200,
                json={
                    "code": 200,
                    "data": {
                        "upload": {
                            "url": "https://storage.example/upload-slot",
                            "headers": {"Content-Type": "image/jpeg"},
                        },
                        "download_url": "https://cdn.wavespeed.ai/input/abc.jpg",
                    },
                },
            )
        if request.method == "PUT" and str(request.url) == "https://storage.example/upload-slot":
            put_auth_headers.append(request.headers.get("Authorization"))
            return httpx.Response(200)
        if request.method == "POST" and request.url.path == "/api/v3/wavespeed-ai/flux-kontext-dev":
            body = json.loads(request.content)
            assert body["image"] == "https://cdn.wavespeed.ai/input/abc.jpg"
            return httpx.Response(200, json={"code": 200, "data": {"id": "pred_xyz", "status": "created"}})
        if request.method == "GET" and request.url.path == "/api/v3/predictions/pred_xyz/result":
            poll_calls += 1
            if poll_calls == 1:
                return httpx.Response(200, json={"code": 200, "data": {"id": "pred_xyz", "status": "processing"}})
            return httpx.Response(
                200,
                json={
                    "code": 200,
                    "data": {
                        "id": "pred_xyz",
                        "status": "completed",
                        "outputs": ["https://cdn.wavespeed.ai/outputs/pred_xyz.jpg"],
                        "timings": {"inference": 3100},
                    },
                },
            )
        if request.method == "GET" and str(request.url) == "https://cdn.wavespeed.ai/outputs/pred_xyz.jpg":
            return httpx.Response(200, content=out_bytes)
        raise AssertionError(f"Unexpected request: {request.method} {request.url}")

    _, models = load_models()
    mock_http = httpx.Client(transport=httpx.MockTransport(handler))
    client = WaveSpeedClient(
        api_key="test-key",
        rate_limits=RateLimitConfig(max_rpm=60, max_concurrency=2, max_retries=3, poll_interval_sec=2.0),
        http_client=mock_http,
    )

    run_dir = run_batch(
        input_dir=tmp_path,
        output_root=tmp_path / "out",
        limit=1,
        model_slugs=["flux-kontext-dev"],
        prompt="White background studio photo",
        usd_inr_rate=Decimal("85.00"),
        rate_limits=RateLimitConfig(max_rpm=60, max_concurrency=1, max_retries=3, poll_interval_sec=2.0),
        live=True,
        client=client,
    )

    assert put_auth_headers == [None], "WaveSpeed API key must never be sent to storage PUT URL"
    local_img = run_dir / "images" / "LB-SKU-28" / "flux-kontext-dev.jpg"
    assert local_img.is_file()
    with (run_dir / "cost_log.csv").open("r", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    assert len(rows) == 1
    assert rows[0]["status"] == "completed"
    assert rows[0]["cost_paise"] == "213"
    # Ensure WaveSpeed output URL is never leaked into CSV or manifest
    assert "cdn.wavespeed.ai" not in (run_dir / "cost_log.csv").read_text(encoding="utf-8")
    assert "cdn.wavespeed.ai" not in (run_dir / "manifest.json").read_text(encoding="utf-8")


def test_dry_run_and_viewer_endpoints(tmp_path: Path) -> None:
    sku_dir = tmp_path / "skus"
    sku_dir.mkdir()
    _make_sample_jpg(sku_dir / "LB-SKU-10.jpg")
    _make_sample_jpg(sku_dir / "LB-SKU-28.jpg")
    out_root = tmp_path / "outputs"

    run_dir = run_batch(
        input_dir=sku_dir,
        output_root=out_root,
        limit=2,
        model_slugs=["flux-kontext-dev", "qwen-image-2.1-edit"],
        prompt="Test prompt",
        usd_inr_rate=Decimal("85.00"),
        rate_limits=RateLimitConfig(),
        live=False,
    )

    app = create_app(output_root=out_root)
    tc = TestClient(app)
    assert tc.get("/health").json() == {"status": "ok", "runs": 1}
    home = tc.get("/")
    assert home.status_code == 200
    assert "LB-SKU-10" in home.text
    assert "213 paise" in home.text

    csv_resp = tc.get(f"/runs/{run_dir.name}/cost_log.csv")
    assert csv_resp.status_code == 200
    assert "wavespeed-ai/flux-kontext-dev" in csv_resp.text

    img_resp = tc.get(f"/runs/{run_dir.name}/files/images/LB-SKU-28/flux-kontext-dev.jpg")
    assert img_resp.status_code == 200

    # Path traversal blocked
    bad = tc.get(f"/runs/{run_dir.name}/files/../../etc/passwd")
    assert bad.status_code in (403, 404)


def test_estimate_run_cost() -> None:
    rate, models = load_models()
    usd, inr, paise = estimate_run_cost(20, list(models.values()), rate)
    # 20 * (0.025 + 0.030 + 0.080) = 20 * 0.135 = $2.70 -> ₹229.50 (22950 paise)
    assert usd == Decimal("2.700")
    assert inr == Decimal("229.50")
    assert paise == 22950


def test_csv_formula_escaping(tmp_path: Path) -> None:
    csv_path = tmp_path / "cost_log.csv"
    logger = CostLogger(csv_path)
    row = logger.log(
        CallRecord(
            run_id="r1",
            mode="dry-run",
            sku_id="=SUM(A1:A2)",
            source_file="=SUM(A1:A2).jpg",
            provider="wavespeed",
            model_slug="flux-kontext-dev",
            model_id="wavespeed-ai/flux-kontext-dev",
            attempt=1,
            status="dry_run_ok",
            units=1,
            cost_usd=Decimal("0.025"),
            usd_inr_rate=Decimal("85.00"),
            elapsed_sec=0.1,
        )
    )
    assert row["sku_id"] == "'=SUM(A1:A2)"
    assert row["source_file"] == "'=SUM(A1:A2).jpg"


def test_download_failure_retries_without_resubmitting_and_502_not_retried(tmp_path: Path) -> None:
    sku = _make_sample_jpg(tmp_path / "LB-SKU-99.jpg")
    out_bytes = sku.read_bytes()
    submit_count = 0
    download_count = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal submit_count, download_count
        if request.method == "POST" and request.url.path == "/api/v3/media/uploads":
            return httpx.Response(
                200,
                json={
                    "data": {
                        "upload": {"url": "https://storage.example/slot", "headers": {}},
                        "download_url": "https://cdn.wavespeed.ai/in.jpg",
                    }
                },
            )
        if request.method == "PUT":
            return httpx.Response(200)
        if request.method == "POST" and request.url.path == "/api/v3/wavespeed-ai/flux-kontext-dev":
            submit_count += 1
            return httpx.Response(200, json={"data": {"id": "pred_dl", "status": "created"}})
        if request.method == "POST" and request.url.path == "/api/v3/wavespeed-ai/flux-kontext-max":
            submit_count += 1
            return httpx.Response(502, text="Bad Gateway")
        if request.method == "GET" and request.url.path == "/api/v3/predictions/pred_dl/result":
            return httpx.Response(
                200,
                json={
                    "data": {
                        "id": "pred_dl",
                        "status": "completed",
                        "outputs": ["https://cdn.wavespeed.ai/out.jpg"],
                        "timings": {"inference": 1000},
                    }
                },
            )
        if request.method == "GET" and str(request.url) == "https://cdn.wavespeed.ai/out.jpg":
            download_count += 1
            if download_count == 1:
                return httpx.Response(503, text="Temporary error")
            return httpx.Response(200, content=out_bytes)
        raise AssertionError(f"Unexpected {request.method} {request.url}")

    mock_http = httpx.Client(transport=httpx.MockTransport(handler))
    client = WaveSpeedClient(
        api_key="test-key",
        rate_limits=RateLimitConfig(max_rpm=120, max_concurrency=1, max_retries=3, poll_interval_sec=2.0),
        http_client=mock_http,
    )
    run_dir = run_batch(
        input_dir=tmp_path,
        output_root=tmp_path / "out",
        limit=1,
        model_slugs=["flux-kontext-dev", "flux-kontext-max"],
        prompt="Studio white",
        usd_inr_rate=Decimal("85.00"),
        rate_limits=RateLimitConfig(max_rpm=120, max_concurrency=1, max_retries=3, poll_interval_sec=2.0),
        live=True,
        client=client,
    )
    # 1 submit for dev (download retried without re-submit) + 1 submit for max (502 not retried)
    assert submit_count == 2
    assert download_count == 2
    assert (run_dir / "images" / "LB-SKU-99" / "flux-kontext-dev.jpg").is_file()


def test_same_stem_skus_same_second_runs_and_hash_in_viewer(tmp_path: Path) -> None:
    sku_dir = tmp_path / "skus"
    sku_dir.mkdir()
    _make_sample_jpg(sku_dir / "SKU#1.jpg")
    Image.new("RGB", (200, 200), (200, 30, 30)).save(sku_dir / "SKU#1.png", format="PNG")
    out_root = tmp_path / "outputs"

    run1 = run_batch(
        input_dir=sku_dir,
        output_root=out_root,
        limit=10,
        model_slugs=["flux-kontext-dev"],
        prompt="Test",
        usd_inr_rate=Decimal("85.00"),
        rate_limits=RateLimitConfig(),
        live=False,
    )
    run2 = run_batch(
        input_dir=sku_dir,
        output_root=out_root,
        limit=10,
        model_slugs=["flux-kontext-dev"],
        prompt="Test",
        usd_inr_rate=Decimal("85.00"),
        rate_limits=RateLimitConfig(),
        live=False,
    )
    assert run1 != run2
    manifest = json.loads((run1 / "manifest.json").read_text(encoding="utf-8"))
    sku_ids = [s["sku_id"] for s in manifest["skus"]]
    assert sku_ids == ["SKU#1__jpg", "SKU#1__png"]

    tc = TestClient(create_app(output_root=out_root))
    page = tc.get(f"/?run={run1.name}")
    assert page.status_code == 200
    assert "SKU%231.jpg" in page.text
    assert "SKU%231__jpg" in page.text
    assert tc.get(f"/runs/{run1.name}/files/originals/SKU%231.jpg").status_code == 200
    assert tc.get(f"/runs/{run1.name}/files/images/SKU%231__jpg/flux-kontext-dev.jpg").status_code == 200
