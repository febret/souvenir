import {
  assignmentsAfterTagToggle,
  clampBrowseTransform,
  matchesTagCountFilter,
  normalizePlaybackRate,
  normalizeVideoSpeedStore,
  taggedDefinitions,
  tagSelectionState,
  updateBrowseSelection,
  videoSpeedFor,
  VIDEO_SPEEDS_STORAGE_KEY,
  withVideoSpeed,
  zoomBrowseTransform,
} from "../core/browse.js";
import {
  constrainDirectory,
  normalizeDirectoryPath,
  parentDirectoryPath,
} from "../core/directory-navigation.js";
import { isImage, isVideo, normalizeMediaEntry, sortMedia } from "../core/media.js";
import { normalizeTagDefinitions, normalizeTagIds } from "../core/tags.js";
import {
  applyTagPillPreview,
  createTagPill,
  TagPreviewResolver,
} from "./tag-pill.js";

function isAnimatedGif(media) {
  return /^image\/gif\b/i.test(media?.mimeType ?? media?.type ?? "")
    || /\.gif$/i.test(media?.name ?? media?.path ?? "");
}

export class BrowseController {
  constructor(document, {
    api,
    selectedDirectories,
    tagDefinitions,
    libraryId = () => "",
    storage = null,
    onClose,
    onError,
  }) {
    this.document = document;
    this.api = api;
    this.selectedDirectories = selectedDirectories;
    this.tagDefinitions = tagDefinitions;
    this.libraryId = libraryId;
    this.storage = storage;
    this.onClose = onClose;
    this.onError = onError;
    this.path = "";
    this.entries = [];
    this.selectedIds = new Set();
    this.anchorIndex = null;
    this.page = 0;
    this.pageSize = 100;
    this.loadingGeneration = 0;
    this.savingTags = false;
    this.selectMode = false;
    this.tagsPanelOpen = false;
    this.viewerTagsOpen = false;
    this.viewerEntry = null;
    this.transform = { zoom: 1, x: 0, y: 0 };
    this.pointers = new Map();
    this.dragOrigin = null;
    this.pinchOrigin = null;
    this.videoLoop = true;
    this.videoRate = 1;
    this.videoSpeedStore = this.#readVideoSpeedStore();
    this.randomTagGeneration = 0;
    this.randomTagPending = false;
    this.tagPreviewResolver = new TagPreviewResolver({
      api: this.api,
      selectedDirectories: () => [...this.selectedDirectories()],
      onUpdate: (tagIds) => this.#refreshTagPillPreviews(tagIds),
    });
    this.elements = {
      shell: document.querySelector("#browse-shell"),
      topbar: document.querySelector(".browse-topbar"),
      workspace: document.querySelector(".browse-workspace"),
      exit: document.querySelector("#exit-browse"),
      breadcrumbs: document.querySelector("#browse-breadcrumbs"),
      sort: document.querySelector("#browse-sort"),
      typeFilter: document.querySelector("#browse-type-filter"),
      tagCountFilter: document.querySelector("#browse-tag-count-filter"),
      up: document.querySelector("#browse-up"),
      pagePrev: document.querySelector("#browse-prev"),
      pageNext: document.querySelector("#browse-next"),
      fullscreen: document.querySelector("#browse-fullscreen"),
      viewerFullscreen: document.querySelector("#browse-viewer-fullscreen"),
      selectMode: document.querySelector("#browse-select-mode"),
      state: document.querySelector("#browse-state"),
      grid: document.querySelector("#browse-grid"),
      selectionStatus: document.querySelector("#browse-selection-status"),
      selectAll: document.querySelector("#browse-select-all"),
      tagsToggle: document.querySelector("#browse-tags-toggle"),
      tagsPanel: document.querySelector("#browse-tags-panel"),
      tagsClose: document.querySelector("#browse-tags-close"),
      tagHelp: document.querySelector("#browse-tags-help"),
      tagList: document.querySelector("#browse-tag-list"),
      tagError: document.querySelector("#browse-tag-error"),
      viewer: document.querySelector("#browse-viewer"),
      viewerBackdrop: document.querySelector("#browse-viewer-backdrop"),
      viewerTitle: document.querySelector("#browse-viewer-title"),
      viewerClose: document.querySelector("#browse-viewer-close"),
      viewerStage: document.querySelector("#browse-viewer-stage"),
      viewerContent: document.querySelector("#browse-viewer-content"),
      viewerImage: document.querySelector("#browse-viewer-image"),
      viewerVideo: document.querySelector("#browse-viewer-video"),
      imageControls: document.querySelector("#browse-image-controls"),
      zoomOut: document.querySelector("#browse-zoom-out"),
      zoomIn: document.querySelector("#browse-zoom-in"),
      zoomValue: document.querySelector("#browse-zoom-value"),
      fit: document.querySelector("#browse-fit"),
      videoControls: document.querySelector("#browse-video-controls"),
      videoLoop: document.querySelector("#browse-video-loop"),
      videoSpeed: document.querySelector("#browse-video-speed"),
      previous: document.querySelector("#browse-viewer-prev"),
      next: document.querySelector("#browse-viewer-next"),
      viewerTagsToggle: document.querySelector("#browse-viewer-tags-toggle"),
      viewerTags: document.querySelector("#browse-viewer-tags"),
      viewerTagPills: document.querySelector("#browse-viewer-tag-pills"),
      viewerTagsStatus: document.querySelector("#browse-viewer-tags-status"),
    };
    this.#bindEvents();
    this.#syncFullscreenButtons();
    this.viewerReturnFocus = null;
  }

