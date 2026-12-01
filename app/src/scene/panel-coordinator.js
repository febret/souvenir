import * as THREE from "three";

import {
  PanelStore,
  applyPanelGesture,
  buildClonePanelPayload,
  createPersistentRandomSeed,
  createSlideshowState,
  cycleRepeatMode,
  isImage,
  interactionMode,
  makePanelId,
  matchesTagFilter,
  mediaId,
  nextMedia,
  normalizeMediaEntry,
  normalizeRepeatMode,
  normalizeTagDefinitions,
  normalizeTagIds,
  panelColor,
  playbackPolicy,
  previousMedia,
  randomMedia,
  selectShuffleMedia,
  shouldReplayAdvance,
  slideshowTransition,
  sortMedia,
  VIDEO_SEEK_STEP_SECONDS,
} from "../core/index.js";
import { loadLayout, saveLayout } from "./layout-storage.js";
import { MediaBrowserView } from "./media-browser-view.js";
import { PanelView } from "./panel-view.js";

const DEFAULT_PANEL_POSITION = { x: 0, y: 1.35, z: -1.45 };
const LIBRARY_CATALOG_TTL_MS = 15000;

function layoutRuntime(value = {}) {
  const shuffleItem = value.shuffleItem ? normalizeMediaEntry(value.shuffleItem) : null;
  return {
    playlist: Array.isArray(value.playlist) ? value.playlist.map(normalizeMediaEntry) : [],
    tagPlaylist: Array.isArray(value.tagPlaylist) ? value.tagPlaylist.map(normalizeMediaEntry) : null,
    slideshow: createSlideshowState(value.slideshow ?? {}),
    shuffleItem: shuffleItem?.path ? shuffleItem : null,
  };
}

function normalizedTagDefinitions(payload) {
  const values = Array.isArray(payload) ? payload : payload?.tags ?? payload?.definitions ?? [];
  return normalizeTagDefinitions(values);
}

// Owns panel state, views, media runtime, browsing, tags, gestures, and layout persistence.
export class PanelCoordinator {
  constructor({
    api,
    settings,
    storage,
    libraryId,
    scene,
    camera,
    maskWorkflow,
    splatWorkflow = null,
    getEnvironmentMode,
    setEnvironmentMode,
    isZenMode,
    updateControls,
    onPanelsChanged,
    onCompositionChanged,
    onError,
  }) {
    this.api = api;
    this.getSettings = settings;
    this.storage = storage;
    this.libraryId = libraryId;
    this.scene = scene;
    this.camera = camera;
    this.maskWorkflow = maskWorkflow;
    this.splatWorkflow = splatWorkflow;
    this.getEnvironmentMode = getEnvironmentMode;
    this.isZenMode = isZenMode;
    this.updateControls = updateControls;
    this.onPanelsChanged = onPanelsChanged;
    this.onCompositionChanged = onCompositionChanged;
    this.onError = onError;
    this.panelViews = new Map();
    this.panelState = { panels: [], focusedId: null };
    this.panelTagFilterSignatures = new Map();
    this.runtime = new Map();
    this.tagDefinitions = [];
    this.playlistGenerations = new Map();
    this.tagSlideshowGenerations = new Map();
    this.loadedMedia = new Map();
    this.mediaGenerations = new Map();
    this.mediaTagLookup = new Map();
    this.pendingTagSaves = new Set();
    this.browser = null;
    this.saveTimer = null;
    this.overlayScene = null;
    this.libraryCatalog = null;
    this.libraryCatalogAt = 0;
    this.pendingAutoplay = new Map();
    this.shufflePending = false;

    let saved = {
      panels: [],
      focusedId: null,
      runtime: {},
      environmentMode: getEnvironmentMode(),
      libraryId,
    };
    try {
      saved = loadLayout(storage, libraryId);
    } catch (error) {
      onError?.(error);
      storage.removeItem("souvenir.layout.v1");
    }
    this.store = new PanelStore({
      panels: saved.panels,
      focusedId: saved.focusedId,
    });
    for (const [panelId, value] of Object.entries(saved.runtime)) {
      this.runtime.set(panelId, layoutRuntime(value));
    }
    setEnvironmentMode(saved.environmentMode, { persist: false });
    if (this.store.getState().panels.length === 0) {
      this.store.add({ transform: { position: DEFAULT_PANEL_POSITION } });
    }
    this.panelState = this.store.getState();
    this.unsubscribe = this.store.subscribe((state, change) => this.reconcile(state, change));
    this.reconcile(this.panelState, {
      type: "structure",
      panelIds: this.panelState.panels.map((panel) => panel.id),
      focusChanged: true,
    });
  }

  getPanel(panelId) {
    return this.panelState.panels.find((panel) => panel.id === panelId) ?? null;
  }

  runtimeFor(panelId) {
    if (!this.runtime.has(panelId)) this.runtime.set(panelId, layoutRuntime());
    return this.runtime.get(panelId);
  }

