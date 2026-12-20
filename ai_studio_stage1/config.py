"""Configuration loader for Ecomr AI Studio Stage 1."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

PACKAGE_DIR = Path(__file__).resolve().parent
MODELS_FILE = PACKAGE_DIR / "models.json"
DEFAULT_INPUT_DIR = PACKAGE_DIR / "sample_skus"
DEFAULT_OUTPUT_DIR = PACKAGE_DIR / "outputs"

DEFAULT_STUDIO_PROMPT = (
    "Keep the exact product box, brand name, text, colors, and proportions unchanged. "
    "Place the product centered on a pure white seamless e-commerce studio background (#FFFFFF) "
    "with soft natural contact shadow beneath the box and crisp, even studio lighting. "
    "Do not alter or misspell any text on the packaging."
)


@dataclass(frozen=True)
class ModelSpec:
    slug: str
    provider: str
    model_id: str
    display_name: str
    docs_url: str
    unit_price_usd: Decimal
    unit_type: str
    image_field: str  # "image" or "images_list"
    default_params: dict[str, Any]
    licence: str
    commercial_use_allowed: bool
    notes: str = ""

    def build_payload(self, image_url: str, prompt: str) -> dict[str, Any]:
        payload: dict[str, Any] = dict(self.default_params)
        payload["prompt"] = prompt
        if self.image_field == "images_list":
            payload["images"] = [image_url]
        else:
            payload["image"] = image_url
        return payload


@dataclass(frozen=True)
class RateLimitConfig:
    max_rpm: int = 20
    max_concurrency: int = 3
    max_retries: int = 3
    poll_interval_sec: float = 2.5
    max_poll_wait_sec: float = 180.0

    def __post_init__(self) -> None:
        if self.max_retries < 1 or self.max_retries > 3:
            raise ValueError("max_retries must be between 1 and 3 (roadmap rule)")
        if self.poll_interval_sec < 2.0:
            raise ValueError("WaveSpeed requires polling interval >= 2.0 seconds")
        if self.max_rpm < 1 or self.max_concurrency < 1:
            raise ValueError("max_rpm and max_concurrency must be >= 1")


def load_models(models_path: Path = MODELS_FILE) -> tuple[Decimal, dict[str, ModelSpec]]:
    raw = json.loads(models_path.read_text(encoding="utf-8"))
    default_rate = Decimal(str(raw.get("usd_inr_default", "85.00")))
    specs: dict[str, ModelSpec] = {}
    for item in raw["models"]:
        spec = ModelSpec(
            slug=item["slug"],
            provider=item["provider"],
            model_id=item["model_id"],
            display_name=item["display_name"],
            docs_url=item["docs_url"],
            unit_price_usd=Decimal(str(item["unit_price_usd"])),
            unit_type=item.get("unit_type", "image"),
            image_field=item.get("image_field", "image"),
            default_params=item.get("default_params", {}),
            licence=item["licence"],
            commercial_use_allowed=bool(item.get("commercial_use_allowed", False)),
            notes=item.get("notes", ""),
        )
        specs[spec.slug] = spec
    return default_rate, specs


def get_wavespeed_api_key() -> str:
    """Read WAVESPEED_API_KEY from environment. Never hardcode keys in code."""
    key = os.environ.get("WAVESPEED_API_KEY", "").strip()
    if not key:
        raise RuntimeError(
            "WAVESPEED_API_KEY environment variable is not set. "
            "Export it before running in --live mode (or use --dry-run to test without spending credits)."
        )
    return key