  async open(mediaPath = null) {
    this.elements.shell.hidden = false;
    this.elements.shell.inert = false;
    this.selectMode = false;
    this.#applySelectModeUI();
    this.#setTagsPanel(false);
    const requested = typeof mediaPath === "string" ? mediaPath.trim() : "";
    const startDirectory = requested
      ? parentDirectoryPath(requested)
      : "";
    await this.navigate(constrainDirectory(startDirectory, this.selectedDirectories()));
    if (requested) {
      const opened = await this.#openViewerByPath(requested);
      if (opened) return;
    }
    this.elements.exit.focus();
  }

  close() {
    this.loadingGeneration += 1;
    const fullscreen = this.document.fullscreenElement;
    if (fullscreen && (fullscreen === this.elements.shell || this.elements.shell.contains(fullscreen))) {
      const result = this.document.exitFullscreen?.();
      result?.catch?.(() => {});
    }
    this.closeViewer();
    this.#setTagsPanel(false);
    this.selectMode = false;
    this.#applySelectModeUI();
    this.selectedIds.clear();
    this.entries = [];
    this.elements.grid.replaceChildren();
    this.elements.shell.hidden = true;
    this.elements.shell.inert = true;
    this.onClose?.();
  }

  async navigate(path) {
    const next = constrainDirectory(path, this.selectedDirectories());
    const generation = ++this.loadingGeneration;
    this.path = next;
    this.selectedIds.clear();
    this.anchorIndex = null;
    this.page = 0;
    this.elements.state.textContent = "Loading media…";
    this.elements.grid.setAttribute("aria-busy", "true");
    this.#renderBreadcrumbs();
    this.#renderSelection();
    try {
      const payload = await this.api.directory(next, this.selectedDirectories(), { limit: 500 });
      if (generation !== this.loadingGeneration) return;
      const rawEntries = Array.isArray(payload)
        ? payload
        : payload?.entries ?? payload?.items ?? [];
      this.entries = rawEntries.map((entry) => {
        if (entry?.kind === "directory") {
          return {
            ...entry,
            path: normalizeDirectoryPath(entry.path),
            name: entry.name || normalizeDirectoryPath(entry.path).split("/").at(-1),
          };
        }
        return normalizeMediaEntry(entry);
      });
      this.#render();
    } catch (error) {
      if (generation !== this.loadingGeneration) return;
      this.entries = [];
      this.elements.grid.replaceChildren();
      this.elements.state.textContent = "Media could not be loaded.";
      this.onError?.(error);
    } finally {
      if (generation === this.loadingGeneration) {
        this.elements.grid.setAttribute("aria-busy", "false");
      }
    }
  }

  refreshTagDefinitions() {
    this.#renderTags();
    this.#renderViewerTags();
  }

