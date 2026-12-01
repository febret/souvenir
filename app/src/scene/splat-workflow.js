import { normalizePowerOfTwoResolution } from "../core/settings.js";

const AUTO_SPLAT_POLL_INTERVAL_MS = 1200;

// Owns splat presence, generation, loading, and per-panel splat mode.
export class SplatWorkflow {
  constructor({
    api,
    getSettings = () => ({}),
    getPanels,
    getPanel,
    getPanelView,
    setSplatEnabled,
    disableDepth,
    refreshMask,
    ensureSparkRenderer = async () => null,
    isCurrentMediaRequest,
    getMediaGeneration,
    onError,
    delay = (milliseconds) => new Promise((resolve) => setTimeout(resolve, milliseconds)),
  }) {
    this.api = api;
    this.getSettings = getSettings;
    this.getPanels = getPanels;
    this.getPanel = getPanel;
    this.getPanelView = getPanelView;
    this.setSplatEnabled = setSplatEnabled;
    this.disableDepth = disableDepth;
    this.refreshMask = refreshMask;
    this.ensureSparkRenderer = ensureSparkRenderer;
    this.isCurrentMediaRequest = isCurrentMediaRequest;
    this.getMediaGeneration = getMediaGeneration;
    this.onError = onError;
    this.delay = delay;
    this.splatStates = new Map();
    this.splatPollers = new Map();
    this.splatVersions = new Map();
    this.disposed = false;
  }

  splatGenerationResolution() {
    return normalizePowerOfTwoResolution(
      this.getSettings()?.splatMaxResolution ?? 1024,
      1024,
    );
  }

  splatStatus(path) {
    return this.splatStates.get(path)?.status ?? "idle";
  }

  async toggleSplat(panel) {
    const path = panel?.media?.selectedId;
    const view = this.getPanelView(panel?.id);
    if (!path || !view || !view.getNativeImageDimensions()) {
      throw new Error("Select an image before enabling splat mode.");
    }
    if (panel.splatEnabled) {
      if (["queued", "running"].includes(this.splatStatus(path))) {
        try {
          await this.api.cancelAutoSplat(path);
        } catch {
          // The job may have completed between the status check and cancel.
        }
      }
      this.setSplatEnabled(panel.id, false);
      view.setSplatState({ enabled: false, busy: false });
      return;
    }
    const info = await this.api.splatInfo(path);
    if (!info?.exists) {
      view.showSplatPrompt();
      return;
    }
    view.hideAdmPrompt();
    await this.disableDepth(panel);
    this.setSplatEnabled(panel.id, true);
    await this.loadPanelSplat(panel.id, { path }, this.getMediaGeneration(panel.id));
  }

  async loadPanelSplat(panelId, item, generation) {
    const panel = this.getPanel(panelId);
    const view = this.getPanelView(panelId);
    if (!view) return;
    if (!panel?.splatEnabled || !item?.path) {
      view.setSplatState({ enabled: false });
      return;
    }
    if (view.mediaType !== "image") {
      this.setSplatEnabled(panelId, false);
      view.setSplatState({ enabled: false });
      return;
    }
    const version = this.splatVersions.get(item.path) ?? 0;
    const info = await this.api.splatInfo(item.path);
    if (!this.isCurrentMediaRequest(panelId, item.path, generation)
      || (this.splatVersions.get(item.path) ?? 0) !== version
      || !this.getPanel(panelId)?.splatEnabled) return;
    if (!info?.exists) {
      const state = await this.api.autoSplatStatus(item.path).catch(() => null);
      if (!this.isCurrentMediaRequest(panelId, item.path, generation)
        || !this.getPanel(panelId)?.splatEnabled) return;
      if (state && ["queued", "running"].includes(state.status)) {
        this.splatStates.set(item.path, state);
        view.setSplatState({ enabled: true, busy: true });
        this.pollSplat(item.path).catch((error) => this.onError?.(error));
        return;
      }
      this.setSplatEnabled(panelId, false);
      view.setSplatState({ enabled: false });
      return;
    }
    view.setSplatState({ enabled: true, busy: true });
    try {
      await this.ensureSparkRenderer();
      const result = await view.loadSplat(this.api.splatUrl(item.path, info.updated_at));
      if (!result) return;
      if (!this.isCurrentMediaRequest(panelId, item.path, generation)
        || (this.splatVersions.get(item.path) ?? 0) !== version) {
        view.clearSplat();
        return;
      }
      view.setSplatState({ enabled: true, busy: false });
    } catch (error) {
      if (this.isCurrentMediaRequest(panelId, item.path, generation)) {
        this.setSplatEnabled(panelId, false);
        view.setSplatState({ enabled: false, busy: false });
        throw error;
      }
    }
  }

