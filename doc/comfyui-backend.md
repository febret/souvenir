# ComfyUI GPU backend

Souvenir performs all server-side inference on a ComfyUI instance on the local
network. The application server itself has no GPU stack: it decodes and resizes
the source image, uploads the pixels, queues an API-format workflow, polls the
ComfyUI history, downloads the result, and stores it under the media home as
before. This covers background masks (BiRefNet), depth fields (Depth Anything
3), and image-to-3D gaussian splats (TripoSplat).

Default backend: `http://delphi:8188`.

## Configuration

| Variable | Default | Meaning |
|----------|---------|---------|
| `SOUVENIR_COMFYUI_URL` | `http://delphi:8188` | ComfyUI base URL (scheme, host, port; no path) |
| `SOUVENIR_COMFYUI_TIMEOUT` | `300` | Maximum seconds to wait for one workflow |
| `SOUVENIR_COMFYUI_MASK_MODEL` | `birefnet.safetensors` | Background-removal model file name |
| `SOUVENIR_COMFYUI_DEPTH_MODEL` | `depth_anything_3_mono_large.safetensors` | Depth Anything 3 model file name |
| `SOUVENIR_COMFYUI_SPLAT_MODEL` | `triposplat_fp16.safetensors` | TripoSplat diffusion model file name |
| `SOUVENIR_COMFYUI_SSH` | `ssh` | SSH executable used by the provisioning script only |
| `SOUVENIR_COMFYUI_MODELS_DIR` | `<remote home>/.local/share/ComfyUI/models` | Remote models directory used by the provisioning script only |

The variables are inherited by the supervised worker across `\r` restarts. Use a
LAN IP if `delphi` does not resolve from the machine running Souvenir.

```bash
SOUVENIR_COMFYUI_URL=http://192.168.1.20:8188 ./start.sh
```

## Requirements on the GPU host

- ComfyUI **0.37.0 or newer** with the core nodes:
  - `LoadImage`
  - `LoadBackgroundRemovalModel`, `RemoveBackground`, `MaskToImage`
  - `LoadDA3Model`, `DA3Inference`, `DA3Render`
  - `TripoSplatPreprocessImage`, `TripoSplatConditioning`,
    `VAEDecodeTripoSplat`, `SplatToFile3D`, `SaveGLB`
  - `PreviewImage`
- Model files under the ComfyUI `models/` directory:
  - `background_removal/birefnet.safetensors` (~424 MiB)
  - `geometry_estimation/depth_anything_3_mono_large.safetensors` (~1.34 GiB)
  - `diffusion_models/triposplat_fp16.safetensors` (~707 MiB)
  - `clip_vision/dino_v3_vit_h.safetensors` (~1.57 GiB)
  - `vae/flux2-vae.safetensors` (~321 MiB)
  - `vae/triposplat_vae_decoder_fp16.safetensors` (~550 MiB)

The default host (`delphi`) is provisioned by the sibling `delphi-comfyui`
project. Souvenir adds the Depth Anything 3 model because that toolkit does not
currently use it, and uses the public Comfy-Org and VAST-AI repacks:

```text
https://huggingface.co/Comfy-Org/BiRefNet/resolve/main/background_removal/birefnet.safetensors
https://huggingface.co/Comfy-Org/Depth-Anything-3/resolve/main/geometry_estimation/depth_anything_3_mono_large.safetensors
https://huggingface.co/VAST-AI/TripoSplat/resolve/main/diffusion_models/triposplat_fp16.safetensors
https://huggingface.co/VAST-AI/TripoSplat/resolve/main/clip_vision/dino_v3_vit_h.safetensors
https://huggingface.co/VAST-AI/TripoSplat/resolve/main/vae/flux2-vae.safetensors
https://huggingface.co/VAST-AI/TripoSplat/resolve/main/vae/triposplat_vae_decoder_fp16.safetensors
```

Alternative depth models, selectable with `--depth-model` /
`SOUVENIR_COMFYUI_DEPTH_MODEL`:

| File | Size | Notes |
|------|------|-------|
| `depth_anything_3_mono_large.safetensors` | 1.34 GiB | Default; highest-quality relative depth |
| `depth_anything_3_metric_large.safetensors` | 1.34 GiB | Metric depth; same runtime path |
| `depth_anything_3_base.safetensors` | 542 MiB | Smaller multi-view-capable model |
| `depth_anything_3_small.safetensors` | 137 MiB | Fastest; matches the old Depth-Anything-V2-Small footprint |

## Provisioning / re-downloading models

`scripts/install_comfyui_models.py` checks the HTTP API, verifies the files over
SSH, and downloads missing files **on the remote host** with `curl` (resumable).
It never runs SSH from the Souvenir web server.

```bash
# Read-only verification; exits nonzero if a model is missing
python scripts/install_comfyui_models.py --check

# Install missing models for the default host (delphi, user febret)
python scripts/install_comfyui_models.py

# Re-download a damaged file
python scripts/install_comfyui_models.py --force

# Another host / user / directory / model
python scripts/install_comfyui_models.py \
  --host gpu-box --user me --url http://gpu-box:8188 \
  --depth-model depth_anything_3_small.safetensors

# Show every known model URL
python scripts/install_comfyui_models.py --list-models

# Reclaim space used by downloaded SPZ files in ComfyUI's output/souvenir tree
python scripts/install_comfyui_models.py --clean-splat-outputs
```

Options: `--url`, `--host`, `--user`, `--ssh`, `--models-dir`, `--mask-model`,
`--depth-model`, `--check`, `--force`, `--list-models`.

ComfyUI refreshes its model lists when the directory changes, so a restart is
normally unnecessary. If `LoadDA3Model` still has an empty `model_name` combo
after a download, restart the service:

