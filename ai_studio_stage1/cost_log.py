"""Cost calculation (to the exact paisa) and CSV logging for every AI Studio call."""

from __future__ import annotations

import csv
import threading
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

PAISE_QUANT = Decimal("0.01")
USD_QUANT = Decimal("0.000001")
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _sanitize_csv_text(value: str) -> str:
    """Neutralize leading spreadsheet formula characters in untrusted text columns."""
    if value and value[0] in _FORMULA_PREFIXES:
        return "'" + value
    return value

COST_LOG_FIELDS = [
    "timestamp_utc",
    "run_id",
    "mode",
    "sku_id",
    "source_file",
    "provider",
    "model_slug",
    "model_id",
    "attempt",
    "status",
    "units",
    "cost_usd",
    "cost_inr",
    "cost_paise",
    "usd_inr_rate",
    "elapsed_sec",
    "inference_ms",
    "task_id",
    "local_output_path",
    "error",
]


def usd_to_inr_and_paise(cost_usd: Decimal, usd_inr_rate: Decimal) -> tuple[Decimal, int]:
    """Convert USD cost to INR (2 decimal places) and exact integer paise."""
    cost_inr = (cost_usd * usd_inr_rate).quantize(PAISE_QUANT, rounding=ROUND_HALF_UP)
    cost_paise = int((cost_inr * 100).to_integral_value(rounding=ROUND_HALF_UP))
    return cost_inr, cost_paise


@dataclass(frozen=True)
class CallRecord:
    run_id: str
    mode: str  # "live" or "dry-run"
    sku_id: str
    source_file: str
    provider: str
    model_slug: str
    model_id: str
    attempt: int
    status: str  # "completed", "failed", "dry_run_ok"
    units: int
    cost_usd: Decimal
    usd_inr_rate: Decimal
    elapsed_sec: float
    inference_ms: int | None = None
    task_id: str = ""
    local_output_path: str = ""
    error: str = ""
    timestamp_utc: str = ""

    def to_csv_row(self) -> dict[str, str]:
        ts = self.timestamp_utc or datetime.now(timezone.utc).isoformat(timespec="seconds")
        usd = self.cost_usd.quantize(USD_QUANT, rounding=ROUND_HALF_UP)
        inr, paise = usd_to_inr_and_paise(usd, self.usd_inr_rate)
        return {
            "timestamp_utc": ts,
            "run_id": _sanitize_csv_text(self.run_id),
            "mode": self.mode,
            "sku_id": _sanitize_csv_text(self.sku_id),
            "source_file": _sanitize_csv_text(self.source_file),
            "provider": self.provider,
            "model_slug": self.model_slug,
            "model_id": self.model_id,
            "attempt": str(self.attempt),
            "status": self.status,
            "units": str(self.units),
            "cost_usd": f"{usd:.6f}",
            "cost_inr": f"{inr:.2f}",
            "cost_paise": str(paise),
            "usd_inr_rate": f"{self.usd_inr_rate:.2f}",
            "elapsed_sec": f"{self.elapsed_sec:.3f}",
            "inference_ms": "" if self.inference_ms is None else str(self.inference_ms),
            "task_id": _sanitize_csv_text(self.task_id),
            "local_output_path": _sanitize_csv_text(self.local_output_path),
            "error": _sanitize_csv_text(self.error),
        }


class CostLogger:
    """Thread-safe append-only CSV logger. Every call is logged without exception."""

    def __init__(self, csv_path: Path) -> None:
        self.csv_path = csv_path
        self._lock = threading.Lock()
        self.csv_path.parent.mkdir(parents=True, exist_ok=True)
        if not self.csv_path.exists():
            with self.csv_path.open("w", newline="", encoding="utf-8") as fh:
                writer = csv.DictWriter(fh, fieldnames=COST_LOG_FIELDS)
                writer.writeheader()

    def log(self, record: CallRecord) -> dict[str, str]:
        row = record.to_csv_row()
        with self._lock:
            with self.csv_path.open("a", newline="", encoding="utf-8") as fh:
                writer = csv.DictWriter(fh, fieldnames=COST_LOG_FIELDS)
                writer.writerow(row)
        return row


def summarize_cost_csv(csv_path: Path) -> list[dict[str, str]]:
    """Aggregate cost_log.csv by model to report exact cost per image to the paisa."""
    groups: dict[str, list[dict[str, str]]] = defaultdict(list)
    with csv_path.open("r", newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            groups[row["model_slug"]].append(row)

    summary: list[dict[str, str]] = []
    for slug in sorted(groups.keys()):
        rows = groups[slug]
        total_calls = len(rows)
        ok_rows = [r for r in rows if r["status"] in ("completed", "dry_run_ok")]
        failed_calls = total_calls - len(ok_rows)
        total_units = sum(int(r["units"]) for r in ok_rows)
        total_usd = sum((Decimal(r["cost_usd"]) for r in rows), Decimal("0"))
        total_inr = sum((Decimal(r["cost_inr"]) for r in rows), Decimal("0"))
        total_paise = sum(int(r["cost_paise"]) for r in rows)
        avg_sec = sum(float(r["elapsed_sec"]) for r in ok_rows) / len(ok_rows) if ok_rows else 0.0

        if total_units > 0:
            per_img_usd = (total_usd / total_units).quantize(USD_QUANT, rounding=ROUND_HALF_UP)
            per_img_inr = (total_inr / total_units).quantize(PAISE_QUANT, rounding=ROUND_HALF_UP)
            per_img_paise = int((per_img_inr * 100).to_integral_value(rounding=ROUND_HALF_UP))
        else:
            per_img_usd = Decimal("0")
            per_img_inr = Decimal("0.00")
            per_img_paise = 0

        summary.append(
            {
                "model_slug": slug,
                "model_id": rows[0]["model_id"],
                "provider": rows[0]["provider"],
                "total_calls": str(total_calls),
                "succeeded": str(len(ok_rows)),
                "failed": str(failed_calls),
                "total_units": str(total_units),
                "total_cost_usd": f"{total_usd:.6f}",
                "total_cost_inr": f"{total_inr:.2f}",
                "total_cost_paise": str(total_paise),
                "cost_per_image_usd": f"{per_img_usd:.6f}",
                "cost_per_image_inr": f"{per_img_inr:.2f}",
                "cost_per_image_paise": str(per_img_paise),
                "avg_elapsed_sec": f"{avg_sec:.2f}",
            }
        )
    return summary


def write_summary_csv(cost_csv_path: Path, summary_csv_path: Path) -> list[dict[str, str]]:
    summary = summarize_cost_csv(cost_csv_path)
    if not summary:
        return []
    fieldnames = list(summary[0].keys())
    with summary_csv_path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(summary)
    return summary
