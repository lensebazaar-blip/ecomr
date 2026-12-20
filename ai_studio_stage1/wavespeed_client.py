"""WaveSpeedAI REST API v3 client (direct media upload, submit, poll with backoff, local download).

Follows WaveSpeedAI official docs:
- Upload:  POST https://api.wavespeed.ai/api/v3/media/uploads -> PUT to upload.url (no API key on PUT)
- Submit:  POST https://api.wavespeed.ai/api/v3/{model_id} (never auto-retried on unclear failure)
- Poll:    GET  https://api.wavespeed.ai/api/v3/predictions/{id}/result (interval >= 2s, retry 429/5xx)
"""

from __future__ import annotations

import mimetypes
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from .config import ModelSpec, RateLimitConfig

WAVESPEED_BASE_URL = "https://api.wavespeed.ai/api/v3"
TERMINAL_FAILURE_STATUSES = {"failed", "cancelled", "timeout", "deleted"}


class WaveSpeedError(RuntimeError):
    """Raised when a WaveSpeed API call fails."""

    def __init__(self, message: str, *, status_code: int | None = None, retryable: bool = False) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.retryable = retryable


class RateLimiter:
    """Simple thread-safe sliding-window requests-per-minute limiter."""

    def __init__(self, max_rpm: int) -> None:
        self.max_rpm = max_rpm
        self._timestamps: deque[float] = deque()
        self._lock = threading.Lock()

    def acquire(self) -> None:
        while True:
            with self._lock:
                now = time.monotonic()
                while self._timestamps and now - self._timestamps[0] >= 60.0:
                    self._timestamps.popleft()
                if len(self._timestamps) < self.max_rpm:
                    self._timestamps.append(now)
                    return
                wait_for = 60.0 - (now - self._timestamps[0]) + 0.05
            time.sleep(min(wait_for, 5.0))


@dataclass(frozen=True)
class PredictionResult:
    task_id: str
    status: str
    output_urls: list[str]
    inference_ms: int | None
    elapsed_sec: float


