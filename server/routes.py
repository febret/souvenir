from __future__ import annotations

import json
import random
import re
import uuid
from datetime import datetime, timezone
from email.utils import formatdate
from io import BytesIO
from pathlib import Path
from typing import Iterator, Literal

from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, Response, StreamingResponse
from PIL import Image, UnidentifiedImageError

from .auto_depth import AutoDepthGenerator, AutoDepthService
from .auto_mask import AutoMaskGenerator, AutoMaskService
from .auto_splat import AutoSplatService, SplatGenerator
from .commentary import COMMENTARY_TYPES, commentary_entries, commentary_type, resolve_commentary_file
from .depth_maps import MAX_DEPTH_MAP_BYTES, DepthMapStore
from .media import TTS_WORK_DIRNAME, content_type, file_etag, is_allowed, is_internal_path, is_media, media_type, media_url, metadata, parse_included_dirs, poster_cache_variants, relative_text, resolve_under_root
from .masks import MAX_MASK_BYTES, MaskStore
from .splats import MAX_SPLAT_BYTES, SPLAT_MEDIA_TYPE, SplatStore
from .tags import DEFAULT_ADM_DEPTH_INTENSITY, TagStore
from .thumbnails import POSTER_TIME_MAX, POSTER_TIME_MIN, create_thumbnail
from .trash import move_media
from .tts import (
    CommentaryTtsService,
    TtsGenerator,
    normalize_tts_text,
    normalize_tts_tuning,
    require_request_id,
    validate_tts_voice,
)

_RANGE = re.compile(r"^bytes=(\d*)-(\d*)$")
MAX_UPLOAD_IMAGE_BYTES = 64 * 1024 * 1024
MAX_UPLOAD_VIDEO_BYTES = 512 * 1024 * 1024
MAX_UPLOAD_IMAGE_DIMENSION = 16384
MAX_UPLOAD_COMMENTARY_BYTES = 64 * 1024 * 1024
_SUPPORTED_UPLOAD_IMAGE_FORMATS: dict[str, tuple[str, str]] = {
    "JPEG": ("image/jpeg", ".jpg"),
    "PNG": ("image/png", ".png"),
    "WEBP": ("image/webp", ".webp"),
    "GIF": ("image/gif", ".gif"),
}
_SUPPORTED_UPLOAD_VIDEO_TYPES: dict[str, str] = {
    "video/mp4": ".mp4",
    "video/webm": ".webm",
}


def _included(root: Path, include: list[str], included_dirs: list[str]) -> tuple[Path, ...]:
    return parse_included_dirs([*include, *included_dirs], root)


def _visible_children(root: Path, directory: Path, included: tuple[Path, ...]) -> list[Path]:
    result: list[Path] = []
    for child in directory.iterdir():
        if is_internal_path(child.relative_to(root)):
            continue
        try:
            resolved, relative = resolve_under_root(root, child.relative_to(root))
        except (HTTPException, OSError, RuntimeError, ValueError):
            continue
        if is_allowed(relative, included) and (resolved.is_dir() or is_media(resolved)):
            result.append(resolved)
    return sorted(result, key=lambda item: (not item.is_dir(), item.name.casefold()))


def _tree(root: Path, directory: Path, included: tuple[Path, ...]) -> dict:
    item = metadata(root, directory)
    item["children"] = [
        _tree(root, child, included)
        for child in _visible_children(root, directory, included) if child.is_dir()
    ]
    return item


def _parse_range(header: str, size: int) -> tuple[int, int] | None:
    match = _RANGE.fullmatch(header.strip())
    if not match or size == 0:
        return None
    start_text, end_text = match.groups()
    if not start_text and not end_text:
        return None
    if start_text:
        start = int(start_text)
        end = int(end_text) if end_text else size - 1
        if start >= size or end < start:
            return None
        return start, min(end, size - 1)
    suffix = int(end_text)
    if suffix <= 0:
        return None
    return max(0, size - suffix), size - 1


def _file_chunks(path: Path, start: int, length: int, chunk_size: int = 64 * 1024) -> Iterator[bytes]:
    with path.open("rb") as handle:
        handle.seek(start)
        remaining = length
        while remaining:
            data = handle.read(min(chunk_size, remaining))
            if not data:
                break
            remaining -= len(data)
            yield data


def _stream_media(path: Path, request: Request, *, response_media_type: str | None = None) -> Response:
    stat = path.stat()
    size = stat.st_size
    response_media_type = response_media_type or content_type(path)
    etag = file_etag(path)
    last_modified = formatdate(stat.st_mtime, usegmt=True)
    headers = {"Accept-Ranges": "bytes", "ETag": etag, "Last-Modified": last_modified}
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers={"ETag": etag})
    range_header = request.headers.get("range")
    if range_header is None:
        headers["Content-Length"] = str(size)
        if request.method == "HEAD":
            return Response(status_code=200, headers=headers, media_type=response_media_type)
        return StreamingResponse(_file_chunks(path, 0, size), status_code=200, headers=headers, media_type=response_media_type)
    if_range = request.headers.get("if-range")
    if if_range is not None and if_range != etag:
        headers["Content-Length"] = str(size)
        if request.method == "HEAD":
            return Response(status_code=200, headers=headers, media_type=response_media_type)
        return StreamingResponse(_file_chunks(path, 0, size), status_code=200, headers=headers, media_type=response_media_type)
    selected = _parse_range(range_header, size)
    if selected is None:
        return Response(status_code=416, headers={**headers, "Content-Range": f"bytes */{size}"})
    start, end = selected
    length = end - start + 1
    headers.update({"Content-Range": f"bytes {start}-{end}/{size}", "Content-Length": str(length)})
    if request.method == "HEAD":
        return Response(status_code=206, headers=headers, media_type=response_media_type)
    return StreamingResponse(_file_chunks(path, start, length), status_code=206, headers=headers, media_type=response_media_type)


