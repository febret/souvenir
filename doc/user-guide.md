# Souvenir user guide

Souvenir is a private local-media gallery for Meta Quest 3. The server reads
photos and videos from one folder on your computer; Quest Browser displays them
as movable panels over passthrough. Media remains on the local network.

Supported formats are JPEG, PNG, WebP, GIF, MP4, and WebM.

![Souvenir home screen](images/home.png)

## 1. Install and start Souvenir

### Requirements

- Python 3.11 or newer
- Node.js 20.19 or newer
- A computer and Quest 3 on the same local network
- A ComfyUI server on the LAN for auto mask and depth generation (optional)
- Meta Quest Browser with hand tracking enabled

From the Souvenir folder, install the server and build the local web app:

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
npm install
npm run build
```

On Windows PowerShell, activate the environment with:

```powershell
.\.venv\Scripts\Activate.ps1
```

Choose the folder that contains your media and start Souvenir:

```bash
SOUVENIR_MEDIA_HOME=/path/to/gallery ./start.sh
```

To enable optional commentary, point `SOUVENIR_COMMENTARY_DIR` at a separate
audio folder:

```bash
SOUVENIR_MEDIA_HOME=/path/to/gallery \
SOUVENIR_COMMENTARY_DIR=/path/to/commentary \
./start.sh
```

Commentary supports WAV, MP3, OGG/Opus, M4A/AAC, and WebM audio that Quest
Browser can decode.

The default port is `8000`. Set another port when necessary:

```bash
SOUVENIR_MEDIA_HOME=/path/to/gallery SOUVENIR_PORT=5000 ./start.sh
```

On Windows, where `start.sh` is not available, use:

```powershell
$env:SOUVENIR_MEDIA_HOME = "D:\Pictures"
python -m server --host 0.0.0.0 --port 8000 --https
```

### GPU backend (auto mask, depth, and splats)

Auto Mask, automatic depth generation, and Splat generation do not run on the
Souvenir computer. They are sent to a ComfyUI server on the local network, by
default `http://delphi:8188`. Set `SOUVENIR_COMFYUI_URL` to use another host, and
run `python scripts/install_comfyui_models.py` once to verify or download the
required models on that host. See the
[ComfyUI backend guide](comfyui-backend.md) for details.

If the backend is unavailable, manual mask drawing and all other media features
still work; auto mask/depth/splat requests fail with an error in the panel
status.

The terminal stays open while the server runs. Find the computer's LAN IP
address, such as `192.168.1.42`, and open
`https://192.168.1.42:8000` in Quest Browser.

### Reload server code without closing clients

The terminal process supervises the serving worker. After changing server code
or rebuilding the web app, type the literal command below in the running
Souvenir terminal and press Enter:

```text
\r
```

Souvenir gracefully stops the current worker and starts a fresh one on the same
host and port. Open Quest and desktop browser pages remain open and reconnect
when the new worker is ready. This restart also runs a fresh first-load media
scan. Press `Ctrl+C` to stop both the worker and supervisor completely.

### Trust the local certificate on Quest

Immersive WebXR works only in a secure HTTPS context. On first start, Souvenir
creates these files inside `<media home>/.souvenir-certs/`:

- `ca.pem`: the public Souvenir Local CA certificate
- `ca-key.pem`: the private CA key
- `server.pem` and `server-key.pem`: the HTTPS server identity

Keep `ca-key.pem` and `server-key.pem` private. Copy **only `ca.pem`** to the
Quest, for example through USB or Meta Quest Developer Hub, rename it to
`Souvenir-CA.crt` if the Quest file picker requires a `.crt` extension, and use
the Quest/Android **Install a CA certificate** flow to install it. The exact
Settings path can vary by Quest OS release; look under **Security and privacy →
Encryption and credentials**, or open the certificate from the Files app.

Restart Quest Browser after installation. The address bar should then show a
trusted HTTPS connection. The installed CA is valid only for this local
Souvenir instance. Souvenir automatically extends its server certificate when a
new LAN address is detected while preserving the trusted CA.

