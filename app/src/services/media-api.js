export class MediaApiError extends Error {
  constructor(message, status = 0) {
    super(message);
    this.name = "MediaApiError";
    this.status = status;
  }
}

export const DIRECTORY_PAGE_LIMIT = 500;

async function readJson(response) {
  if (!response.ok) {
    const text = await response.text();
    let detail = text;
    try {
      const body = JSON.parse(text);
      detail = body.detail ?? body.message ?? "";
    } catch (error) {
      if (!(error instanceof SyntaxError)) throw error;
    }
    throw new MediaApiError(
      detail || `The media server returned ${response.status}.`,
      response.status,
    );
  }
  if (response.status === 204) {
    return null;
  }
  return response.json();
}

function addPath(url, path) {
  if (path) {
    url.searchParams.set("path", path);
  }
  return url;
}

function noStore(options = {}) {
  return { ...options, cache: "no-store" };
}

function maskUrl(baseUrl, endpoint, path, blur) {
  const url = addPath(new URL(`${baseUrl}${endpoint}`, window.location.origin), path);
  if (blur != null) url.searchParams.set("blur", String(blur));
  return url;
}

export class MediaApi {
  constructor(baseUrl = "") {
    this.baseUrl = baseUrl;
  }

  async health() {
    return readJson(await fetch(`${this.baseUrl}/api/health`));
  }

  async libraryStatus() {
    return readJson(await fetch(`${this.baseUrl}/api/library-status`));
  }

  async tree() {
    return readJson(await fetch(`${this.baseUrl}/api/tree`));
  }

  async directory(path = "", includedDirectories = [], options = {}) {
    const opts = options ?? {};
    const url = addPath(new URL(`${this.baseUrl}/api/media`, window.location.origin), path);
    for (const directory of includedDirectories) {
      url.searchParams.append("included_dirs", directory);
    }
    if (opts.sort) url.searchParams.set("sort", String(opts.sort));
    if (opts.limit != null && Number.isInteger(opts.limit) && opts.limit > 0) {
      url.searchParams.set("limit", String(opts.limit));
    }
    if (opts.offset != null && Number.isInteger(opts.offset) && opts.offset >= 0) {
      url.searchParams.set("offset", String(opts.offset));
    }
    return readJson(await fetch(url));
  }

  async mediaItem(path) {
    const url = new URL(`${this.baseUrl}/api/media/item`, window.location.origin);
    url.searchParams.set("path", path ?? "");
    return readJson(await fetch(url, noStore()));
  }

  async randomMediaByTag(tagId, { includedDirectories = [], exclude = "" } = {}) {
    const url = new URL(`${this.baseUrl}/api/media/random`, window.location.origin);
    url.searchParams.set("tag_id", String(tagId ?? ""));
    for (const directory of includedDirectories) {
      url.searchParams.append("included_dirs", directory);
    }
    if (exclude) url.searchParams.set("exclude", exclude);
    return readJson(await fetch(url, noStore()));
  }

  async uploadImages(files, options = {}) {
    return this.uploadMedia(files, options);
  }

  async uploadMedia(files, options = {}) {
    const uploads = Array.from(files ?? []);
    if (!uploads.length) {
      throw new MediaApiError("Select at least one file to upload.");
    }
    const form = new FormData();
    uploads.forEach((file) => {
      form.append("files", file);
    });
    const query = new URLSearchParams();
    if (options.autoDepth) {
      query.set("auto_depth", "1");
    }
    if (options.autoMask) {
      query.set("auto_mask", "1");
    }
    if (query.has("auto_depth") || query.has("auto_mask")) {
      query.set("max_resolution", String(options.maxResolution ?? 512));
    }
    const suffix = query.toString() ? `?${query.toString()}` : "";
    return readJson(await fetch(`${this.baseUrl}/api/uploads${suffix}`, noStore({
      method: "POST",
      body: form,
    })));
  }

  async tags() {
    return readJson(await fetch(`${this.baseUrl}/api/tags`, noStore()));
  }

  async commentary() {
    return readJson(await fetch(`${this.baseUrl}/api/commentary`, noStore()));
  }