def add_routes(
    app: FastAPI,
    root: Path,
    commentary_root: Path | None = None,
    *,
    upload_root: Path,
    auto_mask_generator: AutoMaskGenerator | None = None,
    auto_depth_generator: AutoDepthGenerator | None = None,
    auto_splat_generator: SplatGenerator | None = None,
    tts_generator: TtsGenerator | None = None,
) -> None:
    masks = MaskStore(root)
    auto_masks = AutoMaskService(root, masks, generator=auto_mask_generator)
    depth_maps = DepthMapStore(root)
    auto_depth = AutoDepthService(root, depth_maps, generator=auto_depth_generator)
    splats = SplatStore(root)
    auto_splat = AutoSplatService(root, splats, masks, generator=auto_splat_generator)
    tts = (
        CommentaryTtsService(commentary_root / TTS_WORK_DIRNAME, generator=tts_generator)
        if commentary_root is not None
        else None
    )
    app.state.auto_mask_service = auto_masks
    app.state.auto_depth_service = auto_depth
    app.state.auto_splat_service = auto_splat
    app.state.commentary_tts = tts
    tags = TagStore(root)

    @app.get("/api/health")
    def health() -> dict:
        return {"status": "ok", "media_home": str(root), "library_id": app.state.library_id}

    @app.get("/api/library-status")
    def library_status() -> dict:
        return {**app.state.library_scan.progress.snapshot(), "library_id": app.state.library_id}

    @app.get("/api/tree")
    def directory_tree(include: list[str] = Query(default=[]), included_dirs: list[str] = Query(default=[])) -> dict:
        allowed = _included(root, include, included_dirs)
        return _tree(root, root, allowed)

    @app.get("/api/media")
    def directory_listing(
        path: str = "",
        include: list[str] = Query(default=[]),
        included_dirs: list[str] = Query(default=[]),
        sort: str = Query(default="name"),
        limit: int = Query(default=200, ge=1, le=500),
        offset: int = Query(default=0, ge=0),
    ) -> dict:
        directory, relative = resolve_under_root(root, path, directory=True)
        _reject_internal_path(relative)
        allowed = _included(root, include, included_dirs)
        assignments, adm_settings = tags.listing_snapshot()
        children = _visible_children(root, directory, allowed)
        total = len(children)
        sort_mode = sort.lower() if isinstance(sort, str) else "name"
        if sort_mode == "mtime":
            def _mtime_key(item: Path) -> tuple[bool, int, str]:
                try:
                    mtime = item.stat().st_mtime_ns if item.exists() else 0
                except OSError:
                    mtime = 0
                return (not item.is_dir(), -mtime, item.name.casefold())
            children = sorted(children, key=_mtime_key)
        elif sort_mode == "size":
            def _size_key(item: Path) -> tuple[bool, int, str]:
                try:
                    size = item.stat().st_size if item.is_file() else -1
                except OSError:
                    size = -1
                return (not item.is_dir(), size, item.name.casefold())
            children = sorted(children, key=_size_key)
        page = children[offset:offset + limit]
        entries = [
            metadata(
                root,
                child,
                tag_ids=assignments.get(relative_text(child.relative_to(root)), []) if child.is_file() else [],
            )
            for child in page
        ]
        for entry in entries:
            if entry["kind"] != "file" or not entry["media_type"] or not entry["media_type"].startswith("image/"):
                continue
            setting = adm_settings.get(entry["path"])
            entry["adm"] = {
                "configured": isinstance(setting, dict),
                "enabled": bool(setting.get("enabled", False)) if isinstance(setting, dict) else False,
                "depth_intensity": float(setting.get("depth_intensity", DEFAULT_ADM_DEPTH_INTENSITY)) if isinstance(setting, dict) else DEFAULT_ADM_DEPTH_INTENSITY,
                "soft_depth_enabled": bool(setting.get("soft_depth_enabled", False)) if isinstance(setting, dict) else False,
                "soft_depth_blur": float(setting.get("soft_depth_blur", 12)) if isinstance(setting, dict) else 12,
                "fade_depth_enabled": bool(setting.get("fade_depth_enabled", False)) if isinstance(setting, dict) else False,
                "fade_depth_start": float(setting.get("fade_depth_start", 0.5)) if isinstance(setting, dict) else 0.5,
                "focus_blur_enabled": bool(setting.get("focus_blur_enabled", False)) if isinstance(setting, dict) else False,
                "focus_position": str(setting.get("focus_position", "middle")) if isinstance(setting, dict) else "middle",
                "focus_strength": str(setting.get("focus_strength", "middle")) if isinstance(setting, dict) else "middle",
                "light_fx_enabled": bool(setting.get("light_fx_enabled", False)) if isinstance(setting, dict) else False,
                "light_direction": str(setting.get("light_direction", "front")) if isinstance(setting, dict) else "front",
                "light_color": str(setting.get("light_color", "white")) if isinstance(setting, dict) else "white",
                "ambient_color": str(setting.get("ambient_color", "white")) if isinstance(setting, dict) else "white",
                "ambient_intensity": float(setting.get("ambient_intensity", 0.5)) if isinstance(setting, dict) else 0.5,
            }
        return {"path": relative_text(relative), "entries": entries, "directories": [entry for entry in entries if entry["kind"] == "directory"], "files": [entry for entry in entries if entry["kind"] == "file"], "total": total, "limit": limit, "offset": offset, "has_more": offset + len(entries) < total}

    @app.get("/api/media/item")
    def media_item(path: str = Query(default="")) -> Response:
        relative = _media_relative(root, path)
        source = root / relative
        return _no_store({
            "entry": metadata(root, source, tag_ids=tags.tag_ids(relative)),
        })

    @app.get("/api/media/random")
    def random_tagged_media(
        tag_id: str = Query(default=""),
        include: list[str] = Query(default=[]),
        included_dirs: list[str] = Query(default=[]),
        exclude: str = Query(default=""),
    ) -> Response:
        requested_tag = tag_id.strip()
        if not requested_tag:
            raise HTTPException(422, "tag_id is required")
        allowed = _included(root, include, included_dirs)
        assignments = tags.assignments()
        candidates: list[tuple[Path, Path, list[str]]] = []
        for path, assigned_ids in assignments.items():
            if requested_tag not in assigned_ids or path == exclude:
                continue
            try:
                resolved, relative = resolve_under_root(root, path, directory=False)
            except HTTPException:
                continue
            if is_internal_path(relative) or not is_allowed(relative, allowed) or not is_media(resolved):
                continue
            candidates.append((resolved, relative, assigned_ids))
        if not candidates:
            return _no_store({"entry": None})
        resolved, relative, assigned_ids = random.choice(candidates)
        return _no_store({
            "entry": metadata(root, resolved, tag_ids=assigned_ids),
        })

    @app.post("/api/uploads", status_code=201)
    async def upload_images(
        files: list[UploadFile] = File(default=[]),
        generate_depth: bool = Query(default=False, alias="auto_depth"),
        generate_mask: bool = Query(default=False, alias="auto_mask"),
        max_resolution: int = Query(default=512, ge=64, le=2048),
    ) -> Response:
        if not files:
            raise HTTPException(422, "at least one media file is required")
        if is_internal_path(upload_root.relative_to(root)):
            raise HTTPException(500, "upload path is invalid")
        uploads: list[tuple[str, str, bytes]] = [await _read_upload_media(file) for file in files]
        try:
            upload_root.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            raise HTTPException(500, "upload directory is unavailable") from error
        if not upload_root.is_dir():
            raise HTTPException(500, "upload directory is unavailable")
        created: list[Path] = []
        try:
            for stem, suffix, payload in uploads:
                created.append(_write_unique_upload(upload_root, stem=stem, suffix=suffix, payload=payload))
        except OSError as error:
            for created_path in created:
                try:
                    created_path.unlink(missing_ok=True)
                except OSError:
                    pass
            raise HTTPException(500, "upload failed while saving files") from error
        queued_depth: list[dict[str, object]] = []
        queued_mask: list[dict[str, object]] = []
        if generate_depth or generate_mask:
            for created_path in created:
                relative = created_path.relative_to(root)
                if not (media_type(created_path) or "").startswith("image/"):
                    continue
                if generate_depth:
                    queued_depth.append(auto_depth.request(relative, max_dimension=max_resolution))
                if generate_mask:
                    queued_mask.append(auto_masks.request(relative, max_dimension=max_resolution))
        return _no_store(
            {
                "directory": relative_text(upload_root.relative_to(root)),
                "entries": [metadata(root, path) for path in created],
                "auto": {"depth": queued_depth, "mask": queued_mask},
            },
            status_code=201,
        )

    @app.get("/api/tags")
    def list_tags():
        return _no_store(tags.list_tags())

    @app.post("/api/tags", status_code=201)
    async def create_tag(request: Request):
        body = await _json_object(request)
        _require_exact_keys(body, {"name"})
        return tags.create(body["name"])

    @app.patch("/api/tags/{tag_id}")
    async def rename_tag(tag_id: str, request: Request):
        body = await _json_object(request)
        _require_exact_keys(body, {"name"})
        return tags.rename(tag_id, body["name"])

    @app.delete("/api/tags/{tag_id}", status_code=204)
    def delete_tag(tag_id: str) -> Response:
        tags.delete(tag_id)
        return Response(status_code=204)

    @app.get("/api/media-tags")
    def get_media_tags(path: str):
        relative = _media_relative(root, path)
        return _no_store({"path": relative_text(relative), "tag_ids": tags.tag_ids(relative)})

    @app.put("/api/media-tags")
    async def put_media_tags(path: str, request: Request):
        relative = _media_relative(root, path)
        body = await _json_object(request)
        _require_exact_keys(body, {"tag_ids"})
        return _no_store(tags.replace_assignment(relative, body["tag_ids"]))

    @app.get("/api/media-adm")
    def get_media_adm(path: str):
        relative = _image_relative(root, path)
        return _no_store(tags.media_adm_setting(relative))

    @app.put("/api/media-adm")
    async def put_media_adm(path: str, request: Request):
        relative = _image_relative(root, path)
        body = await _json_object(request)
        accepted = {
            "enabled",
            "depth_intensity",
            "soft_depth_enabled",
            "soft_depth_blur",
            "fade_depth_enabled",
            "fade_depth_start",
            "focus_blur_enabled",
            "focus_position",
            "focus_strength",
            "light_fx_enabled",
            "light_direction",
            "light_color",
            "ambient_color",
            "ambient_intensity",
        }
        if not isinstance(body, dict) or not set(body).issubset(accepted):
            raise HTTPException(422, "invalid ADM payload")
        required = {"enabled", "depth_intensity"}
        if not required.issubset(set(body)):
            raise HTTPException(422, "ADM payload must include enabled and depth_intensity")
        return _no_store(
            tags.replace_media_adm_setting(
                relative,
                enabled=body.get("enabled"),
                depth_intensity=body.get("depth_intensity"),
                soft_depth_enabled=body.get("soft_depth_enabled", False),
                soft_depth_blur=body.get("soft_depth_blur", 12),
                fade_depth_enabled=body.get("fade_depth_enabled", False),
                fade_depth_start=body.get("fade_depth_start", 0.5),
                focus_blur_enabled=body.get("focus_blur_enabled", False),
                focus_position=body.get("focus_position", "middle"),
                focus_strength=body.get("focus_strength", "middle"),
                light_fx_enabled=body.get("light_fx_enabled", False),
                light_direction=body.get("light_direction", "front"),
                light_color=body.get("light_color", "white"),
                ambient_color=body.get("ambient_color", "white"),
                ambient_intensity=body.get("ambient_intensity", 0.5),
            )
        )

    @app.put("/api/media-tags/bulk")
    async def put_media_tags_bulk(request: Request):
        body = await _json_object(request)
        _require_exact_keys(body, {"assignments"})
        raw_assignments = body["assignments"]
        if not isinstance(raw_assignments, list):
            raise HTTPException(422, "assignments must be an array")
        assignments: list[tuple[Path, object]] = []
        seen_paths: set[str] = set()
        for assignment in raw_assignments:
            if not isinstance(assignment, dict):
                raise HTTPException(422, "each assignment must be a JSON object")
            _require_exact_keys(assignment, {"path", "tag_ids"})
            path = assignment.get("path")
            if not isinstance(path, str):
                raise HTTPException(422, "path must be a string")
            relative = _media_relative(root, path)
            canonical_path = relative_text(relative)
            if canonical_path in seen_paths:
                raise HTTPException(422, "duplicate media path")
            seen_paths.add(canonical_path)
            assignments.append((relative, assignment["tag_ids"]))
        return _no_store({"assignments": tags.replace_assignments(assignments)})

    @app.get("/api/commentary")
    def list_commentary() -> Response:
        if commentary_root is None:
            return _no_store({"available": False, "entries": []})
        return _no_store({
            "available": True,
            "entries": commentary_entries(
                commentary_root,
                tags.commentary_assignments(),
                tags.commentary_captions(),
                tags.commentary_volumes(),
            ),
        })

    @app.api_route("/api/commentary/file", methods=["GET", "HEAD"])
    def commentary_file(path: str, request: Request) -> Response:
        source, _ = _commentary_relative(commentary_root, path)
        return _stream_media(source, request, response_media_type=commentary_type(source))

    @app.post("/api/commentary", status_code=201)
    async def save_commentary(
        file: UploadFile = File(...),
        tags_value: str = Form(default="[]", alias="tags"),
    ) -> Response:
        _check_commentary_root(commentary_root)
        tag_ids = _parse_tag_ids(tags_value)
        stem, suffix, payload = await _read_commentary_audio(file)
        try:
            commentary_root.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            raise HTTPException(500, "commentary directory is unavailable") from error
        if not commentary_root.is_dir():
            raise HTTPException(500, "commentary directory is unavailable")
        try:
            created = _write_unique_upload(
                commentary_root,
                stem=stem,
                suffix=suffix,
                payload=payload,
            )
        except OSError as error:
            raise HTTPException(500, "commentary save failed while writing the file") from error
        relative = created.relative_to(commentary_root)
        try:
            assignment = tags.replace_commentary_assignment(relative, tag_ids)
        except Exception:
            try:
                created.unlink(missing_ok=True)
            except OSError:
                pass
            raise
        stat = created.stat()
        return _no_store(
            {
                "name": created.name,
                "path": relative_text(relative),
                "media_type": commentary_type(created),
                "size": stat.st_size,
                "mtime": datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat(),
                "url": media_url(relative, "/api/commentary/file"),
                "tag_ids": list(assignment["tag_ids"]),
                "caption": "",
                "volume": 1.0,
            },
            status_code=201,
        )

    @app.get("/api/commentary/tts/voices")
    def tts_voices() -> Response:
        _require_tts(tts)
        try:
            return _no_store({"voices": tts.list_voices()})
        except RuntimeError as error:
            raise HTTPException(502, str(error)) from error

    @app.post("/api/commentary/tts", status_code=201)
    async def request_tts(request: Request) -> Response:
        _require_tts(tts)
        body = await _json_object(request)
        _require_exact_keys(body, {"text", "voice", "pitch", "rate"})
        text = normalize_tts_text(body["text"])
        voice = validate_tts_voice(body["voice"])
        pitch = normalize_tts_tuning(body["pitch"], name="pitch")
        rate = normalize_tts_tuning(body["rate"], name="rate")
        return _no_store(
            tts.request(text, voice, rate_percent=rate, pitch_percent=pitch),
            status_code=201,
        )

    @app.api_route("/api/commentary/tts/file", methods=["GET", "HEAD"])
    def tts_file(request_id: str, request: Request) -> Response:
        _require_tts(tts)
        request_id = require_request_id(request_id)
        found = tts.file(request_id)
        if found is None:
            raise HTTPException(404, "TTS audio is not ready")
        source, tts_media_type = found
        return _stream_media(source, request, response_media_type=tts_media_type)

    @app.get("/api/commentary/tts/{request_id}")
    def tts_status(request_id: str) -> Response:
        _require_tts(tts)
        request_id = require_request_id(request_id)
        snapshot = tts.status(request_id)
        if snapshot is None:
            raise HTTPException(404, "TTS request was not found")
        return _no_store(snapshot)

    @app.delete("/api/commentary/tts/{request_id}")
    def cancel_tts(request_id: str) -> Response:
        _require_tts(tts)
        request_id = require_request_id(request_id)
        return _no_store(tts.cancel(request_id))

    @app.get("/api/commentary-tags")
    def get_commentary_tags(path: str) -> Response:
        _, relative = _commentary_relative(commentary_root, path)
        return _no_store({"path": relative_text(relative), "tag_ids": tags.commentary_tag_ids(relative)})

    @app.put("/api/commentary-tags")
    async def put_commentary_tags(path: str, request: Request) -> Response:
        _, relative = _commentary_relative(commentary_root, path)
        body = await _json_object(request)
        _require_exact_keys(body, {"tag_ids"})
        return _no_store(tags.replace_commentary_assignment(relative, body["tag_ids"]))

    @app.get("/api/commentary-caption")
    def get_commentary_caption(path: str) -> Response:
        _, relative = _commentary_relative(commentary_root, path)
        return _no_store({
            "path": relative_text(relative),
            "caption": tags.commentary_caption(relative),
        })

    @app.put("/api/commentary-caption")
    async def put_commentary_caption(path: str, request: Request) -> Response:
        _, relative = _commentary_relative(commentary_root, path)
        body = await _json_object(request)
        _require_exact_keys(body, {"caption"})
        return _no_store(tags.replace_commentary_caption(relative, body["caption"]))

    @app.get("/api/commentary-volume")
    def get_commentary_volume(path: str) -> Response:
        _, relative = _commentary_relative(commentary_root, path)
        return _no_store({
            "path": relative_text(relative),
            "volume": tags.commentary_volume(relative),
        })

    @app.put("/api/commentary-volume")
    async def put_commentary_volume(path: str, request: Request) -> Response:
        _, relative = _commentary_relative(commentary_root, path)
        body = await _json_object(request)
        _require_exact_keys(body, {"volume"})
        return _no_store(tags.replace_commentary_volume(relative, body["volume"]))

    @app.api_route("/api/file", methods=["GET", "HEAD"])
    def media(path: str, request: Request):
        source, relative = resolve_under_root(root, path, directory=False)
        _reject_internal_path(relative)
        if not media_type(source):
            raise HTTPException(404, "unsupported media type")
        return _stream_media(source, request)

    @app.get("/api/thumbnail")
    def thumbnail(path: str, request: Request, poster_time: float = Query(default=1.0, ge=POSTER_TIME_MIN, le=POSTER_TIME_MAX)):
        source, relative = resolve_under_root(root, path, directory=False)
        _reject_internal_path(relative)
        if not media_type(source):
            raise HTTPException(404, "unsupported media type")
        try:
            cached = create_thumbnail(root, source, relative, poster_time=poster_time)
        except (OSError, ValueError) as error:
            raise HTTPException(500, "thumbnail generation failed") from error
        etag = file_etag(cached)
        if request.headers.get("if-none-match") == etag:
            return Response(status_code=304, headers={"ETag": etag})
        return FileResponse(cached, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600", "ETag": etag})

    @app.delete("/api/media")
    def delete_media(path: str):
        source, relative = resolve_under_root(root, path, directory=False)
        _reject_internal_path(relative)
        if media_type(source) is None:
            raise HTTPException(404, "unsupported media type")
        move_media(root, relative)
        tags.remove_media(relative)
        masks.delete(relative)
        depth_maps.delete(relative)
        splats.delete(relative)
        try:
            variants = poster_cache_variants(root, relative)
            for cache in variants:
                if cache.is_file() and not cache.is_symlink():
                    cache.unlink()
        except OSError as error:
            raise HTTPException(
                500,
                "media was trashed but its cached thumbnail could not be removed",
            ) from error
        auto_masks.cancel(relative)
        auto_depth.cancel(relative)
        auto_splat.cancel(relative)
        return _no_store({"path": relative_text(relative), "trashed": True})

    @app.get("/api/mask-info")
    def mask_info(path: str):
        relative = masks.media_relative(path)
        return Response(
            content=json_response(masks.info(relative)),
            media_type="application/json",
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/api/mask")
    def get_mask(path: str, variant: Literal["display", "binary"] = "display"):
        relative = masks.media_relative(path)
        return Response(content=masks.read(relative, variant=variant), media_type="image/png", headers={"Cache-Control": "no-store"})

    @app.put("/api/mask")
    async def put_mask(path: str, request: Request, blur: int = Query(default=0, ge=0, le=64)):
        relative = masks.media_relative(path)
        content_type_header = request.headers.get("content-type", "")
        if content_type_header.split(";", 1)[0].strip().lower() != "image/png":
            raise HTTPException(415, "mask content type must be image/png")
        content_length = request.headers.get("content-length")
        if content_length is not None:
            try:
                declared_length = int(content_length)
            except ValueError as error:
                raise HTTPException(400, "invalid Content-Length") from error
            if declared_length < 0:
                raise HTTPException(400, "invalid Content-Length")
            if declared_length > MAX_MASK_BYTES:
                raise HTTPException(413, "mask body is too large")
        body = await _read_mask_body(request)
        return masks.write(relative, body, blur)

    @app.delete("/api/mask")
    def delete_mask(path: str):
        relative = masks.media_relative(path)
        return masks.delete(relative)

    @app.post("/api/mask/auto")
    def request_auto_mask(
        path: str,
        max_resolution: int = Query(default=512, ge=64, le=2048),
    ):
        relative = _image_relative(root, path)
        return _no_store(auto_masks.request(relative, max_dimension=max_resolution))

    @app.get("/api/mask/auto")
    def auto_mask_status(path: str):
        relative = _image_relative(root, path)
        return _no_store(auto_masks.status(relative))

    @app.delete("/api/mask/auto")
    def cancel_auto_mask(path: str):
        relative = _image_relative(root, path)
        return _no_store(auto_masks.cancel(relative))

    @app.get("/api/depth-info")
    def depth_info(path: str):
        relative = depth_maps.image_relative(path)
        return Response(
            content=json_response(depth_maps.info(relative)),
            media_type="application/json",
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/api/depth")
    def get_depth(path: str):
        relative = depth_maps.image_relative(path)
        return Response(content=depth_maps.read(relative), media_type="image/png", headers={"Cache-Control": "no-store"})

    @app.put("/api/depth")
    async def put_depth(path: str, request: Request):
        relative = depth_maps.image_relative(path)
        content_type_header = request.headers.get("content-type", "")
        if content_type_header.split(";", 1)[0].strip().lower() != "image/png":
            raise HTTPException(415, "depth content type must be image/png")
        content_length = request.headers.get("content-length")
        if content_length is not None:
            try:
                declared_length = int(content_length)
            except ValueError as error:
                raise HTTPException(400, "invalid Content-Length") from error
            if declared_length < 0:
                raise HTTPException(400, "invalid Content-Length")
            if declared_length > MAX_DEPTH_MAP_BYTES:
                raise HTTPException(413, "depth body is too large")
        body = await _read_depth_body(request)
        return depth_maps.write(relative, body)

    @app.delete("/api/depth")
    def delete_depth(path: str):
        relative = depth_maps.image_relative(path)
        return depth_maps.delete(relative)

    @app.post("/api/depth/auto")
    def request_auto_depth(
        path: str,
        max_resolution: int = Query(default=512, ge=64, le=2048),
    ):
        relative = _image_relative(root, path)
        return _no_store(auto_depth.request(relative, max_dimension=max_resolution))

    @app.get("/api/depth/auto")
    def auto_depth_status(path: str):
        relative = _image_relative(root, path)
        return _no_store(auto_depth.status(relative))

    @app.delete("/api/depth/auto")
    def cancel_auto_depth(path: str):
        relative = _image_relative(root, path)
        return _no_store(auto_depth.cancel(relative))

    @app.get("/api/splat-info")
    def splat_info(path: str):
        relative = splats.image_relative(path)
        return Response(
            content=json_response(splats.info(relative)),
            media_type="application/json",
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/api/splat")
    def get_splat(path: str):
        relative = splats.image_relative(path)
        info = splats.info(relative)
        data = splats.read(relative)
        headers = {"Cache-Control": "private, max-age=86400"}
        if info.get("updated_at"):
            headers["ETag"] = f'"{info["updated_at"]}"'
        return Response(content=data, media_type=SPLAT_MEDIA_TYPE, headers=headers)

    @app.delete("/api/splat")
    def delete_splat(path: str):
        relative = splats.image_relative(path)
        return splats.delete(relative)

    @app.post("/api/splat/auto")
    def request_auto_splat(
        path: str,
        max_resolution: int = Query(default=1024, ge=64, le=2048),
    ):
        relative = _image_relative(root, path)
        return _no_store(auto_splat.request(relative, max_dimension=max_resolution))

    @app.get("/api/splat/auto")
    def auto_splat_status(path: str):
        relative = _image_relative(root, path)
        return _no_store(auto_splat.status(relative))

    @app.delete("/api/splat/auto")
    def cancel_auto_splat(path: str):
        relative = _image_relative(root, path)
        return _no_store(auto_splat.cancel(relative))

    @app.post("/api/adm/auto")
    def request_adm(
        path: str,
        max_resolution: int = Query(default=512, ge=64, le=2048),
    ):
        relative = _image_relative(root, path)
        return _no_store(
            _adm_status(
                relative,
                request_missing=True,
                max_resolution=max_resolution,
            )
        )

    @app.get("/api/adm/auto")
    def adm_status(path: str):
        relative = _image_relative(root, path)
        return _no_store(_adm_status(relative, request_missing=False))

    @app.delete("/api/adm/auto")
    def cancel_adm(path: str):
        relative = _image_relative(root, path)
        mask = auto_masks.status(relative)
        depth = auto_depth.cancel(relative)
        return _no_store(_combined_adm_snapshot(relative, mask, depth))

    def _adm_status(
        relative: Path,
        *,
        request_missing: bool,
        max_resolution: int = 512,
    ) -> dict[str, object]:
        depth_info = depth_maps.info(relative)
        mask_state = auto_masks.status(relative)
        depth_state = (
            auto_depth.request(relative, max_dimension=max_resolution)
            if request_missing and not depth_info["exists"]
            else auto_depth.status(relative)
        )
        return _combined_adm_snapshot(relative, mask_state, depth_state)

    def _combined_adm_snapshot(relative: Path, mask_state: dict[str, object], depth_state: dict[str, object]) -> dict[str, object]:
        depth_status = str(depth_state.get("status", "idle"))
        if depth_status == "failed":
            status = "failed"
        elif depth_status == "running":
            status = "running"
        elif depth_status == "queued":
            status = "queued"
        elif depth_status == "cancelled":
            status = "cancelled"
        elif bool(depth_state.get("depth", {}).get("exists")):
            status = "completed"
        else:
            status = "idle"
        return {
            "path": relative_text(relative),
            "status": status,
            "mask": mask_state,
            "depth": depth_state,
        }


async def _read_mask_body(request: Request) -> bytes:
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_MASK_BYTES:
            raise HTTPException(413, "mask body is too large")
        chunks.append(chunk)
    return b"".join(chunks)


async def _read_depth_body(request: Request) -> bytes:
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_DEPTH_MAP_BYTES:
            raise HTTPException(413, "depth body is too large")
        chunks.append(chunk)
    return b"".join(chunks)


async def _read_upload_media(file: UploadFile) -> tuple[str, str, bytes]:
    content_type_header = (file.content_type or "").split(";", 1)[0].strip().lower()
    if content_type_header.startswith("image/"):
        return await _read_upload_image(file)
    if content_type_header in _SUPPORTED_UPLOAD_VIDEO_TYPES:
        return await _read_upload_video(file)
    raise HTTPException(415, "upload content type must be image/* or video/mp4, video/webm")


async def _read_upload_image(file: UploadFile) -> tuple[str, str, bytes]:
    content_type_header = (file.content_type or "").split(";", 1)[0].strip().lower()
    if not content_type_header.startswith("image/"):
        raise HTTPException(415, "upload content type must be image/*")
    payload = await file.read()
    if not payload:
        raise HTTPException(422, "uploaded image is empty")
    if len(payload) > MAX_UPLOAD_IMAGE_BYTES:
        raise HTTPException(413, "uploaded image is too large")
    try:
        with Image.open(BytesIO(payload)) as image:
            if image.width <= 0 or image.height <= 0:
                raise HTTPException(422, "uploaded image has invalid dimensions")
            if image.width > MAX_UPLOAD_IMAGE_DIMENSION or image.height > MAX_UPLOAD_IMAGE_DIMENSION:
                raise HTTPException(413, "uploaded image dimensions are too large")
            image_format = image.format
    except HTTPException:
        raise
    except (UnidentifiedImageError, OSError, ValueError):
        raise HTTPException(415, "unsupported uploaded image format") from None
    if image_format not in _SUPPORTED_UPLOAD_IMAGE_FORMATS:
        raise HTTPException(415, "unsupported uploaded image format")
    _, canonical_suffix = _SUPPORTED_UPLOAD_IMAGE_FORMATS[image_format]
    stem, suffix = _upload_stem_and_suffix_from_name(file.filename, fallback_suffix=canonical_suffix)
    if media_type(Path(f"x{suffix}")) != _SUPPORTED_UPLOAD_IMAGE_FORMATS[image_format][0]:
        suffix = canonical_suffix
    return stem, suffix, payload


def _looks_like_mp4(payload: bytes) -> bool:
    return len(payload) >= 12 and payload[4:8] == b"ftyp"


def _looks_like_webm(payload: bytes) -> bool:
    return payload[:4] == b"\x1a\x45\xdf\xa3"


async def _read_upload_video(file: UploadFile) -> tuple[str, str, bytes]:
    content_type_header = (file.content_type or "").split(";", 1)[0].strip().lower()
    canonical_suffix = _SUPPORTED_UPLOAD_VIDEO_TYPES.get(content_type_header)
    if canonical_suffix is None:
        raise HTTPException(415, "unsupported uploaded video format")
    payload = await _read_bounded(file, MAX_UPLOAD_VIDEO_BYTES, too_large_message="uploaded video is too large")
    if not payload:
        raise HTTPException(422, "uploaded video is empty")
    valid = _looks_like_mp4(payload) if canonical_suffix == ".mp4" else _looks_like_webm(payload)
    if not valid:
        raise HTTPException(415, "unsupported uploaded video format")
    stem, suffix = _upload_stem_and_suffix_from_name(file.filename, fallback_suffix=canonical_suffix)
    # Container magic already validated against the declared content type;
    # trust the content type over the filename extension.
    suffix = canonical_suffix
    return stem, suffix, payload


async def _read_bounded(file: UploadFile, max_bytes: int, *, too_large_message: str = "uploaded file is too large") -> bytes:
    chunks: list[bytes] = []
    total = 0
    while total <= max_bytes:
        chunk = await file.read(min(1024 * 1024, max_bytes + 1 - total))
        if not chunk:
            break
        chunks.append(chunk)
        total += len(chunk)
    if total > max_bytes:
        raise HTTPException(413, too_large_message)
    return b"".join(chunks)


def _upload_stem_and_suffix_from_name(filename: str | None, *, fallback_suffix: str) -> tuple[str, str]:
    name = "" if filename is None else Path(filename).name.strip()
    if not name:
        raise HTTPException(422, "uploaded file must have a filename")
    candidate = Path(name)
    stem = candidate.stem.strip() if candidate.suffix else name
    stem = stem.rstrip(".")
    if not stem:
        stem = "image"
    suffix = candidate.suffix.lower() if candidate.suffix else fallback_suffix
    if suffix and media_type(Path(f"x{suffix}")) is None:
        suffix = fallback_suffix
    return stem, suffix


def _write_unique_upload(destination_root: Path, *, stem: str, suffix: str, payload: bytes) -> Path:
    index = 1
    while True:
        filename = f"{stem}{suffix}" if index == 1 else f"{stem} ({index}){suffix}"
        destination = destination_root / filename
        try:
            with destination.open("xb") as handle:
                handle.write(payload)
            return destination
        except FileExistsError:
            index += 1


def _reject_internal_path(relative: Path) -> None:
    if is_internal_path(relative):
        raise HTTPException(404, "media path was not found")


def _media_relative(root: Path, path: str) -> Path:
    source, relative = resolve_under_root(root, path, directory=False)
    _reject_internal_path(relative)
    if media_type(source) is None:
        raise HTTPException(404, "unsupported media type")
    return source.relative_to(root)


def _image_relative(root: Path, path: str) -> Path:
    source, relative = resolve_under_root(root, path, directory=False)
    _reject_internal_path(relative)
    source_type = media_type(source)
    if source_type is None or not source_type.startswith("image/"):
        raise HTTPException(404, "unsupported media type")
    return source.relative_to(root)


def _commentary_relative(root: Path | None, path: str) -> tuple[Path, Path]:
    if root is None:
        raise HTTPException(404, "commentary is unavailable")
    return resolve_commentary_file(root, path)


def _commentary_unavailable() -> HTTPException:
    return HTTPException(404, "commentary is unavailable")


def _check_commentary_root(root: Path | None) -> None:
    if root is None:
        raise _commentary_unavailable()


def _require_tts(tts: CommentaryTtsService | None) -> CommentaryTtsService:
    if tts is None:
        raise _commentary_unavailable()
    return tts


def _parse_tag_ids(raw: str) -> list[str]:
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as error:
        raise HTTPException(422, "tags must be a JSON array of tag IDs") from error
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise HTTPException(422, "tags must be a JSON array of tag IDs")
    return value


async def _read_commentary_audio(file: UploadFile) -> tuple[str, str, bytes]:
    content_type_header = (file.content_type or "").split(";", 1)[0].strip().lower()
    if not content_type_header.startswith("audio/"):
        raise HTTPException(415, "upload content type must be audio/*")
    payload = await file.read()
    if not payload:
        raise HTTPException(422, "uploaded commentary is empty")
    if len(payload) > MAX_UPLOAD_COMMENTARY_BYTES:
        raise HTTPException(413, "uploaded commentary is too large")
    if not _looks_like_audio(payload):
        raise HTTPException(422, "uploaded commentary is not a supported audio file")
    stem, suffix = _commentary_stem_and_suffix_from_name(file.filename)
    return stem, suffix, payload


def _looks_like_audio(payload: bytes) -> bool:
    head = payload[:16]
    if head.startswith(b"RIFF") and payload[8:12] == b"WAVE":
        return True
    if head.startswith((b"ID3", b"OggS", b"fLaC", b"FORM")):
        return True
    if payload[4:8] == b"ftyp":
        return True
    if len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0:
        # MP3 frame sync or ADTS header.
        return True
    return False


def _commentary_stem_and_suffix_from_name(filename: str | None) -> tuple[str, str]:
    name = "" if filename is None else Path(filename).name.strip()
    suffix = (Path(name).suffix.lower() if name else "")
    if suffix not in COMMENTARY_TYPES:
        suffix = ".wav"
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    stem = f"commentary-{stamp}-{uuid.uuid4().hex[:6]}"
    return stem, suffix


async def _json_object(request: Request) -> dict:
    try:
        body = await request.json()
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise HTTPException(422, "request body must be a JSON object") from None
    if not isinstance(body, dict):
        raise HTTPException(422, "request body must be a JSON object")
    return body


def _require_exact_keys(body: dict, expected: set[str]) -> None:
    if set(body) != expected:
        raise HTTPException(422, f"request body must contain only {', '.join(sorted(expected))}")


def _no_store(value: dict, *, status_code: int = 200) -> Response:
    return Response(
        content=json.dumps(value, ensure_ascii=False, separators=(",", ":")),
        status_code=status_code,
        media_type="application/json",
        headers={"Cache-Control": "no-store"},
    )


def json_response(value: dict[str, bool | int | str | None]) -> bytes:
    return json.dumps(value, separators=(",", ":")).encode("utf-8")