Remove the installed **Souvenir Local CA** from Quest credentials when Souvenir
is no longer used. If `.souvenir-certs` is deleted, Souvenir creates a new CA
and the new `ca.pem` must be installed again.

## 2. Configure the gallery

When the server starts, it scans the media home once. The terminal reports when
the scan starts, periodic file/media/folder totals for larger libraries, and a
completion summary. The home page shows the same live counts and current
relative path. Gallery launch buttons remain disabled until the scan and folder
loading complete. If scanning fails, check the actionable message on the home
page and the detailed server log.

The Portal is bounded to the current browser window. On desktop, the Library,
Playback, Tags, and Commentary sections each have a maximize control that fills
the Portal configuration area. Use the same control again or press `Escape` to
return to the four-panel dashboard. On narrow screens, the panels also become
accordions: open one section at a time with its **+** button, then maximize it
when you want that section to use all available configuration space.

The home screen includes these panels:

1. **Choose folders** limits the spatial browser to selected media-home
   subfolders. Only top-level folders are shown initially; use the arrow beside
   a folder to expand or collapse its children. Selecting or clearing a folder
   applies to all of its descendants. A partially selected parent shows an
   indeterminate checkbox. Collapsing a folder does not change its selections,
   and nested folders return to their collapsed state after a reload. If
   nothing is selected, the entire media home is available. **Select all/Clear**
   changes every folder at once.
2. **Autoplay videos** controls whether a normally selected video starts
   immediately.
3. **Image duration** sets how long images remain visible during a slideshow.
   Videos in a slideshow always play to completion before advancing.
4. **Organize shared tags** defines reusable labels such as Horse, Blue, or
   Portrait. Enter a name and choose **Add**; existing definitions can be
   renamed or deleted. Definitions are stored by the server and are shared by
   every panel and browser client using this media home. Deleting a definition
   also removes it from media assignments and saved panel filters. Definitions
   and assignments live in `<media home>/.souvenir-tags.json`; this same atomic
   metadata file also stores commentary tag assignments, captions, and volume.
   Include it when backing up any of those features.
5. **Commentary** appears when `SOUVENIR_COMMENTARY_DIR` is configured. It lists
   audio recursively in a compact, internally scrolling list and lets you
   explicitly Play/Stop one test sound at a time. Assigned tags appear beside
   each filename. Use **All**,
   **Untagged only**, or one or more tag chips to filter the sound list; multiple
   selected tags use AND matching. Choose **Captions** on a sound to enter its
   caption sequence in an overlay and save it on the server. Plain text
   is one caption message; separate messages with `#` characters. Every message
   appears for one second, and every `#` inserts a one-second gap in the caption
   timeline while the audio continues normally. For example,
   `Welcome##Look left` displays “Welcome” for one second, leaves captions blank
   for two seconds, then displays “Look left” for one second. Choose **Tags** and
   check definitions to save a separate commentary assignment on the server.
   Tags and Captions open mutually exclusive overlays; choose **Close** to
   dismiss an unfinished edit. Without a configured directory, the card explains
   how to enable it; an empty or failed commentary library never disables
   gallery launch.
   Each compact sound row also has a **Volume** slider. Its saved 0–100% level is
   applied both to portal test playback and automatic AR commentary, which lets
   you reduce louder recordings to match quieter source recordings.
    Choose **Add commentary** to type a line (up to 2000 characters), pick a
    voice, adjust pitch (±Hz) and rate (±%), then **Generate preview**. The panel
    remembers the last selected voice, pitch, and rate and restores them the next
    time it opens. Use the
   **Filter voices** box above the voice list to narrow it by name, locale, or
   gender when the catalog is large. Press
   **Replay** to listen — previews never autoplay, since browsers require a
   gesture. Trim start/end with the sliders (or keep full length), check shared
   tags, and **Save to folder** to store the clip in `SOUVENIR_COMMENTARY_DIR`
   with its tag assignment. Trimming decodes audio in-browser; very long
   previews may take a moment on Quest. Verify new voices on Quest Browser
   before a show, as headset audio decoding can differ from desktop.
6. Use **Caption size**, **Transparency**, and **Distance** in the Commentary
   card to control the AR caption card on this device. These display preferences
   are saved in the browser with the other portal settings. Transparency ranges
   from fully opaque to 80% transparent, keeping captions readable.

