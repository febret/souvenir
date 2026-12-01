# Souvenir architecture

This document describes how Souvenir's local FastAPI server and browser-based
Three.js/OpenXR client fit together. It is intended for contributors extending
the media APIs, spatial UI, input system, or persistence model.

## Architectural goals

Souvenir is designed around a few constraints:

- Media stays on the local computer and local network.
- Meta Quest 3 passthrough and hand input are the primary runtime target.
- Browser-native media is streamed directly; there is no transcoding pipeline.
- Filesystem paths remain relative to a configured media root.
- Renderer-independent state and geometry live in small core modules so they
  can be tested without an XR headset.
- Durable masks, shared tags, commentary assignments, captions, and per-sound
  volume belong to the server; per-device UI/layout preferences belong to
  browser storage.
- GPU inference (auto masks and depth fields) is delegated to a ComfyUI server
  on the local network; the Souvenir server itself has no torch/CUDA stack.

## System context

```mermaid
flowchart LR
  User[Quest 3 user]
  Browser[Quest Browser<br/>Portal + Three.js/OpenXR client]
  Supervisor[Python console supervisor]
  Worker[Uvicorn worker<br/>FastAPI application]
  Comfy[ComfyUI on LAN<br/>delphi:8188]
  Library[(Configured media root)]
  Commentary[(Optional commentary root)]
  Internal[(Internal data<br/>certs, thumbnails, masks,<br/>tags + commentary metadata)]

  User -->|hand rays / pinch gestures| Browser
  Browser -->|HTTPS JSON, PNG masks,<br/>media/audio byte ranges| Worker
  Supervisor -->|spawn, stop, \\r restart| Worker
  Worker -->|safe relative paths| Library
  Worker -->|safe audio-relative paths| Commentary
  Worker -->|scaled PNG + workflow| Comfy
  Comfy -->|mask/depth PNG| Worker
  Worker --> Internal
  Worker -->|static app/dist| Browser
  Browser -->|settings + library-scoped layout| LocalStorage[(Browser localStorage)]
```

The Python supervisor and Uvicorn worker are separate processes. Restarting the
worker reloads code and static assets while browser clients remain open on the
same address.

## Repository structure

| Path | Responsibility |
|---|---|
| `server/` | FastAPI application, media/commentary filesystem boundaries, TLS, thumbnails, masks, tags, commentary metadata, scan progress, ComfyUI GPU client, and supervision |
| `app/` | Portal HTML/CSS, renderer-independent client core, Three.js scene, OpenXR input, and bundled assets |
| `test/server/` | Pytest unit and API tests |
| `test/client/` | Vitest tests for state, geometry, persistence, and media-layout logic |
| `test/browser/` | Playwright portal and real WebGL scene flows |
| `doc/` | User and architecture documentation |

---

## Server architecture

### Process and startup model

`start.sh` validates `SOUVENIR_MEDIA_HOME` and runs:

```text
python -m server --host 0.0.0.0 --port <port> --https
```

`server.__main__` has two modes:

1. **Supervisor mode** owns the terminal, reads console commands, and starts a
   child Python process.
2. **Worker mode** (`--worker`) creates and runs the Uvicorn/FastAPI
   application.

The literal console command `\r` gracefully stops the worker and starts a new
one with the same Python executable, host, port, media-home environment, HTTPS
flag, and certificate directory. `Ctrl+C` stops both processes. Worker shutdown
has a bounded graceful period followed by targeted forced termination.

The supervisor logic is split between:

- `server/__main__.py`: CLI, worker lifecycle, stdin thread, and OS signals.
- `server/supervisor.py`: worker command construction and injectable lifecycle
  helpers used by tests.

### Configuration, library identity, and TLS

`server/config.py` reads:

- `SOUVENIR_MEDIA_HOME` (required existing directory)
- `SOUVENIR_COMMENTARY_DIR` (optional existing audio directory)
- `SOUVENIR_PORT` (default `8000`)
- `SOUVENIR_COMFYUI_URL` (default `http://delphi:8188`)
- `SOUVENIR_COMFYUI_TIMEOUT` (workflow wait, default `300` seconds)
- `SOUVENIR_COMFYUI_MASK_MODEL` / `SOUVENIR_COMFYUI_DEPTH_MODEL`
  (ComfyUI model file names; see `doc/comfyui-backend.md`)

It also derives a versioned SHA-256 `library_id` from the canonical resolved
root. The ID does not reveal the raw path and lets the client distinguish, for
example, `/g` from `/g/Intel`.

For HTTPS, `server/certificates.py` maintains a local CA and server identity.
The server certificate includes localhost and discovered LAN addresses. New
addresses cause a server-certificate reissue under the existing trusted CA.
Generated files normally live in `<media root>/.souvenir-certs/`.

### FastAPI composition and lifecycle

`server/application.py:create_app()`:

1. Resolves and validates the media root.
2. Creates a `LibraryScanService`.
3. Registers API routes from `server/routes.py`.
4. Registers static app/SPA fallback routes.
5. Starts the first-load scan from the FastAPI lifespan.

Shared process state is intentionally small:

- `app.state.media_home`
- `app.state.library_id`
- `app.state.library_scan`

The library scan runs in a daemon thread. `LibraryScanProgress` protects mutable
progress with a lock and exposes scanning/ready/error state, file/media/folder
counts, current relative path, messages, and timestamps. The scan is for startup
observability; directory APIs still read the filesystem directly rather than
querying a persistent index.

### Filesystem and media boundary

`server/media.py` is the central trust boundary:

