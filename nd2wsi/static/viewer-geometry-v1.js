/* Pure viewer geometry shared by the main pane and the translucent window:
   tile sources, flip-aware element/image point conversion and centre-only
   camera moves. Functions only; callers pass their own viewport, info and OSD. */
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.Nd2ViewerGeometry = api;
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  "use strict";

  // info: { width, height, tileSize, levels: [{ width, height, path }, ...] }
  // with server level 0 = full resolution. query is the tile URL suffix
  // including its leading "?" (or ""): a string, or a zero-argument function
  // read at every tile request so a tile refresh (LUT, channel switch, frame
  // change) picks up the current settings without reopening the source.
  function makeTileSource({ info, OSD, baseUrl = "", query = "" }) {
    // server levels: index 0 = full resolution; OSD wants level 0 = smallest.
    const levels = info.levels.slice().reverse();
    const suffix = typeof query === "function" ? query : () => query;
    const levelCoordDenom = (lv) => {
      const ds = Number(lv.downsample);
      const exactFloor =
        Number.isInteger(ds) &&
        ds > 1 &&
        Math.floor(info.width / ds) === lv.width &&
        Math.floor(info.height / ds) === lv.height;
      return exactFloor ? info.width / ds : lv.width;
    };
    return {
      width: info.width,
      height: info.height,
      tileSize: info.tileSize,
      tileOverlap: 0,
      minLevel: 0,
      maxLevel: levels.length - 1,
      getLevelScale: function (l) {
        return levels[l].width / info.width;
      },
      getNumTiles: function (l) {
        // exact integer tile counts (float drift in scale*width could otherwise
        // request one tile past the edge on odd-sized levels)
        return new OSD.Point(
          Math.ceil(levels[l].width / info.tileSize),
          Math.ceil(levels[l].height / info.tileSize)
        );
      },
      getTileAtPoint: function (l, point) {
        const lv = levels[l];
        const denom = levelCoordDenom(lv);
        const maxTx = Math.max(0, Math.ceil(lv.width / info.tileSize) - 1);
        const maxTy = Math.max(0, Math.ceil(lv.height / info.tileSize) - 1);
        const tx = Math.min(maxTx, Math.max(0, Math.floor((point.x * denom) / info.tileSize)));
        const ty = Math.min(maxTy, Math.max(0, Math.floor((point.y * denom) / info.tileSize)));
        return new OSD.Point(tx, ty);
      },
      getTileBounds: function (l, x, y, isSource) {
        const makeRect = (rx, ry, rw, rh) =>
          typeof OSD?.Rect === "function"
            ? new OSD.Rect(rx, ry, rw, rh)
            : { x: rx, y: ry, width: rw, height: rh };
        const lv = levels[l];
        const px = x * info.tileSize;
        const py = y * info.tileSize;
        const sx = Math.max(0, Math.min(info.tileSize, lv.width - px));
        const sy = Math.max(0, Math.min(info.tileSize, lv.height - py));
        if (isSource) {
          const mult =
            l === levels.length - 1 &&
            /(?:^|[?&])enhance=2x(?:&|$)/.test(String(suffix() || ""))
              ? 2
              : 1;
          return makeRect(0, 0, sx * mult, sy * mult);
        }
        const denom = levelCoordDenom(lv);
        return makeRect(
          px / denom,
          py / denom,
          sx / denom,
          sy / denom
        );
      },
      getTileUrl: function (l, x, y) {
        return baseUrl + "api/tile/" + levels[l].path + "/" + x + "/" + y + ".jpg" + suffix();
      },
    };
  }

  // A viewer-element point as OSD's conversions expect it: OSD leaves its
  // horizontal display flip out of element/image conversions, so mirror x
  // first. The viewport may be absent before the viewer exists.
  function flipAwareElementPoint(viewport, point, OSD) {
    const p = new OSD.Point(Number(point.x), Number(point.y));
    if (viewport?.getFlip()) {
      p.x = viewport.getContainerSize().x - p.x;
    }
    return p;
  }

  function viewerElementToImagePoint(viewport, point, OSD) {
    return viewport.viewerElementToImageCoordinates(
      flipAwareElementPoint(viewport, point, OSD)
    );
  }

  // OSD includes rotation in this conversion; the horizontal flip is applied
  // separately, the inverse of flipAwareElementPoint.
  function imageToViewerElementPoint(viewport, point, OSD) {
    const p = viewport.imageToViewerElementCoordinates(
      new OSD.Point(Number(point.x), Number(point.y))
    );
    if (viewport.getFlip()) {
      p.x = viewport.getContainerSize().x - p.x;
    }
    return p;
  }

  // The four corners of an image-space rectangle ({ x, y, width, height } or
  // { x, y, w, h }) as element points, clockwise from the top-left corner.
  function rectCornersToElementPoints(viewport, rect, OSD) {
    const width = rect.width ?? rect.w, height = rect.height ?? rect.h;
    return [
      [rect.x, rect.y], [rect.x + width, rect.y],
      [rect.x + width, rect.y + height], [rect.x, rect.y + height],
    ].map(([x, y]) => imageToViewerElementPoint(viewport, { x, y }, OSD));
  }

  // Move the camera so imagePoint is centred while keeping the displayed scale,
  // even if a previous zoom is still animating: only the centre changes, both
  // immediately. With OSD the point is handed over as an OSD.Point, otherwise
  // as (x, y); OpenSeadragon accepts both forms.
  function centerOnPreservingZoom(viewport, imagePoint, OSD) {
    const center = OSD
      ? viewport.imageToViewportCoordinates(new OSD.Point(imagePoint.x, imagePoint.y))
      : viewport.imageToViewportCoordinates(imagePoint.x, imagePoint.y);
    viewport.zoomTo(viewport.getZoom(true), null, true);
    viewport.panTo(center, true);
    return center;
  }

  // Reset an OpenSeadragon TiledImage in place so the next draw rebuilds tile
  // records through getTileUrl without reopening the source. Emptying
  // tilesMatrix forces fresh tile URLs; clearing imageLoader (when requested)
  // drops queued unstarted jobs from superseded display revisions; calling
  // setClip with the unchanged clip schedules the tile pass.
  function resetTiledImage(item, options = {}) {
    if (!item || typeof item.reset !== "function") return false;
    if (
      options &&
      options.clearImageLoader === true &&
      typeof item.viewer?.imageLoader?.clear === "function"
    ) {
      item.viewer.imageLoader.clear();
    }
    item.reset();
    if (item.tilesMatrix) item.tilesMatrix = {};
    if (
      typeof item._setFullyLoaded === "function" &&
      typeof item.getDrawArea === "function" &&
      item.getDrawArea()
    ) {
      item._setFullyLoaded(false);
    }
    if (typeof item.setClip === "function" && typeof item.getClip === "function") {
      item.setClip(item.getClip());
    }
    return true;
  }

  // Canonical ?-less query string so internal display-query comparisons stay
  // independent of leading "?" or encoding variants.
  function normalizeQuery(raw) {
    let text = "";
    try {
      text = raw ? String(raw) : "";
    } catch (_) {
      return "";
    }
    const body = text.replace(/^\?/, "");
    if (!body) return "";
    return typeof URLSearchParams === "function"
      ? new URLSearchParams(body).toString()
      : body;
  }

  // Identify whether a tile belongs to the currently active reset generation.
  // Prefers exact object identity in item.tilesMatrix (handles A -> B -> A
  // and post-reset stale tiles even when URLs collide), falling back to
  // normalized URL query matching for minimal mocks without tilesMatrix.
  function isActiveTile(item, tile, activeQuery) {
    if (
      item &&
      item.tilesMatrix &&
      tile &&
      Number.isInteger(tile.level) &&
      Number.isInteger(tile.x) &&
      Number.isInteger(tile.y)
    ) {
      return item.tilesMatrix[tile.level]?.[tile.x]?.[tile.y] === tile;
    }
    if (typeof tile?.getUrl === "function") {
      const url = String(tile.getUrl() || "");
      const qIdx = url.indexOf("?");
      const urlQuery = qIdx >= 0 ? url.slice(qIdx + 1) : "";
      return normalizeQuery(urlQuery) === normalizeQuery(activeQuery);
    }
    return true;
  }

  // Paint-gated tile refresh controller shared by the main viewer and the
  // translucent overlay. Holds at most one reset in flight at a time, coalesces
  // newer display queries until full visible coverage paints (or the progress
  // watchdog expires), and suppresses obsolete tile-load failures.
  function createTileRefreshGate({
    getItem,
    getViewer,
    onBeforeReset,
    onPaintComplete,
    onActiveTileError,
    setTimer,
    clearTimer,
    stallTimeoutMs = 2000,
  } = {}) {
    const timeoutMs =
      Number.isFinite(stallTimeoutMs) && stallTimeoutMs > 0 ? stallTimeoutMs : 2000;
    let activeQuery = "";
    let paintedQuery = null;
    let pendingQuery = null;
    let pendingForce = false;
    let rendering = false;
    let drawnActive = false;
    let dirtySinceDraw = false;
    let fullyLoadedReady = false;
    let activeFailed = false;
    let stallTimer = null;
    let disposed = false;

    function currentItem() {
      return typeof getItem === "function" ? getItem() : null;
    }

    function currentViewer() {
      return typeof getViewer === "function" ? getViewer() : null;
    }

    function clearWatchdog() {
      if (stallTimer !== null) {
        const id = stallTimer;
        stallTimer = null;
        if (typeof clearTimer === "function") clearTimer(id);
      }
    }

    function armWatchdog() {
      clearWatchdog();
      if (disposed || !rendering || typeof setTimer !== "function") return;
      stallTimer = setTimer(() => {
        stallTimer = null;
        if (disposed || !rendering) return;
        rendering = false;
        // Keep paintedQuery = null so an A -> B -> A revisit still resets.
        const hasPending = !disposed && pendingQuery !== null;
        onPaintComplete?.(null, { timedOut: true, hasPending });
        if (!disposed && !rendering && pendingQuery !== null) {
          const next = pendingQuery;
          pendingQuery = null;
          pendingForce = false;
          beginReset(next);
        }
      }, timeoutMs);
    }

    function completePaint() {
      clearWatchdog();
      rendering = false;
      paintedQuery = activeQuery;
      const hasPending =
        !disposed && pendingQuery !== null && (pendingForce || pendingQuery !== paintedQuery);
      onPaintComplete?.(paintedQuery, { timedOut: false, hasPending });
      if (!disposed && !rendering && pendingQuery !== null) {
        const next = pendingQuery;
        const force = pendingForce;
        pendingQuery = null;
        pendingForce = false;
        if (force || next !== paintedQuery) {
          beginReset(next);
        }
      }
    }

    function beginReset(next) {
      if (disposed) return false;
      clearWatchdog();
      const hadPainted = paintedQuery !== null;
      activeQuery = next;
      pendingQuery = null;
      pendingForce = false;
      paintedQuery = null;
      drawnActive = false;
      dirtySinceDraw = false;
      fullyLoadedReady = false;
      activeFailed = false;
      const item = currentItem();
      onBeforeReset?.(item, { hadPainted });
      if (disposed) return false;
      if (!item || typeof item.reset !== "function") {
        rendering = false;
        paintedQuery = next;
        currentViewer()?.forceRedraw?.();
        const hasPending =
          !disposed && pendingQuery !== null && (pendingForce || pendingQuery !== paintedQuery);
        onPaintComplete?.(paintedQuery, { timedOut: false, hasPending });
        if (!disposed && !rendering && pendingQuery !== null) {
          const queued = pendingQuery;
          const force = pendingForce;
          pendingQuery = null;
          pendingForce = false;
          if (force || queued !== paintedQuery) beginReset(queued);
        }
        return true;
      }
      const offscreen = typeof item.getDrawArea === "function" && !item.getDrawArea();
      if (offscreen) {
        rendering = false;
        resetTiledImage(item, { clearImageLoader: true });
        currentViewer()?.forceRedraw?.();
        paintedQuery = next;
        const hasPending =
          !disposed && pendingQuery !== null && (pendingForce || pendingQuery !== paintedQuery);
        onPaintComplete?.(paintedQuery, { timedOut: false, hasPending });
        if (!disposed && !rendering && pendingQuery !== null) {
          const queued = pendingQuery;
          const force = pendingForce;
          pendingQuery = null;
          pendingForce = false;
          if (force || queued !== paintedQuery) beginReset(queued);
        }
        return true;
      }
      rendering = true;
      resetTiledImage(item, { clearImageLoader: true });
      currentViewer()?.forceRedraw?.();
      if (rendering && !disposed && stallTimer === null) {
        armWatchdog();
      }
      return true;
    }

    function resetState(query, options) {
      clearWatchdog();
      const painted = Boolean(options?.painted ?? true);
      activeQuery = normalizeQuery(query);
      paintedQuery = painted ? activeQuery : null;
      pendingQuery = null;
      pendingForce = false;
      rendering = false;
      drawnActive = false;
      dirtySinceDraw = false;
      fullyLoadedReady = false;
      activeFailed = false;
    }

    function init(initialQuery, options) {
      resetState(initialQuery, options);
    }

    function getActiveQuery() {
      return activeQuery;
    }

    function isRendering() {
      return rendering;
    }

    function request(nextQuery, options) {
      if (disposed) return false;
      const force = Boolean(options && options.force);
      const next = normalizeQuery(nextQuery);
      if (!rendering && !force && next === paintedQuery) {
        activeQuery = next;
        return false;
      }
      if (rendering) {
        pendingQuery = next;
        pendingForce = pendingForce || force;
        return true;
      }
      beginReset(next);
      return true;
    }

    function onTileLoaded(event) {
      if (disposed || !rendering) return;
      const item = currentItem();
      if (event?.tiledImage && event.tiledImage !== item) return;
      if (isActiveTile(item, event?.tile, activeQuery)) {
        dirtySinceDraw = true;
        armWatchdog();
      }
    }

    function onTiledImageDrawn(event) {
      if (disposed) return;
      const item = currentItem();
      if (event?.tiledImage && event.tiledImage !== item) return;
      const hasActiveTile =
        !Array.isArray(event?.tiles) ||
        (event.tiles.length > 0 && event.tiles.every((tile) => isActiveTile(item, tile, activeQuery)));
      if (hasActiveTile) {
        if (event?.tiles?.length) drawnActive = true;
        dirtySinceDraw = false;
      }
      if (rendering) {
        const fullyLoaded =
          fullyLoadedReady ||
          typeof item?.getFullyLoaded !== "function" ||
          Boolean(item.getFullyLoaded());
        if (hasActiveTile && fullyLoaded) {
          completePaint();
        }
        return;
      }
      if (
        !activeFailed &&
        paintedQuery === null &&
        hasActiveTile &&
        (typeof item?.getFullyLoaded !== "function" || Boolean(item.getFullyLoaded()))
      ) {
        paintedQuery = activeQuery;
        onPaintComplete?.(activeQuery, { timedOut: false, hasPending: false });
      }
    }

    function onFullyLoadedChange(event) {
      if (disposed || !rendering) return;
      const item = currentItem();
      const src =
        event?.tiledImage ||
        (event?.eventSource && event.eventSource !== currentViewer() ? event.eventSource : null);
      if (src && src !== item) return;
      if (event?.fullyLoaded === false || item?.getFullyLoaded?.() === false) {
        fullyLoadedReady = false;
        return;
      }
      fullyLoadedReady = true;
      const offscreen = typeof item?.getDrawArea === "function" && !item.getDrawArea();
      const needsDraw = typeof item?.needsDraw === "function" && Boolean(item.needsDraw());
      if ((drawnActive && !dirtySinceDraw && !needsDraw) || offscreen) {
        completePaint();
        return;
      }
      if (!drawnActive && typeof item?.needsDraw === "function" && item.needsDraw() === false) {
        currentViewer()?.forceRedraw?.();
      }
    }

    function onTileLoadFailed(event) {
      if (disposed) return false;
      const item = currentItem();
      if (event?.tiledImage && event.tiledImage !== item) return false;
      if (!isActiveTile(item, event?.tile, activeQuery)) return false;
      activeFailed = true;
      onActiveTileError?.(event);
      clearWatchdog();
      rendering = false;
      paintedQuery = null;
      drawnActive = false;
      dirtySinceDraw = false;
      fullyLoadedReady = false;
      if (!disposed && !rendering && pendingQuery !== null) {
        const next = pendingQuery;
        pendingQuery = null;
        pendingForce = false;
        beginReset(next);
      }
      return true;
    }

    function dispose() {
      disposed = true;
      rendering = false;
      pendingQuery = null;
      pendingForce = false;
      drawnActive = false;
      dirtySinceDraw = false;
      fullyLoadedReady = false;
      activeFailed = false;
      clearWatchdog();
    }

    return {
      init,
      getActiveQuery,
      isPainted(query) {
        // The scheduler also completes resets for offscreen or missing items.
        // A capture needs a draw containing tiles from this revision.
        return !disposed && drawnActive && paintedQuery === normalizeQuery(query);
      },
      isRendering,
      request,
      onTileLoaded,
      onTiledImageDrawn,
      onFullyLoadedChange,
      onTileLoadFailed,
      resetState,
      dispose,
    };
  }

  return {
    makeTileSource, flipAwareElementPoint, viewerElementToImagePoint,
    imageToViewerElementPoint, rectCornersToElementPoints, centerOnPreservingZoom,
    resetTiledImage, normalizeQuery, isActiveTile, createTileRefreshGate,
  };
});
