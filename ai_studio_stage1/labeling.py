"""IT Rules 2026 AI-generated labelling (EXIF metadata + visible badge) and dry-run image preview."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw, ImageEnhance, ImageOps


def apply_ai_label(
    image_bytes: bytes,
    *,
    model_id: str,
    task_id: str,
    visible_badge: bool = True,
    badge_text: str = "AI-generated",
) -> bytes:
    """Embed AI-generated EXIF metadata and (optionally) a subtle corner badge."""
    with Image.open(BytesIO(image_bytes)) as img:
        rgb = img.convert("RGB")
        if visible_badge:
            rgb = _draw_corner_badge(rgb, badge_text)

        exif = rgb.getexif()
        # EXIF tags: 270 ImageDescription, 305 Software, 315 Artist
        exif[270] = f"AI-generated product image | model={model_id} | task={task_id}"
        exif[305] = "Ecomr AI Studio (AI-generated)"
        exif[315] = "Ecomr AI Studio"

        buf = BytesIO()
        rgb.save(buf, format="JPEG", quality=92, exif=exif.tobytes())
        return buf.getvalue()


def _draw_corner_badge(img: Image.Image, text: str) -> Image.Image:
    out = img.copy()
    draw = ImageDraw.Draw(out, "RGBA")
    w, h = out.size
    pad_x, pad_y = 10, 6
    bbox = draw.textbbox((0, 0), text)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    margin = max(8, min(w, h) // 40)
    x1 = max(margin, w - tw - pad_x * 2 - margin)
    y1 = max(margin, h - th - pad_y * 2 - margin)
    x2 = w - margin
    y2 = h - margin
    draw.rounded_rectangle([x1, y1, x2, y2], radius=6, fill=(15, 23, 42, 185))
    draw.text((x1 + pad_x, y1 + pad_y - 1), text, fill=(255, 255, 255, 240))
    return out


def make_dry_run_preview(source_path: Path, model_slug: str, model_id: str) -> bytes:
    """Create a deterministic local preview for --dry-run (no API call, zero spend)."""
    with Image.open(source_path) as img:
        rgb = ImageOps.contain(img.convert("RGB"), (800, 800))
        canvas = Image.new("RGB", (800, 800), (255, 255, 255))
        x = (800 - rgb.width) // 2
        y = (800 - rgb.height) // 2
        canvas.paste(rgb, (x, y))

        # Slight deterministic studio tone variation per model so side-by-side layout is clear
        if "dev" in model_slug:
            canvas = ImageEnhance.Contrast(canvas).enhance(1.06)
        elif "qwen" in model_slug:
            canvas = ImageEnhance.Sharpness(canvas).enhance(1.20)
            canvas = ImageEnhance.Brightness(canvas).enhance(1.03)
        elif "max" in model_slug:
            canvas = ImageEnhance.Color(canvas).enhance(1.08)
            canvas = ImageEnhance.Contrast(canvas).enhance(1.10)

        buf = BytesIO()
        canvas.save(buf, format="JPEG", quality=90)
        return apply_ai_label(
            buf.getvalue(),
            model_id=model_id,
            task_id=f"dry-run-{model_slug}",
            visible_badge=True,
            badge_text=f"DRY-RUN · AI-generated ({model_slug})",
        )