  commentaryFileUrl(path) {
    const url = addPath(
      new URL(`${this.baseUrl}/api/commentary/file`, window.location.origin),
      path,
    );
    return url.toString();
  }

  async commentaryTags(path) {
    const url = addPath(
      new URL(`${this.baseUrl}/api/commentary-tags`, window.location.origin),
      path,
    );
    return readJson(await fetch(url, noStore()));
  }

  async saveCommentaryTags(path, tagIds) {
    const url = addPath(
      new URL(`${this.baseUrl}/api/commentary-tags`, window.location.origin),
      path,
    );
    return readJson(await fetch(url, noStore({
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ tag_ids: tagIds }),
    })));
  }

  async saveCommentaryCaption(path, caption) {
    const url = addPath(
      new URL(`${this.baseUrl}/api/commentary-caption`, window.location.origin),
      path,
    );
    return readJson(await fetch(url, noStore({
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ caption }),
    })));
  }

  async saveCommentaryVolume(path, volume) {
    const url = addPath(
      new URL(`${this.baseUrl}/api/commentary-volume`, window.location.origin),
      path,
    );
    return readJson(await fetch(url, noStore({
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ volume }),
    })));
  }

  async ttsVoices() {
    return readJson(await fetch(`${this.baseUrl}/api/commentary/tts/voices`, noStore()));
  }

  async requestTts(text, voice, pitch, rate) {
    return readJson(await fetch(`${this.baseUrl}/api/commentary/tts`, noStore({
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text, voice, pitch, rate }),
    })));
  }

  ttsFileUrl(requestId) {
    const url = new URL(`${this.baseUrl}/api/commentary/tts/file`, window.location.origin);
    url.searchParams.set("request_id", requestId);
    return url.toString();
  }

  async downloadTtsPreview(url) {
    const response = await fetch(url, noStore());
    if (!response.ok) {
      throw new MediaApiError("The generated preview could not be downloaded.", response.status);
    }
    return response.blob();
  }

  async ttsStatus(requestId) {
    return readJson(await fetch(
      `${this.baseUrl}/api/commentary/tts/${encodeURIComponent(requestId)}`,
      noStore(),
    ));
  }

  async cancelTts(requestId) {
    return readJson(await fetch(
      `${this.baseUrl}/api/commentary/tts/${encodeURIComponent(requestId)}`,
      noStore({ method: "DELETE" }),
    ));
  }

  async saveCommentaryAudio(file, tagIds = []) {
    const form = new FormData();
    form.append("file", file);
    form.append("tags", JSON.stringify(tagIds));
    return readJson(await fetch(`${this.baseUrl}/api/commentary`, noStore({
      method: "POST",
      body: form,
    })));
  }

  async createTag(name) {
    return readJson(await fetch(`${this.baseUrl}/api/tags`, noStore({
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name }),
    })));
  }

  async renameTag(id, name) {
    return readJson(await fetch(
      `${this.baseUrl}/api/tags/${encodeURIComponent(String(id))}`,
      noStore({
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name }),
      }),
    ));
  }

  async deleteTag(id) {
    return readJson(await fetch(
      `${this.baseUrl}/api/tags/${encodeURIComponent(String(id))}`,
      noStore({ method: "DELETE" }),
    ));
  }

  async mediaTags(path) {
    const url = new URL(`${this.baseUrl}/api/media-tags`, window.location.origin);
    url.searchParams.set("path", path ?? "");
    return readJson(await fetch(url, noStore()));
  }

  async saveMediaTags(path, tagIds) {
    const url = new URL(`${this.baseUrl}/api/media-tags`, window.location.origin);
    url.searchParams.set("path", path ?? "");
    return readJson(await fetch(url, noStore({
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ tag_ids: tagIds }),
    })));
  }

  async saveMediaTagsBulk(assignments) {
    return readJson(await fetch(`${this.baseUrl}/api/media-tags/bulk`, noStore({
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ assignments }),
    })));
  }

  async deleteMedia(path) {
    const url = new URL(`${this.baseUrl}/api/media`, window.location.origin);
    url.searchParams.set("path", path ?? "");
    return readJson(await fetch(url, noStore({ method: "DELETE" })));
  }

  async mediaAdm(path) {
    const url = new URL(`${this.baseUrl}/api/media-adm`, window.location.origin);
    url.searchParams.set("path", path ?? "");
    return readJson(await fetch(url, noStore()));
  }

  async saveMediaAdm(path, enabled, depthIntensity, extra = {}) {
    const url = new URL(`${this.baseUrl}/api/media-adm`, window.location.origin);
    url.searchParams.set("path", path ?? "");
    return readJson(await fetch(url, noStore({
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        enabled: Boolean(enabled),
        depth_intensity: Number(depthIntensity),
        soft_depth_enabled: Boolean(extra.soft_depth_enabled),
        soft_depth_blur: Number.isFinite(extra.soft_depth_blur) ? Number(extra.soft_depth_blur) : 12,
        fade_depth_enabled: Boolean(extra.fade_depth_enabled),
        fade_depth_start: Number.isFinite(extra.fade_depth_start) ? Number(extra.fade_depth_start) : 0.5,
        focus_blur_enabled: Boolean(extra.focus_blur_enabled),
        focus_position: extra.focus_position ?? "middle",
        focus_strength: extra.focus_strength ?? "middle",
        light_fx_enabled: Boolean(extra.light_fx_enabled),
        light_direction: extra.light_direction ?? "front",
        light_color: extra.light_color ?? "white",
        ambient_color: extra.ambient_color ?? "white",
        ambient_intensity: Number.isFinite(extra.ambient_intensity) ? Number(extra.ambient_intensity) : 0.5,
      }),
    })));
  }

  thumbnailUrl(path, options = {}) {
    const url = addPath(
      new URL(`${this.baseUrl}/api/thumbnail`, window.location.origin),
      path,
    );
    const posterTime = options?.posterTime;
    if (typeof posterTime === "number" && Number.isFinite(posterTime)) {
      url.searchParams.set("poster_time", String(posterTime));
    }
    return url.toString();
  }

  fileUrl(path) {
    const url = addPath(
      new URL(`${this.baseUrl}/api/file`, window.location.origin),
      path,
    );
    return url.toString();
  }

  async maskInfo(path) {
    const url = maskUrl(this.baseUrl, "/api/mask-info", path);
    return readJson(await fetch(url, noStore()));
  }

  async loadMask(path, variant = "display") {
    const url = maskUrl(this.baseUrl, "/api/mask", path);
    if (variant === "binary") url.searchParams.set("variant", "binary");
    const response = await fetch(url, noStore());
    if (!response.ok) {
      let detail = "";
      try {
        const body = await response.json();
        detail = body.detail ?? body.message ?? "";
      } catch {
        detail = await response.text();
      }
      throw new MediaApiError(
        detail || `The media server returned ${response.status}.`,
        response.status,
      );
    }
    return response.blob();
  }

  async saveMask(path, png, blur = 0) {
    const safeBlur = Math.min(64, Math.max(0, Math.round(Number(blur) || 0)));
    const url = maskUrl(this.baseUrl, "/api/mask", path, safeBlur);
    return readJson(await fetch(url, noStore({
      method: "PUT",
      headers: { "Content-Type": "image/png" },
      body: png,
    })));
  }

  async deleteMask(path) {
    const url = maskUrl(this.baseUrl, "/api/mask", path);
    return readJson(await fetch(url, noStore({ method: "DELETE" })));
  }

  async requestAutoMask(path, maxResolution = 512) {
    const url = maskUrl(this.baseUrl, "/api/mask/auto", path);
    url.searchParams.set("max_resolution", String(maxResolution));
    return readJson(await fetch(url, noStore({ method: "POST" })));
  }

  async autoMaskStatus(path) {
    const url = maskUrl(this.baseUrl, "/api/mask/auto", path);
    return readJson(await fetch(url, noStore()));
  }

  async cancelAutoMask(path) {
    const url = maskUrl(this.baseUrl, "/api/mask/auto", path);
    return readJson(await fetch(url, noStore({ method: "DELETE" })));
  }

  async depthInfo(path) {
    const url = maskUrl(this.baseUrl, "/api/depth-info", path);
    return readJson(await fetch(url, noStore()));
  }

  async loadDepth(path) {
    const url = maskUrl(this.baseUrl, "/api/depth", path);
    const response = await fetch(url, noStore());
    if (!response.ok) {
      let detail = "";
      try {
        const body = await response.json();
        detail = body.detail ?? body.message ?? "";
      } catch {
        detail = await response.text();
      }
      throw new MediaApiError(
        detail || `The media server returned ${response.status}.`,
        response.status,
      );
    }
    return response.blob();
  }

  async deleteDepth(path) {
    const url = maskUrl(this.baseUrl, "/api/depth", path);
    return readJson(await fetch(url, noStore({ method: "DELETE" })));
  }

  async requestAutoDepth(path, maxResolution = 512) {
    const url = maskUrl(this.baseUrl, "/api/depth/auto", path);
    url.searchParams.set("max_resolution", String(maxResolution));
    return readJson(await fetch(url, noStore({ method: "POST" })));
  }

  async autoDepthStatus(path) {
    const url = maskUrl(this.baseUrl, "/api/depth/auto", path);
    return readJson(await fetch(url, noStore()));
  }

  async cancelAutoDepth(path) {
    const url = maskUrl(this.baseUrl, "/api/depth/auto", path);
    return readJson(await fetch(url, noStore({ method: "DELETE" })));
  }

  splatUrl(path, version = null) {
    const url = maskUrl(this.baseUrl, "/api/splat", path);
    if (version) url.searchParams.set("v", String(version));
    return url.toString();
  }

  async splatInfo(path) {
    const url = maskUrl(this.baseUrl, "/api/splat-info", path);
    return readJson(await fetch(url, noStore()));
  }

  async deleteSplat(path) {
    const url = maskUrl(this.baseUrl, "/api/splat", path);
    return readJson(await fetch(url, noStore({ method: "DELETE" })));
  }

  async requestAutoSplat(path, maxResolution = 1024) {
    const url = maskUrl(this.baseUrl, "/api/splat/auto", path);
    url.searchParams.set("max_resolution", String(maxResolution));
    return readJson(await fetch(url, noStore({ method: "POST" })));
  }

  async autoSplatStatus(path) {
    const url = maskUrl(this.baseUrl, "/api/splat/auto", path);
    return readJson(await fetch(url, noStore()));
  }

  async cancelAutoSplat(path) {
    const url = maskUrl(this.baseUrl, "/api/splat/auto", path);
    return readJson(await fetch(url, noStore({ method: "DELETE" })));
  }

  async requestAdm(path, maxResolution = 512) {
    const url = maskUrl(this.baseUrl, "/api/adm/auto", path);
    url.searchParams.set("max_resolution", String(maxResolution));
    return readJson(await fetch(url, noStore({ method: "POST" })));
  }

  async admStatus(path) {
    const url = maskUrl(this.baseUrl, "/api/adm/auto", path);
    return readJson(await fetch(url, noStore()));
  }

  async cancelAdm(path) {
    const url = maskUrl(this.baseUrl, "/api/adm/auto", path);
    return readJson(await fetch(url, noStore({ method: "DELETE" })));
  }
}

export function flattenDirectoryTree(payload) {
  const roots = Array.isArray(payload)
    ? payload
    : payload.directories ?? payload.children ?? (payload.root ? [payload.root] : []);
  const result = [];

  function visit(node, depth) {
    if (!node || typeof node !== "object") {
      return;
    }
    const path = node.path ?? node.relative_path ?? "";
    const name = node.name ?? (path ? path.split("/").at(-1) : "Media home");
    result.push({ name, path, depth });
    for (const child of node.children ?? node.directories ?? []) {
      visit(child, depth + 1);
    }
  }

  for (const root of roots) {
    visit(root, 0);
  }
  return result;
}
