from __future__ import annotations

import threading
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from typing import Literal, Protocol

from PIL import Image, ImageOps

from .comfyui import (
    ComfyUiCancelled,
    ComfyUiClient,
    ComfyUiError,
    ComfyUiOutput,
    outputs_files,
    splat_workflow,
)
from .config import comfyui_settings
from .auto_mask import AUTO_MASK_DEFAULT_BLUR, AUTO_MASK_DEFAULT_THRESHOLD
from .masks import MaskStore, foreground_mask_rgba_png
from .splats import SplatStore

AutoSplatStatus = Literal["idle", "queued", "running", "completed", "failed", "cancelled"]
DEFAULT_AUTO_SPLAT_DIMENSION = 1024
MAX_AUTO_SPLAT_DIMENSION = 2048
SPLAT_PREPROCESS_SIZE = 1024
SPLAT_GAUSSIANS = 262144
COMFYUI_DEVICE = "comfyui"
SPLAT_MASK_NODE = "5"
SPLAT_FILE_NODE = "15"


def _timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def _fit_within_max_dimension(
    width: int,
    height: int,
    max_dimension: int = DEFAULT_AUTO_SPLAT_DIMENSION,
) -> tuple[int, int]:
    source_width = max(1, int(width))
    source_height = max(1, int(height))
    scale = min(1.0, max_dimension / max(source_width, source_height))
    return max(1, round(source_width * scale)), max(1, round(source_height * scale))


def _prepare_splat_input(
    image: Image.Image,
    *,
    max_dimension: int = DEFAULT_AUTO_SPLAT_DIMENSION,
) -> Image.Image:
    target_size = _fit_within_max_dimension(*image.size, max_dimension=max_dimension)
    if target_size == image.size:
        return image
    return image.resize(target_size, Image.Resampling.LANCZOS)


def _png_bytes(image: Image.Image) -> bytes:
    output = BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


class SplatGenerator(Protocol):
    def generate(self, source: Path, *, max_dimension: int = DEFAULT_AUTO_SPLAT_DIMENSION) -> tuple[bytes, bytes | None, str]: ...

    def cancel(self) -> None: ...

    def close(self) -> None: ...


class ComfyUiAutoSplatGenerator:
    """Generate a masked TripoSplat gaussian splat on the configured ComfyUI server."""

    def __init__(
        self,
        *,
        client: ComfyUiClient | None = None,
        model: str | None = None,
    ) -> None:
        settings = comfyui_settings()
        self._client = client or ComfyUiClient(settings.base_url, timeout=settings.timeout)
        self.model = model or settings.splat_model
        self.background_model = settings.mask_model
        self.clip_vision_model = settings.splat_clip_vision
        self.conditioning_vae = settings.splat_vae
        self.decoder_vae = settings.splat_decoder
        self._lock = threading.Lock()
        self._cancel_event: threading.Event | None = None
        self._prompt_id: str | None = None

    def generate(self, source: Path, *, max_dimension: int = DEFAULT_AUTO_SPLAT_DIMENSION) -> tuple[bytes, bytes | None, str]:
        with Image.open(source) as loaded:
            oriented = ImageOps.exif_transpose(loaded).convert("RGB")
            source_size = oriented.size
        image = _prepare_splat_input(oriented, max_dimension=max_dimension)
        upload_ref = self._client.upload_image(_png_bytes(image))
        cancel_event = self._begin()
        try:
            workflow = splat_workflow(
                upload_ref,
                background_model=self.background_model,
                splat_model=self.model,
                clip_vision_model=self.clip_vision_model,
                conditioning_vae=self.conditioning_vae,
                decoder_vae=self.decoder_vae,
                num_gaussians=SPLAT_GAUSSIANS,
                size=SPLAT_PREPROCESS_SIZE,
                seed=0,
            )
            try:
                prompt_id = self._client.submit(workflow)
                self._set_prompt(prompt_id)
                outputs = self._client.wait_for_outputs(prompt_id, cancel_event=cancel_event)
            except ComfyUiCancelled:
                raise
            except ComfyUiError as error:
                raise _actionable_error(error) from error
            files = outputs_files(outputs, SPLAT_FILE_NODE)
            if len(files) != 1:
                raise ComfyUiError(
                    f"ComfyUI returned {len(files)} splat files; expected exactly one"
                )
            splat_data = self._client.download_file(files[0])
            mask_data: bytes | None = None
            mask_output = outputs.get(SPLAT_MASK_NODE)
            images = mask_output.get("images") if isinstance(mask_output, dict) else None
            if isinstance(images, list) and images:
                mask_ref = _image_ref(images[0])
                if mask_ref is not None:
                    foreground_png = self._client.download_image(mask_ref)
                    try:
                        with Image.open(BytesIO(foreground_png)) as foreground_image:
                            foreground = foreground_image.convert("L")
                    except OSError as error:
                        raise ComfyUiError("ComfyUI returned an unreadable mask image") from error
                    mask_data = foreground_mask_rgba_png(
                        foreground,
                        source_size,
                        threshold=AUTO_MASK_DEFAULT_THRESHOLD,
                    )
        finally:
            self._end()
        return splat_data, mask_data, COMFYUI_DEVICE

    def cancel(self) -> None:
        with self._lock:
            event = self._cancel_event
            prompt_id = self._prompt_id
        if event is not None:
            event.set()
        if prompt_id is not None:
            self._client.cancel(prompt_id)

    def close(self) -> None:
        self.cancel()

    def _begin(self) -> threading.Event:
        event = threading.Event()
        with self._lock:
            self._cancel_event = event
            self._prompt_id = None
        return event

    def _set_prompt(self, prompt_id: str) -> None:
        with self._lock:
            self._prompt_id = prompt_id
            cancelled = self._cancel_event is not None and self._cancel_event.is_set()
        if cancelled:
            self._client.cancel(prompt_id)

    def _end(self) -> None:
        with self._lock:
            self._cancel_event = None
            self._prompt_id = None


