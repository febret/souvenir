from __future__ import annotations

import threading
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from typing import Literal, Protocol

from PIL import Image, ImageOps

from .comfyui import ComfyUiCancelled, ComfyUiClient, ComfyUiError, depth_workflow
from .config import comfyui_settings
from .depth_maps import DepthMapStore

AutoDepthStatus = Literal["idle", "queued", "running", "completed", "failed", "cancelled"]
DEFAULT_AUTO_DEPTH_DIMENSION = 512
MAX_AUTO_DEPTH_DIMENSION = 2048
COMFYUI_DEVICE = "comfyui"


def _timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def _fit_within_max_dimension(
    width: int,
    height: int,
    max_dimension: int = DEFAULT_AUTO_DEPTH_DIMENSION,
) -> tuple[int, int]:
    source_width = max(1, int(width))
    source_height = max(1, int(height))
    scale = min(1.0, max_dimension / max(source_width, source_height))
    return max(1, round(source_width * scale)), max(1, round(source_height * scale))


def _prepare_depth_input(
    image: Image.Image,
    *,
    max_dimension: int = DEFAULT_AUTO_DEPTH_DIMENSION,
) -> Image.Image:
    target_size = _fit_within_max_dimension(*image.size, max_dimension=max_dimension)
    if target_size == image.size:
        return image
    return image.resize(target_size, Image.Resampling.LANCZOS)


def _png_bytes(image: Image.Image) -> bytes:
    output = BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


class AutoDepthGenerator(Protocol):
    def generate(self, source: Path, *, max_dimension: int = DEFAULT_AUTO_DEPTH_DIMENSION) -> tuple[bytes, str]: ...

    def cancel(self) -> None: ...

    def close(self) -> None: ...


class ComfyUiAutoDepthGenerator:
    """Generate a Depth Anything 3 depth field on the configured ComfyUI server."""

    def __init__(
        self,
        *,
        client: ComfyUiClient | None = None,
        model: str | None = None,
    ) -> None:
        settings = comfyui_settings()
        self._client = client or ComfyUiClient(settings.base_url, timeout=settings.timeout)
        self.model = model or settings.depth_model
        self._lock = threading.Lock()
        self._cancel_event: threading.Event | None = None
        self._prompt_id: str | None = None

    def generate(self, source: Path, *, max_dimension: int = DEFAULT_AUTO_DEPTH_DIMENSION) -> tuple[bytes, str]:
        with Image.open(source) as loaded:
            image = _prepare_depth_input(
                ImageOps.exif_transpose(loaded).convert("RGB"),
                max_dimension=max_dimension,
            )
        upload_ref = self._client.upload_image(_png_bytes(image))
        cancel_event = self._begin()
        try:
            workflow = depth_workflow(
                upload_ref,
                depth_model=self.model,
                max_dimension=max_dimension,
            )
            try:
                prompt_id = self._client.submit(workflow)
                self._set_prompt(prompt_id)
                outputs = self._client.wait_for_images(prompt_id, cancel_event=cancel_event)
            except ComfyUiCancelled:
                raise
            except ComfyUiError as error:
                raise _actionable_error(error) from error
            if len(outputs) != 1:
                raise ComfyUiError(
                    f"ComfyUI returned {len(outputs)} depth images; expected exactly one"
                )
            data = self._client.download_image(outputs[0])
        finally:
            self._end()

        try:
            with Image.open(BytesIO(data)) as loaded_depth:
                depth_image = loaded_depth.convert("L")
        except OSError as error:
            raise ComfyUiError("ComfyUI returned an unreadable depth image") from error
        if depth_image.size != image.size:
            depth_image = depth_image.resize(image.size, Image.Resampling.LANCZOS)
        return _png_bytes(depth_image), COMFYUI_DEVICE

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


def _actionable_error(error: ComfyUiError) -> ComfyUiError:
    return ComfyUiError(
        f"{error}. Check that ComfyUI is running and its models are installed "
        "(run `python scripts/install_comfyui_models.py`)."
    )


@dataclass
class _JobState:
    request_id: int
    status: AutoDepthStatus
    requested_at: str
    updated_at: str
    started_at: str | None
    completed_at: str | None
    error: str | None
    device: str | None
    max_dimension: int
    cancel_requested: bool = False


class AutoDepthService:
    def __init__(
        self,
        root: Path,
        depth_maps: DepthMapStore,
        *,
        generator: AutoDepthGenerator | None = None,
    ) -> None:
        self._root = root
        self._depth_maps = depth_maps
        self._generator = generator or ComfyUiAutoDepthGenerator()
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
            self._thread = threading.Thread(target=self._run, name="souvenir-auto-depth", daemon=True)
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

    def request(self, relative: Path, *, max_dimension: int = DEFAULT_AUTO_DEPTH_DIMENSION) -> dict[str, object]:
        path = relative.as_posix()
        resolved_max_dimension = max(64, min(MAX_AUTO_DEPTH_DIMENSION, int(max_dimension)))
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
            data, device = self._generator.generate(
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
            self._depth_maps.write(relative, data)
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
        depth_info = self._depth_maps.info(relative)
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
                "depth": depth_info,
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
            "depth": depth_info,
        }