class WaveSpeedClient:
    """Minimal, explicit HTTP client for WaveSpeedAI v3."""

    def __init__(
        self,
        api_key: str,
        rate_limits: RateLimitConfig | None = None,
        base_url: str = WAVESPEED_BASE_URL,
        http_client: httpx.Client | None = None,
    ) -> None:
        self._api_key = api_key
        self.rate_limits = rate_limits or RateLimitConfig()
        self.base_url = base_url.rstrip("/")
        self._limiter = RateLimiter(self.rate_limits.max_rpm)
        self._owns_client = http_client is None
        self._client = http_client or httpx.Client(timeout=httpx.Timeout(60.0, connect=10.0))

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> "WaveSpeedClient":
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

    def _auth_headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }

    def upload_file(self, file_path: Path) -> str:
        """Upload a local image via WaveSpeed's direct-upload ticket flow and return download_url."""
        data = file_path.read_bytes()
        content_type = mimetypes.guess_type(file_path.name)[0] or "application/octet-stream"

        self._limiter.acquire()
        ticket_resp = self._client.post(
            f"{self.base_url}/media/uploads",
            headers=self._auth_headers(),
            json={
                "filename": file_path.name,
                "size": len(data),
                "content_type": content_type,
            },
        )
        if ticket_resp.status_code >= 400:
            raise WaveSpeedError(
                f"Upload ticket failed ({ticket_resp.status_code}): {ticket_resp.text[:300]}",
                status_code=ticket_resp.status_code,
                retryable=ticket_resp.status_code in (429, 500, 502, 503, 504),
            )

        body = ticket_resp.json()
        ticket_data = body.get("data", body)
        upload_info = ticket_data["upload"]
        upload_url = upload_info["url"]
        upload_headers = dict(upload_info.get("headers") or {})
        download_url = ticket_data["download_url"]

        # Important: never send the WaveSpeed API key to the storage PUT URL.
        put_resp = self._client.put(upload_url, headers=upload_headers, content=data)
        if put_resp.status_code >= 400:
            raise WaveSpeedError(
                f"Direct file PUT failed ({put_resp.status_code}): {put_resp.text[:300]}",
                status_code=put_resp.status_code,
                retryable=put_resp.status_code in (429, 500, 502, 503, 504),
            )
        return str(download_url)

    def submit_prediction(self, model: ModelSpec, image_url: str, prompt: str) -> str:
        """Submit one prediction. Never auto-retry on unclear failure to avoid double-billing."""
        payload = model.build_payload(image_url=image_url, prompt=prompt)
        self._limiter.acquire()
        resp = self._client.post(
            f"{self.base_url}/{model.model_id}",
            headers=self._auth_headers(),
            json=payload,
        )
        if resp.status_code == 429:
            retry_after = float(resp.headers.get("Retry-After", "5"))
            raise WaveSpeedError(
                f"Rate limited (429) on submit; Retry-After={retry_after}s",
                status_code=429,
                retryable=True,
            )
        if resp.status_code >= 400:
            # Ambiguous 5xx responses may have already created a billable task; never auto-retry submit.
            raise WaveSpeedError(
                f"Submit failed ({resp.status_code}): {resp.text[:300]}",
                status_code=resp.status_code,
                retryable=False,
            )
        body = resp.json()
        task = body.get("data", body)
        task_id = task.get("id", "")
        if not task_id:
            raise WaveSpeedError(f"Submit response missing task id: {body}", retryable=False)
        return str(task_id)

    def poll_result(self, task_id: str) -> PredictionResult:
        """Poll GET /predictions/{task_id}/result until completed or terminal failure."""
        started = time.monotonic()
        url = f"{self.base_url}/predictions/{task_id}/result"
        interval = self.rate_limits.poll_interval_sec
        backoff = interval

        while True:
            elapsed = time.monotonic() - started
            if elapsed > self.rate_limits.max_poll_wait_sec:
                raise WaveSpeedError(
                    f"Polling timed out after {elapsed:.1f}s for task {task_id}",
                    retryable=False,
                )

            try:
                self._limiter.acquire()
                resp = self._client.get(url, headers={"Authorization": f"Bearer {self._api_key}"})
            except httpx.HTTPError as exc:
                time.sleep(min(backoff, 15.0))
                backoff = min(backoff * 1.5, 15.0)
                continue

            if resp.status_code in (429, 500, 502, 503, 504):
                retry_after = float(resp.headers.get("Retry-After", str(backoff)))
                time.sleep(min(max(retry_after, 2.0), 30.0))
                backoff = min(backoff * 1.5, 15.0)
                continue

            if resp.status_code >= 400:
                raise WaveSpeedError(
                    f"Poll failed ({resp.status_code}) for {task_id}: {resp.text[:300]}",
                    status_code=resp.status_code,
                    retryable=False,
                )

            body = resp.json()
            data = body.get("data", body)
            status = str(data.get("status", "")).lower()

            if status == "completed":
                outputs = [str(u) for u in (data.get("outputs") or [])]
                timings = data.get("timings") or {}
                inf_ms = timings.get("inference")
                return PredictionResult(
                    task_id=task_id,
                    status="completed",
                    output_urls=outputs,
                    inference_ms=int(inf_ms) if inf_ms is not None else None,
                    elapsed_sec=time.monotonic() - started,
                )

            if status in TERMINAL_FAILURE_STATUSES:
                err_msg = data.get("error") or f"Task ended with status '{status}'"
                raise WaveSpeedError(
                    f"Task {task_id} failed ({status}): {err_msg}",
                    retryable=status in ("timeout", "failed"),
                )

            time.sleep(interval)

    def download_output(self, output_url: str) -> bytes:
        """Download WaveSpeed output bytes so we store locally and never expose WaveSpeed URLs."""
        resp = self._client.get(output_url)
        if resp.status_code >= 400:
            raise WaveSpeedError(
                f"Output download failed ({resp.status_code})",
                status_code=resp.status_code,
                retryable=resp.status_code in (429, 500, 502, 503, 504),
            )
        return resp.content