  getMediaTagLookup() {
    const lookup = new Map(this.mediaTagLookup);
    for (const runtime of this.runtime.values()) {
      this.rememberMediaTags(runtime.playlist);
      if (runtime.shuffleItem) this.rememberMediaTags(runtime.shuffleItem);
    }
    for (const panel of this.panelState.panels) {
      const runtime = this.runtimeFor(panel.id);
      const selected = [...runtime.playlist, ...(runtime.shuffleItem ? [runtime.shuffleItem] : [])].find(
        (item) => mediaId(item) === panel.media.selectedId,
      );
      if (selected) this.rememberMediaTags(selected);
    }
    for (const [path, tagIds] of this.mediaTagLookup) lookup.set(path, tagIds);
    return lookup;
  }

  /**
   * Reconciles only structurally or explicitly changed panels, preserving
   * expensive Three.js resources for unrelated store updates.
   */
  reconcile(state, change = null) {
    this.panelState = state;
    const structural = !change || change.type === "structure" || change.type === "reset";
    const changedPanelIds = structural
      ? new Set(state.panels.map((panel) => panel.id))
      : new Set(change.panelIds ?? []);
    const panelIds = new Set(state.panels.map((panel) => panel.id));
    const panelEntries = state.panels.map((panel, index) => ({
      id: panel.id,
      number: index + 1,
      color: panelColor(index),
    }));
    if (structural) {
      for (const [panelId, view] of this.panelViews) {
        if (!panelIds.has(panelId)) {
          view.dispose();
          this.scene.remove(view);
          this.panelViews.delete(panelId);
          this.runtime.delete(panelId);
          this.loadedMedia.delete(panelId);
          this.mediaGenerations.delete(panelId);
          this.maskWorkflow.panelRemoved(panelId);
          this.playlistGenerations.delete(panelId);
          this.tagSlideshowGenerations.delete(panelId);
          this.panelTagFilterSignatures.delete(panelId);
          this.pendingTagSaves.delete(panelId);
        }
      }
    }

    for (const [index, panel] of state.panels.entries()) {
      if (!changedPanelIds.has(panel.id)) continue;
      const runtime = this.runtimeFor(panel.id);
      const tagFilterSignature = panel.tagFilter.join("\u0000");
      const tagFilterChanged = this.panelTagFilterSignatures.get(panel.id) !== tagFilterSignature;
      if (tagFilterChanged) {
        this.panelTagFilterSignatures.set(panel.id, tagFilterSignature);
        runtime.playlist = runtime.playlist.filter((item) => matchesTagFilter(item, panel.tagFilter));
      }
      let view = this.panelViews.get(panel.id);
      if (!view) {
        view = new PanelView(panel, {
          onAction: (panelId, action) => this.handleAction(panelId, action),
          onVideoEnded: (panelId) => this.videoEnded(panelId),
          onMaskDraw: (panelId, phase, uv) => this.maskWorkflow.draw(panelId, phase, uv),
          onMaskSetting: (panelId, setting, value) => {
            this.maskWorkflow.setEditorSetting(panelId, setting, value);
          },
          onAdmSetting: (panelId, setting, value) => {
            this.maskWorkflow.setAdmSetting(panelId, setting, value);
          },
          onError: (error) => this.onError?.(error),
        });
        this.panelViews.set(panel.id, view);
        this.scene.add(view);
        if (this.overlayScene) view.setOverlayScene(this.overlayScene, this.overlayDomHost);
      }
      view.applyState({
        ...panel,
        number: index + 1,
        color: panelColor(index),
        focused: state.focusedId === panel.id,
        slideshow: { playing: runtime.slideshow.active },
      });
      view.setTagDefinitions(this.tagDefinitions);
      const selected = [
        ...runtime.playlist,
        ...(runtime.tagPlaylist ?? []),
        ...(runtime.shuffleItem ? [runtime.shuffleItem] : []),
      ].find((item) => mediaId(item) === panel.media.selectedId);
      if (selected) this.rememberMediaTags(selected);
      view.setMediaTagSelection(selected?.tag_ids ?? []);
      view.setSlideshowTags({
        definitions: this.slideshowTagDefinitions(selected, panel.slideshowTagIds),
        selectedTagIds: panel.slideshowTagIds,
        visible: runtime.slideshow.active && panel.slideshowMode === "tag"
          && state.focusedId === panel.id,
      });
      if (runtime.slideshow.active && panel.slideshowMode === "tag"
        && panel.slideshowTagIds.length && !Array.isArray(runtime.tagPlaylist)) {
        this.refreshTagSlideshowPlaylist(panel).catch((error) => {
          this.onError?.(new Error(`Could not restore tag slideshow media: ${error.message}`));
        });
      }
      if (tagFilterChanged && this.browser?.panelId === panel.id) {
        this.browser.setTagFilter(panel.tagFilter);
      }
      if (
        panel.media.selectedId
        && !this.isMediaLoaded(panel.id, panel.media.selectedId)
      ) {
        if (selected) {
          this.showMedia(panel.id, selected);
        } else {
          this.restorePlaylist(panel).catch((error) => this.onError?.(error));
        }
      }
    }
    if (structural || change?.focusChanged) {
      for (const [panelId, view] of this.panelViews) {
        if (panelId !== state.focusedId) view.closeOptions?.();
      }
      this.onPanelsChanged?.(panelEntries, state.focusedId);
    }
    this.scheduleSave();
    this.onCompositionChanged?.();
  }