- Only JPEG, PNG, WebP, GIF, MP4, and WebM are media.
- Requests must use relative paths.
- Absolute paths, drive paths, `.` components, and `..` traversal are rejected.
- Strict resolution must remain under the configured root, preventing symlink
  escapes.
- Internal directories are excluded from scans/listings and rejected by direct
  media routes:
  - `.souvenir-certs`
  - `.souvenir-thumbnails`
  - `.souvenir-masks`
  - `.souvenir-depth`
  - `.souvenir-splats`
  - `.trashcan`
- The internal `.souvenir-tags.json` state file is likewise excluded from media
  listings and direct file/thumbnail access.

Metadata contains relative path, type, size, modification time, and generated
file/thumbnail URLs. The server does not expose host filesystem paths as media
identifiers.

`DELETE /api/media` (see API surface below) moves a validated media file into
`<media root>/.trashcan`, mirroring the file's relative directory structure and
uniquifying collisions with a numeric suffix. The move is the authoritative
step; afterwards the server purges that media's derived state (media tag
assignments, ADM settings, mask, depth map, splat, cached thumbnail, and any
queued auto mask/depth/splat jobs). `.trashcan` follows the same containment
rules as the other internal directories and is excluded from scans, listings,
and direct media routes.

### API surface

| Endpoint | Responsibility |
|---|---|
| `GET /api/health` | Worker health, media-home diagnostic, and `library_id` |
| `GET /api/library-status` | First-load scan progress plus `library_id` |
| `GET /api/tree` | Recursive directory metadata |
| `GET /api/media?path=` | One directory's child directories and media entries, with optional `sort`, bounded `limit`/`offset` pagination (default 200, max 500), and `total`/`has_more`; the portal and XR browser request the 500 maximum and page that result client-side |
| `GET /api/media/item?path=` | One validated media entry with its metadata and applied tag IDs, used to reopen a shared viewer URL |
| `GET /api/media/random?tag_id=` | One random media entry carrying the requested tag across the browsable media home, with optional `included_dirs` scope and an `exclude` path used to avoid reopening the current item |
| `DELETE /api/media?path=` | Move a validated media file to the internal `.trashcan` and purge its derived state |
| `POST /api/uploads` | Validate and store one or more uploaded images or videos under `<media_home>/<upload_dirname>`. Optional `auto_depth`/`auto_mask` flags queue queued images for ADM depth and background mask generation via the existing services. |
| `GET, HEAD /api/file?path=` | Full or single-range media streaming with `ETag`/`If-Range` support |
| `GET /api/thumbnail?path=` | Cached JPEG image thumbnail or video poster frame (`poster_time` 0–60s), `ETag`-conditional |
| `GET /api/mask-info?path=` | No-store mask presence, blur, timestamp, and URL |
| `GET /api/mask?path=` | Raw persisted erase-mask PNG |
| `PUT /api/mask?path=&blur=` | Validate and save normalized PNG + blur metadata |
| `DELETE /api/mask?path=` | Idempotently remove a media mask |
| `GET, PUT, DELETE /api/depth` | Depth-map PNG, metadata, and deletion |
| `GET /api/splat-info?path=` | No-store splat presence, timestamp, and versioned URL |
| `GET, DELETE /api/splat?path=` | Raw gzipped SPZ bytes or deletion |
| `POST, GET, DELETE /api/splat/auto?path=` | Queue, poll, or cancel TripoSplat generation |
| `GET, POST /api/tags` | List or create shared tag definitions |
| `PATCH, DELETE /api/tags/{id}` | Rename or delete a stable tag definition |
| `GET, PUT /api/media-tags?path=` | Read or replace one media file's tag IDs |
| `PUT /api/media-tags/bulk` | Atomically replace tag IDs for multiple validated media paths |
| `GET /api/commentary` | Commentary availability and recursive audio metadata |
| `GET, HEAD /api/commentary/file?path=` | Full or ranged browser-native audio |
| `POST /api/commentary` | Validate audio magic + size, save uniquely, attach shared tag IDs |
| `GET /api/commentary/tts/voices` | No-store Edge-TTS voice catalog (6h server cache, 10s fetch timeout) |
| `POST /api/commentary/tts` | Queue a `{text, voice, pitch, rate}` preview; returns queued snapshot |
| `GET /api/commentary/tts/{id}` | Poll queued/running/completed/failed/cancelled snapshot |
| `DELETE /api/commentary/tts/{id}` | Cancel a queued/running preview |
| `GET, HEAD /api/commentary/tts/file?request_id=` | Full or ranged preview audio for completed jobs |
| `GET, PUT /api/commentary-tags?path=` | Read or replace one sound's shared tag IDs |
| `GET, PUT /api/commentary-caption?path=` | Read or replace one sound's caption sequence |
| `GET, PUT /api/commentary-volume?path=` | Read or replace one sound's normalized 0–1 volume |

Video seeking depends on byte-range responses. Valid ranges return `206` with
`Content-Range`; invalid ranges return `416`. Media and thumbnail responses
carry an `ETag` derived from file size and modification time and honor
`If-None-Match` (`304`) and `If-Range` (stale validators fall back to `200`).

`upload_dirname` defaults to `uploads` and is configurable with
`SOUVENIR_UPLOAD_DIRNAME`. Uploads remain inside `SOUVENIR_MEDIA_HOME` and then
flow through normal media listing/file/thumbnail APIs. `POST /api/uploads`
accepts images (JPEG, PNG, WebP, GIF up to 64 MiB, Pillow-validated) and videos
(MP4, WebM up to 512 MiB, container-magic validated); depth/mask auto-generation
flags apply to images only.