Folder choices, playback preferences, and caption-display preferences are saved
in Quest Browser and restored on the next visit. Shared tags, assignments,
captions, and per-sound volume are server-owned and follow the media library
instead of one browser.

The title bar offers three ways to open Souvenir:

- **Upload media** imports local image (JPEG, PNG, WebP, GIF) or video
  (MP4, WebM) files into
  `<SOUVENIR_MEDIA_HOME>/<SOUVENIR_UPLOAD_DIRNAME>` (`uploads` by default).
  With **Generate depth on upload** and/or **Generate background mask on
  upload** checked in the Playback settings, every uploaded image is queued
  in the background for auto depth map and/or auto background mask generation
  and the portal reports the number queued.

  Both toggles persist per browser; generation runs from the server's
  background workers, which forward each job to the configured ComfyUI GPU
  backend, and feeds the same `.souvenir-depth` and `.souvenir-masks` stores
  used by in-app ADM and Auto Mask, so the results are ready whenever that media
  is opened afterward. The **Background generation resolution** setting governs
  the inference size for these upload-time jobs too.
- **Browse mode** opens a conventional desktop media browser.
- **Desktop preview** runs the spatial gallery scene with mouse input.
- **Enter passthrough** requests immersive AR and the browser's passthrough and
  hand-tracking permissions.

### Browse mode

Browse mode lists images, videos, animated GIFs, and reachable subfolders from
the folders selected on the Portal. If no folders are selected, the full media
home remains available. Use the breadcrumbs or the **↑** button to navigate, and
use the Sort, Show, and Tags controls to reorder the current folder or filter it
by media type or applied-tag count.

Click any thumbnail to open it immediately in the full-screen viewer. The grid
keeps almost all of the window for thumbnails; file names appear over a
thumbnail when it is hovered or focused. The **⛶** button in the header or the
viewer toggles browser fullscreen for the browse workspace.

