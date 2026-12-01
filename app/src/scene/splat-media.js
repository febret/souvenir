import * as THREE from "three";

// @sparkjsdev/spark is loaded on first splat use so the main client bundle stays small.
// Quaternion(1, 0, 0, 0) is a 180° rotation about X; TripoSplat's 3DGS
// convention needs it to stand upright in panel space.
const SPLAT_ORIENTATION = new THREE.Quaternion(1, 0, 0, 0);
const SPLAT_ORIENTATION_MATRIX = new THREE.Matrix4().makeRotationFromQuaternion(
  SPLAT_ORIENTATION,
);

/**
 * Owns one loaded SplatMesh plus its oriented bounds. The generation counter
 * mirrors MediaTexture so a stale load cannot replace a newer panel media.
 */
export class SplatMedia {
  constructor() {
    this.mesh = null;
    this.bounds = null;
    this.url = null;
    this.loadGeneration = 0;
  }

  async load(url, { onProgress } = {}) {
    const generation = this.loadGeneration + 1;
    this.loadGeneration = generation;
    this.release();
    const { SplatMesh } = await import("@sparkjsdev/spark");
    if (generation !== this.loadGeneration) return null;
    const mesh = new SplatMesh({
      url,
      raycastable: false,
      onProgress,
    });
    try {
      await mesh.initialized;
    } catch (error) {
      mesh.dispose();
      throw error;
    }
    if (generation !== this.loadGeneration) {
      mesh.dispose();
      return null;
    }
    const box = mesh.getBoundingBox().clone().applyMatrix4(SPLAT_ORIENTATION_MATRIX);
    mesh.quaternion.copy(SPLAT_ORIENTATION);
    this.mesh = mesh;
    this.bounds = box;
    this.url = url;
    return { mesh, bounds: box, generation };
  }

  release() {
    if (this.mesh) {
      this.mesh.dispose();
      this.mesh = null;
    }
    this.bounds = null;
    this.url = null;
  }

  dispose() {
    this.loadGeneration += 1;
    this.release();
  }
}