When the portal's **Generate depth on upload** / **Generate background mask on
upload** settings are enabled, the client appends `auto_depth=1`, `auto_mask=1`,
and `max_resolution=<admMaxResolution>` to `POST /api/uploads`. After the files
are written, the upload endpoint enqueues each created media path into
`AutoDepthService` and/or `AutoMaskService` and returns their job snapshots in a
new `auto: {depth: [...], mask: [...]}` response field (empty arrays when no
flag is set). The in-process queue workers forward each job to ComfyUI and store
the returned artifacts into `.souvenir-depth/` and `.souvenir-masks/` exactly
like in-app ADM and Auto Mask requests; queued/running jobs for the same path are
deduplicated by the services.

### GPU inference and ComfyUI

`server/comfyui.py` is the only GPU boundary. It speaks ComfyUI's REST API with
the Python standard library (no torch, transformers, or local model downloads):

1. `ComfyUiAutoMaskGenerator` / `ComfyUiAutoDepthGenerator` /
   `ComfyUiAutoSplatGenerator` decode the source, resize it to the requested
   inference dimension, and upload a temporary PNG.
2. `mask_workflow` runs `LoadImage → LoadBackgroundRemovalModel →
   RemoveBackground → MaskToImage → PreviewImage` (BiRefNet).
3. `depth_workflow` runs `LoadImage → LoadDA3Model → DA3Inference (mono) →
   DA3Render (min_max depth) → PreviewImage` (Depth Anything 3).
4. `splat_workflow` runs the same BiRefNet mask through TripoSplat
   (`TripoSplatPreprocessImage → TripoSplatConditioning → KSampler →
   VAEDecodeTripoSplat → SplatToFile3D(spz) → SaveGLB`), and also previews the
   mask so the service can persist it alongside the splat.
5. The client polls `/history/<prompt_id>`, downloads `/view`, and returns PNG
   or SPZ bytes in the existing `(bytes, device)` generator contracts. `device`
   is `comfyui`.

`AutoSplatService` stores the SPZ under `.souvenir-splats` and, when the image
has no existing mask, the automatic BiRefNet mask under `.souvenir-masks`
(manual masks are never overwritten). Its status snapshot contains both `splat`
and `mask` info so the client can refresh the cutout after generation.
Delete/trash purges `.souvenir-splats` with the other derived state.

Configuration comes from `SOUVENIR_COMFYUI_URL` (default
`http://delphi:8188`), `SOUVENIR_COMFYUI_TIMEOUT`, and the mask/depth/splat
model file names (see `server/config.py:comfyui_settings`). The worker tolerates
ComfyUI queue delays up to the timeout, removes cancelled queued prompts with
`POST /queue`, and interrupts only its own running prompt with
`POST /interrupt {"prompt_id": ...}` so sharing the GPU host with
`delphi-comfyui` tooling is safe. Failures are reported through the existing
auto mask/depth/splat status `error` field; the server never silently falls back
to CPU inference.

The browser renders splats with Spark (`@sparkjsdev/spark`). The library is
imported lazily on first use, a single `SparkRenderer` is attached to the main
scene, and each panel owns a `SplatMesh` constrained to `raycastable: false`.
The invisible panel surface remains the ray/UV proxy, so panel selection, mask
editing, and gestures continue to work. Splat mode is mutually exclusive with
the depth-displacement mode per panel.

Model files live on the GPU host, not in the media root. They are installed or
re-downloaded with `scripts/install_comfyui_models.py`, which checks the HTTP
API, verifies files over SSH, and downloads only missing artifacts. See
[comfyui-backend.md](comfyui-backend.md) for the model list, provisioning, and
troubleshooting.

### Thumbnails and masks

`server/thumbnails.py` caches path-hashed JPEGs under
`.souvenir-thumbnails`. Image thumbnails use Pillow and EXIF transpose. Video
posters use an `ffmpeg` frame grab at a clamped `poster_time` (default 1s) when
`ffmpeg` is installed, falling back to the generated placeholder otherwise, so
there is no new runtime dependency. Poster cache keys include the quantized
poster time plus size/mtime validation. Per-path locks deduplicate concurrent
generations for the same thumbnail.

`server/masks.py:MaskStore` stores a raw erase-mask PNG and JSON metadata under
`.souvenir-masks`, keyed by a SHA-256 of the normalized relative media path.
Uploads are:

- limited to 16 MiB;
- required to be PNG;
- limited to 2048 pixels per dimension;
- decoded, validated, and re-encoded as RGBA;
- written through exclusive temporary files, `fsync`, and `os.replace`;
- rolled back when a paired metadata update fails.

An in-process `RLock` coordinates reads/writes. The PNG/JSON pair has
best-effort rollback consistency but is not a cross-process transactional data
store; a database-backed `MaskStore` would be the natural extension for
multi-writer deployments.

`server/tags.py:TagStore` keeps stable tag definitions, separate media and
commentary path assignments, commentary caption strings, and per-sound volume
values in the atomic single-file store `.souvenir-tags.json`. Reads are cached
by file size/mtime under the store lock and invalidated on save, and
`listing_snapshot()` serves assignments plus ADM settings from a single parse
so directory listings no longer read the file twice. Versions 1–4
migrate to schema version 5 without losing assignments or captions. Captions
are trimmed, control-character checked, and limited to 5000 characters; volume
is constrained to 0–1 and omitted from storage at its default of 1. Tag names
are trimmed, length/control-character checked, limited to 100 definitions, and
case-insensitively unique. Renames retain IDs; deletes remove the ID from every
assignment namespace. Media directory listings and commentary metadata include
canonical ordered `tag_ids`.