To edit tags in bulk, press **Select** (or Ctrl-click / Command-click, or
Shift-click for a range) and choose thumbnails. The tag drawer edits every
selected image or video together: checking a tag adds it to all selected items,
and clearing it removes it from all selected items. A partially assigned tag
first appears indeterminate. **Select all** selects the visible media in the
current folder. Large folders are split into pages of 100 items (up to 500 in a
folder); use the **‹**/**›** buttons to move between pages.

The full-screen viewer fits media to the window, fills the surrounding space
with a blurred copy of the same media, and supports:

- the **+**, **-**, and **Fit** controls;
- mouse-wheel zoom centered on the pointer;
- pointer or touch drag to pan a zoomed image or video;
- two-finger pinch zoom and pan;
- Left/Right Arrow to move through the current media results;
- `0` to fit, `+`/`-` to zoom, and Escape to close.

Animated GIFs play in place. Videos autoplay when opened and loop by default.
Their standard playback controls remain available, along with a **Loop** toggle
and a speed selector from 0.25× to 2×. Each video remembers its own speed in this
browser; reopening that video restores it.

While an item is open, its path is added to the page address as the `media`
parameter. Copying that address and opening it in another window reopens the
same item in the full-screen viewer.

The **#** side button in the viewer opens the tag pills applied to the current
item. Choosing a pill opens another random item from anywhere in the media home
that has the same tag. If no other item has that tag, the viewer says so. Use the
back arrow in the Browse mode header, or press Escape outside the viewer, to
return to the Portal.

### Tagging mode

The **Tag your memories** button on the Portal opens the full-screen tagging
mode: a 3×3 grid of the least-tagged pictures and videos from your selected
folders. The grid fills almost the entire window; the compact header keeps the
current tag, remaining count, and **Next tag →** control within reach. Choosing
**Next tag →** applies the grid's tag assignments to the server immediately
before showing the next tag, so your progress is saved even if you leave before
finishing every tag. Once every tag has been applied to a batch, the batch is
saved and the next batch loads.

Use the **⛶** button to enter browser fullscreen. The **Stats** button opens a
floating drawer with timers, records, combo, score, commentary, Max tags, and
Delete Picture controls without reducing the grid size. Press **Stats** again or
Escape to close the drawer.

The **Max tags** toggle restricts the grid to pictures and videos that currently
have **one or fewer tags**, so you can focus on unfinished items. Toggling it
reloads the challenge pool; the current session restarts with the matching media
only.

The **Delete Picture** control toggles delete mode. With delete mode on, clicking
a picture or video moves it to `<media home>/.trashcan` and the grid refills from
the remaining pool. Tag selections already made on the other cells stay intact.
Click **Delete Picture** again (or press **Next tag →**) to return to normal
tagging. Deleted media disappears from the gallery and all media APIs; the
`.trashcan` folder is internal and can be inspected or restored from the media
home on the computer.

## 3. Hand controls

Souvenir needs no controllers:

- **Point** with a hand to focus a panel or button. Focused panels show their
  controls.
- **Pinch** index finger and thumb to select a control or media item.
- **Pinch and move one hand** on an unlocked panel to move and reorient it. The
  point where your hand ray first intersects the panel becomes the grab point.
  Souvenir keeps that point at the same ray distance while your hand moves and
  turns, so the panel follows the ray without sliding away from the selected
  point.
- **Pinch two different points on the same unlocked panel** to grab it with both
  hands. Each selected point stays at its original hand-ray distance. Moving the
  two rays together moves and rotates the panel; spreading or closing them
  scales it at the same time, like holding a physical frame by two corners.
- On a locked panel, one-hand movement pans its content and a two-hand gesture
  zooms the content instead.
- Pinch and drag an empty part of the panel's **OPTIONS** window to move it. The
  window belongs to its panel, so moving the panel carries the window along.
- Pinch two points on a panel's **OPTIONS** window with both hands to rescale
  that window without moving it.

For reliable tracking, keep both hands in front of the headset and avoid
overlapping them.

## 4. Panels

The high-resolution **PANEL CONTROLS** window below the gallery contains:

- **Add panel** creates a new blank panel.
- **Remove** deletes the currently focused panel.
- **Set Environment** opens the environment chooser.
- **Commentary** enables or disables tag-aware commentary playback. It is
  disabled when the server has no commentary sounds.
- **Snapshot** saves the current scene into a numbered slot, and the eight
  numbered buttons beside it select or update those snapshots.
- **Shuffle** replaces the media on every open panel at once. Each panel
  independently draws a random item that carries all of the tags on that
  panel's current media, chosen from every Portal-enabled folder rather than
  only the current folder. Candidates may carry extra tags. Minimized panels
  are left alone, no two panels receive the same media, and shuffled videos
  start playing.

Pinch and drag an empty part of its title bar/background to move and reorient
the window. In desktop preview, pointer-drag the title bar. Dragging action
controls does not move the window; the buttons remain selectable after the
window has been relocated.

### Save and recall scene snapshots

The **Snapshot** button on the PANEL CONTROLS window saves the whole scene so
you can rebuild an arrangement later:

1. Arrange your panels, media, and settings.
2. Point at **Snapshot** and pinch (or click) it. The scene is saved into the
   first empty numbered slot and that slot becomes selected; an empty slot
   appears dimmed until it holds a snapshot.
3. To rebuild a saved arrangement, pinch (or click) its number. Panels,
   positions, sizes, rotations, the selected media, panel settings, and the
   environment mode all return to the saved state. A slideshow captured in a
   snapshot always comes back stopped, showing the media that was on screen.
4. To replace a snapshot, select its number, adjust the scene, then pinch
   **Snapshot** again. Selecting an empty numbered slot and pressing
   **Snapshot** fills that slot instead.

You can keep up to eight snapshots. To clear one, press and hold its numbered
button for about half a second; the slot becomes empty and is available again.
Snapshots are saved in this browser for the current media home and are restored
the next time you open the scene on the same device.

### Choose an environment

Choose **Set Environment**, then select:

- **Normal** — no background effect.
- **Dark** — places a translucent black layer over passthrough.
- **Night** — darkens passthrough with a deep dusk-blue tint.
- **Underwater** — adds a blue/cyan tint and slow animated caustic bands for a
  gentle wavy impression.
- **Red** — darkens passthrough with a red filter.

The selection is saved with the spatial layout. The effect is rendered as a
transparent OpenXR application-background layer before virtual panels, so
panels and their media remain untinted.

WebXR does not expose the passthrough camera feed to web applications. These
modes therefore behave like colored glass over the real world rather than true
camera post-processing; Underwater animates the overlay but cannot distort the
camera image itself. Darkening works best on headsets reporting the
`alpha-blend` environment mode. Devices using additive blending can show the
color but cannot reliably darken passthrough.

### Commentary selection and playback

Commentary starts only after you explicitly select the **Commentary** button:

1. Souvenir collects tags from the current media in every open panel. A tag's
   count increases once per panel containing it.
2. Each sound's score is the sum of those counts for the tags assigned to that
   sound.
3. If any scores are positive, Souvenir keeps the three highest-scoring sounds
   and chooses randomly between them, weighted by score.
4. If every score is zero, it chooses uniformly from all available sounds.
5. When more than one eligible sound exists, it avoids immediately repeating
   the previous sound.

Only one audio element plays at a time. When a sound ends, Souvenir recomputes
scores from the panels currently open and chooses the next sound. Turning
Commentary off, leaving preview/XR, or encountering an unrecoverable playback
error pauses and clears the audio. The enabled state is intentionally not
restored after reload because browsers require a fresh user gesture for audio.
Before each sound starts, Souvenir applies that file's saved Portal volume.

If the selected sound has captions, each message follows the sound's playback
clock, so pausing or delayed playback cannot make the text drift. The caption
card stays at the configured distance directly in front of the current desktop
camera or Quest headset and continuously faces the viewer.

Pointing the hand ray (or mouse pointer) at a panel never selects it.
A panel is selected only by pointing at it and pinching/clicking it
(a tap without dragging). Exactly one panel is selected at a time: the
selected panel shows its top controls, and tapping a different media panel
moves the selection there and fully closes the previous panel's controls,
tag list, and configuration window. Tapping empty space deselects
everything, leaving no panel controls visible. Dragging a panel to move it
or resizing it with the mouse wheel never changes the selection by itself.

Each selected full panel has a set of controls along its top:

- **Media** opens the media browser.
- **Lock** freezes position, orientation, and panel size. Hand movement now pans
  or zooms the content.
- **Min** turns the panel into a fixed-size movable thumbnail. Pinch the
  thumbnail to restore it. A thumbnail can be moved but not resized.
- **Clone** duplicates the panel to its right with
  the same media and settings. The copy is a normal panel: it starts
  unlocked and unminimized with its slideshow stopped, and can be moved,
  retargeted, or changed independently.
- **Play** starts or stops a slideshow using the panel's current directory and
  sort order.
- **Video Play/Pause**, **-15s**, and **+15s** appear only while the panel is
  showing a video. Video Play/Pause starts or pauses that video, and the two
  skip buttons move it 15 seconds backwards or forwards without changing whether
  it is playing. A skip never moves outside the video, so **+15s** near the end
  jumps to the end and lets the video finish normally. The row re-centers and
  rescales when these buttons appear or disappear.
- **Zoom** switches gestures between panel transformation and content
  pan/zoom without locking the panel.
- **Ratio** cycles the panel frame through **Native**, **1:1**, **4:3**,
  **3:2**, **16:9**, and **9:16**. The panel keeps its current width where
  possible and changes height; at size limits, both dimensions adjust to retain
  the selected ratio. Native follows the current picture's pixel aspect ratio.
  Changing pictures updates a Native panel automatically. While minimized, the
  new ratio is applied when the thumbnail is restored.
- **Erase BG** opens draw-mask mode for the current picture or video.
- **Mask** enables or disables that media's saved transparency mask on this
  panel. The choice is saved with the panel; other panels keep their own toggle
  state.
- **Tags** opens the current media's tag dropdown. Select any number of
  predefined tags; selected entries show a check mark. Assignments are saved on
  the server and appear when the same media is opened in another panel or
  client. Use Prev/Next for longer definition lists and Close when finished.
- **Gear** opens the panel's configuration window (**OPTIONS**). Its tag list
  starts collapsed, and the window can be dragged anywhere while staying attached
  to its panel.

Pinch the leftmost 25% of a populated panel for the previous item or the
rightmost 25% for the next item. Navigation wraps around the current directory.
Pinching the center of a video toggles play/pause, and the toolbar's
**Video Play/Pause**, **-15s**, and **+15s** buttons do the same from the top row.

Double tap nearly the same point on a picture to cycle its display mode:

- **1:1** uses the image's native size at 1,000 pixels per metre and crops only
  when it is larger than the panel.
- **Fill** covers the complete panel and center-crops overflow.
- **Fit** shows the complete image without stretching and leaves frame space
  where the aspect ratios differ.

The mode briefly appears in the panel corner and is saved with the layout.
A single picture tap still performs previous/next navigation after the short
double-tap detection interval. Video taps remain immediate.

![A photo panel in desktop spatial preview](images/xr-preview.png)

## 5. Erase a media background

Souvenir can save one reusable transparency mask for each picture or video:

1. Load the media and choose **Erase BG**.
2. Pinch and hold on Quest, or hold the desktop pointer, then draw over the
   regions to erase. The working mask appears in pink. Drawing follows the
   underlying source even when the panel uses Fit, Fill, 1:1, content zoom, or
   content pan.
3. Point around the image to preview the pink brush outline, then use the
   **Brush** slider to set its size.
4. Use the **Blur** slider to soften or sharpen the edge around the complete
   mask. The painted mask remains binary and fully erased; blur only feathers
   its outer boundary.
5. Choose **Auto Mask** to request a server-generated background mask for the
   current picture. While generation is in progress, the mask is locked, grayed
   out, and outlined with a pulsing glow; choose **Auto Mask** again to cancel.
6. Choose **Apply** to save and activate the mask, **Cancel** to discard the
   current edit, or **Clear**, then **Apply**, to delete the saved mask.

Panel movement and media navigation are disabled while drawing. Starting the
editor stops that panel's slideshow; changing media cancels an unfinished edit
instead of saving it to the wrong file.

Auto Mask is available for pictures only, but applied masks work with both
pictures and videos. The server sends an aspect-preserving copy, no larger than
512 pixels on either axis and with width and height in multiples of 32, to the
configured ComfyUI GPU backend. It restores the returned BiRefNet mask to the
source picture dimensions, stores a binary mask, and stores a blurred version
generated from that binary mask using the saved blur value. The client uses the
blurred mask for display and the binary mask while editing. The server stores
normalized mask PNGs and blur metadata under `<media home>/.souvenir-masks/`.
This internal folder is not exposed in the gallery. Include it when backing up
the media home if you want to preserve masks. Once saved, a mask is loaded
automatically whenever that media appears in any existing or new panel. New
panels apply masks by default; use **Mask** to turn one off locally without
deleting the shared server mask. If the ComfyUI backend cannot be reached, the
panel reports the generation error and leaves the current mask unchanged.

Automatic depth fields are generated on the same ComfyUI backend (Depth
Anything 3) and saved in `.souvenir-depth`. For generated image depth data, open
panel **Options** and choose **Delete depth** in the depth section to remove the
saved depth map and turn off 3D mode for that media. A failed depth request is
reported in the panel and can be retried once the backend is available.

### Splat mode

A picture can also be displayed as a 3D gaussian splat instead of a depth-mapped
image. Open panel **Options** and choose **Splat**:

- If a splat already exists, the panel switches to it immediately.
- If not, choose **Generate** in the prompt. Souvenir automatically masks the
  main subject with BiRefNet, sends the image to TripoSplat on the ComfyUI
  backend, and replaces the flat image with the splat when it completes. The
  generated mask is saved for the picture unless a manual mask already exists
  (manual edits are preserved).
- Generation typically takes two to three minutes and is queued behind other
  ComfyUI work. The panel shows a pulsing outline while it runs. Choosing
  **Splat** again while it is generating cancels the request; choosing it after
  completion turns the splat display off.
- **Splat** and **3D Mode** are mutually exclusive. Enabling one turns the other
  off for that panel.
- Use **Delete splat** in the options depth section to remove the stored splat
  and return the panel to the flat image.

The splat is shown in the same panel as the picture and moves, rotates, and
scales with the panel like any other media. Splats are rendered only when
needed; the first splat load also downloads the renderer. The
**Splat generation resolution** portal setting controls the uploaded long edge
(default 1024 px). Stored splats live under `<media home>/.souvenir-splats/`,
are hidden from the gallery, and should be included in media-home backups.

## 6. Browse media

Choose **Media** on a panel. The spatial browser opens at that panel's last
directory, or at the first selected home-screen folder.

![Spatial media browser in thumbnail mode](images/media-browser.png)

Pinch and drag an empty part of the browser header/background to move and
reorient the browser window. Grab two empty points to move, rotate, and scale it
with the same fixed-ray interaction as media panels. On desktop preview, drag
the same empty area to move it. Buttons and media tiles remain selection targets
and do not move the window.

The directory bar keeps a working directory (**CWD**) separate from a temporary
subdirectory preview. It only offers folders enabled on the portal:

- **Up** makes the CWD's parent the new working directory.
- **Subdir ▾** opens a paginated dropdown of the CWD's enabled direct
  subdirectories. Choosing one makes it the new CWD, allowing you to drill down.
- **<** previews the previous direct subdirectory without changing the CWD. From
  the CWD itself, it starts at the last subdirectory.
- **>** previews the next direct subdirectory without changing the CWD. From the
  CWD itself, it starts at the first subdirectory.
- **.** returns the media view from a subdirectory preview to the CWD.

Only media from the displayed directory appears in the content grid; folders
are never mixed into a flat media list. The remaining browser controls are:

- **Page -/Page +** move between pages in large directories.
- **View** cycles filename-only, thumbnail, and large-preview layouts.
- **Sort** cycles filename, modified date (newest first), size (smallest first),
  and random order.
- **Filter Tags** opens a multi-select tag filter. A media item is shown only
  when it contains **every** selected tag (AND matching). Select multiple tags,
  use **Clear** to remove the filter, and Close to return to the grid. Directory
  controls remain available even when no media in the displayed folder matches.
- **Close** returns without changing media.

Random order uses a seed saved in browser storage, so it remains stable across
Portal visits as well as during previous/next navigation and slideshows. A
panel's selected tag filter is saved with its layout and also limits
previous/next navigation and slideshow playlists. Pinch
a media item to place it on the current panel. If tags on the currently
displayed item change so it no longer passes the filter, it
may remain visible until the next selection/navigation; subsequent items still
come only from the filtered playlist.

## 7. Slideshows and video

A slideshow uses the last playlist and sort order selected for that panel:

- Images advance after the configured image duration.
- Videos start automatically in slideshow mode and advance only after their
  `ended` event.
- **Play** stops the slideshow without clearing the current item.

In the panel **Options** window, the **Slideshow mode** section offers
playback controls that are saved with the panel:

- **Normal** retains the playlist's ordered behavior above.
- **Tag** shows up to five randomly chosen tags from the displayed item along
  the panel's left edge while playing. Select one or more tags to have the
  following item chosen randomly from media in every Portal-enabled folder
  carrying all selected tags. Use **Clear** to remove retained selections.
  With no selected tags, Tag mode advances through the panel's current
  directory exactly like Normal mode.
- **Shuffle** picks the next item randomly instead of following playlist order.
- **Repeat** cycles `All` (wrap around) → `One` (replay the current item) →
  `Off` (stop at the end of ordered playlists).

Normal video selection follows the home-screen **Autoplay videos** preference.
Playback position is never saved: reloading a page, restoring a snapshot, or
choosing the same video again starts it from the beginning.

## 8. Saved layouts

Souvenir saves panel transforms and dimensions; selected media and directory;
sort, view, tag filter, slideshow mode, shuffle, repeat, and selected slideshow tags, display mode, aspect ratio, and mask toggle; lock,
minimize, content pan/zoom, slideshow state, focused panel, and environment mode
in browser storage. Reloading the page or returning later restores the layout.

Layouts are scoped to the server's current media-home identity. If
`SOUVENIR_MEDIA_HOME` changes—for example, from `/g` to `/g/Intel`—Souvenir
starts a blank spatial layout instead of replaying old relative paths such as
`Intel/cm2/photo.jpg` against the new root. Home-screen folder preferences are
reconciled separately. Existing layouts created before library identities were
introduced reset once during migration.

If a saved file has been removed, Souvenir reports it and clears that panel's
missing selection. Clear the site's browser data to reset all settings and the
layout.

Scene snapshots (section 4) are stored the same way and are scoped to the same
media-home identity, so they are restored on the next visit and ignored if the
media home changes.

## 9. Desktop preview

Desktop preview is useful for arranging a test layout and checking the server:

- Drag empty space to orbit the camera.
- Click spatial controls and media.
- Drag a panel to move it.
- Use the mouse wheel over a panel to resize it; when locked or in Zoom mode,
  the wheel zooms its content.
- Use the mouse wheel over a panel's **OPTIONS** window title bar to rescale
  the window up or down.
- Press `Esc` or use the upper-right close button to return home.

In desktop preview each panel's **OPTIONS** (gear) control opens a standard
2D window instead of the in-scene options panel used on Quest. The window
appears beside the panel, only for the selected panel, and can be dragged
anywhere by its title bar. It stays attached to its panel: move the panel and
the window moves with it, while the window itself never shifts on the panel. The
dragged placement is kept while the preview stays open but is not saved with the
layout. Scroll the mouse wheel over the title bar to rescale it, which grows the
window from its top-left corner; the wheel still scrolls the tag list below it.
It offers
the same choices as the Quest options panel: save mode, depth and lighting
controls, and **Tags**. The tag list starts collapsed; choose **Tags** to expand
it and **Tags** again to collapse it. Close it with the **✕** button or by
tapping another panel (which fully closes it, so it must be reopened with the
gear).
On Quest the window is the in-scene OPTIONS chrome; pinch and drag its
background to move it, or pinch it with both hands to rescale (a hardware-only
check to confirm in passthrough).

Physical passthrough and optical hand tracking can only be validated on Quest.

## Troubleshooting

### Enter passthrough is disabled

- Confirm the page uses `https://`, not `http://`.
- Confirm Quest trusts `ca.pem`; restart Quest Browser after installation.
- Use the LAN IP covered by the current certificate.
- Confirm immersive WebXR and hand tracking are enabled in Quest settings.

### The certificate warning remains

- Check that the installed certificate is `ca.pem`, not `server.pem`.
- Confirm the computer and Quest clocks are correct.
- Restart Souvenir after a LAN address change, then reload Quest Browser.
- If the CA directory was deleted, install the newly generated `ca.pem`.

### The library is empty

- Confirm `SOUVENIR_MEDIA_HOME` points to an existing readable directory.
- Use supported file extensions.
- Clear folder selections on the home screen to expose the whole media home.
- Check the server terminal for a path or permission error.

### A video does not play

- Video thumbnails show a poster frame when the server has `ffmpeg`
  available, otherwise a placeholder tile. Either way the video itself
  streams directly.
- Quest Browser must support the codec inside the MP4 or WebM container. H.264
  video with AAC audio in MP4 is the most broadly supported Quest choice.
- Try selecting the video and pinching the center once if normal autoplay is
  disabled.

### Commentary captions or volume are missing

- Confirm the sound still exists at the same relative path under
  `SOUVENIR_COMMENTARY_DIR`.
- Check that `<media home>/.souvenir-tags.json` is present and writable; it holds
  commentary tags, captions, and volume as well as media tags.
- Volume can attenuate a sound from 100% down to silence; it does not amplify
  above the source recording's original level.
- Captions appear only while Commentary is enabled and only during each
  one-second message window. `#` characters create blank caption intervals; they
  do not pause the audio.

### Hand input is unreliable

- Improve room lighting and keep hands in the headset cameras' field of view.
- Move panels slightly farther away if their controls overlap visually.
- Exit and re-enter passthrough after changing Quest hand-tracking settings.