  async restorePlaylist(panel) {
    if (!panel.media.directory) return;
    const payload = await this.api.directory(
      panel.media.directory,
      this.getSettings().mediaDirectories,
    );
    const entries = (payload.entries ?? payload.items ?? payload ?? [])
      .filter((entry) => entry.kind !== "directory")
      .map(normalizeMediaEntry)
      .filter((entry) => matchesTagFilter(entry, panel.tagFilter));
    const runtime = this.runtimeFor(panel.id);
    runtime.playlist = this.sort(entries, panel.media.sort);
    this.rememberMediaTags(entries);
    this.maskWorkflow.rememberAdm(entries);
    const selected = runtime.playlist.find((item) => mediaId(item) === panel.media.selectedId);
    if (selected) {
      this.panelViews.get(panel.id)?.setMediaTagSelection(selected.tag_ids);
      await this.showMedia(panel.id, selected);
    } else {
      this.store.setMedia(panel.id, null);
      this.onError?.(new Error("A saved media file is no longer available and was cleared."));
    }
  }

  sort(entries, mode) {
    const seed = createPersistentRandomSeed({ storage: this.storage });
    return sortMedia(entries.map(normalizeMediaEntry), { mode, seed });
  }

  async showMedia(panelId, item) {
    const view = this.panelViews.get(panelId);
    if (!view) return;
    const generation = this.beginMediaRequest(panelId, item);
    this.rememberMediaTags(item);
    const runtime = this.runtimeFor(panelId);
    runtime.slideshow = slideshowTransition(
      runtime.slideshow,
      { type: "set-current", mediaId: mediaId(item), now: performance.now() },
    ).state;
    const forceAutoplay = this.pendingAutoplay.get(panelId) === mediaId(item);
    this.pendingAutoplay.delete(panelId);
    const policy = playbackPolicy(item, {
      autoplayVideos: this.getSettings().autoplayVideos || forceAutoplay,
      slideshowActive: runtime.slideshow.active,
    });
    const result = await view.showMedia(
      item,
      item.url ?? item.file_url ?? this.api.fileUrl(item.path),
      policy,
    );
    if (!this.isCurrentMediaRequest(panelId, item.path, generation)) return;
    const panel = this.getPanel(panelId);
    if (!result && panel?.media.selectedId === mediaId(item)) {
      this.loadedMedia.delete(panelId);
    }
    if (result) {
      const current = this.getPanel(panelId);
      const width = result.naturalWidth ?? result.width;
      const height = result.naturalHeight ?? result.height;
      if (current && !current.mediaPoses[mediaId(item)]
        && Number.isFinite(width) && width > 0
        && Number.isFinite(height) && height > 0) {
        this.store.setDimensions(panelId, {
          width: current.dimensions.width,
          height: current.dimensions.width * height / width,
        });
      }
      this.maskWorkflow.loadPanelEffects(panelId, item, generation);
      this.splatWorkflow?.loadPanelSplat(panelId, item, generation).catch((error) => {
        if (this.isCurrentMediaRequest(panelId, item.path, generation)) {
          this.onError?.(new Error(`Could not load splat: ${error.message}`));
        }
      });
    }
    this.scheduleSave();
  }

  rememberMediaTags(media) {
    for (const item of Array.isArray(media) ? media : [media]) {
      const path = String(item?.path ?? item?.id ?? "").trim();
      if (path) this.mediaTagLookup.set(path, normalizeTagIds(item?.tag_ids));
    }
  }

  isMediaLoaded(panelId, path) {
    return this.loadedMedia.get(panelId) === path;
  }

  beginMediaRequest(panelId, item) {
    const generation = (this.mediaGenerations.get(panelId) ?? 0) + 1;
    this.mediaGenerations.set(panelId, generation);
    this.loadedMedia.set(panelId, mediaId(item));
    this.maskWorkflow.prepareMedia(panelId, item);
    return generation;
  }

  getMediaGeneration(panelId) {
    return this.mediaGenerations.get(panelId) ?? 0;
  }

  isCurrentMediaRequest(panelId, path, generation) {
    return this.mediaGenerations.get(panelId) === generation
      && this.getPanel(panelId)?.media.selectedId === path
      && this.panelViews.has(panelId);
  }