`server/commentary.py` treats the optional commentary directory as an
independent filesystem boundary. It recursively discovers supported audio,
skips hidden/symlink entries, returns only relative metadata plus server-owned
tags, captions, and volume, and uses the same range-streaming response path as
media.
Supported types are WAV, MP3, OGG/Opus, M4A/AAC, and WebM.

`POST /api/commentary` accepts `audio/*` uploads up to 64 MiB, sniffs audio
magic bytes (WAV/MP3/OGG/FLAC/M4A/ADTS), saves under a server-generated
`commentary-{timestamp}-{rand}` name, and attaches shared tag IDs atomically;
tag-assignment failure deletes the file. `server/tts.py:CommentaryTtsService`
queues Edge-TTS previews (max 24 pending, last 32 terminal snapshots) into
`<commentary>/.souvenir-tts/`, which is excluded from media listing/scan/file
access via `INTERNAL_DIRECTORIES` and hidden from commentary listing by the
dot-prefix rule. Preview polling is generation-guarded on the client; cancel
marks queued/running jobs cancelled and removes their files.

### Static client

The server prefers `app/dist/` and falls back to `app/` during development.
Existing files use `FileResponse`; other safe paths return `index.html` for SPA
fallback. Static paths are independently constrained to the static root.

---

## Client architecture

### Portal and startup

`app/src/main.js` creates `HomeController`, which owns the non-XR DOM:

- polls `/api/library-status` during startup scanning;
- loads health and validates `library_id`;
- loads the collapsible directory tree;
- persists selected folders, autoplay, slideshow interval, and caption display
  size/transparency/distance, plus ADM defaults and upload-time auto
  depth/background mask toggles;
- manages shared tag definitions plus compact commentary filtering, test
  playback, tags, captions, and per-sound volume;
- detects immersive AR support;
- gates Browse Mode, Desktop Preview, and XR entry until the library is ready.

Browse and tagging controllers are loaded on first entry to their respective
modes. The spatial runtime remains eagerly available so XR/preview launch can
construct its debug and interaction surface synchronously after activation.

`app/src/services/media-api.js:MediaApi` is the HTTP boundary. It wraps server
JSON calls, media/thumbnail URLs, mask GET/PUT/DELETE operations, tag-definition
CRUD, media/commentary tag assignments, commentary captions/volume, commentary
listing, and commentary file URLs. API errors become explicit `MediaApiError`
instances.

Portal settings use schema version 5 under the `souvenir.settings` local-storage
key. Older values receive caption-display, upload-generation, and commentary
TTS (voice/pitch/rate) defaults during reconciliation, and directory selections
are reconciled against the current server tree. The Add-commentary dialog reads
its initial voice/pitch/rate from these settings and writes back the last
selected values, so reopening the panel restores them.
The portal Commentary card owns a separate, explicit-activation HTML audio
element for testing sounds and editing their shared tags, captions, and volume.
Its transient filter state supports AND matching over shared tag IDs plus a
mutually exclusive untagged-only mode; deleted definitions are reconciled out
of the filter.
The viewport-bounded portal uses a compact title bar and a fitted two-by-two
configuration grid. Individual panels own overflow; narrow viewports switch the
same panels to a one-open-at-a-time accordion. Commentary rows keep file
metadata to two lines, render assigned tags inline, and open tag/caption editors
as mutually exclusive fixed overlays so editing never changes row height.
Commentary failures remain local and do not gate gallery launch.

`app/src/ui/browse-controller.js:BrowseController` owns the non-Three.js Browse
Mode workspace. It reuses selected-directory constraints and `MediaApi`
directory responses, renders a thumbnail-first grid, opens media in a
full-window viewer, and manages select-mode, keyboard, and range selection. The
viewer fills letterbox space with a blurred thumbnail of the current media and
uses one shared transform for images, animated GIFs, and native HTML video.
Wheel and two-pointer pinch zoom provide bounded panning. A synchronized
Fullscreen API toggle in both the browse header and viewer enters browser
fullscreen for the workspace. Videos autoplay on open,
loop by default, and expose loop and playback-rate controls; playback rate is
stored per media path and `library_id` in
`souvenir.browse.video-speeds.v1`. Opening a media item writes its relative path
to the page URL as the `media` query parameter, and loading that URL reopens the
item through `GET /api/media/item`. A tag-pill drawer calls
`GET /api/media/random` to open another random item carrying the same tag from
anywhere in the media home. Pure selection, bulk-tag, speed-memory,
playback-rate, applied-tag, and bounded transform calculations live in
`app/src/core/browse.js`. Multi-file edits send complete per-file assignments to
`PUT /api/media-tags/bulk`; `TagStore` validates the complete batch and writes
the metadata file once under its lock, so invalid input cannot leave a partially
updated selection.

`app/src/ui/tagging-controller.js:TaggingController` owns the full-screen
tagging session. It accumulates per-cell tag selections for the current 3×3
grid and persists the whole grid with `PUT /api/media-tags/bulk` each time the
user advances to the next tag, so progress is saved before the queue is
exhausted. Exhausting the queue additionally rotates in the next grid batch.
The grid is the primary layout instead of shrinking beneath the session HUD:
timers, records, score, commentary, max-tags, and delete controls live in an
overlay Stats drawer positioned below the measured compact header. The header
also owns the browser Fullscreen API toggle for the tagging shell.