  async confirmSplatGeneration(panel) {
    const path = panel?.media?.selectedId;
    const view = this.getPanelView(panel?.id);
    if (!path || !view) return;
    view.hideSplatPrompt();
    view.hideAdmPrompt();
    await this.disableDepth(panel);
    this.setSplatEnabled(panel.id, true);
    view.setSplatState({ enabled: true, busy: true });
    let state;
    try {
      state = await this.api.requestAutoSplat(path, this.splatGenerationResolution());
    } catch (error) {
      this.setSplatEnabled(panel.id, false);
      view.setSplatState({ enabled: false, busy: false });
      throw error;
    }
    this.splatStates.set(path, state);
    await this.pollSplat(path);
  }

  cancelSplatPrompt(panel) {
    this.getPanelView(panel?.id)?.hideSplatPrompt();
  }

  async deleteSplat(panel) {
    const path = panel?.media?.selectedId;
    if (!path) return;
    try {
      await this.api.cancelAutoSplat(path);
    } catch {
      // A job that is not running has nothing to cancel.
    }
    await this.api.deleteSplat(path);
    this.splatVersions.set(path, (this.splatVersions.get(path) ?? 0) + 1);
    this.splatStates.set(path, { status: "idle" });
    for (const candidate of this.getPanels()) {
      if (candidate.media.selectedId !== path) continue;
      this.setSplatEnabled(candidate.id, false);
      this.getPanelView(candidate.id)?.setSplatState({ enabled: false, busy: false });
    }
  }

  async pollSplat(path) {
    if (this.splatPollers.has(path) || this.disposed) return;
    let stopped = false;
    const stop = () => { stopped = true; };
    this.splatPollers.set(path, stop);
    try {
      while (!stopped && !this.disposed) {
        const state = await this.api.autoSplatStatus(path);
        this.splatStates.set(path, state);
        if (state?.status === "completed") {
          this.splatVersions.set(path, (this.splatVersions.get(path) ?? 0) + 1);
          const panels = this.getPanels().filter((candidate) => candidate.media.selectedId === path);
          try {
            await this.refreshMask?.(path);
          } catch {
            // The splat itself is valid even if the mask refresh fails.
          }
          for (const candidate of panels) {
            if (!candidate.splatEnabled) continue;
            const view = this.getPanelView(candidate.id);
            view?.setSplatState({ enabled: true, busy: false });
            await this.loadPanelSplat(
              candidate.id,
              { path },
              this.getMediaGeneration(candidate.id),
            ).catch((error) => this.onError?.(error));
          }
          break;
        }
        if (state?.status === "failed" || state?.status === "cancelled") {
          for (const candidate of this.getPanels()) {
            if (candidate.media.selectedId !== path) continue;
            this.setSplatEnabled(candidate.id, false);
            this.getPanelView(candidate.id)?.setSplatState({ enabled: false, busy: false });
          }
          if (state?.status === "failed") {
            this.onError?.(new Error(state.error || "Splat generation failed."));
          }
          break;
        }
        await this.delay(AUTO_SPLAT_POLL_INTERVAL_MS);
      }
    } finally {
      this.splatPollers.delete(path);
    }
  }

  /** Turns splat mode off on a panel without touching server data. */
  disablePanel(panelId) {
    this.setSplatEnabled(panelId, false);
    const view = this.getPanelView(panelId);
    view?.hideSplatPrompt();
    view?.setSplatState({ enabled: false });
  }

  stop() {
    for (const stop of this.splatPollers.values()) stop();
    this.splatPollers.clear();
  }

  dispose() {
    this.disposed = true;
    this.stop();
    this.splatStates.clear();
    this.splatVersions.clear();
  }
}