  handleAction(panelId, action) {
    const panel = this.getPanel(panelId);
    if (!panel) return;
    this.store.focus(panelId);
    if (action === "browse") {
      this.openBrowser(panel);
    } else if (action === "toggle-options") {
      const open = this.panelViews.get(panel.id)?.toggleOptions();
      if (open === false) this.maskWorkflow.flushAdmSettingsForPanel(panel.id);
    } else if (action === "toggle-tag-list") {
      this.panelViews.get(panel.id)?.toggleTagList();
    } else if (action.startsWith("toggle-media-tag:")) {
      if (this.pendingTagSaves.has(panelId)) return;
      const tagId = action.slice("toggle-media-tag:".length);
      const currentIds = this.mediaTagLookup.get(panel.media.selectedId) ?? [];
      const nextIds = panel.media.selectedId
        ? currentIds.includes(tagId)
          ? currentIds.filter((id) => id !== tagId)
          : [...currentIds, tagId]
        : [];
      this.pendingTagSaves.add(panelId);
      this.saveMediaTags(panelId, nextIds)
        .catch((error) => {
          this.onError?.(new Error(`Could not save media tags: ${error.message}`));
        })
        .finally(() => this.pendingTagSaves.delete(panelId));
    } else if (action.startsWith("set-save-mode:")) {
      this.store.setSaveMode(panelId, action.slice("set-save-mode:".length));
    } else if (action.startsWith("set-slideshow-mode:")) {
      this.store.setSlideshowMode(panelId, action.slice("set-slideshow-mode:".length));
    } else if (action === "toggle-slideshow-shuffle") {
      this.store.setSlideshowShuffle(panelId, !panel.slideshowShuffle);
    } else if (action === "cycle-slideshow-repeat") {
      this.store.setSlideshowRepeat(panelId, cycleRepeatMode(panel.slideshowRepeat));
    } else if (action.startsWith("toggle-slideshow-tag:")) {
      const tagId = action.slice("toggle-slideshow-tag:".length);
      const selected = panel.slideshowTagIds.includes(tagId)
        ? panel.slideshowTagIds.filter((id) => id !== tagId)
        : [...panel.slideshowTagIds, tagId];
      this.store.setSlideshowTagIds(panelId, selected);
      this.refreshTagSlideshowPlaylist(this.getPanel(panelId)).catch((error) => {
        this.onError?.(new Error(`Could not refresh tag slideshow media: ${error.message}`));
      });
    } else if (action === "clear-slideshow-tags") {
      this.store.setSlideshowTagIds(panelId, []);
    } else if (action === "toggle-lock") {
      this.store.setLocked(panelId, !panel.locked);
    } else if (action === "toggle-minimize") {
      if (panel.minimized) this.store.restore(panelId);
      else this.store.minimize(panelId);
    } else if (action === "clone-panel") {
      this.clonePanel(panelId);
    } else if (action === "toggle-slideshow") {
      this.toggleSlideshow(panel);
    } else if (action === "toggle-video-playback") {
      this.panelViews.get(panel.id)?.toggleVideoPlayback();
    } else if (action === "seek-video-forward") {
      this.panelViews.get(panel.id)?.seekVideo(VIDEO_SEEK_STEP_SECONDS);
    } else if (action === "seek-video-backward") {
      this.panelViews.get(panel.id)?.seekVideo(-VIDEO_SEEK_STEP_SECONDS);
    } else if (action === "toggle-mask") {
      this.maskWorkflow.toggleMask(panel);
    } else if (action === "toggle-3d-mode") {
      this.splatWorkflow?.disablePanel(panel.id);
      this.maskWorkflow.toggleAdm(panel).catch((error) => {
        this.onError?.(new Error(`Could not toggle 3D mode: ${error.message}`));
      });
    } else if (action === "toggle-splat-mode") {
      this.splatWorkflow?.toggleSplat(panel).catch((error) => {
        this.onError?.(new Error(`Could not toggle splat mode: ${error.message}`));
      });
    } else if (action === "splat-generate-confirm") {
      this.splatWorkflow?.confirmSplatGeneration(panel).catch((error) => {
        this.onError?.(new Error(`Could not start splat generation: ${error.message}`));
      });
    } else if (action === "splat-generate-cancel") {
      this.splatWorkflow?.cancelSplatPrompt(panel);
    } else if (action === "delete-splat") {
      this.splatWorkflow?.deleteSplat(panel).catch((error) => {
        this.onError?.(new Error(`Could not delete splat data: ${error.message}`));
      });
    } else if (action === "toggle-soft-depth") {
      const next = !this.panelViews.get(panel.id)?.softDepthEnabled;
      this.maskWorkflow.setAdmSetting(panel.id, "softDepthEnabled", next);
    } else if (action === "toggle-fade-depth") {
      const next = !this.panelViews.get(panel.id)?.fadeDepthEnabled;
      this.maskWorkflow.setAdmSetting(panel.id, "fadeDepthEnabled", next);
    } else if (action === "toggle-focus-blur") {
      const next = !this.panelViews.get(panel.id)?.focusBlurEnabled;
      this.maskWorkflow.setAdmSetting(panel.id, "focusBlurEnabled", next);
    } else if (action === "toggle-light-fx") {
      const next = !this.panelViews.get(panel.id)?.lightFxEnabled;
      this.maskWorkflow.setAdmSetting(panel.id, "lightFxEnabled", next);
    } else if (action.startsWith("set-light-direction:")) {
      this.maskWorkflow.setAdmSetting(panel.id, "lightDirection", action.slice("set-light-direction:".length));
    } else if (action.startsWith("set-light-color:")) {
      this.maskWorkflow.setAdmSetting(panel.id, "lightColor", action.slice("set-light-color:".length));
    } else if (action.startsWith("set-ambient-color:")) {
      this.maskWorkflow.setAdmSetting(panel.id, "ambientColor", action.slice("set-ambient-color:".length));
    } else if (action.startsWith("set-ambient-intensity:")) {
      this.maskWorkflow.setAdmSetting(panel.id, "ambientIntensity", Number(action.slice("set-ambient-intensity:".length)));
    } else if (action === "edit-erase-mask") {
      this.maskWorkflow.beginEditor(panel);
    } else if (action === "adm-generate-confirm") {
      this.maskWorkflow.confirmAdmGeneration(panel).catch((error) => {
        this.onError?.(new Error(`Could not start ADM generation: ${error.message}`));
      });
    } else if (action === "adm-generate-cancel") {
      this.maskWorkflow.cancelAdmGeneration(panel);
    } else if (action === "delete-depth-mask") {
      this.maskWorkflow.deleteDepth(panel).catch((error) => {
        this.onError?.(new Error(`Could not delete depth data: ${error.message}`));
      });
    } else if (action.startsWith("mask-")) {
      this.maskWorkflow.editorAction(panel, action);
    } else if (action === "previous" || action === "next") {
      this.navigate(panel, action);
    }
  }