```bash
ssh febret@delphi 'systemctl --user restart comfyui@8188.service'
```

## Smoke test

`scripts/comfyui_smoke_test.py` runs the same two generators the server uses and
writes the resulting PNGs, which makes it easy to validate a new host or model:

```bash
python scripts/comfyui_smoke_test.py --check
python scripts/comfyui_smoke_test.py --image sample.jpg --outdir build/smoke
```

The mask PNG is RGBA with alpha marking the erased background; the depth PNG is
an 8-bit greyscale field with near content bright (the convention used by the
panel 3D effect). Add `--splat` to also run the slower image-to-splat pipeline
and write the `.spz` plus its auto-generated mask.

## Request flow and behavior

1. The source image is decoded and resized locally:
   - masks: longest edge `max_resolution` (default 512), rounded to multiples of
     32 to match the model patch size;
   - depth: longest edge `max_resolution` (default 512), EXIF orientation applied;
   - splats: longest edge `splatMaxResolution` (default 1024).
2. The scaled PNG is uploaded to ComfyUI's input tree under `souvenir/` with a
   content-addressed file name. No media path or library name is sent.
3. Souvenir submits the API workflow and polls `/history/<prompt_id>` every
   ~0.4 s until the configured timeout.
4. The output is downloaded from `/view` (`PreviewImage` writes to ComfyUI's
   temporary directory, so Souvenir image sidecars do not appear in ComfyUI's
   output gallery; the SPZ uses `SaveGLB` under `output/souvenir/`). Upload names
   are derived from the PNG bytes, so repeated jobs on the same scaled image
   reuse one small input file instead of accumulating duplicates.
5. The mask is thresholded (foreground `>= 0.48`), inverted into the background
   alpha, resized to the source dimensions, and saved by the existing
   `.souvenir-masks` store. Depth is stored in `.souvenir-depth` as before.
   A splat job writes the TripoSplat SPZ to `.souvenir-splats` and, if the image
   has no existing mask, stores the BiRefNet mask it used so the image retains
   its subject cutout. The ComfyUI-side `output/souvenir/` copy is not needed
   after download; reclaim it with
   `scripts/install_comfyui_models.py --clean-splat-outputs`.

### Splat pipeline

The splat workflow chains `LoadImage → LoadBackgroundRemovalModel →
RemoveBackground → TripoSplatPreprocessImage` (1024 px, erode 1) →
`TripoSplatConditioning` (DINOv3 ViT-H + Flux2 VAE) → `KSampler` (20 steps,
DPM++ 2M) → `VAEDecodeTripoSplat` (262,144 gaussians) → `SplatToFile3D(spz)` →
`SaveGLB`. The BiRefNet mask is previewed to a temp PNG so Souvenir can persist
it. Default runtime on `delphi` is ~2–3 minutes after model load; the mask and
workflow do not require the text-to-image stage.

Splats are served from `/api/splat?path=...` as `application/octet-stream` with
the raw gzipped SPZ payload and a versioned URL. The browser uses Spark
(`@sparkjsdev/spark`), loaded lazily the first time a splat is displayed.

Cancellation is targeted and shared-host friendly:

- a queued job is removed with `POST /queue {"delete": [prompt_id]}`;
- a running job is interrupted with `POST /interrupt {"prompt_id": prompt_id}`,
  which ComfyUI ignores when that prompt is no longer the active one.

Jobs time out after `SOUVENIR_COMFYUI_TIMEOUT` seconds; Souvenir then cancels the
remote prompt and reports the failure through the existing auto mask/depth/splat
status API. The status `device` field is `comfyui` for these jobs.

ComfyUI may be shared with other tooling. Souvenir queues behind existing work
and never performs a global interrupt.

## Troubleshooting

| Symptom | Check |
|---------|-------|
| `ComfyUI backend at ... is unreachable` | `curl http://delphi:8188/system_stats`; verify `SOUVENIR_COMFYUI_URL` and DNS/LAN access |
| `rejected the request ... model_name` / empty depth combo | Run `python scripts/install_comfyui_models.py`, then restart ComfyUI if needed |
| Job stays queued | Another ComfyUI workload is running; check `http://delphi:8188/queue` and raise the timeout if needed |
| `did not finish within N seconds` | Increase `SOUVENIR_COMFYUI_TIMEOUT`; the first Mono-Large load is the slowest |
| Auto mask works but depth fails | Depth needs `LoadDA3Model` (ComfyUI 0.37+) and the geometry-estimation model |
| Splat request fails with a node/model error | Splat needs the TripoSplat nodes and four model files; run `python scripts/install_comfyui_models.py --check` |
| Splat loads but is empty or mis-oriented | Ensure the SPZ is gzipped `NGSP`; SPZ and TripoSplat use the 180° X panel orientation in `SplatMedia` |
| First splat mode selection pauses briefly | Spark is a lazy ~0.9 MiB gzip chunk plus the SPZ download; later loads use the HTTP cache |
| Everything fails after a ComfyUI rebuild | The container is ephemeral; models live under `~/.local/share/ComfyUI/models`. Re-run the install script |

## Security notes

- Media pixels are sent over plain HTTP on the local network; use a trusted LAN
  or an HTTPS reverse proxy if that traffic must be encrypted.
- The web server has no SSH credentials and does not install anything. Only the
  explicit provisioning script uses SSH.
- Uploaded inputs use content-addressed names under ComfyUI's `input/souvenir/`
  tree; each unique scaled image keeps one small PNG. To purge them when no jobs
  are running: `ssh febret@delphi 'rm -rf ~/.local/share/ComfyUI/input/souvenir'`.
- ComfyUI's temp output files are managed by ComfyUI itself.