### Spatial runtime and ownership

`SpatialApp` in `app/src/scene/spatial-app.js` is the runtime orchestrator. It
owns:

- Three.js scene, camera, alpha-enabled renderer, and desktop `OrbitControls`;
- WebXR session startup (`immersive-ar`, `local-floor`, optional hand tracking);
- environment background pass;
- main `SpatialToolbar`;
- `InteractionController`;
- feature controllers and the top-level render schedule.

Feature controllers keep independent state machines out of the renderer
composition root:

- `CommentaryController` owns scoring, audio lifecycle, volume, and the
  camera-facing `CaptionView`;
- `SnapshotController` owns the eight device-local scene snapshot slots:
  capture, selection, restore, clearing, and `libraryId`-scoped persistence.
- `MaskWorkflow` owns erase-mask/depth caches, stale-response generations,
  editor state, ADM/automatic-mask polling, and panel application.
- `PanelCoordinator` owns the serializable `PanelStore`, change-aware
  `PanelView` reconciliation, `MediaBrowserView`, panel playlists/slideshows,
  media request generations, inline tag saves, gestures, and layout persistence.

The panel store publishes a serializable snapshot plus a compact change
descriptor. `SpatialApp` caches that subscribed snapshot and reconciles only the
affected panel views; callers should not poll and clone the store from the
animation loop. Intent-level operations such as pose changes and media selection
are atomic so one interaction produces one reconciliation and one persistence
schedule.

Renderer-independent state remains in `app/src/core/`; Three.js objects remain
in `app/src/scene/`. Transport media is normalized once by
`app/src/core/media.js` before entering panel runtime state, while
`app/src/core/tags.js` owns tag ID/definition normalization and AND-filter
matching shared by the store, menus, browser, and orchestrator. This keeps
API-shape compatibility and filtering rules out of Three.js views.

### Scene and interaction flow

```mermaid
flowchart TD
  Input[Desktop pointer / WebXR target rays]
  IC[InteractionController]
  Math[Pure ray + gesture math<br/>core/]
  App[SpatialApp orchestrator]
  PC[PanelCoordinator]
  Store[PanelStore]
  Toolbar[SpatialToolbar<br/>environment chooser]
  Browser[MediaBrowserView]
  Panels[PanelView instances]
  Media[MediaTexture + mask alpha maps]
  Caption[CaptionView<br/>audio-clock timeline]
  FX[EnvironmentEffects<br/>background pre-pass]
  API[MediaApi]

  Input --> IC
  IC <--> Math
  IC -->|activation / absolute gestures / draw UVs| App
  App --> PC
  PC <--> Store
  App --> Toolbar
  PC --> Browser
  PC -->|snapshots| Panels
  Panels --> Media
  App --> Caption
  App <--> API
  FX -->|render first, clear depth| Panels
```

The interaction controller raycasts only meshes registered on the shared
interaction layer, then rejects hits beneath hidden ancestors. This avoids
running geometry raycasts against decorative meshes while preserving one scene
traversal. Buttons opt out of gesture targeting, while panel/browser
backgrounds expose manipulation targets.

#### One- and two-hand manipulation

- `app/src/core/ray-drag.js` captures one ray-hit anchor, fixed hit distance, and
  controller-relative orientation, then solves absolute poses.
- `app/src/core/two-hand-ray-drag.js` captures two anchors and ray lengths. Current
  endpoints determine midpoint translation, a stable hand-frame rotation, and
  uniform scale.
- `InteractionController` clones each controller ray immediately because
  Three.js reuses the mutable `Raycaster.ray` vectors; retaining those references
  would let sampling hand B overwrite hand A and collapse the two-point solve.
- Unlocked panels apply absolute transform plus uniformly scaled dimensions.
- The Media Browser uses the same anchored one-/two-hand solver and applies a
  bounded object scale.
- Minimized panels move/rotate but do not resize.
- Locked/content-zoom panels redirect gestures to content pan/zoom.
- Releasing one hand after a two-hand gesture rebases the remaining anchor to
  avoid a transform jump.

Desktop preview uses the same activation path, with pointer drag and wheel
adapters where multiple XR rays are unavailable.

### Panels, browser, and toolbar

`app/src/core/store.js:PanelStore` is the source of truth for serializable panel
state:

- transform and dimensions;
- minimized restoration dimensions;
- media directory, selected ID, sort, and view;
- persistent panel-local tag filter plus slideshow mode/tag selections;
- lock and content-zoom state;
- content pan/zoom;
- slideshow/display/aspect settings;
- per-panel mask enablement.

`app/src/scene/panel-view.js:PanelView` adapts this state to Three.js meshes and
canvas-texture controls. It also owns image double-tap arbitration, video
play/pause, side navigation, mask overlay/alpha textures, and mask-editor
controls. Its top control row is defined by one `CONTROL_DEFINITIONS` table;
entries flagged `videoOnly` are laid out only while the panel displays a video,
and the row is re-centered and rescaled whenever that set changes. Because the
desktop preview moves the row into a screen-space overlay, a relayout mirrors
only the anchor's scale: copying the overlay group's world position back into
the anchor would walk the row off screen on every frame. Stable panel options
live in
`app/src/scene/panel-options-view.js:PanelOptionsView`; it rebuilds dynamic tag
controls only when their definitions, selection, save mode, or panel layout
changes, and it starts with the tag list collapsed. CPU depth-plane construction
lives separately in `app/src/scene/depth-surface.js`. Gaussian splats are owned
by `PanelView` through `SplatMedia`/`SplatMesh`, fitted to the panel with
`core/splat.js`, and are rendered by the lazily imported Spark renderer.
`SplatWorkflow` owns splat presence, generation polling, and mode changes.

