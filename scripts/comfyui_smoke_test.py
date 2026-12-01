#!/usr/bin/env python3
"""Smoke-test Souvenir's remote ComfyUI mask and depth pipelines.

Runs the two generators used by the server against one local image and writes
the returned PNGs. Use it to verify a freshly provisioned ``delphi`` backend or
to diagnose GPU/network problems without starting the web server.

    python scripts/comfyui_smoke_test.py --image sample.jpg
    python scripts/comfyui_smoke_test.py --image sample.jpg --outdir build/smoke
    python scripts/comfyui_smoke_test.py --check
    SOUVENIR_COMFYUI_URL=http://192.168.1.20:8188 python scripts/comfyui_smoke_test.py --check
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from server.auto_depth import ComfyUiAutoDepthGenerator  # noqa: E402
from server.auto_mask import ComfyUiAutoMaskGenerator  # noqa: E402
from server.auto_splat import ComfyUiAutoSplatGenerator  # noqa: E402
from server.comfyui import ComfyUiClient  # noqa: E402
from server.config import COMFYUI_URL_ENV, comfyui_settings  # noqa: E402

REQUIRED_NODES = (
    "LoadImage",
    "RemoveBackground",
    "MaskToImage",
    "LoadDA3Model",
    "DA3Inference",
    "DA3Render",
    "TripoSplatPreprocessImage",
    "TripoSplatConditioning",
    "VAEDecodeTripoSplat",
    "SplatToFile3D",
    "SaveGLB",
)


def _check(client: ComfyUiClient, mask_model: str, depth_model: str, splat_model: str) -> int:
    stats = client.system_stats()
    version = (stats.get("system") or {}).get("comfyui_version")
    print(f"ComfyUI {client.base_url}: version {version or 'unknown'}")
    object_info = client.object_info()
    missing = [node for node in REQUIRED_NODES if node not in object_info]
    if missing:
        print(f"missing nodes: {', '.join(missing)}", file=sys.stderr)
        return 1
    print("required nodes: ok")
    checks = (
        ("LoadBackgroundRemovalModel", "bg_removal_name", mask_model),
        ("LoadDA3Model", "model_name", depth_model),
        ("UNETLoader", "unet_name", splat_model),
    )
    failed = False
    for node, field, expected in checks:
        options = (((object_info.get(node) or {}).get("input") or {}).get("required") or {}).get(field)
        values = []
        if isinstance(options, list) and len(options) >= 2 and isinstance(options[1], dict):
            values = options[1].get("options") or options[0]
        elif isinstance(options, list):
            values = options[0]
        if expected not in values:
            print(f"model not listed: {expected} (run scripts/install_comfyui_models.py)", file=sys.stderr)
            failed = True
        else:
            print(f"model: {expected}")
    return 1 if failed else 0


def main() -> int:
    settings = comfyui_settings()
    parser = argparse.ArgumentParser(description="Smoke-test the ComfyUI mask/depth pipelines.")
    parser.add_argument("--image", type=Path, help="source image for the mask and depth runs")
    parser.add_argument("--outdir", type=Path, default=Path("."), help="where to write results")
    parser.add_argument("--url", default=os.environ.get(COMFYUI_URL_ENV, settings.base_url))
    parser.add_argument("--mask-model", default=settings.mask_model)
    parser.add_argument("--depth-model", default=settings.depth_model)
    parser.add_argument("--splat-model", default=settings.splat_model)
    parser.add_argument("--max-resolution", type=int, default=512)
    parser.add_argument("--splat", action="store_true", help="also run the slower image-to-splat pipeline")
    parser.add_argument("--check", action="store_true", help="only verify the backend and models")
    args = parser.parse_args()

    client = ComfyUiClient(args.url, timeout=settings.timeout)
    print(f"ComfyUI: {client.base_url}")
    try:
        checked = _check(client, args.mask_model, args.depth_model, args.splat_model)
    except Exception as error:  # noqa: BLE001 - CLI boundary
        print(f"error: {error}", file=sys.stderr)
        return 1
    if args.check or checked != 0:
        return checked
    if args.image is None:
        parser.error("--image is required unless --check is used")
    if not args.image.is_file():
        print(f"error: image not found: {args.image}", file=sys.stderr)
        return 1

    args.outdir.mkdir(parents=True, exist_ok=True)
    stem = args.image.stem
    mask_generator = ComfyUiAutoMaskGenerator(client=client, model=args.mask_model)
    depth_generator = ComfyUiAutoDepthGenerator(client=client, model=args.depth_model)
    splat_generator = ComfyUiAutoSplatGenerator(client=client, model=args.splat_model) if args.splat else None
    try:
        started = time.monotonic()
        mask, mask_device = mask_generator.generate(
            args.image, max_dimension=args.max_resolution
        )
        mask_elapsed = time.monotonic() - started
        mask_path = args.outdir / f"{stem}-mask.png"
        mask_path.write_bytes(mask)
        print(f"mask:  {mask_path} ({len(mask)} bytes, {mask_elapsed:.1f}s, {mask_device})")

        started = time.monotonic()
        depth, depth_device = depth_generator.generate(
            args.image, max_dimension=args.max_resolution
        )
        depth_elapsed = time.monotonic() - started
        depth_path = args.outdir / f"{stem}-depth.png"
        depth_path.write_bytes(depth)
        print(f"depth: {depth_path} ({len(depth)} bytes, {depth_elapsed:.1f}s, {depth_device})")

        if splat_generator is not None:
            started = time.monotonic()
            splat, splat_mask, splat_device = splat_generator.generate(
                args.image, max_dimension=max(1024, args.max_resolution)
            )
            splat_elapsed = time.monotonic() - started
            splat_path = args.outdir / f"{stem}.spz"
            splat_path.write_bytes(splat)
            print(f"splat: {splat_path} ({len(splat)} bytes, {splat_elapsed:.1f}s, {splat_device})")
            if splat_mask is not None:
                splat_mask_path = args.outdir / f"{stem}-splat-mask.png"
                splat_mask_path.write_bytes(splat_mask)
                print(f"splat mask: {splat_mask_path} ({len(splat_mask)} bytes)")
    except Exception as error:  # noqa: BLE001 - CLI boundary
        print(f"error: {error}", file=sys.stderr)
        return 1
    finally:
        mask_generator.close()
        depth_generator.close()
        if splat_generator is not None:
            splat_generator.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
