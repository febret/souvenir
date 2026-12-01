"""Minimal client and workflow builders for the remote ComfyUI GPU backend.

Souvenir runs all inference (automatic background masks and depth fields) on a
ComfyUI server on the local network. This module owns the HTTP protocol, the
queue/history polling loop, cancellation, and the API-format workflows. It uses
only the standard library so the server no longer depends on torch.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass
from typing import Any, Iterable

from .config import comfyui_settings

LOGGER = logging.getLogger(__name__)

UPLOAD_SUBFOLDER = "souvenir"
DEFAULT_POLL_INTERVAL = 0.4
_CONTROL_TIMEOUT = 30.0
_TRANSFER_TIMEOUT = 120.0
_HISTORY_FAILURE_LIMIT = 5
DA3_RESOLUTION_MIN = 140
DA3_RESOLUTION_MAX = 2520
DA3_RESOLUTION_STEP = 14


class ComfyUiError(RuntimeError):
    """A ComfyUI request failed or the backend reported a workflow error."""


class ComfyUiCancelled(ComfyUiError):
    """The local job was cancelled before ComfyUI produced an output."""


@dataclass(frozen=True)
class ComfyUiOutput:
    filename: str
    subfolder: str
    type: str


# Backwards-compatible name for the image-specific helpers.
ComfyUiImage = ComfyUiOutput


class ComfyUiClient:
    """Thread-safe ComfyUI REST client for one configured server."""

    def __init__(
        self,
        base_url: str | None = None,
        *,
        timeout: float | None = None,
        poll_interval: float = DEFAULT_POLL_INTERVAL,
    ) -> None:
        settings = comfyui_settings()
        self.base_url = (base_url or settings.base_url).rstrip("/")
        self.timeout = settings.timeout if timeout is None else float(timeout)
        self.poll_interval = max(0.05, float(poll_interval))
        self.client_id = uuid.uuid4().hex

    # ------------------------------------------------------------------
    # Low-level HTTP
    # ------------------------------------------------------------------
    def _url(self, path: str) -> str:
        return f"{self.base_url}{path}"

    def _open(self, request: urllib.request.Request, *, timeout: float) -> bytes:
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.read()
        except urllib.error.HTTPError as error:
            raise ComfyUiError(self._http_error_message(error)) from error
        except urllib.error.URLError as error:
            reason = getattr(error, "reason", None) or error
            raise ComfyUiError(
                f"ComfyUI backend at {self.base_url} is unreachable: {reason}"
            ) from error
        except OSError as error:
            raise ComfyUiError(
                f"ComfyUI backend at {self.base_url} could not be reached: {error}"
            ) from error

    def _http_error_message(self, error: urllib.error.HTTPError) -> str:
        detail = ""
        try:
            raw = error.read().decode("utf-8", errors="replace").strip()
        except OSError:
            raw = ""
        if raw:
            try:
                body = json.loads(raw)
            except json.JSONDecodeError:
                detail = raw[:400]
            else:
                detail = _describe_prompt_error(body) or raw[:400]
        message = f"ComfyUI backend at {self.base_url} rejected the request"
        if error.code:
            message += f" (HTTP {error.code})"
        if detail:
            message += f": {detail}"
        return message

    def _request_json(
        self,
        path: str,
        *,
        payload: dict[str, Any] | None = None,
        method: str | None = None,
        timeout: float = _CONTROL_TIMEOUT,
    ) -> Any:
        data = None
        headers: dict[str, str] = {}
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(
            self._url(path),
            data=data,
            headers=headers,
            method=method or ("POST" if data is not None else "GET"),
        )
        raw = self._open(request, timeout=timeout)
        if not raw:
            return {}
        try:
            return json.loads(raw)
        except json.JSONDecodeError as error:
            raise ComfyUiError(
                f"ComfyUI backend at {self.base_url} returned invalid JSON"
            ) from error

    # ------------------------------------------------------------------
    # Discovery helpers (used by the provisioning/smoke-test scripts)
    # ------------------------------------------------------------------
    def system_stats(self) -> dict[str, Any]:
        value = self._request_json("/system_stats")
        return value if isinstance(value, dict) else {}

    def object_info(self) -> dict[str, Any]:
        value = self._request_json("/object_info", timeout=_TRANSFER_TIMEOUT)
        return value if isinstance(value, dict) else {}

    # ------------------------------------------------------------------
    # Image upload / cleanup
    # ------------------------------------------------------------------
    def upload_image(
        self,
        data: bytes,
        *,
        subfolder: str = UPLOAD_SUBFOLDER,
        prefix: str = "souvenir",
    ) -> str:
        """Upload a PNG to ComfyUI's input directory; return its loader name.

        The file name is derived from the image bytes so repeated jobs on the same
        scaled image reuse one input file instead of accumulating duplicates.
        """
        filename = f"{prefix}-{hashlib.sha256(data).hexdigest()[:32]}.png"
        boundary = uuid.uuid4().hex
        parts: list[bytes] = []
        for field, value in (
            ("type", "input"),
            ("subfolder", subfolder),
            ("overwrite", "true"),
        ):
            parts.append(
                (
                    f"--{boundary}\r\n"
                    f'Content-Disposition: form-data; name="{field}"\r\n\r\n'
                    f"{value}\r\n"
                ).encode("utf-8")
            )
        parts.append(
            (
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="image"; filename="{filename}"\r\n'
                "Content-Type: image/png\r\n\r\n"
            ).encode("utf-8")
            + data
            + b"\r\n"
        )
        parts.append(f"--{boundary}--\r\n".encode("utf-8"))
        request = urllib.request.Request(
            self._url("/upload/image"),
            data=b"".join(parts),
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
            method="POST",
        )
        raw = self._open(request, timeout=_TRANSFER_TIMEOUT)
        try:
            response = json.loads(raw)
        except json.JSONDecodeError as error:
            raise ComfyUiError("ComfyUI returned an invalid upload response") from error
        stored = response.get("name") if isinstance(response, dict) else None
        if not isinstance(stored, str) or not stored:
            raise ComfyUiError("ComfyUI did not return an uploaded image name")
        stored_folder = response.get("subfolder") or subfolder
        return f"{stored_folder}/{stored}" if stored_folder else stored

    # ------------------------------------------------------------------
    # Workflow execution
    # ------------------------------------------------------------------
    def submit(self, workflow: dict[str, Any]) -> str:
        response = self._request_json(
            "/prompt",
            payload={"prompt": workflow, "client_id": self.client_id},
            method="POST",
            timeout=_CONTROL_TIMEOUT,
        )
        prompt_id = response.get("prompt_id") if isinstance(response, dict) else None
        if not isinstance(prompt_id, str) or not prompt_id:
            raise ComfyUiError("ComfyUI did not return a prompt id")
        return prompt_id

    def wait_for_outputs(
        self,
        prompt_id: str,
        *,
        cancel_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        """Wait for a prompt and return its raw ``history.outputs`` mapping."""
        deadline = time.monotonic() + self.timeout
        failures = 0
        while True:
            if cancel_event is not None and cancel_event.is_set():
                self.cancel(prompt_id)
                raise ComfyUiCancelled("generation was cancelled")
            if time.monotonic() > deadline:
                self.cancel(prompt_id)
                raise ComfyUiError(
                    f"ComfyUI job {prompt_id} did not finish within "
                    f"{self.timeout:.0f} seconds"
                )
            try:
                history = self._request_json(
                    f"/history/{urllib.parse.quote(prompt_id)}",
                    timeout=_CONTROL_TIMEOUT,
                )
                failures = 0
            except ComfyUiError as error:
                failures += 1
                if failures >= _HISTORY_FAILURE_LIMIT:
                    self.cancel(prompt_id)
                    raise
                LOGGER.debug("ComfyUI history poll failed: %s", error)
                time.sleep(self.poll_interval)
                continue

            entry = history.get(prompt_id) if isinstance(history, dict) else None
            if isinstance(entry, dict):
                if cancel_event is not None and cancel_event.is_set():
                    self.cancel(prompt_id)
                    raise ComfyUiCancelled("generation was cancelled")
                status = entry.get("status")
                if isinstance(status, dict) and status.get("status_str") == "error":
                    raise ComfyUiError(
                        f"ComfyUI job {prompt_id} failed: {_history_error_message(entry)}"
                    )
                outputs = entry.get("outputs")
                return outputs if isinstance(outputs, dict) else {}
            time.sleep(self.poll_interval)

    def wait_for_images(
        self,
        prompt_id: str,
        *,
        cancel_event: threading.Event | None = None,
    ) -> list[ComfyUiOutput]:
        outputs = self.wait_for_outputs(prompt_id, cancel_event=cancel_event)
        images = _outputs_images(outputs)
        if not images:
            raise ComfyUiError(
                f"ComfyUI job {prompt_id} completed without an image output"
            )
        return images

    def download_image(self, image: ComfyUiOutput) -> bytes:
        query = urllib.parse.urlencode(
            {
                "filename": image.filename,
                "subfolder": image.subfolder,
                "type": image.type,
            }
        )
        request = urllib.request.Request(self._url(f"/view?{query}"))
        return self._open(request, timeout=_TRANSFER_TIMEOUT)

    def download_file(self, image: ComfyUiOutput) -> bytes:
        return self.download_image(image)

    def run(
        self,
        workflow: dict[str, Any],
        *,
        cancel_event: threading.Event | None = None,
    ) -> list[bytes]:
        prompt_id = self.submit(workflow)
        images = self.wait_for_images(prompt_id, cancel_event=cancel_event)
        return [self.download_image(image) for image in images]

    # ------------------------------------------------------------------
    # Cancellation
    # ------------------------------------------------------------------
    def cancel(self, prompt_id: str) -> None:
        """Remove a queued prompt or interrupt it when it is already running."""
        try:
            self._request_json(
                "/queue",
                payload={"delete": [prompt_id]},
                method="POST",
                timeout=10,
            )
        except ComfyUiError as error:
            LOGGER.debug("could not remove ComfyUI prompt %s from the queue: %s", prompt_id, error)
        try:
            queue = self._request_json("/queue", timeout=10)
            running = queue.get("queue_running") if isinstance(queue, dict) else None
            if _queue_contains(running, prompt_id):
                self._request_json(
                    "/interrupt",
                    payload={"prompt_id": prompt_id},
                    method="POST",
                    timeout=10,
                )
        except ComfyUiError as error:
            LOGGER.debug("could not interrupt ComfyUI prompt %s: %s", prompt_id, error)


def mask_workflow(image_ref: str, *, background_model: str) -> dict[str, Any]:
    """BiRefNet foreground mask as a greyscale PNG."""
    return {
        "1": {
            "class_type": "LoadImage",
            "inputs": {"image": image_ref},
        },
        "2": {
            "class_type": "LoadBackgroundRemovalModel",
            "inputs": {"bg_removal_name": background_model},
        },
        "3": {
            "class_type": "RemoveBackground",
            "inputs": {"bg_removal_model": ["2", 0], "image": ["1", 0]},
        },
        "4": {
            "class_type": "MaskToImage",
            "inputs": {"mask": ["3", 0]},
        },
        "5": {
            "class_type": "PreviewImage",
            "inputs": {"images": ["4", 0]},
        },
    }


def depth_workflow(
    image_ref: str,
    *,
    depth_model: str,
    max_dimension: int,
) -> dict[str, Any]:
    """Depth Anything 3 mono depth rendered with the legacy near=white mapping."""
    return {
        "1": {
            "class_type": "LoadImage",
            "inputs": {"image": image_ref},
        },
        "2": {
            "class_type": "LoadDA3Model",
            "inputs": {"model_name": depth_model, "weight_dtype": "default"},
        },
        "3": {
            "class_type": "DA3Inference",
            "inputs": {
                "da3_model": ["2", 0],
                "image": ["1", 0],
                "resolution": da3_resolution(max_dimension),
                "resize_method": "upper_bound_resize",
                "mode": "mono",
            },
        },
        "4": {
            "class_type": "DA3Render",
            "inputs": {
                "da3_geometry": ["3", 0],
                "output": "depth",
                "output.normalization": "min_max",
                "output.apply_sky_clip": False,
            },
        },
        "5": {
            "class_type": "PreviewImage",
            "inputs": {"images": ["4", 0]},
        },
    }


def splat_workflow(
    image_ref: str,
    *,
    background_model: str,
    splat_model: str,
    clip_vision_model: str,
    conditioning_vae: str,
    decoder_vae: str,
    num_gaussians: int = 262144,
    size: int = 1024,
    erode_radius: int = 1,
    seed: int = 0,
) -> dict[str, Any]:
    """TripoSplat image-to-gaussian-splat with automatic BiRefNet matting."""
    return {
        "1": {
            "class_type": "LoadImage",
            "inputs": {"image": image_ref},
        },
        "2": {
            "class_type": "LoadBackgroundRemovalModel",
            "inputs": {"bg_removal_name": background_model},
        },
        "3": {
            "class_type": "RemoveBackground",
            "inputs": {"bg_removal_model": ["2", 0], "image": ["1", 0]},
        },
        "4": {
            "class_type": "MaskToImage",
            "inputs": {"mask": ["3", 0]},
        },
        "5": {
            "class_type": "PreviewImage",
            "inputs": {"images": ["4", 0]},
        },
        "6": {
            "class_type": "TripoSplatPreprocessImage",
            "inputs": {
                "image": ["1", 0],
                "mask": ["3", 0],
                "erode_radius": erode_radius,
                "size": size,
            },
        },
        "7": {
            "class_type": "CLIPVisionLoader",
            "inputs": {"clip_name": clip_vision_model},
        },
        "8": {
            "class_type": "VAELoader",
            "inputs": {"vae_name": conditioning_vae},
        },
        "9": {
            "class_type": "TripoSplatConditioning",
            "inputs": {
                "clip_vision": ["7", 0],
                "vae": ["8", 0],
                "image": ["6", 0],
            },
        },
        "10": {
            "class_type": "UNETLoader",
            "inputs": {"unet_name": splat_model, "weight_dtype": "default"},
        },
        "11": {
            "class_type": "KSampler",
            "inputs": {
                "model": ["10", 0],
                "seed": seed,
                "steps": 20,
                "cfg": 3.0,
                "sampler_name": "dpmpp_2m",
                "scheduler": "simple",
                "positive": ["9", 0],
                "negative": ["9", 1],
                "latent_image": ["9", 2],
                "denoise": 1.0,
            },
        },
        "12": {
            "class_type": "VAELoader",
            "inputs": {"vae_name": decoder_vae},
        },
        "13": {
            "class_type": "VAEDecodeTripoSplat",
            "inputs": {
                "samples": ["11", 0],
                "vae": ["12", 0],
                "num_gaussians": num_gaussians,
                "seed": seed,
            },
        },
        "14": {
            "class_type": "SplatToFile3D",
            "inputs": {"splat": ["13", 0], "format": "spz"},
        },
        "15": {
            "class_type": "SaveGLB",
            "inputs": {"mesh": ["14", 0], "filename_prefix": "souvenir/splat"},
        },
    }


def da3_resolution(max_dimension: int) -> int:
    """Clamp a requested longer edge down to DA3's resolution grid."""
    scaled = (max(1, int(max_dimension)) // DA3_RESOLUTION_STEP) * DA3_RESOLUTION_STEP
    return max(DA3_RESOLUTION_MIN, min(DA3_RESOLUTION_MAX, scaled))


def _outputs_images(outputs: dict[str, Any]) -> list[ComfyUiOutput]:
    images: list[ComfyUiOutput] = []
    for output in outputs.values():
        if not isinstance(output, dict):
            continue
        for image in output.get("images") or []:
            if not isinstance(image, dict):
                continue
            filename = image.get("filename")
            if not isinstance(filename, str) or not filename:
                continue
            images.append(
                ComfyUiOutput(
                    filename=filename,
                    subfolder=str(image.get("subfolder") or ""),
                    type=str(image.get("type") or "output"),
                )
            )
    return images


def outputs_files(outputs: dict[str, Any], *node_ids: str) -> list[ComfyUiOutput]:
    """Collect file outputs from the given nodes (newest Save3D nodes use ``3d``)."""
    files: list[ComfyUiOutput] = []
    for node_id in node_ids:
        output = outputs.get(node_id)
        if not isinstance(output, dict):
            continue
        for key in ("3d", "result", "files", "images"):
            entries = output.get(key)
            if not isinstance(entries, list):
                continue
            for item in entries:
                if not isinstance(item, dict):
                    continue
                filename = item.get("filename")
                if not isinstance(filename, str) or not filename:
                    continue
                files.append(
                    ComfyUiOutput(
                        filename=filename,
                        subfolder=str(item.get("subfolder") or ""),
                        type=str(item.get("type") or "output"),
                    )
                )
    return files


def _history_error_message(entry: dict[str, Any]) -> str:
    status = entry.get("status")
    messages = status.get("messages") if isinstance(status, dict) else None
    for message in messages or []:
        if not isinstance(message, (list, tuple)) or len(message) < 2:
            continue
        kind, detail = message[0], message[1]
        if kind not in {"execution_error", "execution_interrupted"}:
            continue
        if not isinstance(detail, dict):
            continue
        text = (
            detail.get("exception_message")
            or detail.get("exception_type")
            or detail.get("status")
        )
        node = detail.get("node_type") or detail.get("node_id")
        if text and node:
            return f"{node}: {text}"
        if text:
            return str(text)
    return "unknown execution error"


def _queue_contains(queue: Any, prompt_id: str) -> bool:
    if not isinstance(queue, Iterable) or isinstance(queue, (str, bytes, dict)):
        return False
    for item in queue:
        if isinstance(item, (list, tuple)) and len(item) > 1 and item[1] == prompt_id:
            return True
    return False


def _describe_prompt_error(body: Any) -> str:
    if not isinstance(body, dict):
        return ""
    parts: list[str] = []
    error = body.get("error")
    if isinstance(error, dict):
        message = error.get("message") or error.get("details") or error.get("type")
        if message:
            parts.append(str(message))
    elif isinstance(error, str):
        parts.append(error)
    node_errors = body.get("node_errors")
    if isinstance(node_errors, dict):
        for node_id, node in node_errors.items():
            if not isinstance(node, dict):
                continue
            errors = node.get("errors")
            if not isinstance(errors, list):
                continue
            for item in errors:
                if not isinstance(item, dict):
                    continue
                message = item.get("message") or item.get("details")
                if message:
                    parts.append(f"node {node_id}: {message}")
    return "; ".join(parts)
