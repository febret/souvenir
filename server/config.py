from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from .media import TRASH_DIRECTORY

MEDIA_HOME_ENV = "SOUVENIR_MEDIA_HOME"
COMMENTARY_DIR_ENV = "SOUVENIR_COMMENTARY_DIR"
PORT_ENV = "SOUVENIR_PORT"
UPLOAD_DIRNAME_ENV = "SOUVENIR_UPLOAD_DIRNAME"
COMFYUI_URL_ENV = "SOUVENIR_COMFYUI_URL"
COMFYUI_TIMEOUT_ENV = "SOUVENIR_COMFYUI_TIMEOUT"
COMFYUI_MASK_MODEL_ENV = "SOUVENIR_COMFYUI_MASK_MODEL"
COMFYUI_DEPTH_MODEL_ENV = "SOUVENIR_COMFYUI_DEPTH_MODEL"
COMFYUI_SPLAT_MODEL_ENV = "SOUVENIR_COMFYUI_SPLAT_MODEL"
DEFAULT_UPLOAD_DIRNAME = "uploads"
DEFAULT_COMFYUI_URL = "http://delphi:8188"
DEFAULT_COMFYUI_TIMEOUT = 300.0
DEFAULT_COMFYUI_MASK_MODEL = "birefnet.safetensors"
DEFAULT_COMFYUI_DEPTH_MODEL = "depth_anything_3_mono_large.safetensors"
DEFAULT_COMFYUI_SPLAT_MODEL = "triposplat_fp16.safetensors"
DEFAULT_COMFYUI_SPLAT_CLIP_VISION = "dino_v3_vit_h.safetensors"
DEFAULT_COMFYUI_SPLAT_VAE = "flux2-vae.safetensors"
DEFAULT_COMFYUI_SPLAT_DECODER = "triposplat_vae_decoder_fp16.safetensors"
LIBRARY_ID_PREFIX = "root-v1"


@dataclass(frozen=True)
class Settings:
    media_home: Path
    port: int = 8000
    commentary_dir: Path | None = None
    upload_dirname: str = DEFAULT_UPLOAD_DIRNAME


@dataclass(frozen=True)
class ComfyUiSettings:
    base_url: str = DEFAULT_COMFYUI_URL
    timeout: float = DEFAULT_COMFYUI_TIMEOUT
    mask_model: str = DEFAULT_COMFYUI_MASK_MODEL
    depth_model: str = DEFAULT_COMFYUI_DEPTH_MODEL
    splat_model: str = DEFAULT_COMFYUI_SPLAT_MODEL
    splat_clip_vision: str = DEFAULT_COMFYUI_SPLAT_CLIP_VISION
    splat_vae: str = DEFAULT_COMFYUI_SPLAT_VAE
    splat_decoder: str = DEFAULT_COMFYUI_SPLAT_DECODER


def library_id(media_home: str | Path) -> str:
    root = Path(media_home).expanduser().resolve()
    canonical_root = os.path.normcase(str(root))
    digest = hashlib.sha256(canonical_root.encode("utf-8")).hexdigest()
    return f"{LIBRARY_ID_PREFIX}:{digest[:24]}"


def load_settings() -> Settings:
    value = os.environ.get(MEDIA_HOME_ENV)
    if not value:
        raise RuntimeError(f"{MEDIA_HOME_ENV} is required")
    media_home = Path(value).expanduser().resolve()
    if not media_home.is_dir():
        raise RuntimeError(f"{MEDIA_HOME_ENV} must be an existing directory: {media_home}")
    port_value = os.environ.get(PORT_ENV, "8000")
    try:
        port = int(port_value)
    except ValueError as error:
        raise RuntimeError(f"{PORT_ENV} must be an integer") from error
    if not 1 <= port <= 65535:
        raise RuntimeError(f"{PORT_ENV} must be between 1 and 65535")
    return Settings(
        media_home=media_home,
        port=port,
        commentary_dir=commentary_dir(),
        upload_dirname=upload_dirname(),
    )


