from __future__ import annotations

import gzip
import hashlib
import json
import os
import struct
import threading
import uuid
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path

from fastapi import HTTPException

from .media import INTERNAL_DIRECTORIES, SPLAT_DIRECTORY, media_type, media_url, relative_text, resolve_under_root

MAX_SPLAT_BYTES = 64 * 1024 * 1024
MAX_SPLAT_DECOMPRESSED_BYTES = 256 * 1024 * 1024
MAX_SPLAT_POINTS = 4_000_000
SPLAT_MAGIC = 0x5053474E  # "NGSP" little-endian
SPLAT_MEDIA_TYPE = "application/octet-stream"


class SplatStore:
    """Persistent gaussian-splat files for images under one library root."""

    def __init__(self, root: Path) -> None:
        self._root = root
        self._directory = root / SPLAT_DIRECTORY
        self._lock = threading.RLock()

    def image_relative(self, path: str) -> Path:
        source, relative = resolve_under_root(self._root, path, directory=False)
        source_type = media_type(source)
        if any(part in INTERNAL_DIRECTORIES for part in relative.parts) or source_type is None or not source_type.startswith("image/"):
            raise HTTPException(404, "unsupported media type")
        return relative

    def info(self, relative: Path) -> dict[str, bool | str | None]:
        with self._lock:
            metadata = self._load_metadata(relative)
            return self._info(relative, metadata)

    def read(self, relative: Path) -> bytes:
        with self._lock:
            metadata = self._load_metadata(relative)
            if metadata is None:
                raise HTTPException(404, "splat was not found")
            splat_path, _ = self._paths(relative)
            try:
                return splat_path.read_bytes()
            except OSError as error:
                raise HTTPException(500, "splat storage could not be read") from error

    def write(self, relative: Path, data: bytes) -> dict[str, bool | str | None]:
        normalized = normalize_splat(data)
        metadata = {
            "path": relative_text(relative),
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        with self._lock:
            self._ensure_directory()
            previous_metadata = self._load_metadata(relative)
            splat_path, metadata_path = self._paths(relative)
            try:
                previous_data = splat_path.read_bytes() if previous_metadata else None
            except OSError as error:
                raise HTTPException(500, "splat storage could not be read") from error
            splat_temp = self._temporary_path(splat_path)
            metadata_temp = self._temporary_path(metadata_path)
            splat_replaced = False
            try:
                self._write_file(splat_temp, normalized)
                self._write_file(metadata_temp, json.dumps(metadata, separators=(",", ":")).encode("utf-8"))
                os.replace(splat_temp, splat_path)
                splat_replaced = True
                os.replace(metadata_temp, metadata_path)
            except OSError as error:
                self._cleanup_temps(splat_temp, metadata_temp)
                if splat_replaced:
                    try:
                        if previous_data is None:
                            splat_path.unlink()
                        else:
                            self._restore_file(splat_path, previous_data)
                    except OSError as rollback_error:
                        raise HTTPException(
                            500,
                            "splat storage update failed and could not be rolled back",
                        ) from rollback_error
                raise HTTPException(500, "splat storage could not be updated") from error
            return self._info(relative, metadata)

    def delete(self, relative: Path) -> dict[str, bool | str | None]:
        with self._lock:
            metadata = self._load_metadata(relative)
            if metadata is None:
                return self._info(relative, None)
            splat_path, metadata_path = self._paths(relative)
            try:
                splat_data = splat_path.read_bytes()
                metadata_data = metadata_path.read_bytes()
                splat_path.unlink()
                metadata_path.unlink()
            except OSError as error:
                try:
                    if not splat_path.exists() and "splat_data" in locals():
                        self._restore_file(splat_path, splat_data)
                    if not metadata_path.exists() and "metadata_data" in locals():
                        self._restore_file(metadata_path, metadata_data)
                except OSError as rollback_error:
                    raise HTTPException(
                        500,
                        "splat storage deletion failed and could not be rolled back",
                    ) from rollback_error
                raise HTTPException(500, "splat storage could not be deleted") from error
            return self._info(relative, None)

    def _paths(self, relative: Path) -> tuple[Path, Path]:
        digest = hashlib.sha256(relative_text(relative).encode("utf-8")).hexdigest()
        return self._directory / f"{digest}.spz", self._directory / f"{digest}.json"

    def _ensure_directory(self) -> None:
        if self._directory.is_symlink() or (self._directory.exists() and not self._directory.is_dir()):
            raise HTTPException(500, "splat storage directory is invalid")
        try:
            self._directory.mkdir(mode=0o700, exist_ok=True)
        except OSError as error:
            raise HTTPException(500, "splat storage directory could not be created") from error

    def _temporary_path(self, destination: Path) -> Path:
        temporary = self._directory / f".{destination.name}.{uuid.uuid4().hex}.tmp"
        try:
            temporary.relative_to(self._directory)
        except ValueError as error:
            raise HTTPException(500, "splat temporary path is invalid") from error
        return temporary

    @staticmethod
    def _write_file(path: Path, data: bytes) -> None:
        with path.open("xb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())

    def _restore_file(self, destination: Path, data: bytes) -> None:
        temporary = self._temporary_path(destination)
        try:
            self._write_file(temporary, data)
            os.replace(temporary, destination)
        except OSError:
            self._cleanup_temps(temporary)
            raise

    @staticmethod
    def _cleanup_temps(*paths: Path) -> None:
        for path in paths:
            try:
                path.unlink()
            except FileNotFoundError:
                continue
            except OSError:
                continue

    def _load_metadata(self, relative: Path) -> dict[str, str] | None:
        splat_path, metadata_path = self._paths(relative)
        if splat_path.is_symlink() or metadata_path.is_symlink():
            raise HTTPException(500, "splat storage is invalid")
        splat_exists = splat_path.exists()
        metadata_exists = metadata_path.exists()
        if splat_exists != metadata_exists:
            raise HTTPException(500, "splat storage is inconsistent")
        if not splat_exists:
            return None
        if not splat_path.is_file() or not metadata_path.is_file():
            raise HTTPException(500, "splat storage is invalid")
        try:
            loaded = json.loads(metadata_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
            raise HTTPException(500, "splat metadata is malformed") from error
        if not isinstance(loaded, dict):
            raise HTTPException(500, "splat metadata is malformed")
        path = loaded.get("path")
        updated_at = loaded.get("updated_at")
        if path != relative_text(relative) or not isinstance(updated_at, str):
            raise HTTPException(500, "splat metadata is malformed")
        try:
            parsed = datetime.fromisoformat(updated_at)
        except ValueError as error:
            raise HTTPException(500, "splat metadata is malformed") from error
        if parsed.tzinfo is None:
            raise HTTPException(500, "splat metadata is malformed")
        return {"path": path, "updated_at": updated_at}

    @staticmethod
    def _info(relative: Path, metadata: dict[str, str] | None) -> dict[str, bool | str | None]:
        if metadata is None:
            return {
                "exists": False,
                "path": relative_text(relative),
                "updated_at": None,
                "url": None,
            }
        return {
            "exists": True,
            "path": relative_text(relative),
            "updated_at": metadata["updated_at"],
            "url": media_url(relative, "/api/splat"),
        }


def normalize_splat(data: bytes) -> bytes:
    """Validate a Niantic SPZ payload and return the original compressed bytes."""
    if not data:
        raise HTTPException(422, "splat body must not be empty")
    if len(data) > MAX_SPLAT_BYTES:
        raise HTTPException(422, "splat body is too large")
    if len(data) < 2 or data[:2] != b"\x1f\x8b":
        raise HTTPException(422, "splat body must be gzip-compressed SPZ")
    try:
        with gzip.GzipFile(fileobj=BytesIO(data)) as stream:
            header = stream.read(16)
            total = len(header)
            while True:
                chunk = stream.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_SPLAT_DECOMPRESSED_BYTES:
                    raise HTTPException(422, "splat body is too large when decompressed")
    except (OSError, EOFError) as error:
        raise HTTPException(422, "splat body must be a valid SPZ file") from error
    if len(header) < 16:
        raise HTTPException(422, "splat body must be a valid SPZ file")
    magic, version, points, sh_degree, _fractional_bits, _flags, _reserved = struct.unpack("<IIIBBBB", header)
    if magic != SPLAT_MAGIC or version not in {1, 2} or not 0 < points <= MAX_SPLAT_POINTS or sh_degree > 3:
        raise HTTPException(422, "splat body must be a valid SPZ file")
    return data