  isTagSavePending(panelId) {
    return this.pendingTagSaves.has(panelId);
  }

  async openBrowser(panel) {
    this.browser?.dispose();
    if (this.browser) this.scene.remove(this.browser);
    const settings = this.getSettings();
    const browser = new MediaBrowserView({
      api: this.api,
      selectedDirectories: settings.mediaDirectories,
      sortEntries: (entries, mode) => this.sort(entries, mode),
      onSelect: (entry, context) => this.selectMedia(panel.id, entry, context),
      onError: (error) => this.onError?.(error),
      tagDefinitions: this.tagDefinitions,
      tagFilter: panel.tagFilter,
      onTagFilterChange: (tagIds) => this.setPanelTagFilter(panel.id, tagIds),
      onOpenTagFilter: () => this.refreshTagDefinitions(),
    });
    browser.panelId = panel.id;
    this.browser = browser;
    browser.visible = false;
    this.scene.add(browser);
    browser.viewMode = panel.media.view === "grid" ? "large" : panel.media.view;
    browser.sortMode = panel.media.sort;
    const startPath = panel.media.directory ?? settings.mediaDirectories.at(0) ?? "";
    try {
      const definitions = await this.refreshTagDefinitions();
      if (this.browser !== browser) return;
      browser.setTagDefinitions(definitions);
      browser.setTagFilter(this.getPanel(panel.id)?.tagFilter ?? []);
      await browser.open(startPath);
      if (this.browser !== browser) return;
      this.updateControls?.();
      const forward = new THREE.Vector3();
      this.camera.getWorldDirection(forward);
      browser.position.copy(this.camera.position).add(forward.multiplyScalar(1.15));
      browser.quaternion.copy(this.camera.quaternion);
      browser.visible = true;
    } catch (error) {
      this.onError?.(new Error(`Could not open media browser: ${error.message}`));
    }
  }

  selectMedia(panelId, entry, context) {
    const media = normalizeMediaEntry(entry);
    const runtime = this.runtimeFor(panelId);
    runtime.playlist = context.entries.map(normalizeMediaEntry);
    runtime.shuffleItem = null;
    this.pendingAutoplay.delete(panelId);
    this.rememberMediaTags(runtime.playlist);
    this.maskWorkflow.rememberAdm(runtime.playlist);
    this.rememberMediaTags(media);
    this.maskWorkflow.rememberAdm(media);
    this.store.setMediaContext(panelId, {
      directory: context.directory,
      sort: context.sortMode,
      view: context.viewMode === "large" ? "grid" : context.viewMode,
      selectedId: mediaId(media),
    });
    this.browser.visible = false;
  }

  navigate(panel, direction) {
    const runtime = this.runtimeFor(panel.id);
    const item = direction === "next"
      ? nextMedia(runtime.playlist, panel.media.selectedId)
      : previousMedia(runtime.playlist, panel.media.selectedId);
    if (item) {
      runtime.shuffleItem = null;
      this.pendingAutoplay.delete(panel.id);
      this.store.setMedia(panel.id, mediaId(item));
    }
  }

  /**
   * Replaces the media shown by every open, non-minimized panel with a random
   * item that carries at least that panel's current tags. Candidates come from
   * every Portal-enabled folder, each panel is matched independently, and the
   * result never assigns the same media to two panels or hands a panel its own
   * current item. Videos are force-started so a shuffled panel does not sit on
   * a paused frame. The panel's folder playlist is left intact, so the shuffled
   * item is tracked separately as its runtime `shuffleItem`.
   */
  async shufflePanels() {
    if (this.shufflePending) return null;
    this.shufflePending = true;
    try {
      const catalog = await this.collectLibraryCatalog();
      const openPanels = this.panelState.panels.filter(
        (panel) => !panel.minimized && panel.media.selectedId,
      );
      if (!openPanels.length || !catalog.length) return null;
      const lookup = this.getMediaTagLookup();
      const targets = openPanels.map((panel) => {
        const runtime = this.runtimeFor(panel.id);
        const known = [
          ...runtime.playlist,
          ...(runtime.tagPlaylist ?? []),
          ...(runtime.shuffleItem ? [runtime.shuffleItem] : []),
        ].find((item) => mediaId(item) === panel.media.selectedId);
        const inCatalog = catalog.find((item) => mediaId(item) === panel.media.selectedId);
        const tagIds = inCatalog?.tag_ids
          ?? known?.tag_ids
          ?? lookup.get(panel.media.selectedId)
          ?? [];
        return { id: panel.id, currentId: panel.media.selectedId, tagIds };
      });
      const assignments = selectShuffleMedia({
        panels: targets,
        catalog,
        reservedIds: this.panelState.panels.map((panel) => panel.media.selectedId),
      });
      for (const [panelId, item] of Object.entries(assignments)) {
        const panel = this.getPanel(panelId);
        if (!panel || mediaId(item) === panel.media.selectedId) continue;
        this.runtimeFor(panelId).shuffleItem = normalizeMediaEntry(item);
        this.pendingAutoplay.set(panelId, mediaId(item));
        this.store.setMedia(panelId, mediaId(item));
      }
      return Object.keys(assignments).length;
    } finally {
      this.shufflePending = false;
    }
  }