  #bindEvents() {
    this.elements.exit.addEventListener("click", () => this.close());
    this.elements.up.addEventListener("click", () =>
      this.navigate(parentDirectoryPath(this.path)));
    this.elements.sort.addEventListener("change", () => {
      this.anchorIndex = null;
      this.page = 0;
      this.#render();
    });
    this.elements.typeFilter.addEventListener("change", () => {
      this.anchorIndex = null;
      this.page = 0;
      this.#render();
    });
    this.elements.tagCountFilter.addEventListener("change", () => {
      this.anchorIndex = null;
      this.page = 0;
      this.#render();
    });
    this.elements.fullscreen.addEventListener("click", () => this.#toggleFullscreen());
    this.elements.viewerFullscreen.addEventListener("click", () => this.#toggleFullscreen());
    this.document.addEventListener("fullscreenchange", () => {
      this.#syncFullscreenButtons();
      if (this.viewerEntry) this.#applyTransform();
    });
    this.elements.selectMode.addEventListener("click", () => this.#toggleSelectMode());
    this.elements.tagsToggle.addEventListener("click", () =>
      this.#setTagsPanel(!this.tagsPanelOpen));
    this.elements.tagsClose.addEventListener("click", () => this.#setTagsPanel(false));
    this.elements.selectAll.addEventListener("click", () => {
      const visible = this.#visibleMedia();
      const allSelected = visible.length > 0
        && visible.every((entry) => this.selectedIds.has(entry.path));
      this.selectedIds = allSelected
        ? new Set()
        : new Set(visible.map((entry) => entry.path));
      this.anchorIndex = null;
      this.#render();
    });
    this.elements.pagePrev?.addEventListener("click", () => {
      this.page = Math.max(0, this.page - 1);
      this.#render();
    });
    this.elements.pageNext?.addEventListener("click", () => {
      this.page += 1;
      this.#render();
    });
    this.elements.viewerClose.addEventListener("click", () => this.closeViewer());
    this.elements.previous.addEventListener("click", () => this.#stepViewer(-1));
    this.elements.next.addEventListener("click", () => this.#stepViewer(1));
    this.elements.zoomIn.addEventListener("click", () => this.#zoomBy(1.25));
    this.elements.zoomOut.addEventListener("click", () => this.#zoomBy(0.8));
    this.elements.fit.addEventListener("click", () => this.#resetTransform());
    this.elements.videoLoop.addEventListener("click", () => {
      this.videoLoop = !this.videoLoop;
      this.#syncVideoControls();
    });
    this.elements.videoSpeed.addEventListener("change", () => {
      this.videoRate = normalizePlaybackRate(this.elements.videoSpeed.value);
      if (this.viewerEntry && isVideo(this.viewerEntry)) {
        this.#rememberVideoSpeed(this.viewerEntry.path, this.videoRate);
      }
      this.#syncVideoControls();
    });
    this.elements.viewerTagsToggle.addEventListener("click", () =>
      this.#setViewerTagsOpen(!this.viewerTagsOpen));
    this.elements.viewerStage.addEventListener("wheel", (event) => {
      if (!this.viewerEntry) return;
      event.preventDefault();
      const bounds = this.elements.viewerStage.getBoundingClientRect();
      this.#setZoom(
        this.transform.zoom * (event.deltaY < 0 ? 1.15 : 0.87),
        { x: event.clientX - bounds.left - bounds.width / 2, y: event.clientY - bounds.top - bounds.height / 2 },
      );
    }, { passive: false });
    this.elements.viewerStage.addEventListener("pointerdown", (event) => this.#pointerDown(event));
    this.elements.viewerStage.addEventListener("pointermove", (event) => this.#pointerMove(event));
    this.elements.viewerStage.addEventListener("pointerup", (event) => this.#pointerUp(event));
    this.elements.viewerStage.addEventListener("pointercancel", (event) => this.#pointerUp(event));
    this.elements.viewerImage.addEventListener("load", () => this.#resetTransform());
    this.elements.viewerVideo.addEventListener("loadedmetadata", () => this.#resetTransform());
    window.addEventListener("resize", () => {
      if (this.viewerEntry) this.#applyTransform();
    });
    window.addEventListener("keydown", (event) => {
      if (this.elements.shell.hidden) return;
      if (!this.elements.viewer.hidden) {
        if (event.key === "Tab") this.#trapViewerFocus(event);
        else if (event.key === "Escape") {
          if (!this.document.fullscreenElement) this.closeViewer();
        }
        else if (event.key === "ArrowLeft") this.#stepViewer(-1);
        else if (event.key === "ArrowRight") this.#stepViewer(1);
        else if (event.key === "+" || event.key === "=") this.#zoomBy(1.25);
        else if (event.key === "-") this.#zoomBy(0.8);
        else if (event.key === "0") this.#resetTransform();
      } else if (event.key === "Escape") {
        if (this.document.fullscreenElement) return;
        if (this.tagsPanelOpen) this.#setTagsPanel(false);
        else if (this.selectMode) this.#toggleSelectMode();
        else this.close();
      }
    });
  }

  #toggleSelectMode() {
    this.selectMode = !this.selectMode;
    if (!this.selectMode) {
      this.selectedIds.clear();
      this.anchorIndex = null;
    }
    this.#applySelectModeUI();
    this.#render();
    if (this.selectMode) this.#setTagsPanel(true);
    else this.#setTagsPanel(false);
  }

  #applySelectModeUI() {
    this.elements.selectMode.setAttribute("aria-pressed", String(this.selectMode));
    this.elements.selectMode.classList.toggle("is-active", this.selectMode);
    this.elements.shell.classList.toggle("select-mode", this.selectMode);
  }

  #fullscreenSupported() {
    return typeof this.elements.shell.requestFullscreen === "function"
      && typeof this.document.exitFullscreen === "function";
  }

  #toggleFullscreen() {
    if (!this.#fullscreenSupported()) return;
    if (this.document.fullscreenElement === this.elements.shell) {
      const result = this.document.exitFullscreen();
      result?.catch?.(() => {});
      return;
    }
    const result = this.elements.shell.requestFullscreen();
    result?.catch?.(() => {});
  }

  #syncFullscreenButtons() {
    const supported = this.#fullscreenSupported();
    const active = supported && this.document.fullscreenElement === this.elements.shell;
    [this.elements.fullscreen, this.elements.viewerFullscreen].forEach((button) => {
      button.hidden = !supported;
      button.setAttribute("aria-pressed", String(active));
      button.setAttribute("aria-label", active ? "Exit fullscreen" : "Enter fullscreen");
      button.title = active ? "Exit fullscreen" : "Enter fullscreen";
      button.classList.toggle("is-active", active);
    });
  }

  #setTagsPanel(open) {
    this.tagsPanelOpen = Boolean(open);
    this.elements.tagsPanel.hidden = !this.tagsPanelOpen;
    this.elements.tagsToggle.setAttribute("aria-expanded", String(this.tagsPanelOpen));
    this.elements.tagsToggle.classList.toggle("is-active", this.tagsPanelOpen);
    if (this.tagsPanelOpen) this.#renderTags();
  }

  #visibleMedia() {
    const type = this.elements.typeFilter.value;
    const media = this.entries.filter((entry) =>
      entry.kind !== "directory"
      && (type === "all" || (type === "image" && isImage(entry)) || (type === "video" && isVideo(entry)))
      && matchesTagCountFilter(entry, this.elements.tagCountFilter.value));
    return sortMedia(media, { mode: this.elements.sort.value });
  }

  #visibleEntries() {
    const directories = this.entries
      .filter((entry) => entry.kind === "directory")
      .sort((left, right) => left.name.localeCompare(right.name, undefined, { numeric: true }));
    return [...directories, ...this.#visibleMedia()];
  }

  #render() {
    const entries = this.#visibleEntries();
    const visibleMedia = entries.filter((entry) => entry.kind !== "directory");
    const visibleIds = new Set(visibleMedia.map((entry) => entry.path));
    this.selectedIds = new Set([...this.selectedIds].filter((id) => visibleIds.has(id)));
    const pageCount = Math.max(1, Math.ceil(entries.length / this.pageSize));
    this.page = Math.min(Math.max(0, this.page), pageCount - 1);
    const pageEntries = entries.slice(this.page * this.pageSize, (this.page + 1) * this.pageSize);
    this.elements.grid.replaceChildren();
    pageEntries.forEach((entry) => {
      if (entry.kind === "directory") this.elements.grid.append(this.#directoryCard(entry));
      else this.elements.grid.append(this.#mediaCard(entry, visibleMedia));
    });
    const mediaCount = visibleMedia.length;
    const folderCount = entries.length - mediaCount;
    const pageLabel = pageCount > 1 ? ` · ${this.page + 1}/${pageCount}` : "";
    this.elements.state.textContent = entries.length
      ? `${mediaCount} item${mediaCount === 1 ? "" : "s"}${folderCount ? ` · ${folderCount} folder${folderCount === 1 ? "" : "s"}` : ""}${pageLabel}`
      : "No matching media in this folder.";
    this.elements.up.disabled = !this.path;
    if (this.elements.pagePrev) {
      this.elements.pagePrev.disabled = this.page <= 0;
      this.elements.pagePrev.setAttribute("aria-label", "Previous page");
    }
    if (this.elements.pageNext) {
      this.elements.pageNext.disabled = this.page >= pageCount - 1;
      this.elements.pageNext.setAttribute("aria-label", "Next page");
    }
    this.#renderBreadcrumbs();
    this.#renderSelection();
  }

  #directoryCard(entry) {
    const button = this.document.createElement("button");
    button.type = "button";
    button.className = "browse-tile browse-folder";
    button.innerHTML = '<span class="browse-folder-icon" aria-hidden="true">▱</span>';
    const name = this.document.createElement("strong");
    name.textContent = entry.name;
    button.append(name);
    button.addEventListener("click", () => this.navigate(entry.path));
    return button;
  }

  #mediaCard(entry, visibleMedia) {
    const card = this.document.createElement("article");
    card.className = "browse-tile browse-media";
    card.dataset.path = entry.path;
    card.classList.toggle("selected", this.selectedIds.has(entry.path));
    card.classList.toggle("is-selected", this.selectedIds.has(entry.path));

    const open = this.document.createElement("button");
    open.type = "button";
    open.className = "browse-tile-open";
    open.setAttribute("aria-label", `Open ${entry.name}`);
    const thumbnail = this.document.createElement("img");
    thumbnail.src = this.api.thumbnailUrl(entry.path);
    thumbnail.alt = "";
    thumbnail.loading = "lazy";
    const overlay = this.document.createElement("span");
    overlay.className = "browse-tile-overlay";
    const name = this.document.createElement("strong");
    name.className = "browse-tile-name";
    name.textContent = entry.name;
    name.title = entry.name;
    overlay.append(name);
    open.append(thumbnail, overlay);

    if (isVideo(entry)) {
      const type = this.document.createElement("span");
      type.className = "browse-type-badge";
      type.textContent = "VIDEO";
      open.append(type);
    } else if (isAnimatedGif(entry)) {
      const type = this.document.createElement("span");
      type.className = "browse-type-badge browse-type-badge--gif";
      type.textContent = "GIF";
      open.append(type);
    }

    const tagCount = normalizeTagIds(entry.tag_ids).length;
    if (tagCount) {
      const tagBadge = this.document.createElement("span");
      tagBadge.className = "browse-tag-count-badge";
      tagBadge.textContent = `${tagCount}`;
      tagBadge.setAttribute(
        "aria-label",
        `${tagCount} tag${tagCount === 1 ? "" : "s"} applied`,
      );
      tagBadge.title = `${tagCount} tag${tagCount === 1 ? "" : "s"} applied`;
      open.append(tagBadge);
    }

    open.addEventListener("click", (event) => {
      if (this.selectMode || event.ctrlKey || event.metaKey || event.shiftKey) {
        this.#toggleSelection(entry, visibleMedia, event);
        return;
      }
      this.openViewer(entry, open);
    });

    const select = this.document.createElement("button");
    select.type = "button";
    select.className = "browse-tile-select";
    select.setAttribute("aria-pressed", String(this.selectedIds.has(entry.path)));
    select.setAttribute("aria-label", `Select ${entry.name}`);
    select.textContent = "✓";
    select.addEventListener("click", (event) => {
      event.stopPropagation();
      this.#toggleSelection(entry, visibleMedia, { ctrlKey: true, metaKey: false, shiftKey: false });
    });

    card.append(open, select);
    return card;
  }

  #toggleSelection(entry, visibleMedia, event) {
    const index = visibleMedia.findIndex((item) => item.path === entry.path);
    const result = updateBrowseSelection(
      this.selectedIds,
      visibleMedia.map((item) => item.path),
      index,
      {
        toggle: this.selectMode ? !event.shiftKey : Boolean(event.ctrlKey || event.metaKey),
        range: Boolean(event.shiftKey),
        anchorIndex: this.anchorIndex,
      },
    );
    this.selectedIds = result.selectedIds;
    this.anchorIndex = result.anchorIndex;
    this.#render();
  }

  #renderBreadcrumbs() {
    this.elements.breadcrumbs.replaceChildren();
    const home = this.#breadcrumbButton("Media home", "");
    this.elements.breadcrumbs.append(home);
    const parts = this.path.split("/").filter(Boolean);
    let path = "";
    parts.forEach((part) => {
      path = path ? `${path}/${part}` : part;
      const separator = this.document.createElement("span");
      separator.textContent = "/";
      separator.setAttribute("aria-hidden", "true");
      this.elements.breadcrumbs.append(separator, this.#breadcrumbButton(part, path));
    });
  }

  #breadcrumbButton(label, path) {
    const button = this.document.createElement("button");
    button.type = "button";
    button.textContent = label;
    button.disabled = normalizeDirectoryPath(path) === this.path;
    button.addEventListener("click", () => this.navigate(path));
    return button;
  }

  #selectedEntries() {
    return this.entries.filter((entry) =>
      entry.kind !== "directory" && this.selectedIds.has(entry.path));
  }

  #renderSelection() {
    const selected = this.#selectedEntries();
    this.elements.selectionStatus.textContent = selected.length
      ? `${selected.length} selected`
      : "No media selected";
    const visible = this.#visibleMedia();
    const allSelected = visible.length > 0
      && visible.every((entry) => this.selectedIds.has(entry.path));
    this.elements.selectAll.textContent = allSelected ? "Clear selection" : "Select all";
    this.elements.selectAll.disabled = visible.length === 0;
    this.elements.tagsToggle.classList.toggle("has-selection", selected.length > 0);
    this.elements.tagsToggle.dataset.count = String(selected.length);
    this.#renderTags();
  }

  #renderTags() {
    if (!this.tagsPanelOpen) return;
    const selected = this.#selectedEntries();
    const definitions = normalizeTagDefinitions(this.tagDefinitions());
    this.elements.tagList.replaceChildren();
    this.elements.tagList.disabled = !selected.length || this.savingTags;
    this.elements.tagHelp.textContent = selected.length
      ? `Changes apply to ${selected.length} selected item${selected.length === 1 ? "" : "s"}.`
      : "Select one or more files to edit their tags.";
    if (!definitions.length) {
      const empty = this.document.createElement("p");
      empty.textContent = "Create a shared tag on the portal first.";
      this.elements.tagList.append(empty);
      return;
    }
    this.tagPreviewResolver.ensure(definitions.map((tag) => tag.id));
    definitions.forEach((tag) => {
      const label = this.document.createElement("label");
      label.className = "browse-tag-option";
      const input = this.document.createElement("input");
      input.type = "checkbox";
      input.value = tag.id;
      const state = tagSelectionState(selected, tag.id);
      input.checked = state.checked;
      input.indeterminate = state.indeterminate;
      input.addEventListener("change", () => this.#saveTag(tag.id, input.checked));
      const text = createTagPill(this.document, {
        tagId: tag.id,
        label: tag.name,
        className: "tag-pill--compact",
      });
      applyTagPillPreview(text, this.tagPreviewResolver.previewFor(tag.id));
      label.append(input, text);
      this.elements.tagList.append(label);
    });
  }

  #refreshTagPillPreviews(tagIds = null) {
    const relevant = tagIds ? new Set(normalizeTagIds(tagIds)) : null;
    this.elements.tagList.querySelectorAll(".tag-pill[data-tag-id]").forEach((pill) => {
      if (relevant && !relevant.has(pill.dataset.tagId)) return;
      applyTagPillPreview(pill, this.tagPreviewResolver.previewFor(pill.dataset.tagId));
    });
  }

  async #saveTag(tagId, assigned) {
    const selected = this.#selectedEntries();
    if (!selected.length || this.savingTags) return;
    const assignments = assignmentsAfterTagToggle(selected, tagId, assigned);
    this.savingTags = true;
    this.elements.tagError.hidden = true;
    this.#renderTags();
    try {
      const response = await this.api.saveMediaTagsBulk(assignments);
      const savedAssignments = Array.isArray(response?.assignments)
        ? response.assignments
        : assignments;
      const saved = new Map(savedAssignments.map((item) => [
        item.path,
        normalizeTagIds(item.tag_ids),
      ]));
      this.entries.forEach((entry) => {
        if (saved.has(entry.path)) entry.tag_ids = saved.get(entry.path);
      });
      if (this.viewerEntry && saved.has(this.viewerEntry.path)) {
        this.viewerEntry.tag_ids = saved.get(this.viewerEntry.path);
        this.#renderViewerTags();
      }
      this.tagPreviewResolver.invalidate();
      this.#render();
    } catch (error) {
      this.elements.tagError.textContent =
        error instanceof Error ? error.message : "Could not save media tags.";
      this.elements.tagError.hidden = false;
      this.onError?.(error);
    } finally {
      this.savingTags = false;
      this.#renderTags();
    }
  }

  openViewer(entry, returnFocus = null) {
    if (this.elements.viewer.hidden) {
      this.viewerReturnFocus = returnFocus ?? this.document.activeElement;
    }
    this.viewerEntry = entry;
    this.#setViewerTagsOpen(false);
    this.randomTagPending = false;
    this.randomTagGeneration += 1;
    this.elements.topbar.inert = true;
    this.elements.workspace.inert = true;
    this.elements.tagsPanel.inert = true;
    this.elements.viewer.hidden = false;
    this.elements.viewerTitle.textContent = entry.name;
    this.#setViewerBackdrop(entry);
    this.#setViewerUrl(entry.path);
    const image = isImage(entry);
    this.elements.viewerImage.hidden = !image;
    this.elements.viewerVideo.hidden = image;
    this.elements.imageControls.hidden = false;
    this.elements.videoControls.hidden = image;
    if (image) {
      this.elements.viewerVideo.pause();
      this.elements.viewerVideo.removeAttribute("src");
      this.elements.viewerVideo.load();
      this.elements.viewerImage.src = this.api.fileUrl(entry.path);
      this.elements.viewerImage.alt = entry.name;
      this.#resetTransform();
    } else {
      this.elements.viewerImage.removeAttribute("src");
      this.videoRate = this.#rememberedVideoSpeed(entry.path);
      this.elements.viewerVideo.src = this.api.fileUrl(entry.path);
      this.elements.viewerVideo.loop = this.videoLoop;
      this.elements.viewerVideo.playbackRate = this.videoRate;
      this.#syncVideoControls();
      this.#resetTransform();
      this.elements.viewerVideo.play().catch(() => {
        // Native controls remain available when a browser blocks autoplay.
      });
    }
    this.#renderViewerTags();
    this.#updateViewerNavigation();
    this.elements.viewerClose.focus();
    this.#refreshViewerTags(entry);
  }

  closeViewer() {
    if (this.elements.viewer.hidden) return;
    this.randomTagGeneration += 1;
    this.randomTagPending = false;
    this.elements.viewerVideo.pause();
    this.elements.viewerVideo.removeAttribute("src");
    this.elements.viewerVideo.load();
    this.elements.viewerImage.removeAttribute("src");
    this.elements.viewer.hidden = true;
    this.elements.viewerBackdrop.style.backgroundImage = "";
    this.#setViewerUrl("");
    this.elements.topbar.inert = false;
    this.elements.workspace.inert = false;
    this.elements.tagsPanel.inert = false;
    this.#setViewerTagsOpen(false);
    this.viewerEntry = null;
    this.pointers.clear();
    this.dragOrigin = null;
    this.pinchOrigin = null;
    this.#resetTransform();
    if (this.viewerReturnFocus?.isConnected) this.viewerReturnFocus.focus();
    this.viewerReturnFocus = null;
  }

  async #openViewerByPath(path) {
    try {
      const payload = await this.api.mediaItem(path);
      const entry = payload?.entry;
      if (!entry?.path) {
        this.#setViewerUrl("");
        this.elements.state.textContent = "That shared media could not be opened.";
        return false;
      }
      this.openViewer(normalizeMediaEntry(entry), this.elements.exit);
      return true;
    } catch {
      this.#setViewerUrl("");
      this.elements.state.textContent = "That shared media could not be opened.";
      return false;
    }
  }

  #setViewerBackdrop(entry) {
    const url = this.api.thumbnailUrl(entry.path);
    this.elements.viewerBackdrop.style.backgroundImage = `url(${JSON.stringify(url)})`;
  }