def commentary_dir() -> Path | None:
    value = os.environ.get(COMMENTARY_DIR_ENV)
    if value is None:
        return None
    if not value.strip():
        raise RuntimeError(f"{COMMENTARY_DIR_ENV} must be an existing directory")
    root = Path(value).expanduser().resolve()
    if not root.is_dir():
        raise RuntimeError(f"{COMMENTARY_DIR_ENV} must be an existing directory: {root}")
    return root


def upload_dirname() -> str:
    raw = os.environ.get(UPLOAD_DIRNAME_ENV, DEFAULT_UPLOAD_DIRNAME)
    value = raw.strip()
    if not value:
        raise RuntimeError(f"{UPLOAD_DIRNAME_ENV} must be a single directory name")
    if value in {".", ".."}:
        raise RuntimeError(f"{UPLOAD_DIRNAME_ENV} must be a single directory name")
    if "/" in value or "\\" in value:
        raise RuntimeError(f"{UPLOAD_DIRNAME_ENV} must be a single directory name")
    if value.startswith("~") or value.startswith(".souvenir-"):
        raise RuntimeError(f"{UPLOAD_DIRNAME_ENV} must not target internal Souvenir storage")
    if value == TRASH_DIRECTORY:
        raise RuntimeError(f"{UPLOAD_DIRNAME_ENV} must not target the trash directory")
    if os.path.isabs(value) or os.path.splitdrive(value)[0]:
        raise RuntimeError(f"{UPLOAD_DIRNAME_ENV} must be relative")
    return value


def comfyui_settings() -> ComfyUiSettings:
    return ComfyUiSettings(
        base_url=comfyui_url(),
        timeout=comfyui_timeout(),
        mask_model=comfyui_model_name(COMFYUI_MASK_MODEL_ENV, DEFAULT_COMFYUI_MASK_MODEL),
        depth_model=comfyui_model_name(COMFYUI_DEPTH_MODEL_ENV, DEFAULT_COMFYUI_DEPTH_MODEL),
        splat_model=comfyui_model_name(COMFYUI_SPLAT_MODEL_ENV, DEFAULT_COMFYUI_SPLAT_MODEL),
        splat_clip_vision=DEFAULT_COMFYUI_SPLAT_CLIP_VISION,
        splat_vae=DEFAULT_COMFYUI_SPLAT_VAE,
        splat_decoder=DEFAULT_COMFYUI_SPLAT_DECODER,
    )


def comfyui_url() -> str:
    raw = os.environ.get(COMFYUI_URL_ENV, DEFAULT_COMFYUI_URL).strip()
    if not raw:
        raise RuntimeError(f"{COMFYUI_URL_ENV} must not be empty")
    parsed = urlsplit(raw)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise RuntimeError(f"{COMFYUI_URL_ENV} must be an http(s) URL: {raw}")
    if parsed.username or parsed.password:
        raise RuntimeError(f"{COMFYUI_URL_ENV} must not include credentials")
    if parsed.query or parsed.fragment:
        raise RuntimeError(f"{COMFYUI_URL_ENV} must not include a query or fragment")
    if parsed.path not in {"", "/"}:
        raise RuntimeError(f"{COMFYUI_URL_ENV} must not include a path: {raw}")
    return f"{parsed.scheme}://{parsed.netloc}"


def comfyui_timeout() -> float:
    raw = os.environ.get(COMFYUI_TIMEOUT_ENV, str(DEFAULT_COMFYUI_TIMEOUT)).strip()
    try:
        timeout = float(raw)
    except ValueError as error:
        raise RuntimeError(f"{COMFYUI_TIMEOUT_ENV} must be a number of seconds") from error
    if not 1 <= timeout <= 3600:
        raise RuntimeError(f"{COMFYUI_TIMEOUT_ENV} must be between 1 and 3600 seconds")
    return timeout


def comfyui_model_name(env_name: str, default: str) -> str:
    raw = os.environ.get(env_name, default).strip()
    if not raw:
        raise RuntimeError(f"{env_name} must not be empty")
    if raw in {".", ".."} or "/" in raw or "\\" in raw:
        raise RuntimeError(f"{env_name} must be a ComfyUI model file name")
    return raw