  /**
   * Duplicates a panel's persistent media and display settings into a new
   * user-owned panel placed to the right of the source. The clone shares the
   * source's playlist so previous/next works immediately; mask/ADM effects
   * reload per panel from server-owned state when its media shows.
   */
  clonePanel(sourceId) {
    const source = this.getPanel(sourceId);
    if (!source) return null;
    const payload = buildClonePanelPayload(source);
    const cloneId = makePanelId();
    const sourceRuntime = this.runtimeFor(sourceId);
    this.runtime.set(cloneId, {
      playlist: sourceRuntime.playlist.map(normalizeMediaEntry),
      tagPlaylist: Array.isArray(sourceRuntime.tagPlaylist)
        ? sourceRuntime.tagPlaylist.map(normalizeMediaEntry)
        : sourceRuntime.tagPlaylist,
      slideshow: createSlideshowState(),
      shuffleItem: sourceRuntime.shuffleItem ? normalizeMediaEntry(sourceRuntime.shuffleItem) : null,
    });
    try {
      return this.store.add({ ...payload, id: cloneId });
    } catch (error) {
      if (!this.panelViews.has(cloneId)) this.runtime.delete(cloneId);
      throw error;
    }
  }

  #syncSlideshowOptions(panel) {
    const runtime = this.runtimeFor(panel.id);
    const { slideshowIntervalMs } = this.getSettings();
    runtime.slideshow = {
      ...runtime.slideshow,
      intervalMs: Number.isFinite(slideshowIntervalMs)
        ? slideshowIntervalMs
        : runtime.slideshow.intervalMs,
      shuffle: Boolean(panel.slideshowShuffle),
      repeat: normalizeRepeatMode(panel.slideshowRepeat),
    };
    return runtime;
  }

  toggleSlideshow(panel) {
    const runtime = this.#syncSlideshowOptions(panel);
    const type = runtime.slideshow.active ? "stop" : "start";
    runtime.slideshow = slideshowTransition(
      runtime.slideshow,
      { type, now: performance.now() },
    ).state;
    if (runtime.slideshow.active && panel.media.selectedId) {
      const current = [...runtime.playlist, ...(runtime.tagPlaylist ?? []), ...(runtime.shuffleItem ? [runtime.shuffleItem] : [])].find(
        (item) => mediaId(item) === panel.media.selectedId,
      );
      if (current) this.showMedia(panel.id, current);
      if (panel.slideshowMode === "tag" && panel.slideshowTagIds.length) {
        this.refreshTagSlideshowPlaylist(panel).catch((error) => {
          this.onError?.(new Error(`Could not load tag slideshow media: ${error.message}`));
        });
      }
    }
    this.reconcile(this.panelState, { type: "panel", panelIds: [panel.id] });
  }

  /**
   * Stops every panel's slideshow without changing its current media. Used
   * before restoring a snapshot, which never records active playback.
   */
  stopAllSlideshows() {
    for (const runtime of this.runtime.values()) {
      if (runtime.slideshow?.active) {
        runtime.slideshow = slideshowTransition(
          runtime.slideshow,
          { type: "stop", now: performance.now() },
        ).state;
      }
    }
  }

  videoEnded(panelId) {
    const panel = this.getPanel(panelId);
    if (panel) this.advanceSlideshow(panel, { type: "media-ended", now: performance.now() });
  }

  advanceSlideshow(panel, event) {
    const runtime = this.#syncSlideshowOptions(panel);
    const current = [...runtime.playlist, ...(runtime.tagPlaylist ?? []), ...(runtime.shuffleItem ? [runtime.shuffleItem] : [])].find(
      (item) => mediaId(item) === panel.media.selectedId,
    );
    if (panel.slideshowMode === "tag" && panel.slideshowTagIds.length
      && !Array.isArray(runtime.tagPlaylist)) return;
    const transition = slideshowTransition(runtime.slideshow, event, {
      playlist: runtime.playlist,
      currentMedia: current,
    });
    runtime.slideshow = transition.state;
    if (transition.action?.media && panel.slideshowMode === "tag" && panel.slideshowTagIds.length) {
      const matching = runtime.tagPlaylist?.filter((item) =>
        isImage(item) && matchesTagFilter(item, panel.slideshowTagIds)) ?? [];
      const next = randomMedia(matching);
      runtime.slideshow.currentMediaId = mediaId(next ?? current);
      if (next) this.store.setMedia(panel.id, mediaId(next));
      return;
    }
    if (transition.action?.media) {
      const replay = shouldReplayAdvance(transition.action, panel.media.selectedId);
      this.store.setMedia(panel.id, mediaId(transition.action.media));
      if (replay) this.showMedia(panel.id, transition.action.media);
    }
  }

  slideshowTagDefinitions(media, selectedTagIds = []) {
      const assigned = new Set(normalizeTagIds(media?.tag_ids));
      const enabled = new Set(normalizeTagIds(selectedTagIds));
      const matching = this.tagDefinitions.filter((definition) => assigned.has(definition.id));
      const selected = matching.filter((definition) => enabled.has(definition.id));
      const remaining = matching.filter((definition) => !enabled.has(definition.id));
      for (let index = remaining.length - 1; index > 0; index -= 1) {
        const swap = Math.floor(Math.random() * (index + 1));
        [remaining[index], remaining[swap]] = [remaining[swap], remaining[index]];
      }
      return [...selected, ...remaining].slice(0, 5);
    }

  /**
   * Lists every media item (directories excluded) across the Portal-enabled
   * folders, walking the server tree. Shared by tag-slideshow playlists and the
   * shuffle catalog.
   */
  async collectEnabledMedia() {
    const tree = await this.api.tree();
    const directories = [""];
    const visit = (node) => {
      for (const child of node?.children ?? []) {
        if (child?.kind === "directory") {
          directories.push(child.path);
          visit(child);
        }
      }
    };
    visit(tree);
    const selectedDirectories = this.getSettings().mediaDirectories;
    const eligibleDirectories = directories.filter((directory) => selectedDirectories.length === 0
      || selectedDirectories.some((selected) => directory === selected || directory.startsWith(`${selected}/`)));
    const payloads = await Promise.all(eligibleDirectories.map((directory) =>
      this.api.directory(directory, selectedDirectories)));
    const entries = new Map();
    for (const payload of payloads) {
      for (const entry of payload.entries ?? payload.items ?? payload ?? []) {
        if (entry.kind !== "directory") entries.set(mediaId(entry), normalizeMediaEntry(entry));
      }
    }
    return [...entries.values()];
  }

  async collectLibraryCatalog() {
    const now = performance.now();
    if (this.libraryCatalog && now - this.libraryCatalogAt < LIBRARY_CATALOG_TTL_MS) {
      return this.libraryCatalog;
    }
    const catalog = await this.collectEnabledMedia();
    this.libraryCatalog = catalog;
    this.libraryCatalogAt = now;
    this.rememberMediaTags(catalog);
    return catalog;
  }

  invalidateLibraryCatalog() {
    this.libraryCatalog = null;
    this.libraryCatalogAt = 0;
  }

  async refreshTagSlideshowPlaylist(panel) {
      if (!panel || panel.slideshowMode !== "tag" || !panel.slideshowTagIds.length) return;
      const generation = (this.tagSlideshowGenerations.get(panel.id) ?? 0) + 1;
      this.tagSlideshowGenerations.set(panel.id, generation);
      this.runtimeFor(panel.id).tagPlaylist = null;
      const entries = await this.collectEnabledMedia();
      const current = this.getPanel(panel.id);
      if (this.tagSlideshowGenerations.get(panel.id) !== generation
        || current?.slideshowMode !== "tag"
        || current.slideshowTagIds.join("\u0000") !== panel.slideshowTagIds.join("\u0000")) return;
      this.runtimeFor(panel.id).tagPlaylist = this.sort(entries, current.media.sort);
      this.rememberMediaTags(entries);
    }

  tick(time, camera = this.camera) {
    for (const panel of this.panelState.panels) {
      this.advanceSlideshow(panel, { type: "tick", now: time });
      this.panelViews.get(panel.id)?.tick(time, camera);
    }
  }

  focus(target) {
    if (typeof target === "string") this.store.focus(target);
  }

  unfocus() {
    this.store.unfocus();
  }

  applyGesture(target, gesture) {
    if (typeof target?.onGesture === "function") {
      target.onGesture(gesture);
      return;
    }
    const panel = this.getPanel(target);
    if (!panel) return;
    const zenMode = this.isZenMode();
    const mode = interactionMode(panel, gesture?.hands ?? 0, { zen: zenMode });
    if (zenMode && gesture?.hands === 2) return;
    if (gesture.absolutePose && (panel.minimized || !panel.locked) && !zenMode) {
      const nextDimensions = !panel.minimized && gesture.hands === 2 && gesture.absoluteDimensions
        && Number.isFinite(gesture.absoluteDimensions.width)
        && Number.isFinite(gesture.absoluteDimensions.height)
        ? gesture.absoluteDimensions
        : undefined;
      this.store.setPose(target, {
        transform: gesture.absolutePose,
        dimensions: nextDimensions,
      });
      return;
    }
    const next = applyPanelGesture(panel, gesture, {}, { zen: zenMode });
    if (mode === "panel-transform" && gesture.hands === 1) {
      this.store.setTransform(target, next.transform);
    } else if (mode === "panel-transform" && gesture.hands === 2 && !panel.minimized) {
      this.store.setPose(target, {
        transform: next.transform,
        dimensions: next.dimensions,
      });
    } else if (mode === "panel-rescale" && gesture.hands === 2 && !panel.minimized) {
      this.store.setDimensions(target, next.dimensions);
    }
  }

  setZenMode(enabled) {
    for (const view of this.panelViews.values()) view.setZenMode(enabled);
  }

  setOverlayScene(overlayScene, domHost = null) {
    this.overlayScene = overlayScene;
    this.overlayDomHost = domHost ?? null;
    for (const view of this.panelViews.values()) {
      view.setOverlayScene(overlayScene, domHost);
    }
  }

  setPanelTagFilter(panelId, tagIds) {
    this.store.setTagFilter(panelId, tagIds);
    const panel = this.getPanel(panelId);
    if (panel) {
      this.reloadPlaylistAfterTagChange(panel).catch((error) => {
        this.onError?.(new Error(`Could not refresh filtered playlist: ${error.message}`));
      });
    }
  }

  async refreshTagDefinitions() {
    const definitions = normalizedTagDefinitions(await this.api.tags());
    this.tagDefinitions = definitions;
    this.invalidateLibraryCatalog();
    this.store.reconcileTagFilters(definitions.map((definition) => definition.id));
    for (const view of this.panelViews.values()) view.setTagDefinitions(definitions);
    if (this.browser) {
      this.browser.setTagDefinitions(definitions);
      const panel = this.getPanel(this.browser.panelId);
      if (panel) this.browser.setTagFilter(panel.tagFilter);
    }
    for (const panel of this.panelState.panels) {
      this.reloadPlaylistAfterTagChange(panel).catch((error) => {
        this.onError?.(new Error(`Could not refresh filtered playlist: ${error.message}`));
      });
    }
    return definitions;
  }

  async saveMediaTags(panelId, tagIds) {
    const panel = this.getPanel(panelId);
    const path = panel?.media.selectedId;
    if (!path) throw new Error("Select media before changing its tags.");
    const nextTagIds = normalizeTagIds(tagIds);
    await this.api.saveMediaTags(path, nextTagIds);
    this.applyMediaTagAssignment(path, nextTagIds);
  }

  applyMediaTagAssignment(path, tagIds) {
    this.invalidateLibraryCatalog();
    this.mediaTagLookup.set(path, [...tagIds]);
    for (const [panelId, runtime] of this.runtime) {
      for (const item of runtime.playlist) {
        if (item.path === path) item.tag_ids = [...tagIds];
      }
      if (runtime.shuffleItem?.path === path) runtime.shuffleItem.tag_ids = [...tagIds];
      const panel = this.getPanel(panelId);
      if (panel?.media.selectedId === path) {
        this.panelViews.get(panelId)?.setMediaTagSelection(tagIds);
      }
      if (panel) {
        runtime.playlist = runtime.playlist.filter((item) => matchesTagFilter(item, panel.tagFilter));
        this.reloadPlaylistAfterTagChange(panel).catch((error) => {
          this.onError?.(new Error(`Could not refresh tagged playlist: ${error.message}`));
        });
      }
    }
    this.browser?.updateEntryTags(path, tagIds);
  }

  async reloadPlaylistAfterTagChange(panel) {
    if (!panel.media.directory) return;
    const generation = (this.playlistGenerations.get(panel.id) ?? 0) + 1;
    this.playlistGenerations.set(panel.id, generation);
    const directory = panel.media.directory;
    const filter = normalizeTagIds(panel.tagFilter);
    const payload = await this.api.directory(directory, this.getSettings().mediaDirectories);
    const current = this.getPanel(panel.id);
    if (
      this.playlistGenerations.get(panel.id) !== generation
      || current?.media.directory !== directory
      || current.tagFilter.length !== filter.length
      || !current.tagFilter.every((tagId, index) => tagId === filter[index])
    ) {
      return;
    }
    const entries = (payload.entries ?? payload.items ?? payload ?? [])
      .filter((entry) => entry.kind !== "directory")
      .map(normalizeMediaEntry)
      .filter((entry) => matchesTagFilter(entry, filter));
    this.runtimeFor(panel.id).playlist = this.sort(entries, current.media.sort);
    this.rememberMediaTags(entries);
    this.maskWorkflow.rememberAdm(entries);
  }

  scheduleSave() {
    window.clearTimeout(this.saveTimer);
    this.saveTimer = window.setTimeout(() => this.persistNow(), 120);
  }

  persistNow() {
    window.clearTimeout(this.saveTimer);
    saveLayout(
      this.storage,
      this.panelState,
      this.runtime,
      this.libraryId,
      this.getEnvironmentMode(),
    );
  }

  dispose() {
    window.clearTimeout(this.saveTimer);
    this.unsubscribe?.();
    this.browser?.dispose();
    for (const view of this.panelViews.values()) view.dispose();
    this.panelViews.clear();
    this.pendingTagSaves.clear();
  }
}