def _image_ref(item: object) -> ComfyUiOutput | None:
    if not isinstance(item, dict):
        return None
    filename = item.get("filename")
    if not isinstance(filename, str) or not filename:
        return None
    return ComfyUiOutput(
        filename=filename,
        subfolder=str(item.get("subfolder") or ""),
        type=str(item.get("type") or "output"),
    )


def _actionable_error(error: ComfyUiError) -> ComfyUiError:
    return ComfyUiError(
        f"{error}. Check that ComfyUI is running and its TripoSplat models are installed "
        "(run `python scripts/install_comfyui_models.py`)."
    )


@dataclass
class _JobState:
    request_id: int
    status: AutoSplatStatus
    requested_at: str
    updated_at: str
    started_at: str | None
    completed_at: str | None
    error: str | None
    device: str | None
    max_dimension: int
    cancel_requested: bool = False


class AutoSplatService:
    def __init__(
        self,
        root: Path,
        splats: SplatStore,
        masks: MaskStore,
        *,
        generator: SplatGenerator | None = None,
    ) -> None:
        self._root = root
        self._splats = splats
        self._masks = masks
        self._generator = generator or ComfyUiAutoSplatGenerator()
        self._lock = threading.RLock()
        self._condition = threading.Condition(self._lock)
        self._queue: deque[str] = deque()
        self._jobs: dict[str, _JobState] = {}
        self._request_id = 0
        self._running = False
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        with self._condition:
            if self._running:
                return
            self._running = True
            self._thread = threading.Thread(target=self._run, name="souvenir-auto-splat", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        thread: threading.Thread | None
        with self._condition:
            self._running = False
            self._condition.notify_all()
            thread = self._thread
            self._thread = None
        if thread is not None:
            self._generator.cancel()
            thread.join(timeout=5)
        self._generator.close()

    def request(self, relative: Path, *, max_dimension: int = DEFAULT_AUTO_SPLAT_DIMENSION) -> dict[str, object]:
        path = relative.as_posix()
        resolved_max_dimension = max(64, min(MAX_AUTO_SPLAT_DIMENSION, int(max_dimension)))
        with self._condition:
            existing = self._jobs.get(path)
            if existing and existing.status in {"queued", "running"}:
                return self._snapshot(relative, existing)
            self._request_id += 1
            now = _timestamp()
            state = _JobState(
                request_id=self._request_id,
                status="queued",
                requested_at=now,
                updated_at=now,
                started_at=None,
                completed_at=None,
                error=None,
                device=None,
                max_dimension=resolved_max_dimension,
            )
            self._jobs[path] = state
            self._queue.append(path)
            self._condition.notify_all()
            return self._snapshot(relative, state)

    def status(self, relative: Path) -> dict[str, object]:
        with self._lock:
            state = self._jobs.get(relative.as_posix())
            if state is None:
                return self._snapshot(relative, None)
            return self._snapshot(relative, state)

    def cancel(self, relative: Path) -> dict[str, object]:
        path = relative.as_posix()
        cancel_active = False
        with self._condition:
            state = self._jobs.get(path)
            if state is None:
                return self._snapshot(relative, None)
            if state.status == "queued":
                now = _timestamp()
                state.status = "cancelled"
                state.cancel_requested = True
                state.updated_at = now
                state.completed_at = now
            elif state.status == "running":
                state.cancel_requested = True
                state.updated_at = _timestamp()
                cancel_active = True
            snapshot = self._snapshot(relative, state)
        if cancel_active:
            self._generator.cancel()
        return snapshot

    def _run(self) -> None:
        while True:
            with self._condition:
                while self._running and not self._queue:
                    self._condition.wait(timeout=0.5)
                if not self._running:
                    return
                path = self._queue.popleft()
                state = self._jobs.get(path)
                if state is None or state.status != "queued":
                    continue
                if state.cancel_requested:
                    now = _timestamp()
                    state.status = "cancelled"
                    state.updated_at = now
                    state.completed_at = now
                    continue
                state.status = "running"
                state.started_at = _timestamp()
                state.updated_at = state.started_at
                request_id = state.request_id
                max_dimension = state.max_dimension
            self._process(path, request_id, max_dimension)

    def _process(self, path: str, request_id: int, max_dimension: int) -> None:
        relative = Path(path)
        try:
            splat_data, mask_data, device = self._generator.generate(
                self._root / relative,
                max_dimension=max_dimension,
            )
            with self._condition:
                state = self._jobs.get(path)
                if state is None or state.request_id != request_id:
                    return
                if state.cancel_requested:
                    now = _timestamp()
                    state.status = "cancelled"
                    state.updated_at = now
                    state.completed_at = now
                    state.device = device
                    return
            if mask_data is not None and not self._masks.info(relative)["exists"]:
                self._masks.write_generated(relative, mask_data, blur=AUTO_MASK_DEFAULT_BLUR)
            self._splats.write(relative, splat_data)
            with self._condition:
                state = self._jobs.get(path)
                if state is None or state.request_id != request_id:
                    return
                now = _timestamp()
                state.status = "completed"
                state.updated_at = now
                state.completed_at = now
                state.device = device
                state.error = None
        except Exception as error:
            with self._condition:
                state = self._jobs.get(path)
                if state is None or state.request_id != request_id:
                    return
                now = _timestamp()
                state.status = "cancelled" if state.cancel_requested else "failed"
                state.updated_at = now
                state.completed_at = now
                state.error = None if state.cancel_requested else str(error)

    def _snapshot(self, relative: Path, state: _JobState | None) -> dict[str, object]:
        splat_info = self._splats.info(relative)
        mask_info = self._masks.info(relative)
        if state is None:
            return {
                "path": relative.as_posix(),
                "status": "idle",
                "requested_at": None,
                "started_at": None,
                "completed_at": None,
                "updated_at": None,
                "error": None,
                "device": None,
                "max_dimension": None,
                "splat": splat_info,
                "mask": mask_info,
            }
        return {
            "path": relative.as_posix(),
            "status": state.status,
            "requested_at": state.requested_at,
            "started_at": state.started_at,
            "completed_at": state.completed_at,
            "updated_at": state.updated_at,
            "error": state.error,
            "device": state.device,
            "max_dimension": state.max_dimension,
            "splat": splat_info,
            "mask": mask_info,
        }
