import { mediaId } from "./media.js";
import { randomMedia } from "./slideshow.js";
import { matchesTagFilter } from "./tags.js";

/**
 * Media that carries every one of the required tags (a superset match). An
 * empty requirement matches the whole catalog.
 */
export function shuffleCandidates(catalog, tagIds) {
  return (Array.isArray(catalog) ? catalog : [])
    .filter((item) => matchesTagFilter(item, tagIds));
}

/**
 * Chooses one replacement media per panel from a shared catalog.
 *
 * Each panel is matched independently against its current media's tags, so two
 * panels with different tags draw from different pools. `reservedIds` (usually
 * every panel's current media) and already-assigned picks are excluded, which
 * guarantees no two panels end up on the same media and no panel is handed its
 * own current item. Panels are resolved most-constrained-first so a narrow tag
 * match is not starved by a panel with a broad pool.
 *
 * Returns a plain object keyed by panel id; panels with no available candidate
 * are simply absent from the result.
 */
export function selectShuffleMedia({ panels, catalog, reservedIds = [], random = Math.random } = {}) {
  const entries = Array.isArray(catalog) ? catalog : [];
  const targets = (Array.isArray(panels) ? panels : []).map((panel) => ({
    panel,
    currentId: String(panel?.currentId ?? ""),
    pool: shuffleCandidates(entries, panel?.tagIds),
  }));
  const reserved = new Set([
    ...(Array.isArray(reservedIds) ? reservedIds : []),
    ...targets.map((target) => target.currentId),
  ].map((id) => String(id ?? "")).filter(Boolean));
  const used = new Set();
  const assignments = {};
  const ordered = [...targets].sort((left, right) => left.pool.length - right.pool.length);
  for (const { panel, currentId, pool } of ordered) {
    const available = pool.filter((item) => {
      const id = mediaId(item);
      return id && id !== currentId && !reserved.has(id) && !used.has(id);
    });
    const pick = randomMedia(available, random);
    if (!pick) continue;
    const id = mediaId(pick);
    if (!id) continue;
    used.add(id);
    assignments[String(panel?.id ?? "")] = pick;
  }
  return assignments;
}