The options window is a child of its panel, so panel movement carries it along.
`PanelOptionsView` owns the group-level `gestureTarget`/`manipulation`
(`type: "options"`) and applies gestures exactly like `SpatialToolbar`: an
absolute ray-drag pose slides the window in the panel's local space and a
two-hand gesture rescales it within the shared `OPTIONS_SCALE_*` bounds. The
chrome is billboarded and its depth belongs to the panel's UI depth offset, so a
gesture cannot rotate or push it in Z. `PanelView` places the window once beside
the panel and never re-lays it out, so later panel state changes cannot move it
back.

In desktop preview the per-panel options panel is presented as a 2D DOM window
`app/src/scene/panel-options-window.js:PanelOptionsWindow` instead of in-world
chrome. `SpatialApp` passes the scene shell as the window host, and
`PanelView.setOverlayScene` creates/disposes one window per view. Only the
selected panel's window is visible, and selecting another panel (or empty
space) fully closes the previous one; `PanelView` gates both the 3D options group
and the DOM window through the same visibility predicate, so the desktop mode
keeps the 3D OPTIONS chrome out of the world. Window actions reuse the
`PanelCoordinator.handleAction` and mask-workflow setting paths. The window is
stored as a free offset from the panel it belongs to: `PanelView.tick` projects
the panel center into the host and calls `PanelOptionsWindow.follow`, so moving
the panel moves the window while dragging the title bar only changes the offset.
Both the first placement (beside the panel's right edge) and
`app/src/core/options-window.js:optionsWindowPosition` clamping are transient
and never persisted; the clamp applies to the drawn position only, so a window
held against an edge returns to its dragged place as soon as the panel moves
back. The offset and scale survive closing and reopening the window while the
preview stays open. The mouse wheel over the window title bar rescales it 2D
(`transform: scale` with a `top left` origin, so the window grows from its
placed corner) within the same bounds used by the 3D chrome, and the clamp uses
the scaled size.

`app/src/scene/media-browser-view.js:MediaBrowserView` owns bounded directory
navigation, pagination, view modes, sorting, thumbnail cards, and selection
context. Thumbnail textures are held in a bounded LRU cache so page flips reuse
downloads instead of refetching every card. It keeps a working directory separate from an optional direct-child
preview, lists only media in the content grid, and delegates paginated child
selection to `DirectoryMenu`. Media requests carry the portal's
enabled-directory set, and a navigation generation rejects late directory
responses. Its background is movable/scalable; buttons and entries remain
activation-only.

`app/src/scene/spatial-toolbar.js:SpatialToolbar` owns panel add/remove, the
attached environment chooser, and the scene snapshot controls: a **Snapshot**
button plus eight fixed numbered slots (filled slots rebuild the scene when
tapped and clear on press-and-hold). It is movable, while action buttons are
activation-only. Its **Shuffle** button asks `PanelCoordinator.shufflePanels` to
re-roll every open, non-minimized panel. `app/src/core/shuffle.js` holds the
renderer-independent selection: `matchesTagFilter` implements the superset tag
match, and `selectShuffleMedia` resolves panels most-constrained-first while
excluding every panel's current media and earlier picks, so the result never
duplicates a media across panels or reuses a panel's own item. The coordinator
builds the candidate catalog from the server tree across Portal-enabled folders
(shared with the tag-slideshow playlist and cached briefly), tracks a shuffled
cross-folder item in the panel runtime's `shuffleItem` (persisted with the
layout and included in the selected-media lookup, but not in folder
previous/next order), and force-starts videos picked by a shuffle.
`app/src/scene/snapshot-controller.js:SnapshotController`
captures the complete serializable scene (all panels with transforms, scale,
and settings, plus the focused panel and environment mode) into
`souvenir.snapshots.v1`; restoring stops all slideshows and rebuilds panels
through `PanelStore.restoreFrom`.

`app/src/scene/tag-menu.js:TagMenu` is the high-resolution, paginated spatial
multi-select used by `MediaBrowserView` for its persistent panel-local filter.
The panel options component renders the current media's server-global tag
assignment inline with mask, depth, and save-mode controls.

### Media lifecycle

`app/src/scene/media-texture.js:MediaTexture` wraps `TextureLoader` and
`VideoTexture`. A load generation invalidates and disposes late results,
ensuring an older image cannot replace a newer selection. `SpatialApp` adds a
per-panel generation around media and mask stages. Video transport is transient:
`isPlaying()` reports the element state, and `seekBy()` applies a relative skip
clamped to the media bounds using the pure
`app/src/core/video-transport.js:videoSeekTarget` math. Nothing about playback
position reaches `PanelStore`, so a reload, a snapshot restore, or a reload of
the same media always starts at the beginning.

Images and videos use source dimensions to update display mapping:

- **Fit:** contain without stretching.
- **Fill:** centered aspect-correct crop.
- **Actual/1:1:** 1000 source pixels per world metre.

Content pan/zoom layers on these base mappings. Panel frame ratios independently
cycle through Native, 1:1, 4:3, 3:2, 16:9, and 9:16.

