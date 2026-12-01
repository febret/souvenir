#!/usr/bin/env python3
"""Install the ComfyUI models Souvenir needs on the remote GPU host.

Souvenir keeps no inference models locally. The ComfyUI server on ``delphi``
runs BiRefNet background removal and Depth Anything 3 depth estimation, so its
``models/`` tree must contain:

  background_removal/birefnet.safetensors
  geometry_estimation/depth_anything_3_mono_large.safetensors  (default)

This script checks the server over HTTP, verifies the files over SSH, downloads
missing files on the remote host with curl, and reports what is still missing
(including a ComfyUI service restart hint if the model combo has not refreshed).

Examples
--------
    python scripts/install_comfyui_models.py --check
    python scripts/install_comfyui_models.py
    python scripts/install_comfyui_models.py --depth-model depth_anything_3_small.safetensors
    SOUVENIR_COMFYUI_URL=http://192.168.1.20:8188 python scripts/install_comfyui_models.py

The remote ComfyUI is provisioned by the sibling ``delphi-comfyui`` project;
this script only ensures the extra model files Souvenir relies on are present.
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from server.config import (  # noqa: E402
    COMFYUI_DEPTH_MODEL_ENV,
    COMFYUI_MASK_MODEL_ENV,
    COMFYUI_SPLAT_MODEL_ENV,
    COMFYUI_URL_ENV,
    DEFAULT_COMFYUI_DEPTH_MODEL,
    DEFAULT_COMFYUI_MASK_MODEL,
    DEFAULT_COMFYUI_SPLAT_MODEL,
    DEFAULT_COMFYUI_URL,
    comfyui_settings,
)

HF = "https://huggingface.co"
DA3_REPO = f"{HF}/Comfy-Org/Depth-Anything-3/resolve/main/geometry_estimation"
TRIPOSPLAT_REPO = f"{HF}/VAST-AI/TripoSplat/resolve/main"
DEPTH_MODELS = {
    "depth_anything_3_mono_large.safetensors": f"{DA3_REPO}/depth_anything_3_mono_large.safetensors",
    "depth_anything_3_metric_large.safetensors": f"{DA3_REPO}/depth_anything_3_metric_large.safetensors",
    "depth_anything_3_base.safetensors": f"{DA3_REPO}/depth_anything_3_base.safetensors",
    "depth_anything_3_small.safetensors": f"{DA3_REPO}/depth_anything_3_small.safetensors",
}
MASK_MODELS = {
    "birefnet.safetensors": (
        f"{HF}/Comfy-Org/BiRefNet/resolve/main/background_removal/birefnet.safetensors"
    ),
}
SPLAT_MODELS = {
    "triposplat_fp16.safetensors": {
        "diffusion_models/triposplat_fp16.safetensors": f"{TRIPOSPLAT_REPO}/diffusion_models/triposplat_fp16.safetensors",
        "clip_vision/dino_v3_vit_h.safetensors": f"{TRIPOSPLAT_REPO}/clip_vision/dino_v3_vit_h.safetensors",
        "vae/triposplat_vae_decoder_fp16.safetensors": f"{TRIPOSPLAT_REPO}/vae/triposplat_vae_decoder_fp16.safetensors",
        "vae/flux2-vae.safetensors": f"{TRIPOSPLAT_REPO}/vae/flux2-vae.safetensors",
    },
}
REQUIRED_NODES = (
    "LoadImage",
    "LoadBackgroundRemovalModel",
    "RemoveBackground",
    "MaskToImage",
    "PreviewImage",
    "LoadDA3Model",
    "DA3Inference",
    "DA3Render",
    "TripoSplatPreprocessImage",
    "TripoSplatConditioning",
    "VAEDecodeTripoSplat",
    "SplatToFile3D",
    "SaveGLB",
)


def _base_url(value: str) -> str:
    parsed = urllib.parse.urlsplit(value.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise SystemExit(f"invalid ComfyUI URL: {value!r}")
    return f"{parsed.scheme}://{parsed.netloc}"


def _json(url: str, *, method: str = "GET", payload: dict | None = None) -> object:
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(request, timeout=60) as response:
        raw = response.read()
    return json.loads(raw) if raw else {}


def _ssh(ssh_command: str, target: str, command: str, *, timeout: int = 120) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            ssh_command,
            "-o",
            "BatchMode=yes",
            "-o",
            "ConnectTimeout=15",
            target,
            command,
        ],
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def _remote_home(ssh_command: str, target: str) -> str:
    result = _ssh(ssh_command, target, 'printf %s "$HOME"')
    home = result.stdout.strip()
    if result.returncode != 0 or not home.startswith("/"):
        detail = result.stderr.strip() or result.stdout.strip() or "no response"
        raise SystemExit(f"could not resolve the remote home directory: {detail}")
    return home


def _remote_size(ssh_command: str, target: str, remote_path: str) -> int:
    result = _ssh(
        ssh_command,
        target,
        f'if [ -s {shlex.quote(remote_path)} ]; then stat -c %s {shlex.quote(remote_path)}; else echo 0; fi',
    )
    if result.returncode != 0:
        return 0
    try:
        return int(result.stdout.strip() or "0")
    except ValueError:
        return 0


def _expected_size(url: str) -> int | None:
    request = urllib.request.Request(url, method="HEAD")
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            value = response.headers.get("Content-Length")
    except (urllib.error.URLError, OSError):
        return None
    try:
        return int(value) if value is not None else None
    except ValueError:
        return None


def _download(ssh_command: str, target: str, url: str, remote_path: str) -> int:
    command = (
        f'mkdir -p "$(dirname {shlex.quote(remote_path)})" && '
        "curl -fL -C - --retry 10 --retry-all-errors --retry-delay 5 "
        f"--connect-timeout 30 -o {shlex.quote(remote_path)} {shlex.quote(url)}"
    )
    result = _ssh(ssh_command, target, command, timeout=3600)
    if result.returncode != 0:
        detail = result.stderr.strip() or result.stdout.strip()
        print(f"  download failed: {detail}", file=sys.stderr)
    return result.returncode


def _combo_options(object_info: dict, node: str, field: str) -> list[str]:
    node_info = object_info.get(node)
    if not isinstance(node_info, dict):
        return []
    inputs = node_info.get("input")
    if not isinstance(inputs, dict):
        return []
    required = inputs.get("required")
    if not isinstance(required, dict):
        return []
    spec = required.get(field)
    if not isinstance(spec, list) or not spec:
        return []
    if len(spec) >= 2 and isinstance(spec[1], dict):
        options = spec[1].get("options")
        if isinstance(options, list):
            return [str(item) for item in options]
    if isinstance(spec[0], list):
        return [str(item) for item in spec[0]]
    return []


def _selected_models(args: argparse.Namespace) -> dict[str, str]:
    if args.mask_model not in MASK_MODELS:
        raise SystemExit(
            f"unknown mask model {args.mask_model!r}; known: {', '.join(sorted(MASK_MODELS))}"
        )
    if args.depth_model not in DEPTH_MODELS:
        raise SystemExit(
            f"unknown depth model {args.depth_model!r}; known: {', '.join(sorted(DEPTH_MODELS))}"
        )
    if args.splat_model not in SPLAT_MODELS:
        raise SystemExit(
            f"unknown splat model {args.splat_model!r}; known: {', '.join(sorted(SPLAT_MODELS))}"
        )
    selected = {
        f"background_removal/{args.mask_model}": MASK_MODELS[args.mask_model],
        f"geometry_estimation/{args.depth_model}": DEPTH_MODELS[args.depth_model],
    }
    selected.update(SPLAT_MODELS[args.splat_model])
    return selected


def main() -> int:
    settings = comfyui_settings()
    parser = argparse.ArgumentParser(
        description="Install Souvenir's ComfyUI models on the remote GPU host.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--url", default=os.environ.get(COMFYUI_URL_ENV, settings.base_url),
                        help=f"ComfyUI base URL (default: {DEFAULT_COMFYUI_URL})")
    parser.add_argument("--host", default="delphi", help="SSH host (default: delphi)")
    parser.add_argument("--user", default="febret", help="SSH user (default: febret)")
    parser.add_argument("--ssh", default=os.environ.get("SOUVENIR_COMFYUI_SSH", "ssh"),
                        help="ssh executable (default: ssh)")
    parser.add_argument("--models-dir", default=os.environ.get("SOUVENIR_COMFYUI_MODELS_DIR"),
                        help="remote ComfyUI models directory (default: <remote home>/.local/share/ComfyUI/models)")
    parser.add_argument("--output-dir", default=os.environ.get("SOUVENIR_COMFYUI_OUTPUT_DIR"),
                        help="remote ComfyUI output directory used by --clean-splat-outputs")
    parser.add_argument("--mask-model", default=os.environ.get(COMFYUI_MASK_MODEL_ENV, DEFAULT_COMFYUI_MASK_MODEL),
                        help=f"BiRefNet model file (default: {DEFAULT_COMFYUI_MASK_MODEL})")
    parser.add_argument("--depth-model", default=os.environ.get(COMFYUI_DEPTH_MODEL_ENV, DEFAULT_COMFYUI_DEPTH_MODEL),
                        help=f"Depth Anything 3 model file (default: {DEFAULT_COMFYUI_DEPTH_MODEL})")
    parser.add_argument("--splat-model", default=os.environ.get(COMFYUI_SPLAT_MODEL_ENV, DEFAULT_COMFYUI_SPLAT_MODEL),
                        help=f"TripoSplat model file (default: {DEFAULT_COMFYUI_SPLAT_MODEL})")
    parser.add_argument("--check", action="store_true", help="only verify; do not download anything")
    parser.add_argument("--force", action="store_true", help="re-download models even when present")
    parser.add_argument("--clean-splat-outputs", action="store_true",
                        help="delete ComfyUI's output/souvenir tree (downloaded Souvenir splats)")
    parser.add_argument("--list-models", action="store_true", help="list known model files and exit")
    args = parser.parse_args()

    if args.list_models:
        print("mask models:")
        for name, url in MASK_MODELS.items():
            print(f"  {name}\n    {url}")
        print("depth models:")
        for name, url in DEPTH_MODELS.items():
            print(f"  {name}\n    {url}")
        print("splat models (all required files):")
        for name, files in SPLAT_MODELS.items():
            print(f"  {name}")
            for destination, url in files.items():
                print(f"    {destination}\n      {url}")
        return 0

    base_url = _base_url(args.url)
    print(f"ComfyUI: {base_url}")
    try:
        stats = _json(f"{base_url}/system_stats")
    except (urllib.error.URLError, OSError, json.JSONDecodeError) as error:
        print(f"error: ComfyUI is not reachable at {base_url}: {error}", file=sys.stderr)
        return 1
    version = ((stats.get("system") or {}).get("comfyui_version")) if isinstance(stats, dict) else None
    if version:
        print(f"  ComfyUI version: {version}")

    try:
        object_info = _json(f"{base_url}/object_info")
    except (urllib.error.URLError, OSError, json.JSONDecodeError) as error:
        print(f"error: could not read /object_info: {error}", file=sys.stderr)
        return 1
    if not isinstance(object_info, dict):
        print("error: /object_info returned an unexpected response", file=sys.stderr)
        return 1
    missing_nodes = [node for node in REQUIRED_NODES if node not in object_info]
    if missing_nodes:
        print(
            "error: ComfyUI is missing required nodes: "
            + ", ".join(missing_nodes)
            + "\n       Update ComfyUI (Depth Anything 3 and BiRefNet nodes are core).",
            file=sys.stderr,
        )
        return 1
    print("  required nodes: ok")

    target = f"{args.user}@{args.host}"
    remote_home = _remote_home(args.ssh, target)
    models_dir = args.models_dir or f"{remote_home}/.local/share/ComfyUI/models"
    models_dir = models_dir.replace("$HOME", remote_home).replace("~", remote_home, 1)
    print(f"  remote models: {models_dir}")
    output_dir = args.output_dir or f"{remote_home}/.local/share/ComfyUI/output"
    output_dir = output_dir.replace("$HOME", remote_home).replace("~", remote_home, 1)

    failures = 0
    for relative, url in _selected_models(args).items():
        remote_path = f"{models_dir}/{relative}"
        expected = _expected_size(url)
        current = _remote_size(args.ssh, target, remote_path)
        if args.force and not args.check and current:
            _ssh(args.ssh, target, f"rm -f {shlex.quote(remote_path)}")
            current = 0
        if current:
            size_text = f"{current / (1024 * 1024):.1f} MiB"
            if expected is not None and expected != current:
                print(
                    f"  warning: {relative} is {size_text}, expected "
                    f"{expected / (1024 * 1024):.1f} MiB; use --force to re-download"
                )
                failures += 1
            else:
                print(f"  present: {relative} ({size_text})")
            continue
        if args.check:
            print(f"  MISSING: {relative}")
            failures += 1
            continue
        label = f"{expected / (1024 * 1024):.1f} MiB" if expected else "unknown size"
        print(f"  downloading {relative} ({label}) ...")
        if _download(args.ssh, target, url, remote_path) != 0:
            failures += 1
            continue
        current = _remote_size(args.ssh, target, remote_path)
        if not current:
            print(f"  error: {relative} is still missing after download", file=sys.stderr)
            failures += 1
        else:
            print(f"  installed: {relative} ({current / (1024 * 1024):.1f} MiB)")

    try:
        refreshed = _json(f"{base_url}/object_info")
    except (urllib.error.URLError, OSError, json.JSONDecodeError):
        refreshed = None
    if isinstance(refreshed, dict):
        object_info = refreshed

    depth_options = _combo_options(object_info, "LoadDA3Model", "model_name")
    background_options = _combo_options(object_info, "LoadBackgroundRemovalModel", "bg_removal_name")
    if args.depth_model not in depth_options:
        print(
            "  note: ComfyUI has not listed the depth model yet; restart the service if that persists:\n"
            f"        ssh {target} 'systemctl --user restart comfyui@8188.service'",
        )
    if args.mask_model not in background_options:
        print(
            "  note: ComfyUI has not listed the background-removal model yet; "
            "restart the service if that persists.",
        )
    splat_options = _combo_options(object_info, "UNETLoader", "unet_name")
    if args.splat_model not in splat_options:
        print(
            "  note: ComfyUI has not listed the TripoSplat model yet; restart the service if that persists.",
        )

    if args.clean_splat_outputs:
        splat_outputs = f"{output_dir}/souvenir"
        result = _ssh(
            args.ssh,
            target,
            f'if [ -d {shlex.quote(splat_outputs)} ]; then du -sh {shlex.quote(splat_outputs)}; '
            f'rm -rf {shlex.quote(splat_outputs)} && echo cleaned; else echo "no Souvenir splat outputs"; fi',
        )
        if result.returncode != 0:
            print(f"  error: could not clean {splat_outputs}: {result.stderr.strip()}", file=sys.stderr)
            failures += 1
        else:
            print(f"  output cleanup: {result.stdout.strip()}")

    if failures:
        print(f"\n{failures} model check(s) failed.", file=sys.stderr)
        return 1
    print("\nAll required ComfyUI models are installed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
