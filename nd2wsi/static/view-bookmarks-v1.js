/* Portable, source-bound fields of view in level-zero pixels and image zoom. */
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.Nd2ViewBookmarks = api;
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  "use strict";

  const FORMAT = "nd2wsi-view-bookmark/1";
  const index = value => Number.isSafeInteger(value) && value >= 0;
  const finite = Number.isFinite;
  const sceneIndex = info => info.seriesIndex ?? 0;
  const calibration = value => Array.isArray(value) && value.length === 2 && value.every(v => finite(v) && v > 0);

  function fixedPlane(info) {
    const selection = info.selection || {};
    return { t: selection.t ?? 0, p: selection.p ?? 0, z: selection.z_resolved ?? selection.z ?? "mid" };
  }

  function validate(bookmark) {
    const b = bookmark;
    if (b?.format !== FORMAT || typeof b.name !== "string" || !b.name.trim() || b.name.length > 120 ||
        typeof b.sourceIdentity !== "string" || !b.sourceIdentity ||
        typeof b.generation !== "string" || !b.generation || !index(b.seriesIndex) ||
        b.coordinateSpace !== "level-0-pixels" || !(b.pixelSizeUm === null || calibration(b.pixelSizeUm)) ||
        ![b.width, b.height].every(v => index(v) && v > 0) ||
        !b.plane || !index(b.plane.t) || !index(b.plane.p) ||
        !(index(b.plane.z) || ["mid", "max"].includes(b.plane.z)) ||
        !Array.isArray(b.center) || b.center.length !== 2 || !b.center.every(finite) ||
        !finite(b.zoom) || b.zoom <= 0 || !finite(b.rotation) || typeof b.flipped !== "boolean") {
      throw new Error("Invalid view bookmark.");
    }
    return b;
  }

  function checkSource(b, info) {
    validate(b);
    if (!info.source_identity || b.sourceIdentity !== info.source_identity) {
      throw new Error("Open the matching acquisition to restore this bookmark.");
    }
    if (b.seriesIndex >= (info.seriesCount ?? 1)) throw new Error("The bookmarked series is unavailable.");
  }

  function checkTarget(b, info) {
    checkSource(b, info);
    const base = info.levels?.[0];
    if (info.storage === "overview-degraded" || !base || String(base.path) !== "0" || base.downsample !== 1 ||
        base.width !== info.width || base.height !== info.height) {
      throw new Error("Open the native-resolution image to use this bookmark.");
    }
    if (b.seriesIndex !== sceneIndex(info) ||
        b.width !== info.width || b.height !== info.height) {
      throw new Error("The bookmarked series or image dimensions have changed.");
    }
    const pixels = info.pixelSizeUm ?? null;
    if (b.pixelSizeUm === null ? pixels !== null : !calibration(pixels) ||
        !b.pixelSizeUm.every((v, i) => Math.abs(v - pixels[i]) <= 1e-9 * Math.max(v, pixels[i]))) {
      throw new Error("The bookmarked pixel calibration has changed.");
    }
    const { t, p, z } = b.plane, stack = info.plate;
    if (stack) {
      if (t < stack.T && p < stack.P && index(z) && z < stack.Z) return;
    } else {
      const current = fixedPlane(info);
      if (t === current.t && p === current.p && z === current.z) return;
    }
    throw new Error("The bookmarked plane is unavailable.");
  }

  function capture(name, info, frame, viewport) {
    if (!info.source_identity || !info.generation) throw new Error("Source identity is unavailable for this image.");
    if (info.plate && !frame) throw new Error("Choose a site before saving a bookmark.");
    const center = viewport.viewportToImageCoordinates(viewport.getCenter(true));
    const b = { format: FORMAT, name: name.trim(), sourceIdentity: info.source_identity,
      generation: info.generation, seriesIndex: sceneIndex(info), width: info.width, height: info.height,
      coordinateSpace: "level-0-pixels", pixelSizeUm: info.pixelSizeUm ? [...info.pixelSizeUm] : null,
      plane: info.plate ? { t: frame.t, p: frame.p, z: frame.z } : fixedPlane(info),
      center: [center.x, center.y], zoom: viewport.viewportToImageZoom(viewport.getZoom(true)),
      rotation: viewport.getRotation(true), flipped: viewport.getFlip() };
    checkTarget(b, info);
    return b;
  }

  // A target scene can already have a live iframe or may still be starting.
  // The shell consumes this handoff once, after the target is active and ready.
  const pending = new Map();
  function queue(sid, bookmark) { pending.set(sid, validate(bookmark)); }
  function deliver(sid, ready, post, version) {
    if (!ready || !pending.has(sid)) return;
    if (post(sid, { nd2wsi: "restore-bookmark", version, sid, bookmark: pending.get(sid) })) pending.delete(sid);
  }
  return { capture, validate, checkSource, checkTarget, sceneIndex, queue, deliver, discard: sid => pending.delete(sid) };
});
