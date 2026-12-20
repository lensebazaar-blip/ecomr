"""Helper to copy LensBazaar SKU photos into ai_studio_stage1/sample_skus/."""

from __future__ import annotations

import argparse
import glob
import shutil
from pathlib import Path

from .config import DEFAULT_INPUT_DIR


def main() -> int:
    parser = argparse.ArgumentParser(description="Stage LensBazaar SKU photos for Stage 1.")
    parser.add_argument(
        "--source",
        type=Path,
        default=Path("/home/ubuntu/repos/lb-apple-ios/LensBazaar/Assets.xcassets"),
        help="Directory containing product-*.imageset/photo.jpg or plain .jpg/.png SKU images.",
    )
    parser.add_argument("--dest", type=Path, default=DEFAULT_INPUT_DIR)
    parser.add_argument("--limit", type=int, default=20)
    args = parser.parse_args()

    args.dest.mkdir(parents=True, exist_ok=True)
    xcasset_imgs = sorted(glob.glob(str(args.source / "product-*.imageset" / "photo.jpg")))
    if xcasset_imgs:
        picked = xcasset_imgs[: args.limit]
        for img in picked:
            pid = img.split("product-")[1].split(".")[0]
            shutil.copy2(img, args.dest / f"LB-SKU-{pid}.jpg")
        print(f"Staged {len(picked)} LensBazaar SKUs into {args.dest}")
        return 0

    plain = sorted(
        p for p in args.source.iterdir()
        if p.is_file() and p.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp"}
    )[: args.limit]
    for p in plain:
        shutil.copy2(p, args.dest / p.name)
    print(f"Staged {len(plain)} images into {args.dest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