Slideshows keep per-panel runtime state. Images advance on the configured timer;
videos autoplay in slideshow mode and advance only on `ended`. Per-panel
`slideshowShuffle`/`slideshowRepeat` (`all`/`one`/`off`) persist in the panel
store; repeat-one replays the current item and repeat-off stops ordered
playback at the playlist end. Normal mode
advances through the panel playlist. Tag mode exposes randomly sampled tags
from the current item and randomly selects the next AND-matching item from all
Portal-enabled directories; without selected slideshow tags it falls back to
the normal panel-directory playlist.

### Erase-mask editing and application

`app/src/core/erase-mask.js` provides normalized UV conversion, interpolated binary
brush strokes, brush/blur clamping, capped working-canvas dimensions, empty
detection, PNG encoding, and grayscale opacity generation. Opacity generation
thresholds the complete mask before feathering and preserves fully erased
interior pixels, so edge blur never changes brush opacity.

During editing:

1. The panel surface becomes a continuous draw target.
2. Panel movement/navigation are disabled.
3. Source UVs account for current crop, zoom, and pan.
4. A pink overlay displays raw erase strokes and a ray-following outline previews
   brush size.
5. Spatial sliders control brush size and whole-mask edge blur.
6. Apply saves PNG + blur through `MediaApi`; Clear + Apply deletes it.

Saved masks are server-global per relative media path. `SpatialApp` refreshes
all matching panel views, while `maskEnabled` remains a persistent per-panel
toggle. The mask cache is bounded and request/version guards prevent stale mask
responses from affecting newer media.

### Tag definitions, assignments, and filtering

Tag definitions and media assignments are server-global. The portal manages
definitions, while a panel's Tags menu replaces the current media assignment
through `/api/media-tags`.

Each panel stores its own `tagFilter` ID array. The Media Browser uses AND
semantics: files must contain every selected ID, while the separate directory
bar remains navigable even when no files match. The filtered result becomes the
selection playlist, so
previous/next, restored navigation, and slideshow advancement cannot introduce
nonmatching media. Definition refresh reconciles deleted IDs. Assignment writes
are serialized per menu, and versioned directory reloads prevent an older
filter response from replacing a newer playlist.

### Commentary scoring and playback

`app/src/core/commentary.js` is the renderer-independent selection engine:

- aggregate unique current-media tags once per open panel;
- score a sound by summing the panel counts for its unique assigned tags;
- retain the three highest positive scores and select with score-proportional
  randomness;
- fall back to uniform selection across all sounds when no score is positive;
- avoid the previous path when another eligible sound exists.

`SpatialApp` owns one HTML audio element and the commentary lifecycle. Explicit
toolbar activation fetches the current library and starts a selection. The
`ended` event recomputes against current panels before playing the next file.
Disable, scene stop, playback rejection, or audio error pauses and clears the
element. Commentary enablement is not persisted because browser autoplay rules
require a new user gesture.

Each commentary entry carries a normalized volume. Both the portal test player
and `SpatialApp` assign it to the audio element before calling `play()`.

`app/src/core/commentary-captions.js` parses caption strings into a deterministic
timeline. Each non-`#` segment is visible for one second; each `#` advances the
timeline by one second. `app/src/scene/caption-view.js:CaptionView` samples the
audio element's `currentTime`
on every render frame, avoiding drift from buffering or delayed playback. It
uses the current stereo eye midpoint and headset orientation to remain at the
configured distance directly in front of the viewer. Caption size,
transparency, and distance are device-local `souvenir.settings` values.

### Environment rendering

`EnvironmentEffects` does not access the passthrough camera. When an effect is
active, it renders a transparent, camera-following background overlay before the
main scene:

1. clear to transparent;
2. render the tint/underwater shader;
3. clear depth;
4. render panels and UI.

When the overlay is disabled, the transparent passthrough path clears once and
renders the main scene directly, avoiding the background draw and depth clear.

Normal, Dark, Night, Underwater, and Red are defined in
`app/src/core/environment-mode.js`. The current XR stereo eye midpoint positions the
overlay. Underwater animates slow color/opacity bands; it does not distort camera
pixels. Effects work best with WebXR `alpha-blend`; additive environments cannot
reliably darken passthrough.

---

## Persistence model

| Data | Location | Scope |
|---|---|---|
| Folder choices, autoplay, slideshow interval, caption size/transparency/distance, upload-generation depth/mask toggles, splat generation resolution, commentary TTS voice/pitch/rate | `souvenir.settings` in localStorage | Browser/device |
| Stable random-sort seed | `souvenir.media-random-seed` in localStorage | Browser/device |
| Panels, transforms, media state, environment mode, runtime playlists | `souvenir.layout.v1` in localStorage | Browser/device + `library_id` |
| Eight scene snapshots (panels, transforms, scale, settings, environment, focused panel) | `souvenir.snapshots.v1` in localStorage | Browser/device + `library_id` |
| Per-video Browse Mode playback speeds | `souvenir.browse.video-speeds.v1` in localStorage | Browser/device + `library_id` |
| Thumbnail JPEGs | `<media root>/.souvenir-thumbnails` | Server/library |
| Erase masks and blur metadata | `<media root>/.souvenir-masks` | Server/library, shared by all panels/clients |
| Depth maps | `<media root>/.souvenir-depth` | Server/library |
| Gaussian splats (SPZ) | `<media root>/.souvenir-splats` | Server/library |
| Deleted media | `<media root>/.trashcan` | Server/library, excluded from all media routes |
| Tag definitions and media assignments | `<media root>/.souvenir-tags.json` | Server/library, shared by all panels/clients |
| Commentary tags, captions, and volume | `<media root>/.souvenir-tags.json` | Server/library, per-sound metadata |
| Commentary audio bytes | `SOUVENIR_COMMENTARY_DIR` | Optional server audio library |
| Local CA and TLS key material | `<media root>/.souvenir-certs` by default | Server deployment |

