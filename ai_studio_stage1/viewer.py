"""Side-by-side comparison and cost dashboard for Ecomr AI Studio Stage 1."""

from __future__ import annotations

import html
import json
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, HTMLResponse

from .config import DEFAULT_OUTPUT_DIR


def create_app(output_root: Path = DEFAULT_OUTPUT_DIR) -> FastAPI:
    app = FastAPI(title="Ecomr AI Studio — Stage 1 Viewer")
    resolved_root = output_root.resolve()

    def list_runs() -> list[str]:
        if not resolved_root.exists():
            return []
        runs = [
            p.name
            for p in resolved_root.iterdir()
            if p.is_dir() and (p / "manifest.json").is_file()
        ]
        return sorted(runs, reverse=True)

    def load_manifest(run_id: str) -> tuple[Path, dict[str, Any]]:
        run_dir = (resolved_root / run_id).resolve()
        if run_dir.parent != resolved_root or not (run_dir / "manifest.json").is_file():
            raise HTTPException(status_code=404, detail="Run not found")
        return run_dir, json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))

    @app.get("/health")
    def health() -> dict[str, Any]:
        return {"status": "ok", "runs": len(list_runs())}

    @app.get("/runs/{run_id}/cost_log.csv")
    def download_cost_csv(run_id: str) -> FileResponse:
        run_dir, _ = load_manifest(run_id)
        csv_file = run_dir / "cost_log.csv"
        if not csv_file.is_file():
            raise HTTPException(status_code=404, detail="cost_log.csv not found")
        return FileResponse(csv_file, media_type="text/csv", filename=f"{run_id}-cost_log.csv")

    @app.get("/runs/{run_id}/summary_by_model.csv")
    def download_summary_csv(run_id: str) -> FileResponse:
        run_dir, _ = load_manifest(run_id)
        csv_file = run_dir / "summary_by_model.csv"
        if not csv_file.is_file():
            raise HTTPException(status_code=404, detail="summary_by_model.csv not found")
        return FileResponse(csv_file, media_type="text/csv", filename=f"{run_id}-summary.csv")

    @app.get("/runs/{run_id}/files/{rel_path:path}")
    def serve_local_file(run_id: str, rel_path: str) -> FileResponse:
        run_dir, _ = load_manifest(run_id)
        target = (run_dir / rel_path).resolve()
        try:
            target.relative_to(run_dir)
        except ValueError as exc:
            raise HTTPException(status_code=403, detail="Invalid file path") from exc
        if not target.is_file():
            raise HTTPException(status_code=404, detail="File not found")
        return FileResponse(target)

    @app.get("/", response_class=HTMLResponse)
    def index(run: str | None = Query(default=None), q: str = Query(default="")) -> HTMLResponse:
        runs = list_runs()
        if not runs:
            return HTMLResponse(
                "<html><body style='font-family:sans-serif;padding:2rem'>"
                "<h1>Ecomr AI Studio — Stage 1</h1>"
                "<p>No runs found yet. Execute <code>python -m ai_studio_stage1.run_stage1 --dry-run</code> first.</p>"
                "</body></html>"
            )

        selected_run = run if run in runs else runs[0]
        run_dir, manifest = load_manifest(selected_run)
        is_live = manifest.get("mode") == "live"
        badge_bg = "#15803d" if is_live else "#b45309"
        badge_label = "LIVE WAVESPEED RUN" if is_live else "DRY-RUN (ZERO SPEND)"

        run_options = "".join(
            f"<option value='{html.escape(r)}' {'selected' if r == selected_run else ''}>{html.escape(r)}</option>"
            for r in runs
        )

        summary_rows_html = ""
        for row in manifest.get("summary", []):
            summary_rows_html += (
                "<tr>"
                f"<td><strong>{html.escape(row['model_slug'])}</strong><br>"
                f"<span class='muted'>{html.escape(row['model_id'])}</span></td>"
                f"<td>{html.escape(row['succeeded'])}/{html.escape(row['total_calls'])}</td>"
                f"<td>${html.escape(row['cost_per_image_usd'])}</td>"
                f"<td><strong>₹{html.escape(row['cost_per_image_inr'])}</strong> "
                f"<span class='muted'>({html.escape(row['cost_per_image_paise'])} paise)</span></td>"
                f"<td>${html.escape(row['total_cost_usd'])} / ₹{html.escape(row['total_cost_inr'])}</td>"
                f"<td>{html.escape(row['avg_elapsed_sec'])}s</td>"
                "</tr>"
            )

        models = manifest.get("models", [])
        skus = manifest.get("skus", [])
        q_clean = q.strip().lower()
        if q_clean:
            skus = [s for s in skus if q_clean in s["sku_id"].lower()]

        model_headers = "".join(
            f"<th>{html.escape(m['display_name'])}<br><span class='muted'>${html.escape(m['unit_price_usd'])}/img</span></th>"
            for m in models
        )

        sku_rows_html = ""
        run_q = quote(selected_run, safe="")
        for sku in skus:
            sid = sku["sku_id"]
            fname = sku["filename"]
            orig_url = f"/runs/{run_q}/files/originals/{quote(fname, safe='')}"
            cells = [
                f"<td><div class='sku-tag'>{html.escape(sid)}</div>"
                f"<img src='{html.escape(orig_url)}' alt='{html.escape(sid)} original' loading='lazy'></td>"
            ]
            for m in models:
                rel = f"images/{sid}/{m['slug']}.jpg"
                if (run_dir / rel).is_file():
                    img_url = f"/runs/{run_q}/files/{quote(rel, safe='/')}"
                    cells.append(
                        f"<td><img src='{html.escape(img_url)}' alt='{html.escape(sid)} {html.escape(m['slug'])}' loading='lazy'></td>"
                    )
                else:
                    cells.append("<td class='missing'>Failed / Missing</td>")
            sku_rows_html += f"<tr>{''.join(cells)}</tr>"

        page = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width,initial-scale=1">
  <title>Ecomr AI Studio — Stage 1 ({html.escape(selected_run)})</title>
  <style>
    :root {{ --bg:#f8fafc; --card:#ffffff; --ink:#0f172a; --muted:#64748b; --line:#e2e8f0; --accent:#2563eb; }}
    * {{ box-sizing:border-box; }}
    body {{ margin:0; font-family:system-ui,-apple-system,sans-serif; background:var(--bg); color:var(--ink); }}
    header {{ background:#0f172a; color:#fff; padding:16px 24px; display:flex; flex-wrap:wrap; align-items:center; justify-content:space-between; gap:12px; }}
    header h1 {{ margin:0; font-size:18px; }}
    .badge {{ display:inline-block; padding:4px 10px; border-radius:999px; font-size:12px; font-weight:600; background:{badge_bg}; color:#fff; }}
    main {{ max-width:1400px; margin:0 auto; padding:20px 24px 48px; }}
    .bar {{ display:flex; flex-wrap:wrap; gap:12px; align-items:center; justify-content:space-between; margin-bottom:16px; }}
    .controls {{ display:flex; gap:8px; align-items:center; flex-wrap:wrap; }}
    select, input, button, a.btn {{ font:inherit; font-size:13px; padding:7px 11px; border-radius:6px; border:1px solid var(--line); background:#fff; color:var(--ink); text-decoration:none; }}
    button, a.btn.primary {{ background:var(--accent); color:#fff; border-color:var(--accent); cursor:pointer; }}
    .card {{ background:var(--card); border:1px solid var(--line); border-radius:10px; padding:16px; margin-bottom:20px; overflow-x:auto; }}
    table {{ width:100%; border-collapse:collapse; font-size:13px; }}
    th, td {{ text-align:left; padding:10px; border-bottom:1px solid var(--line); vertical-align:top; }}
    th {{ background:#f1f5f9; font-weight:600; }}
    .muted {{ color:var(--muted); font-size:12px; font-weight:400; }}
    .compare img {{ width:100%; max-width:260px; aspect-ratio:1/1; object-fit:contain; background:#fff; border:1px solid var(--line); border-radius:6px; display:block; }}
    .sku-tag {{ font-weight:600; margin-bottom:6px; font-size:13px; }}
    .missing {{ color:#b91c1c; font-weight:600; }}
    .prompt-box {{ font-size:12px; color:var(--muted); margin-top:8px; }}
  </style>
</head>
<body>
  <header>
    <div>
      <h1>Ecomr AI Studio — Phase 1 Stage 1 (Side-by-Side &amp; Cost Bench)</h1>
      <div class="muted" style="color:#cbd5e1">LensBazaar SKUs · Local storage only (WaveSpeed URLs never exposed) · IT Rules 2026 AI-generated labelled</div>
    </div>
    <span class="badge">{badge_label}</span>
  </header>
  <main>
    <div class="bar">
      <form class="controls" method="get" action="/">
        <label>Run: <select name="run" onchange="this.form.submit()">{run_options}</select></label>
        <input type="search" name="q" value="{html.escape(q)}" placeholder="Filter SKU (e.g. 28)">
        <button type="submit">Filter</button>
      </form>
      <div class="controls">
        <a class="btn primary" href="/runs/{html.escape(selected_run)}/cost_log.csv">Download cost_log.csv</a>
        <a class="btn" href="/runs/{html.escape(selected_run)}/summary_by_model.csv">Download summary_by_model.csv</a>
      </div>
    </div>

    <div class="card">
      <h2 style="margin:0 0 10px;font-size:15px">Cost per Image to the Paisa (USD/INR = ₹{html.escape(str(manifest.get('usd_inr_rate', '85.00')))})</h2>
      <table>
        <thead>
          <tr><th>Model</th><th>OK / Calls</th><th>Cost / Image (USD)</th><th>Cost / Image (INR)</th><th>Total Batch Cost</th><th>Avg Time</th></tr>
        </thead>
        <tbody>{summary_rows_html}</tbody>
      </table>
      <div class="prompt-box"><strong>Prompt:</strong> {html.escape(str(manifest.get('prompt', '')))}</div>
    </div>

    <div class="card">
      <h2 style="margin:0 0 10px;font-size:15px">Side-by-Side Comparison ({len(skus)} SKUs)</h2>
      <table class="compare">
        <thead>
          <tr><th>Original LensBazaar SKU</th>{model_headers}</tr>
        </thead>
        <tbody>{sku_rows_html}</tbody>
      </table>
    </div>
  </main>
</body>
</html>"""
        return HTMLResponse(page)

    return app


app = create_app()
