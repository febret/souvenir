const DEFAULT_MARGIN = 0.94;

/**
 * Computes the uniform scale and local offset that fits a rotated splat AABB
 * inside a panel. The splat is centred and scaled so its largest projected
 * dimension stays within the panel with a small margin.
 */
export function fitSplatToPanel(bounds, panelWidth, panelHeight, margin = DEFAULT_MARGIN) {
  const min = bounds?.min ?? {};
  const max = bounds?.max ?? {};
  const minX = Number.isFinite(min.x) ? min.x : 0;
  const minY = Number.isFinite(min.y) ? min.y : 0;
  const minZ = Number.isFinite(min.z) ? min.z : 0;
  const maxX = Number.isFinite(max.x) ? max.x : minX;
  const maxY = Number.isFinite(max.y) ? max.y : minY;
  const maxZ = Number.isFinite(max.z) ? max.z : minZ;
  const sizeX = Math.max(1e-4, maxX - minX);
  const sizeY = Math.max(1e-4, maxY - minY);
  const sizeZ = Math.max(0, maxZ - minZ);
  const centerX = (minX + maxX) / 2;
  const centerY = (minY + maxY) / 2;
  const centerZ = (minZ + maxZ) / 2;
  const safeWidth = Math.max(0.01, Number(panelWidth) || 0.01) * clampMargin(margin);
  const safeHeight = Math.max(0.01, Number(panelHeight) || 0.01) * clampMargin(margin);
  const scale = Math.min(safeWidth / sizeX, safeHeight / sizeY);
  return {
    scale,
    position: {
      x: -centerX * scale,
      y: -centerY * scale,
      z: -centerZ * scale,
    },
    size: { x: sizeX * scale, y: sizeY * scale, z: sizeZ * scale },
    maximumDepth: Math.max(0, (maxZ - centerZ) * scale),
  };
}

function clampMargin(value) {
  return Math.min(1, Math.max(0.1, Number.isFinite(value) ? Number(value) : DEFAULT_MARGIN));
}