Layouts are restored only when their stored `libraryId` matches the server's
current `library_id`. This prevents stale relative paths from one media root
being replayed against another.

Portal commentary tag filters and AR Commentary enablement are intentionally
transient. Filter choices are setup conveniences, and audio enablement requires
a fresh browser user gesture after reload. Caption display settings persist;
caption text and per-sound volume remain server-owned.

## Reliability and security boundaries

- The server is authoritative for filesystem containment and supported media.
- Internal cache/certificate/mask/trash paths and `.souvenir-tags.json` are
  inaccessible through general media routes.
- The client treats API failures as user-visible errors rather than successful
  empty results. `MediaApi` consumes error bodies once and preserves either JSON
  details or plain-text gateway errors.
- Media, mask, directory-playlist, and commentary generations prevent
  asynchronous stale updates; `library_id` rejects stale layouts from another
  media root.
- Canvas and texture resources are explicitly disposed when replaced.
- `SpatialApp.dispose()` releases every owned view, browser, controller,
  environment, orbit control, and renderer resource; nested scene components
  rely on one recursive disposal pass rather than disposing the same meshes
  twice. `InteractionController` also unregisters XR `select` listeners and
  disposes its shared ray geometry/materials.
- XR pose solvers use absolute captured relations rather than accumulating
  frame-to-frame deltas.
- The application has no authentication layer; it is intended for a trusted
  local network. Authentication middleware is required before exposing it
  beyond that boundary.

## Test architecture

### Server: pytest

Temporary media roots and FastAPI `TestClient` cover:

- configuration, library identity, and certificates;
- scan progress/logging/error states;
- traversal, internal paths, and symlink escape;
- metadata, byte ranges, and thumbnail caching;
- mask validation, persistence, concurrency, rollback, and deletion;
- ComfyUI workflow construction, inference-image scaling, result conversion,
  timeout/cancel behavior, and unreachable-backend errors against an in-process
  fake ComfyUI API, including TripoSplat SPZ/mask output extraction;
- tag schema migration, media/commentary assignments, captions, per-sound
  volume, and atomic concurrent updates;
- commentary discovery, supported-format filtering, hidden/symlink rejection,
  and ranged audio streaming;
- static client fallback;
- supervisor parsing and fake child-process lifecycle.

### Client core: Vitest

Pure tests cover:

- settings, layout identity, panel-store persistence, and scene snapshot slots;
- playlists, slideshow policy, display/aspect layout, video seek clamping, and
  panel video-transport action routing;
- one-/two-ray geometry and gesture limits;
- desktop options window anchoring and clamping;
- erase-mask strokes, blur/opacity conversion;
- environment configuration and XR stereo positioning;
- commentary scoring, caption timelines, camera-facing caption pose, volume
  normalization, tag normalization, API error handling, and splat panel fitting.

### Browser: Playwright

API routes are mocked while the real portal and WebGL scene run. The suite uses
four bounded workers: a portal lane plus three feature-balanced scene files
whose WebGL tests are serial within each file. This preserves limited GPU
concurrency while avoiding one global serial queue. The flows cover:

- startup progress, errors, folder hierarchy, and root changes;
- panel/browser/toolbar controls and persistence, including snapshot capture,
  restore, update, and press-and-hold clearing;
- media load races, image modes, ratios, and video playback, including the
  panel toolbar's video play/pause and 15 second skips against a served
  byte-range WebM fixture;
- mask painting/global application/toggles and generated WebM masks;
- portal tag CRUD, cross-panel assignments, AND filters, and race handling;
- compact responsive Portal layout and viewport-bounded commentary rows;
- commentary discovery/test playback/filtering/tagging/captions/volume, weighted
  AR selection, audio-clock caption timing, ended chaining, and audio cleanup;
- environment chooser, render ordering, and persistence;
- absolute panel/browser manipulation contracts;
- options window placement, free dragging, attachment to its panel, collapsed tag
  list, and gesture-driven movement and rescale of the in-scene chrome.

Hardware passthrough composition, optical hand tracking, and real headset audio
placement still require manual Quest smoke checks.

## Extension points and tradeoffs

- Replace direct filesystem listing with a durable catalog for very large
  libraries.
- Replace `MaskStore` with a database/object store for cross-process
  transactions or multi-client editing.
- Replace `TagStore` with transactional storage if multiple worker processes or
  concurrent collaborative tag editors are introduced.
- Pre-index commentary duration/codec metadata if large audio libraries make
  browser-side metadata probing too costly.
- Add real video thumbnail decoding behind the existing thumbnail endpoint.
- Add authentication and authorization before non-local deployment.
- Extend `InteractionController` with explicit hand-joint pinch recognition;
  current input consumes WebXR target-ray/select events.
- Move CPU mask opacity generation into a shader if editing larger masks.
- Profile the bounded, depth-resolution-driven ADM grid before changing its
  256-segment ceiling; visual quality is part of the current behavior.
- Expose an XR framebuffer-scale setting only after device profiling establishes
  useful Quest quality/performance presets.
- Consider a shared label atlas if panel counts make canvas-texture allocation a
  measurable cost after the current dependency-gated rebuilds.
- Allow renaming snapshots or growing the fixed eight-slot toolbar row if users
  need more saved arrangements.
- Add depth-aware XR effects only when a standardized, permissioned depth API is
  available; passthrough camera pixels remain intentionally inaccessible.