  #setViewerUrl(path) {
    const view = this.document.defaultView;
    if (!view?.history?.replaceState || !view.location) return;
    try {
      const url = new URL(view.location.href);
      if (path) url.searchParams.set("media", path);
      else url.searchParams.delete("media");
      view.history.replaceState(null, "", `${url.pathname}${url.search}${url.hash}`);
    } catch {
      // A blocked History API must not prevent media viewing.
    }
  }

  #readVideoSpeedStore() {
    if (!this.storage || typeof this.storage.getItem !== "function") return {};
    try {
      const raw = this.storage.getItem(VIDEO_SPEEDS_STORAGE_KEY);
      return raw ? normalizeVideoSpeedStore(JSON.parse(raw)) : {};
    } catch {
      return {};
    }
  }

  #videoSpeedsForLibrary() {
    const libraryId = String(this.libraryId?.() ?? "");
    return this.videoSpeedStore?.[libraryId] ?? {};
  }

  #rememberedVideoSpeed(path) {
    return videoSpeedFor(this.#videoSpeedsForLibrary(), path);
  }

  #rememberVideoSpeed(path, rate) {
    const libraryId = String(this.libraryId?.() ?? "");
    const speeds = withVideoSpeed(this.#videoSpeedsForLibrary(), path, rate);
    this.videoSpeedStore = { ...this.videoSpeedStore, [libraryId]: speeds };
    try {
      this.storage?.setItem(VIDEO_SPEEDS_STORAGE_KEY, JSON.stringify(this.videoSpeedStore));
    } catch {
      // Speed memory is a convenience; viewing must continue without storage.
    }
  }

  #refreshViewerTags(entry) {
    const path = entry.path;
    this.api.mediaTags(path).then((response) => {
      if (this.elements.viewer.hidden || this.viewerEntry?.path !== path) return;
      const tagIds = normalizeTagIds(response?.tag_ids);
      this.viewerEntry.tag_ids = tagIds;
      const listed = this.entries.find((item) => item.path === path);
      if (listed) listed.tag_ids = tagIds;
      this.#renderViewerTags();
    }).catch(() => {
      // The directory listing already provides a usable tag snapshot.
    });
  }

  #renderViewerTags() {
    if (!this.viewerEntry) {
      this.elements.viewerTagPills.replaceChildren();
      this.elements.viewerTagsStatus.textContent = "";
      return;
    }
    const tags = taggedDefinitions(this.viewerEntry, this.tagDefinitions());
    this.elements.viewerTagPills.replaceChildren();
    this.elements.viewerTagsStatus.textContent = "";
    if (!tags.length) {
      const empty = this.document.createElement("p");
      empty.className = "browse-viewer-tags-empty";
      empty.textContent = "No tags applied to this item.";
      this.elements.viewerTagPills.append(empty);
      return;
    }
    tags.forEach((tag) => {
      const pill = createTagPill(this.document, {
        tagId: tag.id,
        label: tag.name,
        className: "tag-pill--compact browse-viewer-tag-pill",
      });
      pill.setAttribute("role", "button");
      pill.tabIndex = 0;
      const open = () => this.#openRandomTaggedMedia(tag.id);
      pill.addEventListener("click", open);
      pill.addEventListener("keydown", (event) => {
        if (event.key === "Enter" || event.key === " ") {
          event.preventDefault();
          open();
        }
      });
      this.elements.viewerTagPills.append(pill);
    });
  }

  #setViewerTagsOpen(open) {
    this.viewerTagsOpen = Boolean(open) && !this.elements.viewer.hidden;
    this.elements.viewerTags.hidden = !this.viewerTagsOpen;
    this.elements.viewerTagsToggle.setAttribute("aria-expanded", String(this.viewerTagsOpen));
    this.elements.viewerTagsToggle.classList.toggle("is-open", this.viewerTagsOpen);
    this.elements.viewerTagsToggle.setAttribute(
      "aria-label",
      this.viewerTagsOpen ? "Hide tags for this media" : "Show tags for this media",
    );
  }

  async #openRandomTaggedMedia(tagId) {
    if (!this.viewerEntry || this.randomTagPending) return;
    const exclude = this.viewerEntry.path;
    const generation = ++this.randomTagGeneration;
    this.randomTagPending = true;
    this.elements.viewerTagsStatus.textContent = "Finding another item…";
    this.#setViewerTagPillsDisabled(true);
    try {
      const payload = await this.api.randomMediaByTag(tagId, { exclude });
      if (generation !== this.randomTagGeneration || this.elements.viewer.hidden) return;
      const entry = payload?.entry;
      if (!entry) {
        this.elements.viewerTagsStatus.textContent = "No other media has this tag.";
        return;
      }
      this.openViewer(normalizeMediaEntry(entry), this.elements.viewerTagsToggle);
      this.#setViewerTagsOpen(true);
    } catch (error) {
      if (generation !== this.randomTagGeneration) return;
      this.elements.viewerTagsStatus.textContent =
        error instanceof Error ? error.message : "Could not find another item.";
    } finally {
      if (generation === this.randomTagGeneration) {
        this.randomTagPending = false;
        this.#setViewerTagPillsDisabled(false);
      }
    }
  }

  #setViewerTagPillsDisabled(disabled) {
    this.elements.viewerTagPills.querySelectorAll("[role='button']").forEach((pill) => {
      pill.setAttribute("aria-disabled", String(disabled));
      pill.classList.toggle("is-disabled", disabled);
    });
  }

  #trapViewerFocus(event) {
    const focusable = [...this.elements.viewer.querySelectorAll(
      "button:not(:disabled), select:not(:disabled), video[controls], [role='button'][tabindex='0']",
    )].filter((element) => !element.closest("[hidden]"));
    if (!focusable.length) return;
    const current = focusable.indexOf(this.document.activeElement);
    const next = event.shiftKey
      ? (current <= 0 ? focusable.length - 1 : current - 1)
      : (current < 0 || current === focusable.length - 1 ? 0 : current + 1);
    event.preventDefault();
    focusable[next].focus();
  }

  #stepViewer(direction) {
    const media = this.#visibleMedia();
    if (!this.viewerEntry || !media.length) return;
    const current = media.findIndex((entry) => entry.path === this.viewerEntry.path);
    const next = Math.min(media.length - 1, Math.max(0, current + direction));
    if (next !== current && current >= 0) {
      const tagsOpen = this.viewerTagsOpen;
      this.openViewer(media[next]);
      this.#setViewerTagsOpen(tagsOpen);
    }
  }

  #updateViewerNavigation() {
    const media = this.#visibleMedia();
    const index = media.findIndex((entry) => entry.path === this.viewerEntry?.path);
    this.elements.previous.disabled = index <= 0;
    this.elements.next.disabled = index < 0 || index >= media.length - 1;
  }

  #syncVideoControls() {
    this.elements.videoLoop.textContent = this.videoLoop ? "Loop on" : "Loop off";
    this.elements.videoLoop.setAttribute("aria-pressed", String(this.videoLoop));
    this.elements.videoLoop.classList.toggle("is-active", this.videoLoop);
    this.elements.videoSpeed.value = String(this.videoRate);
    if (this.viewerEntry && isVideo(this.viewerEntry)) {
      this.elements.viewerVideo.loop = this.videoLoop;
      this.elements.viewerVideo.playbackRate = this.videoRate;
    }
  }

  #activeMediaElement() {
    if (!this.viewerEntry) return null;
    return isVideo(this.viewerEntry) ? this.elements.viewerVideo : this.elements.viewerImage;
  }

  #resetTransform() {
    this.transform = { zoom: 1, x: 0, y: 0 };
    this.#applyTransform();
  }

  #zoomBy(factor) {
    if (!this.viewerEntry) return;
    this.#setZoom(this.transform.zoom * factor);
  }

  #setZoom(zoom, point = { x: 0, y: 0 }) {
    this.transform = zoomBrowseTransform(this.transform, zoom, point);
    this.#applyTransform();
  }

  #transformMetrics() {
    const bounds = this.elements.viewerStage.getBoundingClientRect();
    const media = this.#activeMediaElement();
    return {
      stageWidth: bounds.width,
      stageHeight: bounds.height,
      naturalWidth: media?.naturalWidth || media?.videoWidth || 0,
      naturalHeight: media?.naturalHeight || media?.videoHeight || 0,
    };
  }

  #applyTransform() {
    this.transform = clampBrowseTransform(this.transform, this.#transformMetrics());
    this.elements.viewerContent.style.transform =
      `translate(${this.transform.x}px, ${this.transform.y}px) scale(${this.transform.zoom})`;
    this.elements.zoomValue.value = `${Math.round(this.transform.zoom * 100)}%`;
    this.elements.zoomOut.disabled = this.transform.zoom <= 1;
    this.elements.zoomIn.disabled = this.transform.zoom >= 8;
    this.elements.viewerStage.classList.toggle("can-pan", this.transform.zoom > 1);
  }

  #pointerDown(event) {
    if (!this.viewerEntry) return;
    this.pointers.set(event.pointerId, { x: event.clientX, y: event.clientY });
    const videoAtFit = isVideo(this.viewerEntry) && this.transform.zoom <= 1;
    if (videoAtFit && this.pointers.size === 1) {
      this.dragOrigin = null;
      return;
    }
    try {
      this.elements.viewerStage.setPointerCapture(event.pointerId);
    } catch {
      // Pointer capture is best-effort for synthetic pointers.
    }
    if (this.pointers.size === 1) {
      this.dragOrigin = {
        pointer: { x: event.clientX, y: event.clientY },
        transform: { ...this.transform },
      };
    } else if (this.pointers.size === 2) {
      const [first, second] = [...this.pointers.values()];
      this.pinchOrigin = {
        distance: Math.hypot(second.x - first.x, second.y - first.y),
        midpoint: { x: (first.x + second.x) / 2, y: (first.y + second.y) / 2 },
        transform: { ...this.transform },
      };
      this.dragOrigin = null;
    }
  }

  #pointerMove(event) {
    if (!this.pointers.has(event.pointerId)) return;
    this.pointers.set(event.pointerId, { x: event.clientX, y: event.clientY });
    if (this.pointers.size === 2 && this.pinchOrigin) {
      event.preventDefault();
      const [first, second] = [...this.pointers.values()];
      const distance = Math.hypot(second.x - first.x, second.y - first.y);
      const midpoint = { x: (first.x + second.x) / 2, y: (first.y + second.y) / 2 };
      const stage = this.elements.viewerStage.getBoundingClientRect();
      const point = {
        x: midpoint.x - stage.left - stage.width / 2,
        y: midpoint.y - stage.top - stage.height / 2,
      };
      this.transform = zoomBrowseTransform(
        this.pinchOrigin.transform,
        this.pinchOrigin.transform.zoom * (distance / Math.max(1, this.pinchOrigin.distance)),
        point,
      );
      this.transform.x += midpoint.x - this.pinchOrigin.midpoint.x;
      this.transform.y += midpoint.y - this.pinchOrigin.midpoint.y;
      this.#applyTransform();
    } else if (this.pointers.size === 1 && this.dragOrigin) {
      event.preventDefault();
      this.transform = {
        ...this.dragOrigin.transform,
        x: this.dragOrigin.transform.x + event.clientX - this.dragOrigin.pointer.x,
        y: this.dragOrigin.transform.y + event.clientY - this.dragOrigin.pointer.y,
      };
      this.#applyTransform();
    }
  }

  #pointerUp(event) {
    this.pointers.delete(event.pointerId);
    this.pinchOrigin = null;
    if (this.pointers.size === 1) {
      const [remaining] = [...this.pointers.values()];
      this.dragOrigin = {
        pointer: { ...remaining },
        transform: { ...this.transform },
      };
    } else {
      this.dragOrigin = null;
    }
  }
}
