# Souvenir - an AR Local Media Viewer
Souvenir is a web-based (OpenXR) media viewer for Meta Quest 3 and similar headsets.
It allows the user to load and see local media files (pictures and videos) in
passthrough mode. Users can open and place multiple virtual panels in passthrough mode
with each displaying a separame image, video or automatic slideshow.


-------------------------------------------------------------------------------
## Quick Start
Install dependencies and build the local client once:
```bash
python -m pip install -r requirements.txt
npm install
npm run build
```

Launch the Souvenir HTTPS server using `start.sh`:
```bash
# Optional, set server port. Default to 8000
# SOUVENIR_PORT=5000
SOUVENIR_MEDIA_HOME=/path/to/gallery ./start.sh
```

Optionally provide browser-native commentary audio (WAV, MP3, OGG/Opus,
M4A/AAC, or WebM):

```bash
SOUVENIR_MEDIA_HOME=/path/to/gallery \
SOUVENIR_COMMENTARY_DIR=/path/to/commentary \
./start.sh
```

Optional upload directory name (under `SOUVENIR_MEDIA_HOME`, defaults to
`uploads`):

```bash
SOUVENIR_MEDIA_HOME=/path/to/gallery \
SOUVENIR_UPLOAD_DIRNAME=uploads \
./start.sh
```

### GPU features (remote ComfyUI)

Souvenir does not run inference on the local machine. Auto mask (BiRefNet
background removal), automatic depth fields (Depth Anything 3), and image-to-3D
gaussian splats (TripoSplat) are forwarded to a ComfyUI server on the local
network. The default backend is `http://delphi:8188`:

```bash
# Point at another ComfyUI host/port (or a LAN IP if delphi does not resolve)
SOUVENIR_COMFYUI_URL=http://192.168.1.20:8188 ./start.sh
```

The ComfyUI server must expose the core ComfyUI 0.37+ nodes `RemoveBackground` /
`LoadBackgroundRemovalModel`, `LoadDA3Model` / `DA3Inference` / `DA3Render`, and
the TripoSplat nodes `TripoSplatPreprocessImage` / `TripoSplatConditioning` /
`VAEDecodeTripoSplat` / `SplatToFile3D` / `SaveGLB`. Check the backend and
install the required model files on the GPU host once:

```bash
python scripts/install_comfyui_models.py --check   # verify backend + models
python scripts/install_comfyui_models.py           # download missing models over SSH
```

See [doc/comfyui-backend.md](doc/comfyui-backend.md) for configuration,
troubleshooting, and the model download details.

On first start, install the generated
`<media home>/.souvenir-certs/ca.pem` certificate authority on the Quest. Then
connect to `https://<server IP>:<port>` in Quest Browser.

See the [illustrated user guide](doc/user-guide.md) for certificate setup,
controls, and troubleshooting.

Contributors can find a server/client overview and component diagrams in the
[architecture guide](doc/architecture.md).

While the server is running, enter `\r` in its console and press Enter to
restart the serving worker and reload code changes. Connected browser clients
remain open and reconnect on the same address.


-------------------------------------------------------------------------------
## Souvenir UI
The souvenir Web UI home shows a configuration panel, letting the user choose:
- what sub-directories of the media home to include 
- whether videos autoplay or not
- slideshow speed
- a button to launch XR mode.

In XR mode, the interface is fully controllable by hand-tracking only (no controllers needed).
A small panel allows the user to create or remove virtual panels. 

Panels are flat screens that the user can move and resize, and that display either
a single image, video or automatic slideshow. A picture can also be shown with a
generated 3D depth field or as a generated gaussian splat.

When a new panel is added, it is blank. Pointing at it shows a set of icons on 
its top left corner:
- 🖼️(picture): lets the user choose what picture to display on this panel. It opens 
a search grid rooted at the media home that shows all media files in the current
directory and lets users select subdirectories etc. The user should be able to see 
files by name only, thumbnail or large grid preview. It should be possible to 
sort files by name, modified date, size, or apply a random sort.
- 🔒(lock): locks this panel position, size and orientation. When a panel is locked,
pinch-zoom interactions resize the content within the panel instead of the content,
and dragging actions pan the content instead of moving the panel.
- ↙️(minimize): turns this panel into a small thumbnail. Thumbnails are smaller 
fixed size versions of a panel can be moved around like panels but cannot be resized.
Touching a thumbnail expands it back to a full panel.
- 🍿(slideshow): starts / stops a slideshow on this panel. Media is played back 
in the last selected sort order. 
- ▶️/⏸(video play/pause), -15s and +15s: shown only while the panel displays a
video. They start or pause that video and skip it 15 seconds backwards or
forwards without changing its play state.
- 🔍(lock/unlock zoom): when toggled, zoom actions on the panel (ie two hand 
pinch-zoom) zoom the panel's content 


### Panel Interaction
When an image or video is loaded on a panel, clicking on the left or hand size 
of the panel (last 25% of the panel space on either side) load the previous or 
next media in the same directory (respecting the sort order last chosen by the 
user).


-------------------------------------------------------------------------------
## Code Structure
These are the project's main directories:
- `server`: contains the server code (based on FastAPI / uvicorn)
- `app`: contains the client code (vanilla JS/html/css, OpenXR, three.js)
- `test`: contains the test suite for Souvenir
