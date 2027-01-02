/* nd2wsi viewer ------------------------------------------------------------ */
"use strict";

/* Script errors in this pane go to the shell, which keeps them in the desktop
   app's session log. Reporting never throws and sends at most 20 a minute;
   errors from the scripts loaded before this one were held by
   early-errors-v1.js and are sent first. */
const paneErrorsSent = [];
function relayPaneError(kind, error, event = null) {
  try {
    if (window.parent === window) return false;
    const now = Date.now();
    while (paneErrorsSent.length && now - paneErrorsSent[0] >= 60000) paneErrorsSent.shift();
    if (paneErrorsSent.length >= 20) return false;
    paneErrorsSent.push(now);
    const text = (value, limit) => {
      try {
        return (typeof value === "string" ? value : value === undefined || value === null ? "" : String(value))
          .slice(0, limit);
      } catch (_error) {
        return "[unprintable]";
      }
    };
    window.parent.postMessage({
      nd2wsi: "client-error", kind,
      message: text(event?.message || error?.message || error, 2000),
      where: event?.filename ? text(`${event.filename}:${event.lineno || 0}:${event.colno || 0}`, 1000) : "",
      stack: text(typeof error?.stack === "string" ? error.stack : "", 8000),
    }, location.origin);
    return true;
  } catch (_error) {
    return false;
  }
}
window.addEventListener("error", (event) => relayPaneError("error", event.error, event));
window.addEventListener("unhandledrejection", (event) => relayPaneError("unhandledrejection", event.reason));
for (const early of window.Nd2EarlyErrors?.drain() || []) relayPaneError(early.kind, early.error, early.event);

window.Nd2ShortcutRouter?.localizeLabels(document);

const $ = (id) => document.getElementById(id);
const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
const fmtInt = (v) => Math.round(v).toLocaleString("en-US");
if (typeof crypto !== "undefined" && typeof crypto.randomUUID !== "function" &&
    typeof crypto.getRandomValues === "function") {
  crypto.randomUUID = () => {
    const bytes = crypto.getRandomValues(new Uint8Array(16));
    bytes[6] = (bytes[6] & 0x0f) | 0x40;
    bytes[8] = (bytes[8] & 0x3f) | 0x80;
    const hex = Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
    return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
  };
}

const state = {
  info: null,
  viewer: null,
  channels: [], // enabled channel indices
  soloPrevChannels: null, // channel visibility snapshot before Option/Alt-solo
  luts: [], // per channel {lo, hi, gamma}; null while at store defaults
  lutPersistence: null, // durable, source-bound display preferences
  lutWidgets: [], // canvas LUT widgets, aligned with luts
  undoStack: [], // bounded 50-step annotation & Astromap undo stack
  redoStack: [], // bounded 50-step redo stack
  historyApplying: false,
  shading: null, // committed, source-bound pyramid correction state
  shadingShellToken: null,
  shadingSeq: 0,
  shadingCommandSeq: -1,
  lutAutoRange: false, // ND2 opens fitted; axis navigation never changes contrast
  lutAutoPending: [], // one initial adjustment; manual edits always take priority
  fittingInitialLut: false, // true only during automatic first-open histogram fit
  syncChannelSwitches: null, // syncs channel switch buttons after programmatic changes
  roi: null, // {x, y, w, h} in level-0 pixels
  roiSite: null, // plate site that owns the ROI; null for WSI or no ROI
  roiOverlayEl: null, // projected SVG polygon in raw image coordinates
  tool: null, // null | "roi" | "measure" | "pin" | "box"
  renderScale: null, // chosen PNG/JPEG downsample; null = finest that fits
  astromap: { exporting: false, rows: new Map(), activeId: null, importSizeError: false },
  annotations: [], // {id, type: "line"|"pin"|"box", ...image coords, text}
  annPath: null, // sidecar file, reported by the server
  annSite: null, // plate site whose sidecar is displayed; null in the grid
  annReady: false, // sidecar load succeeded for the current annotation owner
  editingId: null,
  tempLine: null, // live ruler while dragging
  windows: null, // floating mac-window controllers
  inspect: null, // extended slide metadata, loaded when Slide Info first opens
  inspectLoading: false,
  plate: null, // {t, z, focus, playing, fps, k, ...} for a time series of sites
  annDirty: false, // an edit is waiting for the debounced save
  annRevision: 0,
  annServerRevision: null, // opaque file revision, separate from local edit counter
  annServerRevisions: new Map(), // URL -> revision from our GET/committed save only
  annContext: 0, // changes when a plate switches to another site's sidecar
  annSaveTail: Promise.resolve(),
  annFailedSaves: new Map(), // URL -> latest captured payload that still needs retry
  quitPreparing: false,
  quitRequestId: null,
  annLoadSeq: 0, // only the newest sidecar load may install its items
  tabCount: 0, // supplied by the same-origin shell for conditional Cmd+digit handling
  pixel: {
    hudVisible: false,
    cursor: null, // latest displayed-base coordinate and element position
    result: null,
    queued: null,
    inFlight: null,
    resultKey: null,
    requests: null,
    timer: null,
    lastStarted: 0,
    retryAfter: 0,
    failed: false,
  },
  histogram: {
    requests: null,
    timer: null,
    ready: false,
  },
  viewportRelay: {
    seq: 0,
    timer: null,
    suppressUntil: 0,
    reopening: false,
    contextChanging: false,
    displayRotation: 0,
    displayFlipped: false,
    commandGate: new window.Nd2SpatialPane.PaneCommandGate(crypto.randomUUID()),
    altHeld: false, // Option held: a drag adjusts the alignment instead of both views
    alignmentDrag: null,
    suppressAlignmentDragEnd: false,
    compare: null, // what the shell says about this pane's part in Compare
  },
  landmark: {
    active: false, // the shell asked for alignment points on this pane
    points: [], // level-0 image coordinates, in placement order
    needed: 4,
    clickToZoom: null, // OpenSeadragon setting restored when the mode ends
    editId: null,
    editRevision: -1,
    pointRevision: 0,
  },
  translucentSync: {
    launchSeq: 0,
    launchToken: null,
    generation: "",
    revision: 0,
    acceptedQuery: null,
    inflight: false,
    retryTimer: null,
    retryCount: 0,
  },
  tileRefreshGate: null,
  navRefreshPending: false,
  enhance2x: false,
  enhance2xRev: 1,
  enhance2xStatus: null,
  enhance2xPollTimer: null,
  enhance2xConfirmAction: null,
  enhance2xContextKey: null,
  maxZoomPct: null,
};
// Expose the viewer state handle for same-origin native shell/smoke checks
// without relying on CSP-disallowed `contentWindow.eval(...)`.
window.nd2ViewerState = state;

const plateMode = window.Nd2PlateMode.createMode({
  state, $, document, window,
  localStorage: typeof localStorage !== "undefined" ? localStorage : null,
  ResizeObserver: typeof ResizeObserver === "function" ? ResizeObserver : null,
  rawValueLabel, activeFrameParams, plateZText, renderParams, plateGroupKey,
  plateArrange, wirePlateViewMenu, applyPlateView,
  buildZSlider: () => buildZSlider(),
  buildTimeLine: () => buildTimeLine(),
  renderZSlider: () => renderZSlider(),
  renderTimeLine: () => renderTimeLine(),
  renderPlateAuto: () => renderPlateAuto(),
  setPlateAuto: (value) => setPlateAuto(value),
  wirePlateWheel, wirePlateKeys, paintPlate, setPlateFocus, updateReadout, showToast,
});
const {
  siteLabel, siteLabelText, fmtTickLabel, platePeriodMs, plateInspectionRows,
  platePlaneLabel, currentFocusSummary, plateFrameUrl, plateCellZoom, fmtHm,
  fmtPeriodWords, positionPlateViewMenu, setPlateViewMenuOpen,
  renderPlateViewMenu, layoutPlate,
} = plateMode;
Object.assign(window, {
  siteLabel, siteLabelText, fmtTickLabel, platePeriodMs, plateInspectionRows,
  platePlaneLabel, currentFocusSummary, plateFrameUrl, plateCellZoom, fmtHm,
  fmtPeriodWords, positionPlateViewMenu, setPlateViewMenuOpen,
  renderPlateViewMenu, layoutPlate,
});

const {
  setPlateZ, stepPlateZ, setPlateAuto, setPlateT,
  setPlatePlaying, pausePlatePlayback, buildZSlider, renderZSlider, buildTimeLine,
  renderTimeLine, renderPlateAuto, loadPlateFocus, pollPlateStatus,
} = window.Nd2PlateController.createController({
  state, $, clamp, plateZFor,
  plateZText, platePlaneNote, currentFocusSummary, plateGroupKey,
  platePeriodMs, rawValueLabel, fmtTickLabel, fmtHm,
  fmtPeriodWords, fmtInt, paintPlate, plateFrameChanged, plateFrameShown,
});

// Sidecar persistence: the debounced save, the serialized save queue,
// revision/context guards, failed-save recovery drafts and plate-site owner
// transitions live in annotation-store-v1.js. The store keeps its fields on
// `state` (state.ann*), so the rest of the pane reads them as before; only
// the store writes them. DOM and rendering stay here as callbacks, and the
// wrappers in the annotations section keep the historical function names.
const annotationStore = window.Nd2AnnotationStore.createStore({
  state,
  fetch: (url, init) => fetch(url, init),
  isLocked: () => annLocked(),
  activeFrame: () => activeFrameParams(),
  onStatus: (message) => setAnnStatus(message),
  onRender: () => { renderAnnotations(); rebuildAnnList(); },
  onScope: () => syncFrameScopedControls(),
  onEditorReset: () => { $("ann-editor").hidden = true; },
  onRecoveryNotice: () => updateAnnotationRecoveryNotice(),
  onSaveState: (event) => state.saveStatus?.report(event.channel, event),
  showSidecarNames: () => state.info?.window?.role === "agent",
});

let frameRequests = null;

window.nd2CaptureViewState = () => window.Nd2ViewState.capture(state);

function plateAnnotationScope() {
  return state.plate && state.info?.plate?.annotationScope === "plane" ? "plane" : "site";
}

// Read synchronously from this pane so a delayed viewport message cannot
// associate clicked landmarks with a different acquisition plane.
window.nd2DisplayedFrameKey = () => frameImageReady() ? activeFrameContext()?.key ?? null : null;

window.nd2CompareLandmarkSource = () => {
  const info = state.info;
  if (!info?.source_identity || !info.generation || info.storage === "overview-degraded" ||
      !frameImageReady()) return null;
  const plane = state.plate ? activeFrameParams() : (info.selection || {});
  if (!plane) return null;
  return {
    identity: info.source_identity, generation: info.generation, series: info.seriesIndex ?? 0,
    plane: [plane.t ?? 0, plane.p ?? 0, plane.z_resolved ?? plane.z ?? 0],
    size: [info.width, info.height], umPerPixelXY: info.pixelSizeUm
      ? [info.pixelSizeUm[1], info.pixelSizeUm[0]] : null,
  };
};

// Copy display state and enabled Astromap regions; never edit source annotations.
function captureTranslucentView() {
  if (state.quitPreparing) throw new Error("The viewer is closing");
  if (!state.info) throw new Error("Open an image first");
  if (state.plate && !activeFrameParams()) throw new Error("Choose a site before opening the translucent viewer");
  if (!spatialImageReady()) throw new Error("Wait for the image to finish opening");
  const viewport = state.viewer.viewport;
  const center = viewport.viewportToImageCoordinates(viewport.getCenter(true));
  const annotationScope = typeof plateAnnotationScope === "function"
    ? plateAnnotationScope()
    : (state.plate && state.info?.plate?.annotationScope === "plane" ? "plane" : "site");
  const snapshot = {
    version: 1, query: tileQuery(), center: [center.x, center.y],
    zoom: viewport.viewportToImageZoom(viewport.getZoom(true)),
    rotation: viewport.getRotation(), flip: viewport.getFlip(),
    ...(annotationScope === "plane" ? { annotation_scope: "plane" } : {}),
  };
  const ownerReady = Boolean(state.annReady && annotationOwnerReady());
  const hasBounds = Number.isFinite(state.info?.width) && Number.isFinite(state.info?.height);
  const maxW = hasBounds ? Math.max(0, state.info.width) : 0;
  const maxH = hasBounds ? Math.max(0, state.info.height) : 0;
  const astromapRois = ownerReady
    ? state.annotations
      .filter(item => item.type === "box" && item.astromap === true)
      .map((item, pos) => ({ item, number: pos + 1 }))
      .filter(({ item }) => item.astromapEnabled !== false &&
        Number.isFinite(item.x) && Number.isFinite(item.y) &&
        Number.isFinite(item.w) && Number.isFinite(item.h) &&
        item.w > 0 && item.h > 0 &&
        (hasBounds || (item.x >= 0 && item.y >= 0)))
      .map(({ item, number }) => {
        if (!hasBounds) return { item, number, x: item.x, y: item.y, w: item.w, h: item.h };
        const x0 = Math.max(0, Math.min(maxW, item.x));
        const y0 = Math.max(0, Math.min(maxH, item.y));
        const x1 = Math.max(0, Math.min(maxW, item.x + item.w));
        const y1 = Math.max(0, Math.min(maxH, item.y + item.h));
        return { item, number, x: x0, y: y0, w: x1 - x0, h: y1 - y0 };
      })
      .filter(({ w, h }) => w > 0 && h > 0)
      .slice(0, 2000)
    : [];
  if (astromapRois.length) {
    snapshot.rois = astromapRois.map(({ item, number, x, y, w, h }, index) => ({
      x, y, w, h,
      index: index + 1,
      label: String(item.text || item.astromapImportIndex || number).slice(0, 4096),
    }));
    const selected = astromapRois.findIndex(({ item }) => item.id === state.astromap.activeId);
    if (selected >= 0) snapshot.roiIndex = selected;
  }
  if (ownerReady) {
    snapshot.laser_items = state.annotations
      .filter(item => window.Nd2SlacsLaser?.laser ? window.Nd2SlacsLaser.laser(item)
        : (item?.slacs?.kind === "laser_shot" || item?.kind === "laser_shot"))
      .map(item => {
        const shots = Number.isSafeInteger(item.slacs?.shots) && item.slacs.shots > 0 ? item.slacs.shots : 1;
        const text = String(item.text ?? item.label ?? "");
        const base = {
          id: String(item.id || ""),
          kind: "laser_shot",
          type: item.type === "geojson" ? "geojson" : "box",
          text,
          label: String(item.label ?? item.text ?? ""),
          note: String(item.note ?? ""),
          color: String(item.color || "#a0a6ae"),
          slacs: {
            kind: "laser_shot",
            shots,
            ...(Number.isSafeInteger(item.slacs?.isolation) && item.slacs.isolation > 0
              ? { isolation: item.slacs.isolation } : {}),
          },
        };
        if (item.type === "geojson" && item.geojson) {
          return { ...base, geojson: JSON.parse(JSON.stringify(item.geojson)) };
        }
        return {
          ...base,
          x: Number(item.x), y: Number(item.y), w: Number(item.w), h: Number(item.h),
          ...(item.geojson ? { geojson: JSON.parse(JSON.stringify(item.geojson)) } : {}),
        };
      });
  }
  return snapshot;
}

const TRANSLUCENT_RETRY_DELAYS_MS = [150, 350, 750, 1500];

function cancelTranslucentRetry(sync = state.translucentSync) {
  if (!sync) return;
  if (sync.retryTimer != null && typeof clearTimeout === "function") {
    clearTimeout(sync.retryTimer);
  }
  sync.retryTimer = null;
}

function openTranslucentViewer() {
  if (state.translucentOpening) return Promise.resolve(false);
  state.translucentOpening = true;
  postViewportState("tools");
  return (async () => {
    try {
      const native = (window.parent !== window ? window.parent : window).pywebview?.api;
      if (typeof native?.open_translucent_viewer !== "function") {
        throw new Error("The translucent viewer is available in the desktop app");
      }
      const snapshot = captureTranslucentView();
      const sync = state.translucentSync;
      const openedQuery = typeof displayQuery === "function" ? displayQuery() : null;
      const openedGen = state.info?.generation || "";
      let seq = 0;
      if (sync) {
        if (typeof cancelTranslucentRetry === "function") cancelTranslucentRetry(sync);
        else if (sync.retryTimer != null && typeof clearTimeout === "function") {
          clearTimeout(sync.retryTimer);
          sync.retryTimer = null;
        }
        seq = ++sync.launchSeq;
        sync.launchToken = null;
        sync.generation = "";
        sync.revision = 0;
        sync.acceptedQuery = null;
        sync.inflight = false;
        sync.retryCount = 0;
      }
      const result = await native.open_translucent_viewer(currentSlideSid(), snapshot);
      if (!result?.ok) {
        if (result?.reason === "another_open" && window.parent !== window) {
          window.parent.postMessage({ nd2wsi: "translucent-refused", version: VIEWPORT_PROTOCOL_VERSION,
            sid: currentSlideSid() }, location.origin);
          return false;
        }
        throw new Error(result?.message || "Could not open the translucent viewer");
      }
      if (result.launch_token && sync && sync.launchSeq === seq &&
          !state.quitPreparing && (state.info?.generation || "") === openedGen) {
        sync.launchToken = result.launch_token;
        sync.generation = openedGen;
        sync.revision = 0;
        sync.acceptedQuery = openedQuery;
        sync.retryCount = 0;
        if (typeof displayQuery === "function" && displayQuery() !== openedQuery &&
            typeof publishTranslucentDisplay === "function") {
          publishTranslucentDisplay();
        }
      } else if (result?.launch_token && (state.info?.generation || "") !== openedGen) {
        if (typeof expireTranslucentSync === "function") {
          expireTranslucentSync(result.launch_token, 0);
        }
      }
      return true;
    } catch (error) {
      showToast(error.message || "Could not open the translucent viewer");
      return false;
    } finally {
      state.translucentOpening = false;
      postViewportState("tools");
    }
  })();
}

function clearTranslucentSync() {
  const sync = state.translucentSync;
  if (!sync) return;
  if (typeof cancelTranslucentRetry === "function") cancelTranslucentRetry(sync);
  else if (sync.retryTimer != null && typeof clearTimeout === "function") {
    clearTimeout(sync.retryTimer);
    sync.retryTimer = null;
  }
  sync.launchSeq += 1;
  sync.launchToken = null;
  sync.generation = "";
  sync.revision = 0;
  sync.acceptedQuery = null;
  sync.inflight = false;
  sync.retryTimer = null;
  sync.retryCount = 0;
}

function expireTranslucentSync(tokenOverride = null, revOverride = null) {
  const sync = state.translucentSync;
  const token = tokenOverride ?? sync?.launchToken ?? null;
  const baseRev = revOverride ?? sync?.revision ?? 0;
  const rev = Math.max(1, (Number.isSafeInteger(baseRev) ? baseRev : 0) + 1);
  if (typeof clearTranslucentSync === "function") clearTranslucentSync();
  if (!token) return;
  const native = (window.parent !== window ? window.parent : window).pywebview?.api;
  if (typeof native?.update_translucent_display !== "function") return;
  try {
    Promise.resolve(
      native.update_translucent_display(currentSlideSid(), token, rev, "")
    ).catch(() => {});
  } catch (_) {
    // Best-effort expiry notification; sync is already cleared.
  }
}

function publishTranslucentDisplay({ isRetry = false } = {}) {
  const sync = state.translucentSync;
  if (!sync || !sync.launchToken || state.quitPreparing) return;
  if (!isRetry) {
    if (typeof cancelTranslucentRetry === "function") cancelTranslucentRetry(sync);
    else if (sync.retryTimer != null && typeof clearTimeout === "function") {
      clearTimeout(sync.retryTimer);
      sync.retryTimer = null;
    }
    sync.retryCount = 0;
  }
  if ((state.info?.generation || "") !== sync.generation) {
    if (typeof expireTranslucentSync === "function") expireTranslucentSync();
    else clearTranslucentSync();
    return;
  }
  const desired = displayQuery();
  if (!sync.inflight && desired === sync.acceptedQuery) return;
  if (sync.inflight) return;
  const native = (window.parent !== window ? window.parent : window).pywebview?.api;
  if (typeof native?.update_translucent_display !== "function") return;
  sync.inflight = true;
  const drainSeq = sync.launchSeq;
  const retryDelays = typeof TRANSLUCENT_RETRY_DELAYS_MS !== "undefined"
    ? TRANSLUCENT_RETRY_DELAYS_MS
    : [150, 350, 750, 1500];
  let shouldRetry = false;
  (async () => {
    try {
      while (sync.launchSeq === drainSeq && sync.launchToken && !state.quitPreparing) {
        if ((state.info?.generation || "") !== sync.generation) {
          if (typeof expireTranslucentSync === "function") expireTranslucentSync();
          else clearTranslucentSync();
          break;
        }
        const target = displayQuery();
        if (target === sync.acceptedQuery) break;
        const rev = ++sync.revision;
        const token = sync.launchToken;
        let res;
        try {
          res = await native.update_translucent_display(currentSlideSid(), token, rev, target);
        } catch (_) {
          shouldRetry = true;
          break;
        }
        if (sync.launchSeq !== drainSeq || sync.launchToken !== token) break;
        if (res?.ok === true) {
          sync.acceptedQuery = target;
          sync.retryCount = 0;
          if (typeof cancelTranslucentRetry === "function") cancelTranslucentRetry(sync);
          continue;
        }
        if (res?.closed || res?.stale || res?.stale_generation) {
          clearTranslucentSync();
          break;
        }
        if (res?.invalid || res?.invalid_query) {
          if (typeof cancelTranslucentRetry === "function") cancelTranslucentRetry(sync);
          sync.retryCount = 0;
          if (displayQuery() !== target) continue;
          break;
        }
        shouldRetry = true;
        break;
      }
    } finally {
      if (sync.launchSeq === drainSeq) {
        sync.inflight = false;
        if (sync.launchToken && (state.info?.generation || "") !== sync.generation) {
          if (typeof expireTranslucentSync === "function") expireTranslucentSync();
          else clearTranslucentSync();
        } else if (
          shouldRetry &&
          sync.launchToken &&
          !state.quitPreparing &&
          displayQuery() !== sync.acceptedQuery &&
          (sync.retryCount || 0) < retryDelays.length &&
          typeof setTimeout === "function"
        ) {
          if (typeof cancelTranslucentRetry === "function") cancelTranslucentRetry(sync);
          const attempt = sync.retryCount || 0;
          sync.retryCount = attempt + 1;
          const delay = retryDelays[attempt];
          sync.retryTimer = setTimeout(() => {
            sync.retryTimer = null;
            if (sync.launchSeq === drainSeq && sync.launchToken && !state.quitPreparing) {
              publishTranslucentDisplay({ isRetry: true });
            }
          }, delay);
        }
      }
    }
  })();
}

function wireShellToolState() {
  let wasHidden = state.windows.info.isHidden();
  const observer = new MutationObserver(() => {
    const hidden = state.windows.info.isHidden();
    if (wasHidden === hidden) return;
    wasHidden = hidden;
    postViewportState("tools");
  });
  observer.observe($("win-info"), { attributes: true, attributeFilter: ["class"] });
  window.addEventListener("pagehide", () => observer.disconnect(), { once: true });
}

init().catch((e) => {
  $("boot").textContent = "failed to load: " + e.message;
});

// Every pagehide listener in this pane is a one-shot teardown: the save
// tracker, the minute retry and the LUT and shading controllers are gone
// afterwards. A pane the browser restores from its back/forward cache would
// come back with those already disposed and silently stop saving, so it
// loads afresh instead.
function reloadIfRestoredFromCache(event) {
  if (event.persisted) location.reload();
}
window.addEventListener("pageshow", reloadIfRestoredFromCache);

async function init() {
  const res = await fetch("api/info");
  if (!res.ok) throw new Error("info endpoint returned " + res.status);
  state.info = await res.json();
  const info = state.info;
  state.channels = info.channels.map((_, i) => i);
  state.luts = info.channels.map(() => null);
  state.lutWidgets = [];
  // before the persistence controllers register their pagehide disposers, so
  // the keepalive flush in wireAutoSave() runs ahead of them
  wireAutoSave();
  await initializeDisplayLuts();
  const LatestRequestGate = window.Nd2LatestRequest && window.Nd2LatestRequest.LatestRequestGate;
  if (!LatestRequestGate) throw new Error("latest-request helper did not load");
  state.pixel.requests = new LatestRequestGate();
  state.histogram.requests = new LatestRequestGate();
  frameRequests = createFrameRequests();

  if (info.kind === "plate" && info.plate) {
    state.plate = {
      t: 0,
      z: clamp(Number(info.plate.zHome) || 0, 0, Math.max(0, info.plate.Z - 1)),
      focus: Number(info.plate.P) === 1 ? 0 : null, // a single-position stack opens focused
      playing: false,
      fps: 8,
      k: 8, // reduction of the grid frames; 4 when the cells grow past 260 px
      timer: null,
      everFocused: false,
      stale: false, // the hidden viewer still shows an older frame
      placed: [], // sites sorted by row then col of the current arrangement
      transposed: true, // conditions as rows; the button flips it, remembered
      auto: false, // every site shows its own sharpest plane
      focusMap: null, // {best: [[z per site] per time point], measured, total}
      loaded: new Map(), // "t/<plane>" -> the site frames that have arrived
      view: {
        siteLabels: null, // decided after the site-name pattern is known
        timeline: Number(info.plate.T) > 1,
        zAxis: Number(info.plate.Z) > 1,
      },
    };
  }

  document.title = info.name + " — nd2wsi-viewer";
  $("file-name").textContent = info.name;
  fillContextBadges(info);
  wireEarlyInputGuards();
  wireScenePicker();
  $("plane-note").textContent = planeNote(info);

  const dpr = window.devicePixelRatio || 1;
  if (dpr > 1) {
    $("hw-cell").hidden = false;
    $("hw-val").textContent = "Retina " + (Math.round(dpr * 10) / 10) + "×";
  }

  buildWindows();
  wireSlideInspector();
  wireTheme();
  wireShortcutModal();
  wireDragForward();
  buildChannelPanel();
  buildLevelLamps();
  hydrateMaxZoomSetting();
  buildViewer();
  wireAnnotationPointer();
  wireZoomMaxPopover();
  wireEnhance2x();
  wireAstromapKeys();
  wireShellToolState();
  buildPlate();
  if (state.plate) pollPlateStatus();
  wireCompareRelay();
  initializeShadingCorrection();
  wireTools();
  wireAstromap();
  wireViewBookmarks();
  syncFrameScopedControls();
  wireKeys();
  loadAnnotations();
  if (annLocked()) {
    for (const id of ["tool-measure", "tool-pin", "tool-box", "ann-open"]) {
      const el = $(id);
      if (el) {
        el.disabled = true;
        el.title = "The source file is missing; annotation is locked";
      }
    }
    setAnnStatus("Annotation locked: source file missing");
  }
}

function wireEarlyInputGuards() {
  if (!state.quitBlockersWired) {
    state.quitBlockersWired = true;
    for (const kind of ["pointerdown", "keydown", "beforeinput", "wheel"]) {
      window.addEventListener(kind, (event) => {
        if (!state.quitPreparing && !state.sceneSwitching) return;
        event.preventDefault();
        event.stopImmediatePropagation();
      }, true);
    }
  }
  if (!state.modalKeyGuardWired) {
    state.modalKeyGuardWired = true;
    window.addEventListener("keydown", (ev) => {
      const lutDialog = typeof $ === "function" ? $("lut-dialog") : null;
      const enhDialog = typeof $ === "function" ? $("enhance-confirm") : null;
      const activeDialog = lutDialog?.open ? lutDialog : (enhDialog?.open ? enhDialog : null);
      if (activeDialog) {
        // Keep all viewer/plate/compare shortcuts blocked while a native
        // modal <dialog> is open, while allowing typing, Tab, Enter, and Escape
        // inside the dialog itself.
        if (!activeDialog.contains?.(ev.target) && ev.key !== "Escape" && ev.key !== "Tab") {
          ev.preventDefault();
        }
        ev.stopImmediatePropagation();
        return;
      }
      const shortcutModal = typeof $ === "function" ? $("shortcuts-modal") : null;
      if (shortcutModal && !shortcutModal.hidden) {
        const shortcuts = window.Nd2ShortcutRouter;
        if (ev.key === "Escape" || shortcuts?.isShortcutHelpEvent?.(ev)) {
          ev.preventDefault();
          ev.stopImmediatePropagation();
          if (typeof setShortcutModalOpen === "function") setShortcutModalOpen(false);
          else shortcutModal.hidden = true;
          return;
        }
        if (ev.key === "Tab") {
          ev.preventDefault();
          ev.stopImmediatePropagation();
          $("shortcuts-close")?.focus?.({ preventScroll: true });
          return;
        }
        if (shortcuts?.isNewWindowShortcut?.(ev)) return;
        if ((ev.key === "Enter" || ev.key === " ") &&
            ev.target?.closest?.("#shortcuts-modal button, #shortcuts-modal a")) {
          ev.stopImmediatePropagation();
          return;
        }
        if (["ArrowUp", "ArrowDown", "PageUp", "PageDown", "Home", "End"].includes(ev.key)) {
          ev.stopImmediatePropagation();
          return;
        }
        ev.preventDefault();
        ev.stopImmediatePropagation();
      }
    }, true);
  }
}

function initializeShadingCorrection() {
  state.shading = window.Nd2ShadingCorrection.createController({
    readContext: activeFrameContext,
    fetch: (...args) => fetch(...args),
    isBlocked: () => state.quitPreparing || !spatialImageReady(),
    onState: () => { postShadingState(); renderPixelInspector(); },
    onError: showToast,
    onNotice: showToast,
    onGeneration: refreshShadingPyramid,
  });
  state.shading.load();
  window.addEventListener("pagehide", () => state.shading.dispose(), { once: true });
}

async function refreshShadingPyramid(generation, captured) {
  const info = state.info;
  if (activeFrameContext()?.key !== captured.key) return;
  const response = await fetch("api/info", { cache: "no-store" });
  if (!response.ok) throw new Error("Could not load the rebuilt pyramid (HTTP " + response.status + ")");
  const next = await response.json();
  if (state.info !== info || activeFrameContext()?.key !== captured.key) return;
  if (next.generation !== generation) throw new Error("The pyramid changed again while loading; retrying");
  if (next.width !== info.width || next.height !== info.height || next.kind !== info.kind ||
      !Array.isArray(next.channels) || next.channels.length !== info.channels.length ||
      next.channels.some((channel, index) => channel.label !== info.channels[index].label)) {
    throw new Error("The rebuilt pyramid does not match this slide's geometry or channels");
  }
  // Preserve effective LUT values and existing channel object references
  // (held by LUT widgets and swatch buttons) even if a channel uses defaults.
  const prevChannels = info.channels;
  const discrete = /^(?:u?int\d+|bool|[<>=|]?[iu]\d+)$/.test(String(next.dtype || info.dtype || "").trim());
  prevChannels.forEach((channel, index) => {
    const updated = next.channels?.[index];
    if (!state.luts[index]) {
      const candidate = window.Nd2LutTransfer.currentLut(channel, null);
      if (discrete && candidate.hi - candidate.lo < 1 && updated?.window &&
          (candidate.lo !== updated.window.start || candidate.hi !== updated.window.end)) {
        state.luts[index] = null;
      } else {
        state.luts[index] = candidate;
      }
    }
  });
  const nextChannels = next.channels;
  Object.assign(info, next);
  info.channels = prevChannels;
  prevChannels.forEach((channel, index) => {
    const updated = nextChannels[index];
    if (!updated) return;
    const prevColor = channel.color;
    const prevMeta = channel.metadataColor;
    // Swatch button references live in channelSwatchButtons (WeakMap keyed by channel)
    // so Object.assign preserves them without attaching DOM nodes onto state.info.
    Object.assign(channel, updated);
    if (prevMeta) channel.metadataColor = prevMeta;
    if (prevColor) channel.color = prevColor;
    state.lutWidgets?.[index]?.setDefaultWindow?.(updated.window);
  });
  state.lutAutoPending.fill(false);
  frameRequests?.pixels.invalidate(true);
  frameRequests?.histograms.schedule(0);
  state.inspect = null;
  if (state.windows?.info && !state.windows.info.isHidden()) loadSlideInspector(true);
  $("level-lamps").replaceChildren();
  buildLevelLamps();
  updateScaleStrip();
  if (typeof expireTranslucentSync === "function") expireTranslucentSync();
  else if (typeof clearTranslucentSync === "function") clearTranslucentSync();
  state.enhance2x = false;
  state.enhance2xStatus = null;
  state.enhance2xContextKey = null;
  if (typeof renderEnhance2xControls === "function") renderEnhance2xControls();
  // The coordinate system is unchanged. Keep camera, orientation, ROI and
  // current annotation objects; only invalidate the old pyramid's requests.
  const opened = await reopenPreservingView(true);
  if (!opened) throw new Error("The rebuilt pyramid could not be displayed");
  if (typeof syncEnhance2xForFrame === "function") syncEnhance2xForFrame();
}

function postShadingState() {
  if (window.parent === window || !state.shading || !state.shadingShellToken) return;
  window.parent.postMessage({
    nd2wsi: "shading-state", version: VIEWPORT_PROTOCOL_VERSION,
    ...state.shading.snapshot(), sid: currentSlideSid(),
    paneInstanceId: state.viewportRelay.commandGate.paneInstanceId,
    shellToken: state.shadingShellToken, seq: ++state.shadingSeq,
    blocked: state.quitPreparing || !spatialImageReady(),
  }, location.origin);
}

function receiveShadingCommand(message) {
  if (message.sid !== currentSlideSid()) return;
  if (message.nd2wsi === "shading-status-request") {
    if (typeof message.shellToken !== "string" || !message.shellToken) return;
    state.shadingShellToken = message.shellToken;
    postShadingState();
  } else if (message.nd2wsi === "shading-command") {
    if (message.shellToken !== state.shadingShellToken ||
        message.paneInstanceId !== state.viewportRelay.commandGate.paneInstanceId ||
        !Number.isSafeInteger(message.commandSeq) || message.commandSeq <= state.shadingCommandSeq) return;
    const status = state.shading?.snapshot();
    if (message.action === "dismiss") {
      if (status?.outcome && status.contextKey === message.contextKey) {
        state.shadingCommandSeq = message.commandSeq;
        state.shading.dismissOutcome(message.contextKey);
      } else postShadingState();
      return;
    }
    if (!status || window.Nd2ShadingCorrection.nextAction(status) !== message.action ||
        status.contextKey !== message.contextKey ||
        (message.action !== "cancel" && (message.confirmed !== true ||
          status.generation !== message.generation || status.state !== message.state))) {
      postShadingState();
      return;
    }
    if (message.action === "start") {
      const method = message.method === undefined ? "bffree" : message.method;
      if (!window.Nd2ShadingCorrection.methodSupport(status, method).supported) {
        postShadingState();
        return;
      }
      state.shadingCommandSeq = message.commandSeq;
      state.shading?.activate(message.action, message.contextKey, true, method);
    } else {
      state.shadingCommandSeq = message.commandSeq;
      state.shading?.activate(message.action, message.contextKey, message.confirmed === true);
    }
  }
}

async function initializeDisplayLuts() {
  if (Array.isArray(state.info?.channels)) {
    state.info.channels.forEach((ch) => {
      if (ch && typeof ch.color === "string" && !ch.metadataColor) {
        ch.metadataColor = ch.color.replace(/^#/, "").toUpperCase();
      }
    });
  }
  state.lutPersistence = window.Nd2LutPersistence.createController({
    info: state.info,
    readLuts: () => {
      const channels = state.info?.channels;
      if (!Array.isArray(channels)) return state.luts;
      const activeChannels = Array.isArray(state.soloPrevChannels) && state.soloPrevChannels.length
        ? state.soloPrevChannels : state.channels;
      const visibleSet = Array.isArray(activeChannels) ? new Set(activeChannels) : null;
      const customColors = state.info?.rgb ? channels.map(() => "") : channels.map((ch) => {
        const cur = typeof ch?.color === "string" ? ch.color.replace(/^#/, "").toUpperCase() : "";
        const meta = typeof ch?.metadataColor === "string"
          ? ch.metadataColor.replace(/^#/, "").toUpperCase() : cur;
        return /^[0-9A-F]{6}$/.test(cur) && /^[0-9A-F]{6}$/.test(meta) && cur !== meta ? cur : "";
      });
      const hasHidden = visibleSet !== null && channels.some((_, i) => !visibleSet.has(i));
      if (!customColors.some(Boolean) && !hasHidden) return state.luts;
      return channels.map((ch, i) => {
        const base = state.luts[i];
        const hidden = visibleSet !== null && !visibleSet.has(i);
        if (!customColors[i] && !hidden) return base;
        const lut = window.Nd2LutTransfer.currentLut(ch, base);
        const entry = { ...lut };
        if (customColors[i]) entry.color = customColors[i];
        if (hidden) entry.visible = false;
        return entry;
      });
    },
    fetch: (...args) => fetch(...args),
    reportError: (message) => showToast(String(message)),
    onSaveState: (event) => state.saveStatus?.report(event.channel, event),
  });
  const saved = await state.lutPersistence.load();
  if (saved) {
    if (Array.isArray(saved)) {
      const hasVisibility = saved.some((entry) => entry && entry.visible === false);
      if (Array.isArray(state.channels) || hasVisibility) {
        const restoredChannels = [];
        saved.forEach((entry, i) => {
          if (!entry || entry.visible !== false) restoredChannels.push(i);
        });
        if (restoredChannels.length) {
          state.channels = restoredChannels;
          state.soloPrevChannels = null;
        }
      }
      if (saved.some((entry) => entry && (typeof entry.color === "string" || Object.hasOwn(entry, "visible")))) {
        state.luts = saved.map((entry, i) => {
          if (!entry) return entry;
          if (!state.info?.rgb && typeof entry.color === "string" && entry.color && state.info?.channels?.[i]) {
            state.info.channels[i].color = entry.color.replace(/^#/, "").toUpperCase();
          }
          if (typeof entry.color === "string" || Object.hasOwn(entry, "visible")) {
            const { color: _color, visible: _visible, ...rest } = entry;
            return rest;
          }
          return entry;
        });
      } else {
        state.luts = saved;
      }
    } else {
      state.luts = saved;
    }
  }
  // An explicit renderer handoff represents the view the user just left.
  // It overrides persisted values; both take precedence over initial Auto.
  const handoffApi = window.parent && window.parent !== window ? window.parent.pywebview?.api : null;
  if (handoffApi?.initial_view_state) {
    const display = await handoffApi.initial_view_state(currentSlideSid());
    if (display) {
      window.Nd2ViewState.applyDisplay(state, display);
      state.initialViewHandoff = display;
      state.lutHandoffOutsideSavedRange = !state.luts.every((lut, i) =>
        window.Nd2LutTransfer.fitsChannel(state.info.channels[i], lut, state.info.dtype)) ||
        (Array.isArray(state.channels) && state.channels.length === 0);
      if (state.lutHandoffOutsideSavedRange) {
        showToast("This Metal LUT remains visible but is outside the standard viewer's saved range. Adjust the LUTs here to remember them.");
      } else state.lutPersistence.changed();
    }
  }
  initializeLutAuto();
  // Tab close, native quit and updates await flush before the page is removed.
  window.addEventListener("pagehide", () => state.lutPersistence.dispose(), { once: true });
}

function initializeLutAuto() {
  // A single-channel 16-bit PNG is fitted like an ND2/CZI/LIF channel; RGB images
  // keep their fixed 0-255 axis.
  const fitted = /\.nd2$/i.test(String(state.info.name || "")) ||
    (/\.(czi|lif)$/i.test(String(state.info.name || "")) && !state.info.rgb) ||
    (!!state.info.raster && !state.info.rgb);
  state.lutAutoRange = fitted;
  state.lutAutoPending = state.info.channels.map((_, i) =>
    fitted && !state.initialViewHandoff && !state.luts[i]);
}

function acceptLutHistograms(channels) {
  if (state.quitPreparing) return;
  channels.forEach((histogram, i) => {
    const widget = state.lutWidgets[i];
    if (!widget || !widget.setHistogram(histogram)) return;
    if (state.lutAutoPending[i]) {
      state.lutAutoPending[i] = false;
      state.fittingInitialLut = true;
      try {
        widget.auto();
      } finally {
        state.fittingInitialLut = false;
      }
    }
  });
}

function createFrameRequests() {
  const shared = {
    readContext: activeFrameContext, matchesResponse: responseMatchesFrameContext,
    appendFrameParams, isAbortError: window.Nd2LatestRequest.isAbortError,
    fetch: (...args) => fetch(...args),
  };
  return {
    histograms: window.Nd2FrameData.createHistogramController({
      ...shared, state: state.histogram, onClear: clearHistograms,
      onStatus(status) { setHistogramReady(status === "ready", false, status); },
      onHistograms(channels) {
        acceptLutHistograms(channels);
      },
    }),
    pixels: window.Nd2FrameData.createPixelProbeController({
      ...shared, state: state.pixel, onRender: renderPixelInspector,
      onClearCursor() {
        $("pos-um").textContent = "–";
        $("pos-px").textContent = "–";
        $("pos-px").title = "";
      },
    }),
  };
}

function resolveSceneUrl(res) {
  const rawUrl = typeof res?.url === "string" && res.url ? res.url : null;
  const sid = typeof res?.sid === "string" && /^[A-Za-z0-9_-]{1,64}$/.test(res.sid) ? res.sid : null;
  const path = typeof location !== "undefined" ? String(location.pathname || "") : "";
  const idx = path.indexOf("/s/");
  const rawPrefix = idx > 0 ? path.slice(0, idx) : "";
  const prefix = /^\/[A-Za-z0-9._~%-]+$/.test(rawPrefix) ? rawPrefix : "";
  if (rawUrl && /^(\/[A-Za-z0-9._~%-]+)?\/s\/[A-Za-z0-9_-]+\/$/.test(rawUrl)) {
    if (prefix && rawUrl.startsWith("/s/")) return prefix + rawUrl;
    return rawUrl;
  }
  return sid ? prefix + "/s/" + encodeURIComponent(sid) + "/" : "";
}

function setScenePickerOpen(open) {
  const picker = $("scene-picker");
  const btn = $("scene-picker-btn");
  const menu = $("scene-picker-menu");
  if (!picker || !btn || !menu) return;
  const show = Boolean(open) && !picker.hidden && !btn.disabled;
  menu.hidden = !show;
  btn.setAttribute("aria-expanded", String(show));
  if (show && typeof btn.getBoundingClientRect === "function") {
    const r = btn.getBoundingClientRect();
    const vw = typeof window !== "undefined" && window.innerWidth ? window.innerWidth : 1024;
    const width = menu.offsetWidth || 280;
    menu.style.left = Math.max(8, Math.min(vw - width - 8, r.left)) + "px";
    menu.style.top = Math.max(8, r.bottom + 6) + "px";
    const selected = menu.querySelector?.('[aria-selected="true"]') || menu.querySelector?.(".scene-picker-item");
    selected?.focus?.({ preventScroll: true });
  }
}

async function selectScene(seriesIndex, bookmark = null) {
  const info = state.info;
  if (!info || state.quitPreparing || state.sceneSwitching) return false;
  const currentIndex = Number.isInteger(info.seriesIndex)
    ? info.seriesIndex : Number(info.selection?.p || 0);
  if (!Number.isInteger(seriesIndex) || seriesIndex < 0 || seriesIndex === currentIndex) {
    setScenePickerOpen(false);
    return false;
  }
  const btn = $("scene-picker-btn");
  state.sceneSwitching = true;
  setScenePickerOpen(false);
  if ($("ann-editor") && !$("ann-editor").hidden) closeEditor(true);
  state.cancelToolDrag?.();
  state.cancelAnnotationDrag?.();
  if (btn) {
    btn.disabled = true;
    btn.textContent = `Opening ${seriesIndex + 1} / ${info.seriesCount}…`;
  }
  const flushDirtyState = async () => {
    if (typeof annotationStore !== "undefined" && annotationStore?.flushForUpdate) {
      await annotationStore.flushForUpdate();
    } else if (typeof saveAnnotations === "function" && state.annDirty) {
      await saveAnnotations();
      if (state.annDirty) {
        throw new Error("Could not save unsaved annotations before switching series");
      }
    }
    if (state.lutPersistence?.isDirty?.()) {
      await state.lutPersistence.flush();
      if (state.lutPersistence?.isDirty?.()) {
        throw new Error("Could not save LUT adjustments before switching series");
      }
    }
  };
  try {
    await flushDirtyState();
    const response = await fetch("api/select-scene", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ series: seriesIndex }),
    });
    const data = await response.json();
    if (!response.ok || data?.ok === false || (!data?.sid && !data?.url)) {
      throw new Error(data?.error || `HTTP ${response.status}`);
    }
    if (state.quitPreparing) {
      state.sceneSwitching = false;
      renderScenePicker(info);
      return false;
    }
    const targetUrl = resolveSceneUrl(data);
    if (!targetUrl) {
      throw new Error("Invalid scene target URL");
    }
    if (bookmark) {
      const targetInfo = await fetch(targetUrl + "api/info", { cache: "no-store" });
      if (!targetInfo.ok) throw new Error("Cannot read the bookmarked series.");
      window.Nd2ViewBookmarks.checkTarget(bookmark, await targetInfo.json());
    }
    // Re-flush after opening and validating the target; an in-flight save
    // may have dirtied annotations/LUTs since the first flush.
    await flushDirtyState();
    if (state.quitPreparing) { state.sceneSwitching = false; return false; }
    if (typeof clearTranslucentSync === "function") clearTranslucentSync();
    if (typeof window !== "undefined" && window.parent && window.parent !== window) {
      window.parent.postMessage({
        nd2wsi: "scene-selected",
        version: VIEWPORT_PROTOCOL_VERSION,
        oldSid: currentSlideSid(),
        sid: data.sid,
        name: data.name || info.name,
        url: targetUrl,
        ...(bookmark ? { bookmark } : {}),
      }, location.origin);
    } else if (typeof window !== "undefined" && window.location?.replace) {
      let next = targetUrl;
      if (bookmark) {
        const key = crypto.randomUUID();
        sessionStorage.setItem("nd2wsi.bookmark." + key, JSON.stringify(bookmark));
        next += "#bookmark=" + key;
      }
      window.location.replace(next);
    }
    return true;
  } catch (error) {
    state.sceneSwitching = false;
    showToast("Could not switch series: " + (error?.message || error));
    renderScenePicker(info);
    return false;
  }
}

function renderScenePicker(info = state.info) {
  const picker = $("scene-picker");
  const btn = $("scene-picker-btn");
  const menu = $("scene-picker-menu");
  if (!picker || !btn || !menu) return;
  const list = Array.isArray(info?.seriesList) ? info.seriesList : [];
  const count = Number(info?.seriesCount) || list.length;
  if (!(count > 1 && list.length > 1)) {
    picker.hidden = true;
    menu.hidden = true;
    return;
  }
  const currentIndex = Number.isInteger(info.seriesIndex)
    ? info.seriesIndex : Number(info.selection?.p || 0);
  const currentEntry = list.find((s) => Number(s.index) === currentIndex) || list[0];
  btn.disabled = false;
  btn.textContent = `Series ${currentIndex + 1} / ${count} ▾`;
  btn.title = currentEntry?.name
    ? `Series ${currentIndex + 1} of ${count}: ${currentEntry.name}`
    : `Series ${currentIndex + 1} of ${count}`;
  btn.setAttribute("aria-expanded", "false");
  menu.replaceChildren();
  menu.hidden = true;
  list.forEach((scene, fallbackIdx) => {
    const idx = Number.isInteger(scene?.index) ? scene.index : fallbackIdx;
    const item = document.createElement("button");
    item.type = "button";
    item.className = "scene-picker-item";
    item.dataset.series = String(idx);
    item.setAttribute("role", "option");
    item.setAttribute("aria-selected", String(idx === currentIndex));
    const title = document.createElement("span");
    title.className = "scene-picker-item-name";
    title.textContent = `${idx + 1}. ${scene?.name || "Series " + (idx + 1)}`;
    const meta = document.createElement("span");
    meta.className = "scene-picker-item-meta";
    const metaParts = [
      `${fmtInt(Number(scene?.width) || 0)}×${fmtInt(Number(scene?.height) || 0)}`,
      `${Number(scene?.channels) || 1} ch`,
    ];
    if (Number(scene?.zCount) > 1) metaParts.push(`Z ${scene.zCount}`);
    if (Number(scene?.tCount) > 1) metaParts.push(`T ${scene.tCount}`);
    meta.textContent = metaParts.join(" · ");
    item.append(title, meta);
    item.onclick = () => selectScene(idx);
    menu.append(item);
  });
  picker.hidden = false;
}

function wireScenePicker() {
  const picker = $("scene-picker");
  const btn = $("scene-picker-btn");
  const menu = $("scene-picker-menu");
  if (!picker || !btn || !menu) return;
  renderScenePicker(state.info);
  btn.onclick = (ev) => {
    ev?.stopPropagation?.();
    setScenePickerOpen(menu.hidden);
  };
  menu.addEventListener?.("keydown", (ev) => {
    const items = [...(menu.querySelectorAll?.(".scene-picker-item") || [])];
    if (!items.length) return;
    const idx = items.indexOf(document.activeElement);
    let next = null;
    if (ev.key === "ArrowDown") next = items[(idx + 1 + items.length) % items.length];
    else if (ev.key === "ArrowUp") next = items[(idx - 1 + items.length) % items.length];
    else if (ev.key === "Home") next = items[0];
    else if (ev.key === "End") next = items[items.length - 1];
    else if (ev.key === "Tab") { setScenePickerOpen(false); return; }
    if (next) {
      ev.preventDefault();
      next.focus?.({ preventScroll: true });
    }
  });
  document.addEventListener?.("pointerdown", (ev) => {
    if (!menu.hidden && !picker.contains?.(ev.target) && !menu.contains?.(ev.target)) {
      setScenePickerOpen(false);
    }
  });
  window.addEventListener?.("keydown", (ev) => {
    if (ev.defaultPrevented) return;
    if (ev.key === "Escape" && !menu.hidden) {
      ev.preventDefault();
      ev.stopImmediatePropagation?.();
      ev.stopPropagation?.();
      setScenePickerOpen(false);
      btn.focus?.({ preventScroll: true });
    }
  }, true);
  window.addEventListener?.("resize", () => { if (!menu.hidden) setScenePickerOpen(true); });
  window.addEventListener?.("blur", () => { if (!menu.hidden) setScenePickerOpen(false); });
}

function kindMark(info) {
  // two words: 2D or 3D from the z axis, SLIDE or PLATE from the scan
  // positions. A plate file reports its loops; a converted scan keeps the
  // counts in its notes ("file has 7 Z planes", "file has 6 positions").
  const notes = (info.notes || []).join("\n");
  const zMatch = notes.match(/(?:file|series) has (\d+) Z planes|projection over (\d+) planes|LambdaScan: (\d+) spectral/);
  const pMatch = notes.match(/(?:file|series) has (\d+) (?:positions|scenes|series)/);
  const zPlanes = info.plate ? Number(info.plate.Z) : Number((zMatch && (zMatch[1] || zMatch[2] || zMatch[3])) || 1);
  const positions = info.plate ? Number(info.plate.P) : Number((pMatch && pMatch[1]) || 1);
  return (zPlanes > 1 ? "3D" : "2D") + " " + (positions > 1 ? "PLATE" : "SLIDE");
}

function fillContextBadges(info) {
  // the app mark names the kind of file; the details live in Slide Info
  $("source-badge").textContent = kindMark(info);
  const dimensions = $("file-dims");
  dimensions.textContent = fmtInt(info.width) + " × " + fmtInt(info.height) +
    " px · " + info.channels.length + " ch";
  dimensions.hidden = false;
  dimensions.title = (info.kind === "plate" ? "Dimensions of each site: " : "") + dimensions.textContent;

  const storage = $("storage-badge");
  const storageLabels = {
    compact: "Compact cache",
    full: "Portable pyramid",
    direct: "Direct source",
    "overview-degraded": "Overview only",
  };
  storage.textContent = storageLabels[info.storage] || "";
  storage.hidden = !storage.textContent;
  const storageRow = storage.closest?.(".status-detail");
  if (storageRow) storageRow.hidden = storage.hidden;
  storage.dataset.state = info.storage === "overview-degraded" ? "warning" : "";
  storage.title = info.storage === "compact"
    ? "Native pixels come from the ND2; reduced levels live in the cache"
    : info.storage === "direct"
      ? "The source already contains a usable pyramid"
      : info.storage === "overview-degraded"
        ? "The source is unavailable; only cached reduced levels can be shown"
        : "A self-contained pyramid is stored on disk";

  const calibration = $("calibration-badge");
  calibration.textContent = info.calibrated ? "Calibrated" : "Pixels only";
  calibration.dataset.state = info.calibrated ? "ok" : "warning";
  calibration.title = info.calibrated
    ? "Physical measurements use calibration stored in the source"
    : "No physical calibration was found";
  if (state.saveStatus) renderSaveStatus(state.saveStatus.current());
}

function planeNote(info) {
  if (state.plate) return platePlaneNote();
  const s = info.selection || {};
  const bits = [];
  if (s.t !== undefined && s.t !== 0) bits.push("t=" + s.t);
  if (s.z !== undefined && s.z !== 0) bits.push("z=" + s.z);
  if (s.p !== undefined && s.p !== 0) bits.push("pos=" + s.p);
  if ((info.notes || []).length && bits.length === 0) {
    const zn = (info.notes.find((n) => n.startsWith("Z:")) || "").replace("Z: ", "");
    if (zn) bits.push(zn);
    const z = info.selection && info.selection.z;
    if (z !== undefined && z !== "max") bits.push("z=" + z);
  }
  return bits.join("  ");
}

/* ---- tile source ---------------------------------------------------------- */

function lutParam() {
  // one lo:hi[:gamma] slot per channel; empty slot = store default
  const luts = state.luts;
  if (!luts.some((l) => l)) return "";
  const discrete = /^(?:u?int\d+|bool|[<>=|]?[iu]\d+)$/.test(String(state.info.dtype || ""));
  const limit = (value) => String(discrete ? Math.round(value) : value);
  return state.info.channels
    .map((ch, i) => {
      const l = luts[i];
      if (!l) return "";
      const g = l.gamma === 1 ? "" : ":" + String(l.gamma);
      return limit(l.lo) + ":" + limit(l.hi) + g;
    })
    .join(",");
}

function channelQuery(q) {
  // the visible channel set, the one rule for every request that names it:
  // omitted when every channel shows, "none" when none does. Tiles and
  // previews then draw black, as the screen does; exports refuse that case
  // before they build a URL (downloadRoi)
  if (state.channels.length !== state.info.channels.length)
    q.set("c", state.channels.length ? state.channels.join(",") : "none");
  return q;
}

function colorParam() {
  const channels = state.info?.channels;
  if (!Array.isArray(channels) || state.info?.rgb) return "";
  let changed = false;
  const tokens = channels.map((ch) => {
    const cur = typeof ch?.color === "string" ? ch.color.replace(/^#/, "").toUpperCase() : "";
    const meta = typeof ch?.metadataColor === "string"
      ? ch.metadataColor.replace(/^#/, "").toUpperCase() : cur;
    if (/^[0-9A-F]{6}$/.test(cur) && /^[0-9A-F]{6}$/.test(meta) && cur !== meta) {
      changed = true;
      return cur;
    }
    return "";
  });
  return changed ? tokens.join(",") : "";
}

function displayParams(q = new URLSearchParams()) {
  channelQuery(q);
  const win = lutParam();
  if (win) q.set("win", win);
  const col = colorParam();
  if (col) q.set("col", col);
  return q;
}

function displayQuery() {
  return displayParams().toString();
}

function renderParams(q) {
  // the channel set, the LUT windows, custom channel colors and the cache
  // generation, shared by tiles, plate frames, rendered exports and previews
  displayParams(q);
  // the cache generation makes tile URLs immutable: the browser may keep
  // them, and a rebuilt cache changes the URLs instead of serving stale
  if (state.info.generation) q.set("g", state.info.generation);
  return q;
}

function activeFrameParams() {
  // A multi-site grid has no user-selected frame. User operations must never
  // inherit the hidden viewer's P0 merely because it needs a valid tile source.
  const api = window.Nd2LatestRequest;
  return api.plateFrame(state.plate, plateZFor, false);
}

function backingFrameParams() {
  // Renderer plumbing still needs one explicit frame while OSD is hidden by
  // the grid. This is the only place where P0 is an intentional fallback.
  const api = window.Nd2LatestRequest;
  return api.plateFrame(state.plate, plateZFor, true);
}

function appendFrameParams(q, frame) {
  return window.Nd2LatestRequest.appendFrameParams(q, frame);
}

function activeFrameContext() {
  const frame = state.plate ? activeFrameParams() : null;
  if (state.plate && !frame) return null;
  const sourceId = currentSlideSid();
  const generation = state.info && state.info.generation;
  return {
    sourceId,
    generation,
    frame,
    key: window.Nd2LatestRequest.identityKey(sourceId, generation, frame),
  };
}

function responseMatchesFrameContext(payload, context) {
  const current = activeFrameContext();
  return !!(
    current && context && current.key === context.key &&
    window.Nd2LatestRequest.responseIdentityMatches(payload, context)
  );
}

function plateZFor(p) {
  // the plane a site shows: the one the user set, or with autofocus on the
  // sharpest plane measured for that site at this time point
  const pl = state.plate;
  if (!pl) return 0;
  return window.Nd2PlateUI.displayedZ(pl.focusMap, pl.t, p, pl.z, state.info.plate.Z, pl.auto);
}

function plateGroupKey() {
  // frames of one time point group under the plane they share; with
  // autofocus the sites differ, so they group under the mode instead
  const pl = state.plate;
  return pl.auto ? "a" : String(pl.z);
}

function tileQuery() {
  const q = appendFrameParams(renderParams(new URLSearchParams()), backingFrameParams());
  if (state.enhance2x) {
    q.set("enhance", "2x");
    if ((Number(state.enhance2xRev) || 1) > 1) q.set("er", String(state.enhance2xRev));
  }
  const s = q.toString();
  return s ? "?" + s : "";
}

function makeTileSource() {
  // Serve tiles from the paint gate's pinned active query so an in-flight
  // revision never mixes tile URLs from a queued newer edit.
  return window.Nd2ViewerGeometry.makeTileSource({
    info: state.info,
    OSD: OpenSeadragon,
    query: () => {
      if (state.tileRefreshGate) {
        const q = state.tileRefreshGate.getActiveQuery();
        return q ? "?" + q : "";
      }
      return tileQuery();
    },
  });
}

function flipAwareViewerElementPoint(point) {
  return window.Nd2ViewerGeometry.flipAwareElementPoint(
    state.viewer?.viewport, point, OpenSeadragon);
}

function viewerElementToImagePoint(point) {
  return window.Nd2ViewerGeometry.viewerElementToImagePoint(
    state.viewer.viewport, point, OpenSeadragon);
}

function imageToViewerElementPoint(point) {
  return window.Nd2ViewerGeometry.imageToViewerElementPoint(
    state.viewer.viewport, point, OpenSeadragon);
}

function buildViewer() {
  const tileLoadFailedToast = debounceToast("some tiles failed to load");
  const backdrop = typeof document !== "undefined" && typeof document.getElementById === "function"
    ? document.getElementById("stage-backdrop")
    : null;
  let backdropVisible = false;
  let lastBackdropPose = null;
  const readBackdropPose = () => {
    const vp = state.viewer?.viewport;
    if (!vp) return null;
    const c = vp.getCenter?.(true);
    const z = vp.getZoom?.(true);
    const r = typeof vp.getRotation === "function" ? vp.getRotation(true) : 0;
    const f = typeof vp.getFlip === "function" ? Boolean(vp.getFlip()) : false;
    const s = vp.getContainerSize?.();
    return { cx: c?.x, cy: c?.y, z, r, f, sx: s?.x, sy: s?.y };
  };
  const backdropPoseChanged = (a, b) => {
    if (!a || !b) return a !== b;
    return a.cx !== b.cx || a.cy !== b.cy || a.z !== b.z ||
      a.r !== b.r || a.f !== b.f || a.sx !== b.sx || a.sy !== b.sy;
  };
  const clearStageBackdrop = () => {
    if (backdrop) {
      backdrop.hidden = true;
      if (backdropVisible) {
        const ctx = typeof backdrop.getContext === "function" ? backdrop.getContext("2d") : null;
        if (ctx && backdrop.width > 0 && backdrop.height > 0) {
          ctx.clearRect(0, 0, backdrop.width, backdrop.height);
        }
      }
    }
    backdropVisible = false;
  };
  const captureStageBackdrop = (_item, meta) => {
    if (!backdrop) return false;
    if (backdropVisible) {
      if (backdropPoseChanged(lastBackdropPose, readBackdropPose())) {
        clearStageBackdrop();
        if (meta?.hadPainted === false) return false;
      } else {
        return true;
      }
    } else if (meta?.hadPainted === false) {
      return false;
    }
    const ctx = typeof backdrop.getContext === "function" ? backdrop.getContext("2d") : null;
    const src = state.viewer?.drawer?.canvas;
    if (!ctx || !src || !(src.width > 0 && src.height > 0)) return false;
    try {
      if (backdrop.width !== src.width) backdrop.width = src.width;
      if (backdrop.height !== src.height) backdrop.height = src.height;
      ctx.clearRect(0, 0, backdrop.width, backdrop.height);
      ctx.drawImage(src, 0, 0);
      backdrop.hidden = false;
      backdropVisible = true;
      lastBackdropPose = readBackdropPose();
      return true;
    } catch (_) {
      backdropVisible = true;
      clearStageBackdrop();
      return false;
    }
  };

  state.tileRefreshGate = typeof window.Nd2ViewerGeometry?.createTileRefreshGate === "function"
    ? window.Nd2ViewerGeometry.createTileRefreshGate({
      getItem: () => state.viewer?.world?.getItemAt?.(0),
      getViewer: () => state.viewer,
      onBeforeReset: captureStageBackdrop,
      onPaintComplete: (painted, meta) => {
        if (painted !== null && !meta?.timedOut) {
          clearStageBackdrop();
        }
        if (
          painted !== null &&
          !meta?.timedOut &&
          !meta?.hasPending &&
          state.navRefreshPending &&
          typeof flushNavigatorTiles === "function"
        ) {
          flushNavigatorTiles();
        }
      },
      onActiveTileError: () => {
        clearStageBackdrop();
        tileLoadFailedToast();
      },
      setTimer: typeof setTimeout === "function" ? setTimeout : null,
      clearTimer: typeof clearTimeout === "function" ? clearTimeout : null,
      stallTimeoutMs: 2000,
    })
    : null;
  state.tileRefreshGate?.init?.(typeof tileQuery === "function" ? tileQuery() : "", { painted: !state.plate });

  const viewer = OpenSeadragon({
    id: "stage",
    tileSources: makeTileSource(),
    prefixUrl: "",
    showNavigationControl: false,
    showNavigator: true,
    navigatorPosition: "TOP_RIGHT",
    navigatorSizeRatio: 0.16,
    navigatorAutoFade: false,
    navigatorRotate: true,
    navigatorDisplayRegionColor: "#ffffff",
    animationTime: 0.6,
    springStiffness: 8,
    zoomPerScroll: 1.4,
    minZoomImageRatio: 0.7,
    // Modest digital zoom in CSS pixels regardless of display DPR, so Retina
    // macOS displays reach the same 4 screen px per image px magnification as
    // 1x Windows displays (plates retain 8x for single camera fields), unless
    // the user configured an explicit device-zoom ceiling (100..800 %).
    maxZoomPixelRatio: Number.isFinite(state.maxZoomPct) && state.maxZoomPct >= 100 && state.maxZoomPct <= 800
      ? (state.maxZoomPct / 100) / (window.devicePixelRatio || 1)
      : (state.info.kind === "plate" ? 8 : 4),
    imageSmoothingEnabled: true,
    crossOriginPolicy: false,
    drawer: "canvas",
    // Disable CanvasDrawer's sketchCanvas edge-smoothing pass (OSD default 1.1):
    // when mixed fallback/L0 tiles draw during rapid zoom or pan, OSD computes
    // a single global sketchCanvas scale and subpixel offset from tiles[0]
    // (coarsest fallback first), crushing 1024px Enhance 2x L0 tiles by 4x-16x
    // on Retina or overflowing/clipping sketchCanvas (scale > 1) on 1x displays.
    smoothTileEdgesMinZoom: Infinity,
    // Keep at most six tile requests in flight while retaining enough decoded
    // tiles to hold a full 256x256-tiled 5K Retina viewport without thrashing.
    imageLoaderLimit: 6,
    maxTilesPerFrame: 16,
    maxImageCacheCount: 400,
  });
  state.viewer = viewer;

  let trackedTileItem = null;
  const onTiledImageFullyLoaded = (ev) => state.tileRefreshGate?.onFullyLoadedChange(ev);
  const detachTrackedTileItem = () => {
    if (trackedTileItem && typeof trackedTileItem.removeHandler === "function") {
      trackedTileItem.removeHandler("fully-loaded-change", onTiledImageFullyLoaded);
    }
    trackedTileItem = null;
  };
  const syncTrackedTileItem = (candidate = null) => {
    const nextItem = viewer.world?.getItemAt?.(0) || candidate || null;
    if (nextItem === trackedTileItem) return;
    detachTrackedTileItem();
    if (nextItem && typeof nextItem.addHandler === "function") {
      trackedTileItem = nextItem;
      nextItem.addHandler("fully-loaded-change", onTiledImageFullyLoaded);
    }
  };
  const onWorldAddItem = (ev) => syncTrackedTileItem(ev?.item || null);
  const onWorldRemoveItem = (ev) => {
    if (!ev?.item || ev.item === trackedTileItem) detachTrackedTileItem();
    syncTrackedTileItem();
  };
  viewer.world?.addHandler?.("add-item", onWorldAddItem);
  viewer.world?.addHandler?.("remove-item", onWorldRemoveItem);
  syncTrackedTileItem();
  window.addEventListener?.("pagehide", () => {
    clearStageBackdrop();
    detachTrackedTileItem();
    viewer.world?.removeHandler?.("add-item", onWorldAddItem);
    viewer.world?.removeHandler?.("remove-item", onWorldRemoveItem);
    try {
      viewer.destroy?.();
    } catch (_) {}
  }, { once: true });

  viewer.addHandler("canvas-key", (event) => {
    const original = event.originalEvent;
    // Let the browser compose text, without OSD interpreting a composition
    // key as its built-in rotate, flip, or pan command.
    if (original?.isComposing || original?.keyCode === 229) event.preventDefaultAction = true;
  });
  viewer.addHandler("open", () => {
    clearStageBackdrop();
    syncTrackedTileItem();
    applyDesiredDisplayTransform(false);
    if (state.initialViewHandoff) {
      window.Nd2ViewState.applyCamera(viewer, state.initialViewHandoff);
      state.initialViewHandoff = null;
      window.nd2HandoffApplied = true;
    }
    $("boot").style.display = "none";
    updateReadout();
    restoreRoiOverlay();
    if (!state.viewportRelay.reopening) postViewportState("user");
    refreshAstromapPanel();
  });
  // OpenSeadragon raises update-viewport in the same frame as both of these,
  // and that handler redraws the scale bar.
  viewer.addHandler("animation", () => {
    updateReadout({ scalebar: false });
    scheduleViewportState();
  });
  viewer.addHandler("animation-finish", () => {
    updateReadout({ scalebar: false });
    scheduleViewportState();
  });
  viewer.addHandler("update-viewport", () => {
    const pose = readBackdropPose();
    if (backdropVisible && backdropPoseChanged(lastBackdropPose, pose)) {
      clearStageBackdrop();
    }
    lastBackdropPose = pose;
    refreshAnnotationsForViewport();
    moveRoiOverlay();
    updateScalebar(state.plate && state.plate.focus === null ? plateCellZoom() : null);
    scheduleViewportState();
  });
  for (const event of ["rotate", "flip", "resize"]) {
    viewer.addHandler(event, () => updateScalebar(
      state.plate && state.plate.focus === null ? plateCellZoom() : null
    ));
  }
  viewer.addHandler("open", renderAnnotations);
  viewer.addHandler("open-failed", () => showToast("could not open tile source"));
  viewer.addHandler("tile-loaded", (ev) => state.tileRefreshGate?.onTileLoaded(ev));
  viewer.addHandler("tiled-image-drawn", (ev) => state.tileRefreshGate?.onTiledImageDrawn(ev));
  viewer.addHandler("fully-loaded-change", onTiledImageFullyLoaded);
  viewer.addHandler("tile-load-failed", (ev) => {
    if (state.tileRefreshGate) state.tileRefreshGate.onTileLoadFailed(ev);
    else tileLoadFailedToast();
  });

  const stage = $("stage");
  stage.addEventListener("mousemove", (ev) => {
    state.viewportRelay.altHeld = ev.altKey;
    const pt = elementPoint(ev, stage);
    const img = viewerElementToImagePoint(pt);
    updateCursor(img, pt);
  });
  stage.addEventListener("mouseleave", () => updateCursor(null, null));
  stage.addEventListener("pointerdown", (ev) => {
    state.viewportRelay.altHeld = ev.altKey;
    beginAlignmentDrag(ev);
  }, true);
  viewer.addHandler("canvas-drag", updateAlignmentDrag);
  viewer.addHandler("canvas-drag-end", (event) => {
    if (!state.viewportRelay.suppressAlignmentDragEnd) return;
    event.preventDefaultAction = true; // no flick or constraint jump after the precise drag
    state.viewportRelay.suppressAlignmentDragEnd = false;
    finishAlignmentDrag();
  });
  window.addEventListener("pointerup", () => finishAlignmentDrag(), true);
  window.addEventListener("pointercancel", () => finishAlignmentDrag(true), true);
  window.addEventListener("keydown", (ev) => {
    if (ev.key === "Alt") state.viewportRelay.altHeld = true;
  });
  window.addEventListener("keyup", (ev) => {
    if (ev.key === "Alt") state.viewportRelay.altHeld = false;
  });
  window.addEventListener("blur", () => { state.viewportRelay.altHeld = false; });

  $("zoom-in").onclick = () => viewer.viewport.zoomBy(1.6).applyConstraints();
  $("zoom-out").onclick = () => viewer.viewport.zoomBy(1 / 1.6).applyConstraints();
  $("zoom-fit").onclick = () => viewer.viewport.goHome();
  $("zoom-enhance").onclick = (ev) => handleEnhance2xClick(ev);
}

const MIN_MAX_ZOOM_PCT = 100;
const MAX_MAX_ZOOM_PCT = 800;

function parseMaxZoomPct(raw) {
  if (raw === null || raw === undefined || raw === "") return null;
  const num = typeof raw === "number" ? raw : Number(String(raw).trim());
  if (!Number.isFinite(num)) return null;
  const rounded = Math.round(num);
  if (rounded < MIN_MAX_ZOOM_PCT || rounded > MAX_MAX_ZOOM_PCT) return null;
  return rounded;
}

function defaultDisplayedMaxZoomPct() {
  const baseRatio = state.info?.kind === "plate" ? 8 : 4;
  const dpr = (typeof window !== "undefined" && window.devicePixelRatio) || 1;
  return Math.max(MIN_MAX_ZOOM_PCT, Math.min(MAX_MAX_ZOOM_PCT, Math.round(baseRatio * dpr * 100)));
}

function effectiveDisplayedMaxZoomPct() {
  return parseMaxZoomPct(state.maxZoomPct) ?? defaultDisplayedMaxZoomPct();
}

function hydrateMaxZoomSetting() {
  try {
    const cached = typeof localStorage !== "undefined" ? localStorage.getItem("nd2wsi.maxZoomPct") : null;
    const parsed = parseMaxZoomPct(cached);
    if (parsed !== null) state.maxZoomPct = parsed;
  } catch (_) { /* private mode */ }
}

function syncZoomMaxUi() {
  const cell = $("zoom-cell");
  const pop = $("zoom-max-popover");
  const input = $("zoom-max-input");
  const err = $("zoom-max-error");
  const activePct = effectiveDisplayedMaxZoomPct();
  const isCustom = parseMaxZoomPct(state.maxZoomPct) !== null && activePct !== defaultDisplayedMaxZoomPct();
  if (cell) {
    if (isCustom) cell.setAttribute?.("data-custom-max", "true");
    else cell.removeAttribute?.("data-custom-max");
    cell.title = `Maximum zoom: ${activePct} % · click to change`;
  }
  if (pop && typeof pop.querySelectorAll === "function") {
    pop.querySelectorAll(".zoom-max-preset").forEach((btn) => {
      const match = Number(btn.getAttribute("data-max-zoom")) === activePct;
      btn.classList?.toggle?.("active", match);
      btn.setAttribute?.("aria-pressed", String(match));
    });
  }
  if (input && (typeof document === "undefined" || document.activeElement !== input)) {
    input.value = String(activePct);
  }
  if (err) {
    err.hidden = true;
    err.textContent = "";
  }
}

function applyMaxZoomLimit(pct, { persist = true, toast = false } = {}) {
  const valid = parseMaxZoomPct(pct);
  if (valid === null) return false;
  state.maxZoomPct = valid;
  const vp = state.viewer?.viewport;
  if (vp) {
    const dpr = (typeof window !== "undefined" && window.devicePixelRatio) || 1;
    const ratio = (valid / 100) / dpr;
    vp.maxZoomPixelRatio = ratio;
    if (vp.defaultOptions) vp.defaultOptions.maxZoomPixelRatio = ratio;
    if (typeof vp.applyConstraints === "function") vp.applyConstraints();
  }
  syncZoomMaxUi();
  if (persist) {
    try {
      if (typeof localStorage !== "undefined") localStorage.setItem("nd2wsi.maxZoomPct", String(valid));
    } catch (_) { /* ignore */ }
    if (typeof fetch === "function") {
      fetch(uiSettingsEndpoint(), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ panels: { zoom: { maxZoomPct: valid } } }),
      }).catch(() => {});
    }
  }
  if (toast && typeof showToast === "function") {
    showToast(`Max zoom set to ${valid} %`);
  }
  return true;
}

function setZoomMaxPopoverOpen(open) {
  const cell = $("zoom-cell");
  const pop = $("zoom-max-popover");
  if (!cell || !pop) return false;
  const show = Boolean(open) && !state.quitPreparing && !state.sceneSwitching;
  pop.hidden = !show;
  cell.setAttribute?.("aria-expanded", String(show));
  if (show) {
    syncZoomMaxUi();
    const input = $("zoom-max-input");
    if (input) input.value = String(effectiveDisplayedMaxZoomPct());
    if (typeof cell.getBoundingClientRect === "function") {
      const r = cell.getBoundingClientRect();
      const vw = (typeof window !== "undefined" && window.innerWidth) ? window.innerWidth : 1024;
      const vh = (typeof window !== "undefined" && window.innerHeight) ? window.innerHeight : 768;
      const width = pop.offsetWidth || 228;
      pop.style.left = Math.max(8, Math.min(vw - width - 8, r.left)) + "px";
      pop.style.bottom = Math.max(8, vh - r.top + 6) + "px";
    }
    input?.focus?.({ preventScroll: true });
    input?.select?.();
  }
  return show;
}

function wireZoomMaxPopover() {
  const cell = $("zoom-cell");
  const pop = $("zoom-max-popover");
  const form = $("zoom-max-form");
  const input = $("zoom-max-input");
  const err = $("zoom-max-error");
  if (!cell || !pop) return;
  let userEdited = false;
  syncZoomMaxUi();

  if (typeof fetch === "function") {
    fetch(uiSettingsEndpoint(), { cache: "no-store" })
      .then((res) => (res && res.ok && typeof res.json === "function" ? res.json() : null))
      .then((data) => {
        if (userEdited || !data) return;
        const root = data.settings && typeof data.settings === "object" ? data.settings : data;
        const saved = parseMaxZoomPct(root?.panels?.zoom?.maxZoomPct);
        if (saved !== null) {
          try {
            if (typeof localStorage !== "undefined") localStorage.setItem("nd2wsi.maxZoomPct", String(saved));
          } catch (_) { /* ignore */ }
          applyMaxZoomLimit(saved, { persist: false, toast: false });
        }
      })
      .catch(() => {});
  }

  cell.onclick = (ev) => {
    ev?.stopPropagation?.();
    setZoomMaxPopoverOpen(pop.hidden);
  };

  if (typeof pop.querySelectorAll === "function") {
    pop.querySelectorAll(".zoom-max-preset").forEach((btn) => {
      btn.addEventListener?.("click", (ev) => {
        ev?.stopPropagation?.();
        userEdited = true;
        const target = Number(btn.getAttribute("data-max-zoom"));
        if (applyMaxZoomLimit(target, { persist: true, toast: true })) {
          setZoomMaxPopoverOpen(false);
          cell.focus?.({ preventScroll: true });
        }
      });
    });
  }

  if (form) {
    form.onsubmit = (ev) => {
      ev?.preventDefault?.();
      const parsed = parseMaxZoomPct(input?.value);
      if (parsed === null) {
        if (err) {
          err.textContent = `Enter a number between ${MIN_MAX_ZOOM_PCT} and ${MAX_MAX_ZOOM_PCT} %.`;
          err.hidden = false;
        }
        input?.focus?.({ preventScroll: true });
        return;
      }
      userEdited = true;
      applyMaxZoomLimit(parsed, { persist: true, toast: true });
      setZoomMaxPopoverOpen(false);
      cell.focus?.({ preventScroll: true });
    };
  }

  document.addEventListener?.("pointerdown", (ev) => {
    if (!pop.hidden && !cell.contains?.(ev.target) && !pop.contains?.(ev.target)) {
      setZoomMaxPopoverOpen(false);
    }
  });
  window.addEventListener?.("keydown", (ev) => {
    if (ev.defaultPrevented) return;
    if (ev.key === "Escape" && !pop.hidden) {
      ev.preventDefault();
      ev.stopImmediatePropagation?.();
      ev.stopPropagation?.();
      setZoomMaxPopoverOpen(false);
      cell.focus?.({ preventScroll: true });
    }
  }, true);
  window.addEventListener?.("resize", () => { if (!pop.hidden) setZoomMaxPopoverOpen(true); });
  window.addEventListener?.("blur", () => { if (!pop.hidden) setZoomMaxPopoverOpen(false); });
}

function enhance2xFrameFields() {
  if (!state.plate) return {};
  if (state.plate.focus === null || typeof backingFrameParams !== "function") return null;
  const fp = backingFrameParams();
  if (!fp) return null;
  return {
    t: Number(fp.t ?? 0),
    p: Number(fp.p ?? 0),
    z: Number(fp.z_resolved ?? fp.z ?? 0),
  };
}

function enhance2xContextToken() {
  const gen = String(state.info?.generation || "");
  if (!state.plate) return `slide:${gen}`;
  const ff = enhance2xFrameFields();
  if (!ff) return `grid:${gen}`;
  return `plate:${gen}:${ff.t}:${ff.p}:${ff.z}`;
}

function enhance2xStatusUrl() {
  const ff = enhance2xFrameFields();
  if (!ff || Object.keys(ff).length === 0) return "api/enhance2x/status";
  const q = new URLSearchParams();
  q.set("t", String(ff.t));
  q.set("p", String(ff.p));
  q.set("z", String(ff.z));
  return "api/enhance2x/status?" + q.toString();
}

function formatEnhanceBytes(bytes) {
  const n = Number(bytes);
  if (!Number.isFinite(n) || n <= 0) return "< 1 MB";
  const mb = n / (1024 * 1024);
  if (mb < 1) return `${Math.max(1, Math.round(n / 1024))} KB`;
  if (mb >= 1024) return `${(mb / 1024).toFixed(2)} GB`;
  return `${mb >= 10 ? Math.round(mb) : mb.toFixed(1)} MB`;
}

function formatEnhanceDuration(seconds) {
  const s = Number(seconds);
  if (!Number.isFinite(s) || s < 0) return "Estimating time…";
  if (s < 1) return "Finishing…";
  if (s < 60) return `~${Math.max(1, Math.ceil(s))} sec`;
  const mins = Math.ceil(s / 60);
  return mins < 60 ? `~${mins} min` : `~${(mins / 60).toFixed(1)} hr`;
}

function formatEnhanceEstimate(st) {
  const sec = Number(st?.est_seconds);
  const mb = Number(st?.est_megabytes);
  const timePart = Number.isFinite(sec) && sec > 0 ? formatEnhanceDuration(sec) : "a few moments";
  const sizePart = Number.isFinite(mb) && mb > 0
    ? (mb >= 1024 ? `~${(mb / 1024).toFixed(1)} GB` : `~${Math.round(mb)} MB`)
    : "compact Blosc cache";
  return `Est. time: ${timePart} · Disk cache: ${sizePart} (removable anytime)`;
}

function renderEnhance2xControls() {
  const btn = $("zoom-enhance");
  const card = $("enhance-progress");
  const st = state.enhance2xStatus;
  const building = st?.state === "building";
  const baked = st?.baked === true;
  const active = Boolean(state.enhance2x && baked);

  if (btn) {
    btn.classList?.toggle?.("active", active);
    btn.classList?.toggle?.("cached", baked);
    btn.classList?.toggle?.("building", building);
    btn.setAttribute?.("aria-pressed", String(active));
    if (building) {
      const pct = Math.round(Number(st?.pct) || 0);
      btn.title = `Enhance 2×: Building 2× slide cache (${pct} %)`;
    } else if (baked && active) {
      btn.title = "Enhance 2×: On (cached) · Click to hide, Option-click or right-click to remove cache";
    } else if (baked) {
      btn.title = "Enhance 2×: Off (cache saved) · Click to show, Option-click or right-click to remove cache";
    } else if (st && st.supported === false) {
      btn.title = "Enhance 2× unavailable" + (st.reason ? `: ${st.reason}` : "");
    } else {
      btn.title = "Enhance 2× (build 2× optical-clearing slide cache)";
    }
  }

  if (card) {
    card.hidden = !building;
    if (building) {
      const pct = Math.max(0, Math.min(100, Math.round(Number(st?.pct) || 0)));
      const done = Number(st?.done_tiles) || 0;
      const total = Number(st?.total_tiles) || 0;
      const stageEl = $("enhance-stage");
      const pctEl = $("enhance-pct");
      const barEl = $("enhance-progress-bar");
      const etaEl = $("enhance-eta");
      const cancelBtn = $("enhance-cancel");
      if (stageEl) {
        stageEl.textContent = total > 0 ? `Tiles ${done}/${total}` : "Building 2× slide cache";
      }
      if (pctEl) pctEl.textContent = `${pct}%`;
      if (barEl) barEl.value = pct;
      if (etaEl) {
        const eta = st?.eta_seconds;
        etaEl.textContent = eta !== null && eta !== undefined && Number.isFinite(Number(eta))
          ? (Number(eta) < 1 ? "Finishing…" : `${formatEnhanceDuration(eta)} remaining`)
          : "Estimating time…";
      }
      if (cancelBtn) cancelBtn.disabled = st?.can_cancel === false;
    }
  }
}

function closeEnhanceConfirm() {
  state.enhance2xConfirmAction = null;
  const dialog = $("enhance-confirm");
  if (!dialog) return;
  if (typeof dialog.close === "function" && dialog.open) dialog.close();
  else dialog.open = false;
  dialog.classList?.toggle?.("revoke", false);
}

function openEnhanceConfirm(mode) {
  if (state.quitPreparing) return false;
  const dialog = $("enhance-confirm");
  if (!dialog) return false;
  const ff = enhance2xFrameFields();
  if (ff === null) {
    if (typeof showToast === "function") showToast("Open a site first to use Enhance 2×");
    return false;
  }
  const st = state.enhance2xStatus;
  const generation = String(st?.generation || state.info?.generation || "");
  if (!generation) return false;

  const isRevoke = mode === "revoke";
  state.enhance2xConfirmAction = {
    mode: isRevoke ? "revoke" : "start",
    generation,
    frame: ff,
    token: enhance2xContextToken(),
  };

  const titleEl = $("enhance-confirm-title");
  const bodyEl = $("enhance-confirm-body");
  const estEl = $("enhance-confirm-estimate");
  const goBtn = $("enhance-confirm-continue");
  dialog.classList?.toggle?.("revoke", isRevoke);

  if (isRevoke) {
    if (titleEl) titleEl.textContent = "Remove Enhance 2× Cache?";
    if (bodyEl) {
      bodyEl.textContent = "Deletes the pre-computed 2× viewing cache from disk and returns this slide to 1× native rendering. Original slide data and annotations stay untouched.";
    }
    if (estEl) estEl.textContent = `Saved cache on disk: ${formatEnhanceBytes(st?.cache_bytes)}`;
    if (goBtn) goBtn.textContent = "Remove Cache";
  } else {
    if (titleEl) titleEl.textContent = "Enhance 2×";
    if (bodyEl) {
      bodyEl.textContent = "Pre-computes and saves a 2× optical-clearing pyramid cache for this slide so panning, zooming, and live LUT edits stay instant. Native coordinates, annotations, Astromap, Pixel Inspector, and raw exports remain unchanged.";
    }
    if (estEl) estEl.textContent = formatEnhanceEstimate(st);
    if (goBtn) goBtn.textContent = "Build 2× Cache";
  }

  if (typeof dialog.showModal === "function") {
    if (!dialog.open) dialog.showModal();
  } else {
    dialog.open = true;
  }
  goBtn?.focus?.({ preventScroll: true });
  return true;
}

function clearEnhancePollTimer() {
  if (state.enhance2xPollTimer !== null) {
    clearTimeout(state.enhance2xPollTimer);
    state.enhance2xPollTimer = null;
  }
}

function applyEnhance2xPayload(payload, { silent = true, wasBuilding = false } = {}) {
  if (!payload || typeof payload !== "object") return;
  clearEnhancePollTimer();
  state.enhance2xStatus = payload;
  if (Number.isFinite(Number(payload.enhance_revision)) && Number(payload.enhance_revision) >= 1) {
    state.enhance2xRev = Number(payload.enhance_revision);
  }
  const nextActive = Boolean(payload.baked === true && payload.enabled === true);
  const changed = Boolean(state.enhance2x) !== nextActive;
  state.enhance2x = nextActive;
  renderEnhance2xControls();

  if (changed && typeof refreshTiles === "function" && (!state.plate || state.plate.focus !== null)) {
    refreshTiles({ force: true });
  }

  if (payload.state === "building") {
    state.enhance2xPollTimer = setTimeout(() => {
      state.enhance2xPollTimer = null;
      syncEnhance2xStatus(false);
    }, 350);
  } else if (!silent && wasBuilding) {
    if (payload.state === "ready" && payload.baked) {
      if (typeof showToast === "function") showToast("Enhance 2× cache ready");
    } else if (payload.state === "failed") {
      if (typeof showToast === "function") {
        showToast("Enhance 2× failed" + (payload.reason ? `: ${payload.reason}` : ""));
      }
    } else if (payload.state === "cancelled") {
      if (typeof showToast === "function") showToast("Enhance 2× build cancelled");
    }
  }
}

async function syncEnhance2xStatus(silent = true) {
  const token = enhance2xContextToken();
  const ff = enhance2xFrameFields();
  if (ff === null) {
    clearEnhancePollTimer();
    const hadActive = state.enhance2x;
    state.enhance2x = false;
    state.enhance2xStatus = {
      supported: false,
      write_allowed: true,
      reason: "Open a site from the plate grid first to use Enhance 2×",
      state: "unsupported",
      baked: false,
      enabled: false,
      pct: 0,
      generation: String(state.info?.generation || ""),
      enhance_revision: state.enhance2xRev || 1,
    };
    renderEnhance2xControls();
    if (hadActive && typeof refreshTiles === "function") refreshTiles({ force: true });
    return state.enhance2xStatus;
  }
  if (typeof fetch !== "function") return null;
  const wasBuilding = state.enhance2xStatus?.state === "building";
  try {
    const res = await fetch(enhance2xStatusUrl(), { cache: "no-store" });
    if (!res || !res.ok || typeof res.json !== "function") return null;
    const payload = await res.json();
    if (enhance2xContextToken() !== token) return null;
    applyEnhance2xPayload(payload, { silent, wasBuilding });
    return payload;
  } catch (_) {
    return null;
  }
}

function syncEnhance2xForFrame() {
  const token = enhance2xContextToken();
  if (token === state.enhance2xContextKey) return;
  state.enhance2xContextKey = token;
  closeEnhanceConfirm();
  syncEnhance2xStatus(true);
}

async function postEnhance2xJson(endpoint, body) {
  const res = await fetch(endpoint, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  let payload = null;
  if (res && typeof res.json === "function") {
    try { payload = await res.json(); } catch (_) { payload = null; }
  }
  if (!res || !res.ok) {
    throw new Error(payload?.error || `HTTP ${res ? res.status : "error"}`);
  }
  return payload;
}

async function startEnhance2xBuild(captured) {
  if (!captured || enhance2xContextToken() !== captured.token) return false;
  try {
    const payload = await postEnhance2xJson("api/enhance2x/start", {
      generation: captured.generation,
      ...(captured.frame || {}),
    });
    if (enhance2xContextToken() === captured.token) {
      applyEnhance2xPayload(payload, { silent: false, wasBuilding: true });
    }
    return true;
  } catch (err) {
    if (typeof showToast === "function") showToast(`Enhance 2×: ${err.message || err}`);
    syncEnhance2xStatus(true);
    return false;
  }
}

async function cancelEnhance2xBuild() {
  const ff = enhance2xFrameFields();
  if (ff === null) return false;
  const generation = String(state.enhance2xStatus?.generation || state.info?.generation || "");
  if (!generation) return false;
  try {
    const payload = await postEnhance2xJson("api/enhance2x/cancel", {
      generation,
      ...ff,
    });
    applyEnhance2xPayload(payload, { silent: false, wasBuilding: true });
    return true;
  } catch (err) {
    if (typeof showToast === "function") showToast(`Enhance 2×: ${err.message || err}`);
    return false;
  }
}

async function revokeEnhance2xCache(captured) {
  if (!captured || enhance2xContextToken() !== captured.token) return false;
  try {
    const payload = await postEnhance2xJson("api/enhance2x/revoke", {
      generation: captured.generation,
      ...(captured.frame || {}),
    });
    if (enhance2xContextToken() === captured.token) {
      applyEnhance2xPayload(payload, { silent: true, wasBuilding: false });
      if (typeof showToast === "function") showToast("Enhance 2× cache removed");
    }
    return true;
  } catch (err) {
    if (typeof showToast === "function") showToast(`Enhance 2×: ${err.message || err}`);
    syncEnhance2xStatus(true);
    return false;
  }
}

async function continueEnhanceConfirm() {
  const captured = state.enhance2xConfirmAction;
  closeEnhanceConfirm();
  if (!captured) return false;
  if (captured.mode === "revoke") return revokeEnhance2xCache(captured);
  return startEnhance2xBuild(captured);
}

async function toggleEnhance2xBaked() {
  const ff = enhance2xFrameFields();
  if (ff === null) return false;
  const st = state.enhance2xStatus;
  if (!st?.baked) return false;
  const next = !state.enhance2x;
  state.enhance2x = next;
  st.enabled = next;
  renderEnhance2xControls();
  if (typeof refreshTiles === "function" && (!state.plate || state.plate.focus !== null)) {
    refreshTiles({ force: true });
  }
  if (typeof showToast === "function") {
    showToast(next ? "Enhance 2× on (cached)" : "Enhance 2× off · Option-click ✦ to remove cache");
  }
  if (typeof fetch === "function") {
    postEnhance2xJson("api/enhance2x/toggle", {
      generation: String(st.generation || state.info?.generation || ""),
      enabled: next,
      ...ff,
    }).catch(() => { syncEnhance2xStatus(true); });
  }
  return true;
}

async function handleEnhance2xClick(ev) {
  if (state.quitPreparing) return false;
  const ff = enhance2xFrameFields();
  if (ff === null) {
    if (typeof showToast === "function") showToast("Open a site first to use Enhance 2×");
    return false;
  }
  if (!state.enhance2xStatus && typeof fetch === "function") {
    await syncEnhance2xStatus(true);
  }
  const st = state.enhance2xStatus;
  if (st?.state === "building") {
    renderEnhance2xControls();
    if (typeof showToast === "function") {
      showToast(`Enhance 2× is building (${Math.round(Number(st.pct) || 0)} %)`);
    }
    return false;
  }
  if (st?.baked) {
    if (ev?.altKey) {
      if (st.write_allowed === false) {
        if (typeof showToast === "function") {
          showToast(st.reason || "Enhance 2× cache cannot be removed from this window");
        }
        return false;
      }
      return openEnhanceConfirm("revoke");
    }
    return toggleEnhance2xBaked();
  }
  if (st && st.supported === false) {
    if (typeof showToast === "function") {
      showToast(st.reason || "Enhance 2× is unavailable for this slide");
    }
    return false;
  }
  return openEnhanceConfirm("start");
}

function wireEnhance2x() {
  const btn = $("zoom-enhance");
  const cancelBtn = $("enhance-cancel");
  const confirmDialog = $("enhance-confirm");
  const confirmCancel = $("enhance-confirm-cancel");
  const confirmGo = $("enhance-confirm-continue");

  if (btn) {
    btn.addEventListener?.("contextmenu", (ev) => {
      if (!state.enhance2xStatus?.baked) return;
      ev?.preventDefault?.();
      ev?.stopPropagation?.();
      if (state.enhance2xStatus.write_allowed === false) {
        if (typeof showToast === "function") {
          showToast(state.enhance2xStatus.reason || "Enhance 2× cache cannot be removed from this window");
        }
        return;
      }
      openEnhanceConfirm("revoke");
    });
  }
  if (cancelBtn) {
    cancelBtn.onclick = (ev) => {
      ev?.stopPropagation?.();
      cancelEnhance2xBuild();
    };
  }
  if (confirmCancel) {
    confirmCancel.onclick = () => closeEnhanceConfirm();
  }
  if (confirmGo) {
    confirmGo.onclick = () => { continueEnhanceConfirm(); };
  }
  if (confirmDialog) {
    confirmDialog.addEventListener?.("close", () => {
      state.enhance2xConfirmAction = null;
      confirmDialog.classList?.toggle?.("revoke", false);
    });
    confirmDialog.addEventListener?.("keydown", (ev) => {
      ev?.stopPropagation?.();
      if (ev.key === "Escape" && typeof confirmDialog.close !== "function") {
        ev.preventDefault?.();
        closeEnhanceConfirm();
      }
    });
  }
  renderEnhance2xControls();
  syncEnhance2xForFrame();
}

function reopenPreservingView(preservePose = false) {
  const viewer = state.viewer;
  const bounds = viewer.viewport.getBounds();
  refreshSpatialContext(preservePose);
  let finish;
  const completed = new Promise(resolve => { finish = resolve; });
  const gate = state.viewportRelay.commandGate;
  const capturedIdentity = JSON.stringify(gate.envelope());
  const capturedCommandSeq = gate.latestCommandSeq;
  const readQuery = () => (typeof tileQuery === "function" ? tileQuery() : "");
  const normalize = (raw) => {
    if (typeof window !== "undefined" && typeof window.Nd2ViewerGeometry?.normalizeQuery === "function") {
      return window.Nd2ViewerGeometry.normalizeQuery(raw);
    }
    const body = String(raw || "").replace(/^\?/, "");
    return body && typeof URLSearchParams === "function"
      ? new URLSearchParams(body).toString()
      : body;
  };
  clearTimeout(state.viewportRelay.timer);
  state.viewportRelay.timer = null;
  state.viewportRelay.reopening = true;
  state.viewportRelay.suppressUntil = Number.POSITIVE_INFINITY;
  const initialQuery = readQuery();
  const openedQuery = normalize(initialQuery);
  state.tileRefreshGate?.resetState?.(initialQuery, { painted: false });
  postSpatialReadiness(); // stop shell spatial work while the tile source is closed
  const cleanup = () => {
    viewer.removeHandler("open", restored);
    viewer.removeHandler("open-failed", failed);
  };
  const restored = () => {
    cleanup();
    applyDesiredDisplayTransform(false);
    if (capturedIdentity === JSON.stringify(gate.envelope()) &&
        capturedCommandSeq === gate.latestCommandSeq) viewer.viewport.fitBounds(bounds, true);
    restoreRoiOverlay();
    state.viewportRelay.reopening = false;
    state.viewportRelay.suppressUntil = Date.now() + 180;
    const currentQuery = readQuery();
    if (
      normalize(currentQuery) !== openedQuery &&
      typeof state.tileRefreshGate?.request === "function"
    ) {
      state.navRefreshPending = true;
      state.tileRefreshGate.request(currentQuery, { force: true });
    } else {
      state.tileRefreshGate?.resetState?.(currentQuery, { painted: !state.plate });
    }
    postViewportState("restore");
    finish(true);
  };
  const failed = () => {
    cleanup();
    state.viewportRelay.reopening = false;
    state.viewportRelay.suppressUntil = 0;
    state.tileRefreshGate?.resetState?.(readQuery(), { painted: false });
    postSpatialReadiness();
    finish(false);
  };
  viewer.addHandler("open", restored);
  viewer.addHandler("open-failed", failed);
  viewer.open(makeTileSource());
  return completed;
}

/* ---- channels ------------------------------------------------------------- */

function macSwitch(on, onToggle) {
  // macOS 27 kit switch: capsule track + wide PILL knob (not a circle)
  const b = document.createElement("button");
  b.className = "switch" + (on ? " on" : "");
  b.type = "button";
  b.setAttribute("role", "switch");
  b.setAttribute("aria-checked", String(on));
  const knob = document.createElement("span");
  knob.className = "knob";
  b.append(knob);
  b.addEventListener("click", (ev) => {
    const next = !b.classList.contains("on");
    const outcome = onToggle(next, ev);
    if (outcome !== false && outcome !== "synced") {
      b.classList.toggle("on", next);
      b.setAttribute("aria-checked", String(next));
    }
  });
  return b;
}

const CHANNEL_COLOR_PRESETS = [
  { name: "Cyan", hex: "00FFFF" },
  { name: "Magenta", hex: "FF00FF" },
  { name: "Yellow", hex: "FFFF00" },
  { name: "Green", hex: "00FF00" },
  { name: "Red", hex: "FF3B30" },
  { name: "Blue", hex: "3B82F6" },
  { name: "White", hex: "FFFFFF" },
];

let activeSwatchPopover = null;
const channelSwatchButtons = new WeakMap();

function normalizeChannelHex(raw) {
  const s = typeof raw === "string" ? raw.trim().replace(/^#/, "").toUpperCase() : "";
  return /^[0-9A-F]{6}$/.test(s) ? s : "";
}

function closeChannelColorPopover(restoreFocus = false) {
  if (!activeSwatchPopover) return;
  const { el, anchor, onOutside, onKey } = activeSwatchPopover;
  activeSwatchPopover = null;
  el.hidden = true;
  el.remove?.();
  anchor?.setAttribute?.("aria-expanded", "false");
  document.removeEventListener?.("pointerdown", onOutside, true);
  window.removeEventListener?.("keydown", onKey, true);
  if (restoreFocus) anchor?.focus?.({ preventScroll: true });
}

function setChannelColor(index, rawHex, swatchEl = null, { throttle = false } = {}) {
  const ch = state.info?.channels?.[index];
  if (!ch || state.info?.rgb) return false;
  const hex = normalizeChannelHex(rawHex);
  if (!hex) return false;
  if (!ch.metadataColor) ch.metadataColor = normalizeChannelHex(ch.color) || "FFFFFF";
  const prev = normalizeChannelHex(ch.color);
  ch.color = hex;
  const btn = swatchEl || channelSwatchButtons.get(ch);
  if (btn?.style) btn.style.background = "#" + hex;
  if (prev !== hex) {
    if (!state.lutHandoffOutsideSavedRange) state.lutPersistence?.changed?.();
    if (typeof relayoutLuts === "function") relayoutLuts();
    if (throttle && typeof applyLuts === "function") applyLuts();
    else refreshTiles();
    if (state.roi && typeof scheduleScaleStrip === "function") scheduleScaleStrip();
  }
  if (activeSwatchPopover && activeSwatchPopover.index === index) {
    activeSwatchPopover.sync();
  }
  return true;
}

function openChannelColorPopover(index, anchor) {
  const ch = state.info?.channels?.[index];
  if (!ch || state.info?.rgb) return;
  if (activeSwatchPopover && activeSwatchPopover.anchor === anchor) {
    closeChannelColorPopover(false);
    return;
  }
  closeChannelColorPopover(false);
  if (!ch.metadataColor) ch.metadataColor = normalizeChannelHex(ch.color) || "FFFFFF";

  const pop = document.createElement("div");
  pop.className = "swatch-popover";
  pop.setAttribute("role", "dialog");
  const label = ch.label || "Channel " + index;
  pop.setAttribute("aria-label", label + " color");

  const heading = document.createElement("div");
  heading.className = "swatch-popover-title";
  heading.textContent = label + " color";

  const grid = document.createElement("div");
  grid.className = "swatch-presets";
  const presetBtns = CHANNEL_COLOR_PRESETS.map((preset) => {
    const p = document.createElement("button");
    p.type = "button";
    p.className = "swatch-preset";
    p.dataset.hex = preset.hex;
    p.style.background = "#" + preset.hex;
    p.title = `${preset.name} (#${preset.hex})`;
    p.setAttribute("aria-label", `${preset.name} #${preset.hex}`);
    p.addEventListener("click", () => setChannelColor(index, preset.hex, anchor));
    grid.append(p);
    return p;
  });

  const customRow = document.createElement("label");
  customRow.className = "swatch-custom-row";
  const customText = document.createElement("span");
  customText.textContent = "Custom";
  const colorInput = document.createElement("input");
  colorInput.type = "color";
  colorInput.className = "swatch-custom-input";
  colorInput.setAttribute("aria-label", "Custom " + label + " color");
  colorInput.value = "#" + (normalizeChannelHex(ch.color) || "FFFFFF").toLowerCase();
  colorInput.addEventListener("input", () => setChannelColor(index, colorInput.value, anchor, { throttle: true }));
  colorInput.addEventListener("change", () => {
    setChannelColor(index, colorInput.value, anchor, { throttle: true });
    if (typeof applyLuts?.flush === "function") applyLuts.flush();
    else refreshTiles();
  });
  customRow.append(customText, colorInput);

  const resetBtn = document.createElement("button");
  resetBtn.type = "button";
  resetBtn.className = "btn swatch-reset-btn";
  resetBtn.textContent = "Reset to metadata";
  resetBtn.addEventListener("click", () => setChannelColor(index, ch.metadataColor, anchor));

  pop.append(heading, grid, customRow, resetBtn);
  const host = document.body || $("win-channels") || $("channel-list");
  host?.append?.(pop);
  anchor?.setAttribute?.("aria-expanded", "true");

  if (typeof anchor?.getBoundingClientRect === "function") {
    const r = anchor.getBoundingClientRect();
    const vw = typeof window !== "undefined" && window.innerWidth ? window.innerWidth : 1024;
    const vh = typeof window !== "undefined" && window.innerHeight ? window.innerHeight : 768;
    const pw = pop.offsetWidth || 218;
    const ph = pop.offsetHeight || 142;
    const left = Math.max(8, Math.min(vw - pw - 8, r.left));
    const top = r.bottom + ph + 8 <= vh ? r.bottom + 6 : Math.max(8, r.top - ph - 6);
    pop.style.left = left + "px";
    pop.style.top = top + "px";
  }

  const sync = () => {
    const cur = normalizeChannelHex(ch.color);
    const meta = normalizeChannelHex(ch.metadataColor);
    presetBtns.forEach((b) => b.classList.toggle("active", b.dataset.hex === cur));
    colorInput.value = "#" + (cur || "FFFFFF").toLowerCase();
    resetBtn.disabled = !meta || cur === meta;
  };
  sync();

  const onOutside = (ev) => {
    if (!pop.contains?.(ev.target) && ev.target !== anchor && !anchor?.contains?.(ev.target)) {
      closeChannelColorPopover(false);
    }
  };
  const onKey = (ev) => {
    if (ev.defaultPrevented) return;
    if (ev.key === "Escape") {
      ev.preventDefault();
      ev.stopImmediatePropagation?.();
      ev.stopPropagation?.();
      closeChannelColorPopover(true);
    }
  };
  document.addEventListener?.("pointerdown", onOutside, true);
  window.addEventListener?.("keydown", onKey, true);
  activeSwatchPopover = { index, el: pop, anchor, onOutside, onKey, sync };
  return pop;
}

function buildChannelPanel() {
  const info = state.info;
  // RGB ND2/SVS expose their Red/Green/Blue components through the same LUT
  // controls. Their default windows preserve the original brightfield colours.
  const list = $("channel-list");
  const rangeToggle = $("lut-auto-range");
  rangeToggle.checked = state.lutAutoRange;
  rangeToggle.addEventListener("change", () => {
    state.lutAutoRange = rangeToggle.checked;
    state.lutWidgets.forEach((widget) => widget.setAutoRange(state.lutAutoRange));
  });
  wireLutToolbar();
  const switches = [];
  const syncChannelSwitches = () => {
    switches.forEach((swBtn, idx) => {
      const lit = state.channels.includes(idx);
      swBtn.classList.toggle("on", lit);
      swBtn.setAttribute("aria-checked", String(lit));
    });
  };
  state.syncChannelSwitches = syncChannelSwitches;
  info.channels.forEach((ch, i) => {
    if (!ch.metadataColor) ch.metadataColor = normalizeChannelHex(ch.color) || "FFFFFF";
    ch.color = normalizeChannelHex(ch.color) || ch.metadataColor;
    const row = document.createElement("div");
    row.className = "channel-row";
    const sw = document.createElement("button");
    sw.type = "button";
    sw.className = "swatch";
    sw.style.background = "#" + ch.color;
    const chLabel = ch.label || "Channel " + i;
    sw.setAttribute("aria-label", chLabel + " color");
    sw.setAttribute("aria-haspopup", "dialog");
    sw.setAttribute("aria-expanded", "false");
    sw.title = info.rgb ? chLabel + " (RGB component)" : "Change " + chLabel + " color";
    if (info.rgb) sw.disabled = true;
    else {
      sw.addEventListener("click", (ev) => {
        ev?.preventDefault?.();
        ev?.stopPropagation?.();
        openChannelColorPopover(i, sw);
      });
    }
    channelSwatchButtons.set(ch, sw);
    const name = document.createElement("span");
    name.className = "name";
    name.textContent = chLabel;
    const win = document.createElement("span");
    win.className = "win";
    win.textContent = fmtInt(ch.window.start) + "–" + fmtInt(ch.window.end);
    const auto = document.createElement("button");
    auto.className = "lut-auto";
    auto.type = "button";
    auto.title = "Auto-adjust contrast with a robust bright limit; keep bright backgrounds and ignore zero padding";
    auto.textContent = "Auto";
    auto.addEventListener("click", (ev) => {
      ev.preventDefault();
      if (state.histogram.failed) { loadHistograms(); return; }
      state.lutWidgets[i].auto();
    });
    const reset = document.createElement("button");
    reset.className = "lut-reset";
    reset.type = "button";
    reset.title = "Reset window and gamma";
    reset.textContent = "↺";
    reset.addEventListener("click", (ev) => {
      ev.preventDefault();
      state.lutWidgets[i].reset();
    });
    const toggle = macSwitch(state.channels.includes(i), (next, ev) => {
      if (ev?.altKey && info.channels.length >= 2) {
        if (state.channels.length === 1 && state.channels[0] === i && Array.isArray(state.soloPrevChannels)) {
          const prev = state.soloPrevChannels.filter((c) => Number.isInteger(c) && c >= 0 && c < info.channels.length);
          state.channels = prev.length ? [...new Set(prev)].sort((a, b) => a - b)
            : info.channels.map((_, idx) => idx);
          state.soloPrevChannels = null;
        } else if (state.channels.length === 1 && state.channels[0] === i) {
          state.channels = info.channels.map((_, idx) => idx);
          state.soloPrevChannels = null;
          if (state.lutHandoffOutsideSavedRange) {
            state.lutHandoffOutsideSavedRange = !state.luts.every((value, index) =>
              window.Nd2LutTransfer.fitsChannel(info.channels[index],
                window.Nd2LutTransfer.currentLut(info.channels[index], value), info.dtype));
          }
          if (!state.lutHandoffOutsideSavedRange) state.lutPersistence?.changed?.();
        } else {
          if (!Array.isArray(state.soloPrevChannels) && state.channels.length >= 1) {
            state.soloPrevChannels = [...state.channels];
          }
          state.channels = [i];
        }
        syncChannelSwitches();
        refreshTiles();
        if (state.roi && typeof scheduleScaleStrip === "function") scheduleScaleStrip();
        return "synced";
      }
      state.soloPrevChannels = null;
      const on = new Set(state.channels);
      next ? on.add(i) : on.delete(i);
      if (!on.size) return false; // keep at least one channel lit
      state.channels = [...on].sort((a, b) => a - b);
      syncChannelSwitches();
      if (state.lutHandoffOutsideSavedRange) {
        state.lutHandoffOutsideSavedRange = !state.luts.every((value, index) =>
          window.Nd2LutTransfer.fitsChannel(info.channels[index],
            window.Nd2LutTransfer.currentLut(info.channels[index], value), info.dtype));
      }
      if (!state.lutHandoffOutsideSavedRange) state.lutPersistence?.changed?.();
      refreshTiles();
      if (state.roi && typeof scheduleScaleStrip === "function") scheduleScaleStrip();
      return "synced";
    });
    toggle.title = window.Nd2ShortcutRouter
      ? window.Nd2ShortcutRouter.formatShortcutText("Toggle channel (Option-click to solo)")
      : "Toggle channel (Option-click to solo)";
    switches.push(toggle);
    if (info.channels.length < 2) toggle.style.display = "none";
    row.append(sw, name, win, auto, reset, toggle);
    list.append(row);
    list.append(buildLutRow(i, ch, win));
  });
  loadHistograms();
}

function wireLutToolbar() {
  const transfer = window.Nd2LutTransfer;
  const dialog = $("lut-dialog");
  const fields = $("lut-fields");
  const error = $("lut-error");
  let inputs = [];
  $("lut-type").onclick = () => {
    $("lut-type").lutTooltip.dismiss();
    fields.replaceChildren();
    error.textContent = "";
    inputs = state.info.channels.map((channel, i) => {
      const row = document.createElement("fieldset");
      row.className = "lut-input-row";
      const legend = document.createElement("legend");
      legend.textContent = channel.label || "Channel " + i;
      const values = document.createElement("div");
      values.className = "lut-input-values";
      const lut = transfer.currentLut(channel, state.luts[i]);
      const entry = {};
      for (const [key, caption] of [["lo", "Minimum"], ["hi", "Maximum"], ["gamma", "Gamma"]]) {
        const label = document.createElement("label");
        label.textContent = caption;
        const input = document.createElement("input");
        input.type = "number";
        input.step = "any";
        input.required = true;
        input.value = String(lut[key]);
        input.setAttribute("aria-label", `${legend.textContent} ${caption}`);
        if (key === "gamma") { input.min = "0.25"; input.max = "4"; }
        label.append(input);
        values.append(label);
        entry[key] = input;
      }
      row.append(legend, values);
      fields.append(row);
      return entry;
    });
    dialog.showModal();
    inputs[0]?.lo.focus();
  };
  $("lut-cancel").onclick = () => dialog.close();
  // Keyboard shortcuts belong to the editor until it closes.
  dialog.addEventListener("keydown", (event) => event.stopPropagation());
  $("lut-form").onsubmit = (event) => {
    event.preventDefault();
    const luts = inputs.map((entry) => Object.fromEntries(
      Object.entries(entry).map(([key, input]) => [key, input.valueAsNumber])));
    const invalid = luts.findIndex((lut, i) => !transfer.fitsChannel(state.info.channels[i], lut, state.info.dtype));
    if (invalid !== -1) {
      error.textContent = `${state.info.channels[invalid].label || "Channel " + invalid}: enter a finite minimum below maximum and gamma from 0.25 to 4. Integer ranges must span at least 1.`;
      return;
    }
    luts.forEach((lut, i) => state.lutWidgets[i].setLut(lut));
    applyLuts.flush();
    dialog.close();
    showToast("LUT values applied");
  };
  wireLutToolbarTooltips();
  $("lut-copy").onclick = () => runLutClipboard("copy");
  $("lut-paste").onclick = () => {
    $("lut-paste").lutTooltip.dismiss();
    return runLutClipboard("paste");
  };
}

function wireLutToolbarTooltips() {
  if ($("lut-copy").lutCopyFeedback) return;
  const controllers = ["type", "copy", "paste"].map((action) => {
    const button = $("lut-" + action);
    const tooltip = $("lut-" + action + "-tooltip");
    const description = tooltip.textContent;
    let hovered = false, hoverReady = false, focused = false;
    let copied = false, dismissed = false, disposed = false;
    let hoverTimer = null, successTimer = null;
    const cancelHover = () => {
      clearTimeout(hoverTimer);
      hoverTimer = null;
    };
    const render = () => {
      tooltip.textContent = copied ? "Copied!" : description;
      button.classList.toggle("is-copied", copied);
      tooltip.hidden = disposed || dismissed || !(hoverReady || focused || copied);
      if (tooltip.hidden) return;
      const anchor = button.getBoundingClientRect();
      const tip = tooltip.getBoundingClientRect();
      const left = Math.max(8, Math.min(anchor.left + (anchor.width - tip.width) / 2,
        window.innerWidth - tip.width - 8));
      const top = anchor.top - tip.height - 8;
      tooltip.style.left = `${left}px`;
      tooltip.style.top = `${Math.max(8, Math.min(top >= 8 ? top : anchor.bottom + 8,
        window.innerHeight - tip.height - 8))}px`;
    };
    const reset = () => {
      clearTimeout(successTimer);
      successTimer = null;
      copied = false;
      render();
    };
    const dismiss = () => {
      cancelHover();
      hoverReady = false;
      dismissed = true;
      render();
    };
    const handlers = {
      pointerenter() {
        if (disposed) return;
        cancelHover();
        hovered = true;
        hoverReady = focused || copied;
        dismissed = false;
        if (!focused && !copied) hoverTimer = setTimeout(() => {
          hoverTimer = null;
          hoverReady = hovered;
          render();
        }, 1000);
        render();
      },
      pointerleave() { cancelHover(); hovered = hoverReady = false; render(); },
      focus() {
        if (disposed) return;
        cancelHover();
        focused = true;
        hoverReady = hovered;
        dismissed = false;
        render();
      },
      blur() { focused = false; render(); },
    };
    for (const [event, handler] of Object.entries(handlers)) button.addEventListener(event, handler);
    const controller = {
      render, dismiss, reset,
      succeed() {
        if (disposed) return;
        cancelHover();
        clearTimeout(successTimer);
        copied = true;
        hoverReady = hovered;
        dismissed = false;
        render();
        successTimer = setTimeout(reset, 1800);
      },
      dispose() {
        disposed = true;
        cancelHover();
        reset();
        for (const [event, handler] of Object.entries(handlers)) button.removeEventListener(event, handler);
      },
    };
    button.lutTooltip = controller;
    if (action === "copy") button.lutCopyFeedback = controller;
    return controller;
  });
  const render = () => controllers.forEach((controller) => controller.render());
  const dismiss = (event) => {
    if (event.key === "Escape") controllers.forEach((controller) => controller.dismiss());
  };
  document.addEventListener("keydown", dismiss, true);
  window.addEventListener("resize", render);
  window.addEventListener("scroll", render, true);
  window.addEventListener("pagehide", () => {
    controllers.forEach((controller) => controller.dispose());
    document.removeEventListener("keydown", dismiss, true);
    window.removeEventListener("resize", render);
    window.removeEventListener("scroll", render, true);
  }, { once: true });
}

async function runLutClipboard(action) {
  const button = $(action === "copy" ? "lut-copy" : "lut-paste");
  const transfer = window.Nd2LutTransfer;
  const info = state.info;
  const host = window.parent?.pywebview;
  const nativePlatform = ["cocoa", "edgechromium"].includes(host?.platform);
  const native = nativePlatform ? host.api : null;
  button.disabled = true;
  if (action === "copy") button.lutCopyFeedback.reset();
  try {
    if (action === "copy") {
      const activeVis = Array.isArray(state.soloPrevChannels) && state.soloPrevChannels.length
        ? state.soloPrevChannels : state.channels;
      const text = transfer.encode(info.channels, state.luts, info.dtype, {
        includeColor: !info.rgb,
        visibleChannels: Array.isArray(activeVis) ? activeVis : undefined,
      });
      if (nativePlatform) {
        if (typeof native?.write_lut_clipboard !== "function") throw new Error("Native LUT clipboard writing is unavailable");
        const result = await native.write_lut_clipboard(text);
        if (!result?.ok) throw new Error(result?.message || "Could not copy LUT");
      } else {
        await copyPlainText(text);
      }
      button.lutCopyFeedback.succeed();
      showToast("Channel LUTs copied");
    } else {
      let text;
      if (nativePlatform) {
        if (typeof native?.read_lut_clipboard !== "function") throw new Error("Native LUT clipboard reading is unavailable");
        const result = await native.read_lut_clipboard();
        if (!result?.ok) throw new Error(result?.message || "Could not paste LUT");
        text = result.text;
      } else {
        if (!navigator.clipboard?.readText) throw new Error("Clipboard reading is unavailable in this browser");
        text = await navigator.clipboard.readText();
      }
      if (state.info !== info || state.quitPreparing || state.sceneSwitching) return; // Do not apply a late read to a replaced slide.
      const plan = transfer.planPaste(text, info.channels, info.dtype);
      let visibilityChanged = false;
      if (Array.isArray(state.channels) && plan.updates.some((u) => typeof u.visible === "boolean")) {
        const nextVisible = new Set(
          Array.isArray(state.soloPrevChannels) && state.soloPrevChannels.length
            ? state.soloPrevChannels : state.channels
        );
        plan.updates.forEach(({ index, visible }) => {
          if (typeof visible === "boolean") {
            if (visible) nextVisible.add(index);
            else nextVisible.delete(index);
          }
        });
        if (nextVisible.size > 0) {
          const sorted = [...nextVisible].sort((a, b) => a - b);
          visibilityChanged = sorted.length !== state.channels.length ||
            sorted.some((val, idx) => val !== state.channels[idx]) ||
            Array.isArray(state.soloPrevChannels);
          state.soloPrevChannels = null;
          state.channels = sorted;
          state.syncChannelSwitches?.();
        }
      }
      let colorChanged = false;
      plan.updates.forEach(({ index, lut, color }) => {
        state.lutWidgets[index].setLut(lut);
        if (!info.rgb && typeof color === "string" && color) {
          const ch = info.channels[index];
          if (ch) {
            if (typeof setChannelColor === "function") {
              const prev = typeof normalizeChannelHex === "function" ? normalizeChannelHex(ch.color) : ch.color;
              setChannelColor(index, color, null, { throttle: true });
              if (ch.color !== prev) colorChanged = true;
            } else {
              const hex = color.replace(/^#/, "").toUpperCase();
              if (!ch.metadataColor && typeof ch.color === "string") {
                ch.metadataColor = ch.color.replace(/^#/, "").toUpperCase();
              }
              if (ch.color !== hex) {
                ch.color = hex;
                colorChanged = true;
              }
            }
          }
        }
      });
      if (plan.updates.length) {
        if ((visibilityChanged || colorChanged) && !state.lutHandoffOutsideSavedRange) {
          state.lutPersistence?.changed?.();
        }
        applyLuts.flush();
        if ((visibilityChanged || colorChanged) && state.roi && typeof scheduleScaleStrip === "function") {
          scheduleScaleStrip();
        }
      }
      showToast(plan.updates.length
        ? `Pasted ${plan.updates.length} channel LUT${plan.updates.length === 1 ? "" : "s"}${plan.skipped ? ` · ${plan.skipped} skipped` : ""}`
        : "No compatible, uniquely named channels to paste");
    }
  } catch (error) {
    showToast(error.message || "LUT clipboard unavailable");
  } finally {
    button.disabled = false;
  }
}

/* ---- per-channel LUT (NIS-style histogram + window/gamma curve) ------------
   Each channel gets a small canvas: the intensity histogram filled in the
   channel color, a black (low) and white (high) triangle to drag the display
   window, and a knob on the mapping curve that drags vertically to set gamma
   -- the layout NIS-Elements' LUTs panel uses.  Shift-drag applies to all
   channels. */

// Coalesce all channels from one input event, then keep showing the newest
// contrast during a continuous drag instead of waiting for it to stop.
const applyLuts = (() => {
  let flushing = false;
  const schedule = window.Nd2LutControls.liveUpdate(
    () => refreshTiles({ flushNavigator: flushing }),
    100
  );
  const run = () => schedule();
  run.flush = () => {
    flushing = true;
    try {
      schedule.flush();
    } finally {
      flushing = false;
    }
    if (state.navRefreshPending && !state.tileRefreshGate?.isRendering?.()) {
      flushNavigatorTiles();
    }
  };
  run.cancel = () => schedule.cancel();
  return run;
})();
window.addEventListener("pagehide", () => {
  applyLuts.cancel();
  frameRequests?.histograms.dispose();
  state.tileRefreshGate?.dispose?.();
  if (typeof clearTranslucentSync === "function") clearTranslucentSync();
}, { once: true });

function flushNavigatorTiles() {
  state.navRefreshPending = false;
  const viewer = state.viewer;
  if (!viewer || state.viewportRelay.reopening) return;
  if (state.plate && state.plate.focus === null) return;
  const navItem = viewer.navigator && viewer.navigator.world &&
    viewer.navigator.world.getItemAt(0);
  if (navItem && typeof navItem.reset === "function") {
    resetTiledImage(navItem);
    viewer.forceRedraw();
  }
}

/* Swap the tiles of the open image in place. The tile source builds every
   URL through tileQuery() at request time, so dropping the loaded tiles is
   enough for the next draw to fetch them with the current LUT, channel set
   and frame. This replaces the full viewer reopen that ran on every LUT
   change and let the WebKit content process grow past 3 GB during a drag. */
function refreshTiles(options = {}) {
  if (typeof publishTranslucentDisplay === "function") publishTranslucentDisplay();
  const flushNavigator = options?.flushNavigator !== false;
  const viewer = state.viewer;
  let wasStale = false;
  if (state.plate) {
    // the grid frames follow the same LUT, channel set and t/z; while the
    // stage is hidden the viewer keeps its old tiles and catches up on focus
    paintPlate();
    if (state.plate.focus === null) {
      state.plate.stale = true;
      state.tileRefreshGate?.resetState?.(tileQuery(), { painted: false });
      return;
    }
    wasStale = !!state.plate.stale;
    state.plate.stale = false;
  }
  // a reopen is already in flight and its tile source reads the current
  // query when it opens, so keep the gate aligned without resetting mid-open
  if (state.viewportRelay.reopening) {
    state.tileRefreshGate?.resetState?.(tileQuery(), { painted: false });
    return;
  }
  const item = viewer && viewer.world && viewer.world.getItemAt(0);
  if (!item || typeof item.reset !== "function") {
    reopenPreservingView();
    return;
  }
  if (state.tileRefreshGate) {
    const nextQuery = tileQuery();
    const normalizedNext =
      typeof window !== "undefined" && typeof window.Nd2ViewerGeometry?.normalizeQuery === "function"
        ? window.Nd2ViewerGeometry.normalizeQuery(nextQuery)
        : (() => {
          const body = String(nextQuery || "").replace(/^\?/, "");
          return body && typeof URLSearchParams === "function"
            ? new URLSearchParams(body).toString()
            : body;
        })();
    if (!flushNavigator) state.navRefreshPending = true;
    const requested = state.tileRefreshGate.request(nextQuery, {
      force: !!(options?.force || wasStale),
    });
    const activeMatches =
      typeof state.tileRefreshGate.getActiveQuery === "function"
        ? state.tileRefreshGate.getActiveQuery() === normalizedNext
        : true;
    if (flushNavigator && activeMatches) {
      flushNavigatorTiles();
    } else if (flushNavigator) {
      state.navRefreshPending = true;
    } else if (!requested && state.navRefreshPending && activeMatches) {
      flushNavigatorTiles();
    }
  } else {
    resetTiledImage(item, { clearImageLoader: true });
    if (flushNavigator) {
      flushNavigatorTiles();
    } else {
      state.navRefreshPending = true;
    }
    viewer.forceRedraw();
  }
}

function resetTiledImage(item, options) {
  return window.Nd2ViewerGeometry.resetTiledImage(item, options);
}

function buildLutRow(i, ch, winLabel) {
  const widget = window.Nd2LutControls.createWidget({
    channel: ch, dtype: state.info?.dtype,
    initialLut: state.luts[i], autoRange: state.lutAutoRange,
    label: winLabel, width: state.windows.channels.bodyWidth(), document, window,
    protocolVersion: VIEWPORT_PROTOCOL_VERSION, inkColor, currentTheme, fmtInt,
    onChange(lut) {
      if (state.lutAutoPending) state.lutAutoPending[i] = false;
      state.luts[i] = lut;
      if (state.lutHandoffOutsideSavedRange) {
        state.lutHandoffOutsideSavedRange = !state.luts.every((value, index) =>
          window.Nd2LutTransfer.fitsChannel(state.info.channels[index],
            window.Nd2LutTransfer.currentLut(state.info.channels[index], value), state.info.dtype)) ||
          (Array.isArray(state.channels) && state.channels.length === 0);
      }
      if (!state.lutHandoffOutsideSavedRange) {
        state.lutPersistence?.changed?.({ initialAuto: Boolean(state.fittingInitialLut) });
      }
      applyLuts(); // shared cadence: one tile reload even for shift-drags
    },
    onFlush: () => applyLuts.flush(),
    onManualAxis() {
      if (!state.lutAutoRange) return;
      state.lutAutoRange = false;
      $("lut-auto-range").checked = false;
      state.lutWidgets.forEach((other) => other.freezeAxis());
    },
    onShiftChange: (lut) => state.lutWidgets.forEach((other) => other.setLut(lut)),
  });
  state.lutWidgets[i] = widget;
  return widget.element;
}

function relayoutLuts() {
  const w = state.windows.channels.bodyWidth();
  state.lutWidgets.forEach((wd) => wd && wd.relayout(w));
}

function setHistogramReady(ready, unavailable = false, status = "loading") {
  state.histogram.ready = !!ready;
  state.histogram.failed = status === "failed";
  document.querySelectorAll(".lut-auto").forEach((button) => {
    if (!button.dataset.readyTitle) button.dataset.readyTitle = button.title;
    button.disabled = !ready && !state.histogram.failed;
    button.textContent = state.histogram.failed ? "Retry" : "Auto";
    button.title = ready
      ? button.dataset.readyTitle
      : unavailable
        ? "Choose a site to calculate its histogram"
        : state.histogram.failed
          ? "Histogram could not be loaded. Click to retry. Manual contrast remains available."
          : status === "retrying"
            ? "Histogram request failed; retrying automatically"
            : "Histogram is loading for the current frame";
  });
}

function clearHistograms(unavailable = false) {
  state.lutWidgets.forEach((widget) => widget && widget.clearHistogram());
  setHistogramReady(false, unavailable);
}

function scheduleHistograms(delay) {
  frameRequests.histograms.schedule(delay);
}

function loadHistograms() {
  scheduleHistograms(0);
}

// Invalidate synchronously, before the debounce window can admit an old frame.
function refreshHistograms() {
  scheduleHistograms(300);
}

function debounce(fn, ms) {
  // the arguments are deliberately not forwarded: several of these are
  // wired straight to events, and the event object is not a parameter
  let t = null;
  const run = () => {
    clearTimeout(t);
    t = setTimeout(() => { t = null; fn(); }, ms);
  };
  run.cancel = () => { clearTimeout(t); t = null; };
  return run;
}

/* ---- readout strip -------------------------------------------------------- */

function buildLevelLamps() {
  const lamps = $("level-lamps");
  state.info.levels.forEach((lv) => {
    const el = document.createElement("span");
    el.className = "lamp";
    el.id = "lamp-" + lv.path;
    el.title = lv.width + " × " + lv.height + " (1/" + lv.downsample + ")";
    el.textContent = "L" + lv.path;
    lamps.append(el);
  });
}

function currentImageZoom() {
  const vp = state.viewer.viewport;
  return vp.viewportToImageZoom(vp.getZoom(true)); // CSS px per image px
}

function deviceZoom() {
  // hardware truth: device px per image px (Retina-aware; OSD renders at DPR)
  return currentImageZoom() * (window.devicePixelRatio || 1);
}

function levelForDensity(density) {
  // the coarsest level whose scale still meets the DEVICE sampling density
  const iz = Math.min(density, 1);
  const levels = state.info.levels; // 0 = full res
  for (let k = levels.length - 1; k >= 0; k--) {
    if (1 / levels[k].downsample >= iz) return k;
  }
  return 0;
}

function activeLevel() {
  return levelForDensity(deviceZoom());
}

// Text written on every animation frame is written only when it changes:
// an unchanged write still replaces the text node and invalidates style.
function setText(el, text) {
  if (el.textContent !== text) el.textContent = text;
}

function updateReadout({ scalebar = true } = {}) {
  if (state.plate && state.plate.focus === null) {
    updateGridReadout(scalebar);
    return;
  }
  const dz = deviceZoom();
  setText($("zoom-val"), (dz * 100).toFixed(dz >= 0.1 ? 0 : 1) + " %");
  const act = activeLevel();
  state.info.levels.forEach((lv, k) => {
    $("lamp-" + lv.path).classList.toggle("active", k === act);
  });
  if (scalebar) updateScalebar(currentImageZoom());
}

function updateGridReadout(scalebar = true) {
  // in grid mode the readouts describe a site cell, not the hidden viewer
  const iz = plateCellZoom();
  if (!iz) return;
  const dz = iz * (window.devicePixelRatio || 1);
  setText($("zoom-val"), (dz * 100).toFixed(dz >= 0.1 ? 0 : 1) + " %");
  const act = levelForDensity(dz);
  state.info.levels.forEach((lv, k) => {
    $("lamp-" + lv.path).classList.toggle("active", k === act);
  });
  if (scalebar) updateScalebar(iz);
}

function updateCursor(img, elementPt) {
  if (
    !img || img.x < 0 || img.y < 0 ||
    img.x >= state.info.width || img.y >= state.info.height
  ) {
    $("pos-um").textContent = "–";
    $("pos-px").textContent = "–";
    $("pos-px").title = "";
    state.pixel.cursor = null;
    invalidatePixelProbe(false);
    renderPixelInspector();
    return;
  }

  const x = Math.round(clamp(img.x, 0, Math.max(0, state.info.width - 1)));
  const y = Math.round(clamp(img.y, 0, Math.max(0, state.info.height - 1)));
  state.pixel.cursor = { x, y, point: elementPt };
  const ps = pixelSize();
  $("pos-um").textContent = ps
    ? fmtUm(x * ps[1]) + " , " + fmtUm(y * ps[0])
    : "uncalibrated";
  renderPixelInspector();
  queuePixelProbe(x, y);
}

function pixelResultMatchesCursor(result) {
  const c = state.pixel.cursor;
  const context = activeFrameContext();
  return !!(
    c && result && context && state.pixel.resultKey === context.key &&
    Number(result.x) === c.x && Number(result.y) === c.y
  );
}

function rawValueLabel(value) {
  if (typeof value === "number") {
    if (!Number.isFinite(value)) return "–";
    if (Number.isInteger(value)) return value.toLocaleString("en-US");
    const abs = Math.abs(value);
    return value.toFixed(abs >= 100 ? 1 : abs >= 1 ? 3 : 5).replace(/\.?0+$/, "");
  }
  return value === null || value === undefined ? "–" : String(value);
}

function pixelValueParts(result) {
  if (!result || !Array.isArray(result.values)) return [];
  return result.values.map((item, i) => ({
    name: String((item && item.name) || "C" + i),
    value: rawValueLabel(item && item.value),
  }));
}

function renderPixelInspector() {
  const cursor = state.pixel.cursor;
  const result = pixelResultMatchesCursor(state.pixel.result) ? state.pixel.result : null;
  const hud = $("pixel-hud");
  if (!cursor) {
    hud.hidden = true;
    return;
  }

  const coords = fmtInt(cursor.x) + " , " + fmtInt(cursor.y);
  $("pos-px").textContent = coords;
  $("pos-px").title = coords;

  hud.hidden = !state.pixel.hudVisible;
  if (!state.pixel.hudVisible) return;

  const parts = pixelValueParts(result);
  $("pixel-hud-coord").textContent = coords + " px";
  const um = result && Array.isArray(result.um) ? result.um : null;
  const ps = pixelSize();
  $("pixel-hud-stage").textContent = um
    ? fmtUm(Number(um[0])) + " , " + fmtUm(Number(um[1]))
    : ps
      ? fmtUm(cursor.x * ps[1]) + " , " + fmtUm(cursor.y * ps[0])
      : "Physical position unavailable";

  const values = $("pixel-hud-values");
  values.replaceChildren();
  if (parts.length) {
    for (const part of parts) {
      const row = document.createElement("div");
      const name = document.createElement("span");
      const value = document.createElement("span");
      name.textContent = part.name;
      value.textContent = part.value;
      row.append(name, value);
      values.append(row);
    }
  } else {
    values.textContent = state.pixel.failed ? "Raw values unavailable" : "Reading raw values…";
  }

  const note = $("pixel-hud-note");
  if (result) {
    const level = result.probed_level === undefined ? "" : " · L" + result.probed_level;
    note.textContent = result.sample_kind === "overview-mean"
      ? "Overview mean" + level
      : "Native pixel" + level;
    if (state.shading?.snapshot().applied) note.textContent += " · Original values before Shading Correction";
  } else {
    note.textContent = state.pixel.failed ? "Probe endpoint unavailable; cursor coordinates still work" : "";
  }
  positionPixelHud(cursor.point);
}

function positionPixelHud(point) {
  if (!point || $("pixel-hud").hidden) return;
  const hud = $("pixel-hud");
  const wrap = $("stage-wrap");
  const gap = 16;
  const w = hud.offsetWidth || 220;
  const h = hud.offsetHeight || 96;
  const x = point.x + gap + w <= wrap.clientWidth - 8
    ? point.x + gap
    : point.x - w - gap;
  const y = point.y + gap + h <= wrap.clientHeight - 8
    ? point.y + gap
    : point.y - h - gap;
  hud.style.left = clamp(x, 8, Math.max(8, wrap.clientWidth - w - 8)) + "px";
  hud.style.top = clamp(y, 8, Math.max(8, wrap.clientHeight - h - 8)) + "px";
}

function queuePixelProbe(x, y) {
  if (!state.pixel.hudVisible) return;
  frameRequests.pixels.queue(x, y);
}

function invalidatePixelProbe(requeue = true) {
  frameRequests.pixels.invalidate(Boolean(requeue && state.pixel.hudVisible));
}

function togglePixelInspector() {
  if (state.plate && !activeFrameContext()) {
    state.pixel.hudVisible = false;
    renderPixelInspector();
    showToast("Choose a site before using Pixel Inspector");
    return;
  }
  state.pixel.hudVisible = !state.pixel.hudVisible;
  if (state.pixel.hudVisible && state.pixel.cursor) {
    queuePixelProbe(state.pixel.cursor.x, state.pixel.cursor.y);
  } else if (!state.pixel.hudVisible) {
    invalidatePixelProbe(false);
  }
  renderPixelInspector();
  if (state.pixel.hudVisible && !state.pixel.cursor) {
    showToast("Pixel Inspector on — move over the slide");
  }
}

function screenHorizontalUmPerCssPixel() {
  const ps = pixelSize(); // [source Y, source X] in µm per source pixel
  const viewport = state.viewer?.viewport;
  if (!viewport || !ps || !ps.every((value) => Number.isFinite(value) && value > 0)) {
    return null;
  }
  const size = viewport.getContainerSize();
  if (!(size.x > 0 && size.y > 0)) return null;
  const cssLength = 100;
  const center = { x: size.x / 2, y: size.y / 2 };
  const a = viewerElementToImagePoint(center);
  const b = viewerElementToImagePoint({ x: center.x + cssLength, y: center.y });
  const length = Math.hypot((b.x - a.x) * ps[1], (b.y - a.y) * ps[0]);
  // Both OSD element points and CSS widths are CSS pixels. DPR must not be
  // applied here, even though the separate zoom percentage uses device pixels.
  return Number.isFinite(length) && length > 0 ? length / cssLength : null;
}

// What the scale bar shows. A pan redraws every frame at an unchanged scale;
// the browser normalizes a written width, so the last value is kept here.
const scalebarShown = { display: null, width: null, label: null };

function updateScalebar(iz) {
  const ps = pixelSize();
  // The plate grid is unrotated <img> cells, not the hidden OSD viewport.
  const umPerScreenPx = state.plate && state.plate.focus === null
    ? ps && ps.every((value) => Number.isFinite(value) && value > 0) && iz > 0
      ? ps[1] / iz : null
    : screenHorizontalUmPerCssPixel();
  let shown = { display: "none", width: scalebarShown.width, label: "" };
  if (umPerScreenPx > 0) {
    const target = 110 * umPerScreenPx; // aim for a ~110 px bar
    const nice = niceLength(target);
    if (nice > 0) {
      const label = nice >= 1000
        ? `${Number((nice / 1000).toPrecision(12))} mm`
        : nice < 0.1
          ? `${Number((nice * 1000).toPrecision(12))} nm`
          : `${Number(nice.toPrecision(12))} µm`;
      shown = {
        display: "", width: nice / umPerScreenPx + "px",
        label,
      };
    }
  }
  const bar = $("scalebar");
  if (shown.display !== scalebarShown.display) bar.style.display = shown.display;
  if (shown.width !== scalebarShown.width) bar.style.width = shown.width;
  if (shown.label !== scalebarShown.label) $("scalebar-label").textContent = shown.label;
  Object.assign(scalebarShown, shown);
}

function niceLength(um) {
  if (!Number.isFinite(um) || um <= 0) return 0;
  const pows = [1, 2, 5];
  const baseExp = Math.floor(Math.log10(um));
  let best = Number(`1e${baseExp}`);
  if (!Number.isFinite(best) || best <= 0 || best > um) {
    best = Number(`1e${baseExp - 1}`);
  }
  for (let e = baseExp - 1; e <= baseExp + 1; e++) {
    for (const p of pows) {
      const v = Number(`${p}e${e}`);
      if (Number.isFinite(v) && v > 0 && v <= um && v > best) best = v;
    }
  }
  return best;
}

/* ---- tools: ROI select, ruler, pin, box ------------------------------------ */

const TOOL_BTN = {
  roi: "roi-toggle",
  move: "roi-move",
  measure: "tool-measure",
  pin: "tool-pin",
  box: "tool-box",
  astromap: "astromap-draw",
};

function annLocked() {
  // a degraded overview's base level is level 1: drawing here would save
  // half-scale coordinates into the slide's level-0 sidecar
  return state.info && state.info.storage === "overview-degraded";
}

function frameOwnsRoi(context = activeFrameContext()) {
  if (!state.roi || !context) return false;
  if (!state.plate) return true;
  return window.Nd2LatestRequest.frameOwnsSite(context.frame, state.roiSite);
}

function annotationOwnerReady() {
  if (!state.annReady) return false;
  if (!state.plate) return true;
  const frame = activeFrameParams();
  if (state.info.plate.annotationScope === "plane") return annotationStore.ownsFrame(frame);
  return window.Nd2LatestRequest.frameOwnsSite(frame, state.annSite);
}

function scopedButton(id, disabled, reason) {
  const el = $(id);
  if (!el) return;
  if (!el.dataset.scopeTitle) el.dataset.scopeTitle = el.title || "";
  el.disabled = !!disabled;
  el.title = disabled && reason ? reason : el.dataset.scopeTitle;
}

function syncFrameScopedControls() {
  refreshAstromapPanel();
  if (typeof syncEnhance2xForFrame === "function") syncEnhance2xForFrame();
  const context = activeFrameContext();
  const hasFrame = !!context;
  const chooseSite = "Choose a site first";
  const hasRoi = frameOwnsRoi(context);

  $("roi-full").textContent = state.plate ? "Full Field" : "Whole Slide";
  $("roi-full").dataset.scopeTitle = state.plate
    ? "Mark the full field of the selected site" : "Mark the whole slide";
  $("roi-hint").textContent = !hasFrame
    ? "Choose a site in the grid to select or export a region. All-site export is not available yet."
    : state.plate
      ? "Source-aligned rectangle · Drag on the selected site, or select its full field."
      : "Source-aligned rectangle · Drag on the slide, or select the whole slide.";

  for (const id of ["roi-toggle", "roi-full"]) {
    scopedButton(id, !hasFrame, chooseSite);
  }
  for (const id of ["roi-dl-png", "roi-dl-jpg", "roi-clear"]) {
    scopedButton(id, !hasRoi, hasFrame ? "Mark a region first" : chooseSite);
  }
  const tiffUnavailable = state.info?.tiffExport === false;
  scopedButton("roi-dl-tiff", !hasRoi || tiffUnavailable,
    tiffUnavailable ? state.info.tiffExportReason : hasFrame ? "Mark a region first" : chooseSite);
  syncScaleBarExportControls();
  scopedButton("roi-move", !hasRoi, hasFrame ? "Mark a region first" : chooseSite);
  const nd2Unavailable = Boolean(state.info && state.info.nd2Export === false);
  const nd2Reason = (state.info && typeof state.info.nd2ExportReason === "string" && state.info.nd2ExportReason.trim()) ||
    "ND2 export needs the limnd2 package on the server";
  scopedButton(
    "roi-dl-nd2",
    !hasRoi || nd2Unavailable,
    nd2Unavailable
      ? nd2Reason
      : hasFrame ? "Mark a region first" : chooseSite
  );
  $("roi-dl-nd2")?.classList?.toggle?.("primary", !nd2Unavailable);
  $("roi-dl-tiff")?.classList?.toggle?.("primary", nd2Unavailable && !tiffUnavailable);

  const annotationReady = annotationOwnerReady();
  const annotationReason = hasFrame
    ? state.annReady ? "Annotations are unavailable for this site" : "Loading annotations for this site"
    : chooseSite;
  for (const id of ["tool-measure", "tool-pin", "tool-box", "ann-open"]) {
    scopedButton(id, !annotationReady || annLocked(), annLocked()
      ? "The source file is missing; annotation is locked"
      : annotationReason);
  }
  for (const id of ["ann-export", "ann-geojson"]) {
    scopedButton(id, !annotationReady, annotationReason);
  }
}

function setTool(tool) {
  const turningOff = tool === null || state.tool === tool;
  const annotationTool = tool === "measure" || tool === "pin" || tool === "box" || tool === "astromap";
  if (!turningOff && state.quitPreparing) return;
  if (!turningOff && state.plate && !activeFrameParams()) {
    showToast("Choose a site before using Export or Annotations");
    return;
  }
  if (!turningOff && annotationTool && !annotationOwnerReady()) {
    setAnnStatus("Choose a site and wait for its annotations to load");
    return;
  }
  if (!turningOff && tool === "move" && !frameOwnsRoi()) return;
  if (!turningOff && annotationTool && annLocked()) {
    setAnnStatus("Annotation is locked while the source file is missing");
    return;
  }
  state.cancelToolDrag?.();
  state.tool = state.tool === tool ? null : tool;
  const on = state.tool;
  if ((on === "roi" || on === "move") && state.windows.region.isHidden())
    state.windows.region.open();
  for (const [t, id] of Object.entries(TOOL_BTN)) {
    $(id).classList.toggle("armed", on === t);
  }
  $("roi-toggle").textContent = on === "roi" ? "Drag to Mark…" : "Select Region";
  $("stage").classList.toggle("selecting", !!on && on !== "move");
  $("stage").classList.toggle("moving", on === "move");
  // Astromap owns only Shift + primary drag. Leave the viewer's tracker
  // active for ordinary panning, wheel zoom and trackpad gestures.
  state.viewer.setMouseNavEnabled(!on || on === "astromap");
  if (!on) {
    $("rubber").style.display = "none";
    state.tempLine = null;
    renderAnnotations();
  }
}

function imgPoint(pt) {
  const p = viewerElementToImagePoint(pt);
  return {
    x: clamp(p.x, 0, state.info.width),
    y: clamp(p.y, 0, state.info.height),
  };
}

function imageBoundsOfScreenRect(a, b) {
  // Establish the raw export bounds once: source AABB -> clip -> integer
  // edges. The preview reprojects this same rectangle, not the screen drag.
  const corners = [
    viewerElementToImagePoint({ x: a.x, y: a.y }),
    viewerElementToImagePoint({ x: b.x, y: a.y }),
    viewerElementToImagePoint({ x: b.x, y: b.y }),
    viewerElementToImagePoint({ x: a.x, y: b.y }),
  ];
  if (!corners.every((p) => Number.isFinite(p.x) && Number.isFinite(p.y))) return null;
  const xs = corners.map((c) => c.x), ys = corners.map((c) => c.y);
  // Snap only floating point noise around integer source edges. In particular
  // exact quarter turns must not gain a pixel through sin/cos round-off.
  const snap = (value) => Math.abs(value - Math.round(value)) < 1e-7
    ? Math.round(value) : value;
  const x = Math.floor(snap(clamp(Math.min(...xs), 0, state.info.width)));
  const y = Math.floor(snap(clamp(Math.min(...ys), 0, state.info.height)));
  const right = Math.ceil(snap(clamp(Math.max(...xs), 0, state.info.width)));
  const bottom = Math.ceil(snap(clamp(Math.max(...ys), 0, state.info.height)));
  return { x, y, w: right - x, h: bottom - y };
}

function positionRubber(a, b) {
  const r = imageBoundsOfScreenRect(a, b);
  const rubber = $("rubber");
  let svg = rubber.firstElementChild;
  if (!svg) {
    svg = svgEl("svg", { width: "100%", height: "100%", "aria-hidden": "true" }, rubber);
    svgEl("polygon", {
      fill: "rgba(10, 132, 255, 0.12)", stroke: "var(--accent-soft)",
      "stroke-width": 1.5, "vector-effect": "non-scaling-stroke",
    }, svg);
  }
  const wrap = $("stage-wrap").getBoundingClientRect();
  const stage = $("stage").getBoundingClientRect();
  Object.assign(rubber.style, {
    left: stage.left - wrap.left + "px", top: stage.top - wrap.top + "px",
    width: stage.width + "px", height: stage.height + "px",
    border: "0", borderRadius: "0", background: "none", overflow: "hidden",
  });
  svg.firstElementChild.setAttribute(
    "points", roiOverlayPoints(r).map((p) => p.x + "," + p.y).join(" ")
  );
  return r;
}

function wireTools() {
  const stage = $("stage");
  const rubber = $("rubber");
  let start = null; // element coords
  let startImg = null;
  let dragContext = null;
  let dragPointer = null;
  let current = null;

  const isAnnotationTool = (tool) =>
    tool === "measure" || tool === "pin" || tool === "box" || tool === "astromap";
  const annotationToolBlocked = () =>
    (typeof annotationOwnerReady === "function" && !annotationOwnerReady()) ||
    (typeof annLocked === "function" && annLocked()) ||
    Boolean(state.quitPreparing);

  $("roi-toggle").onclick = () => setTool("roi");
  $("roi-move").onclick = () => {
    if (state.roi) setTool("move");
  };
  $("tool-measure").onclick = () => {
    if (state.tool !== "measure" && annotationToolBlocked()) return;
    setTool("measure");
  };
  $("tool-pin").onclick = () => {
    if (state.tool !== "pin" && annotationToolBlocked()) return;
    setTool("pin");
  };
  $("tool-box").title = "Source-aligned rectangle";
  $("tool-box").onclick = () => {
    if (state.tool !== "box" && annotationToolBlocked()) return;
    setTool("box");
  };

  let moveFrom = null; // roi and its origin at drag start (move mode)
  let landmarkStart = null; // a click, not a drag, places an alignment point
  const drawStart = () => state.tool === "astromap"
    ? imageToViewerElementPoint(startImg) : start;
  // Ends a gesture; one that did not finish (a tool change, a lost pointer,
  // an update freezing the pane) leaves nothing behind: a moved region goes
  // back, the live ruler goes, and a pending landmark click is dropped.
  const clearDrag = () => {
    const pointer = dragPointer;
    if (moveFrom && state.roi === moveFrom.roi) {
      // the size may have changed during the drag (a typed width applied on
      // blur), so the old origin must still keep the region inside the image
      state.roi.x = Math.max(0, Math.min(moveFrom.x, state.info.width - state.roi.w));
      state.roi.y = Math.max(0, Math.min(moveFrom.y, state.info.height - state.roi.h));
      moveRoiOverlay();
    }
    start = startImg = dragContext = dragPointer = current = moveFrom = landmarkStart = null;
    rubber.style.display = "none";
    stage.classList.remove("grabbing");
    if (state.tempLine) {
      state.tempLine = null;
      renderAnnotations();
    }
    try { if (pointer !== null) stage.releasePointerCapture(pointer); } catch (_) { /* optional */ }
  };
  state.cancelToolDrag = clearDrag;
  state.viewer.addHandler("update-viewport", () => {
    if (state.tool === "astromap" && start && current)
      positionRubber(drawStart(), current);
  });
  stage.addEventListener("pointerdown", (ev) => {
    if (dragPointer !== null) return;
    const frameLinked = state.viewportRelay?.compare?.enabled && state.viewportRelay.compare.frameLinked;
    // In linked Compare, Shift-drag belongs to alignment even with Astromap
    // open or armed. Do not turn a busy alignment gesture into a new ROI.
    const astromapDrag = ev.button === 0 && ev.pointerType !== "touch" && ev.shiftKey &&
      !ev.metaKey && !ev.ctrlKey && !ev.altKey && !frameLinked;
    if (!state.tool && !state.landmark.active && astromapDrag && !state.windows.astromap.isHidden() &&
        astromapReady()) setTool("astromap");
    if (state.landmark.active && !state.tool && ev.button === 0) {
      landmarkStart = elementPoint(ev, stage);
      return; // OpenSeadragon keeps the drag, so the user can still pan
    }
    if (!state.tool || ev.button !== 0) return;
    if (state.tool === "astromap" && (!astromapDrag || !astromapReady())) return;
    if (isAnnotationTool(state.tool) && annotationToolBlocked()) {
      setTool(null);
      return;
    }
    if (state.tool === "move" && !state.roi) return;
    start = current = elementPoint(ev, stage);
    // A camera change during the drag must not move its source-image anchor.
    startImg = state.tool === "astromap" ? viewerElementToImagePoint(start) : imgPoint(start);
    dragContext = activeFrameContext()?.key;
    dragPointer = ev.pointerId;
    if (state.tool === "move") {
      moveFrom = { roi: state.roi, x: state.roi.x, y: state.roi.y };
      stage.classList.add("grabbing");
    }
    if (state.tool === "roi" || state.tool === "box" || state.tool === "astromap") {
      rubber.style.display = "block";
      positionRubber(start, start);
    }
    try { stage.setPointerCapture(ev.pointerId); } catch (_) { /* optional */ }
    ev.preventDefault();
    ev.stopPropagation();
  }, true);

  stage.addEventListener("pointermove", (ev) => {
    if (!state.tool || !start || ev.pointerId !== dragPointer) return;
    const cur = current = elementPoint(ev, stage);
    if (state.tool === "move" && moveFrom) {
      const p = imgPoint(cur);
      const r = state.roi;
      r.x = Math.round(clamp(moveFrom.x + (p.x - startImg.x), 0, state.info.width - r.w));
      r.y = Math.round(clamp(moveFrom.y + (p.y - startImg.y), 0, state.info.height - r.h));
      moveRoiOverlay();
    } else if (state.tool === "roi" || state.tool === "box" || state.tool === "astromap") {
      positionRubber(drawStart(), cur);
    } else if (state.tool === "measure") {
      const p = imgPoint(cur);
      state.tempLine = { x1: startImg.x, y1: startImg.y, x2: p.x, y2: p.y };
      renderAnnotations();
    }
    ev.preventDefault();
    ev.stopPropagation();
  }, true);

  stage.addEventListener("pointerup", (ev) => {
    if (landmarkStart) {
      const end = elementPoint(ev, stage);
      const moved = Math.hypot(end.x - landmarkStart.x, end.y - landmarkStart.y);
      landmarkStart = null;
      if (moved < 6 && state.landmark.active && !state.tool) placeLandmark(end);
      return;
    }
    if (!state.tool || !start || ev.pointerId !== dragPointer || ev.button !== 0) return;
    if (dragContext !== activeFrameContext()?.key) {
      setTool(null);
      return;
    }
    const end = elementPoint(ev, stage);
    const endImg = imgPoint(end);
    const rectangle = state.tool === "roi" || state.tool === "box" || state.tool === "astromap"
      ? positionRubber(drawStart(), end) : null;
    rubber.style.display = "none";
    const tool = state.tool;
    const moved = Math.hypot(end.x - start.x, end.y - start.y);

    if (tool === "move") {
      moveFrom = null;
      stage.classList.remove("grabbing");
      updateRoiPanel(); // position changed; size and readouts stay
    } else if (tool === "roi") {
      finishSelection(rectangle);
    } else if (tool === "measure") {
      state.tempLine = null;
      if (annotationToolBlocked()) {
        setTool(null);
      } else if (moved >= 6) {
        addAnnotation({
          type: "line",
          x1: startImg.x, y1: startImg.y, x2: endImg.x, y2: endImg.y,
          text: "",
        });
        setTool(null); // hand the mouse back for panning and zooming
      }
      renderAnnotations();
    } else if (tool === "astromap") {
      if (moved >= 6 && astromapReady()) addAstromapRoi(rectangle);
      setTool(null);
    } else if (tool === "box") {
      if (annotationToolBlocked()) {
        setTool(null);
      } else if (moved >= 6 && rectangle && rectangle.w > 0 && rectangle.h > 0) {
        const item = addAnnotation({ type: "box", ...rectangle, text: "" });
        setTool(null);
        openEditor(item.id);
      }
    } else if (tool === "pin") {
      if (annotationToolBlocked()) {
        setTool(null);
      } else if (moved < 8) {
        const item = addAnnotation({ type: "pin", x: endImg.x, y: endImg.y, text: "" });
        setTool(null);
        openEditor(item.id);
      }
    }
    clearDrag();
    ev.preventDefault();
    ev.stopPropagation();
  }, true);

  const cancelDrag = (ev) => {
    if (ev.pointerId !== dragPointer) return;
    clearDrag();
    if (state.tool === "astromap") setTool(null);
  };
  stage.addEventListener("pointercancel", cancelDrag, true);
  stage.addEventListener("lostpointercapture", cancelDrag, true);

  $("roi-clear").onclick = clearRoi;
  $("roi-full").onclick = () => applyRoi(0, 0, state.info.width, state.info.height);
  $("roi-dl-nd2").onclick = () => downloadRoi("nd2");
  $("roi-dl-tiff").onclick = () => downloadRoi("tiff");
  $("roi-dl-png").onclick = () => downloadRoi("png");
  $("roi-dl-jpg").onclick = () => downloadRoi("jpg");
  $("roi-dl-svg-scale").onclick = () => downloadRoi("svg", true);
  $("roi-dl-jpg-scale").onclick = () => downloadRoi("jpg", true);
  if (state.info.nd2Export === false) {
    const b = $("roi-dl-nd2");
    b.disabled = true;
    b.title = (typeof state.info.nd2ExportReason === "string" && state.info.nd2ExportReason.trim()) ||
      ("ND2 export needs the limnd2 package on the server — " +
       "pip install --index-url https://pypi.laboratory-imaging.com/simple limnd2");
    b.classList?.remove?.("primary");
    if (state.info.tiffExport !== false) $("roi-dl-tiff")?.classList?.add?.("primary");
  }

  wireRoiDims();
  wireAnnotationPanel();
}

/* ---- Astromap: persistent vector regions and bounded whole-slide export --- */

function astromapReady() {
  return !!(state.info && activeFrameContext() && annotationOwnerReady() &&
    !annLocked() && !state.quitPreparing && !state.astromap.exporting && spatialImageReady());
}

function astromapItems() {
  return state.annotations.filter((a) => a.type === "box" && a.astromap === true);
}

function astromapDisplayNote(item) {
  const text = item.text || "";
  // AstroMapper's default NOTE repeats INDEX. Keep it in the annotation and
  // subsequent exports, but show only our numbered button/overlay label.
  return Number.isSafeInteger(item.astromapImportIndex) &&
    text.trim() === String(item.astromapImportIndex) ? "" : text;
}

function selectAstromapRoi(id, locate = true) {
  const item = astromapItems().find((a) => a.id === id);
  if (!item) return false;
  state.astromap.activeId = id;
  renderAnnotations();
  refreshAstromapPanel();
  if (locate) panToAstromapRoi(item);
  return true;
}

function navigateAstromapKey(ev) {
  const step = ev.key === "ArrowLeft" ? -1 : ev.key === "ArrowRight" ? 1 : 0;
  const shortcuts = window.Nd2ShortcutRouter;
  if (!step || ev.defaultPrevented || ev.metaKey || ev.ctrlKey || ev.altKey || ev.shiftKey ||
      !shortcuts || shortcuts.isTypingEvent(ev)) return false;
  if (ev.target.closest?.("#tb-plate-view, #plate-view-menu, #scene-picker, #scene-picker-menu")) return false;
  if (state.quitPreparing || state.landmark.active || state.viewportRelay.alignmentDrag ||
      !state.windows?.astromap || state.windows.astromap.isHidden() ||
      !state.astromap?.activeId || !activeFrameContext() ||
      !annotationOwnerReady() || !spatialImageReady()) return false;
  // Match the numbered rows, including regions excluded from export. Neither
  // their IDs nor imported labels necessarily follow the displayed order.
  const items = astromapItems();
  const index = items.findIndex((item) => item.id === state.astromap.activeId);
  if (index < 0) return false;
  ev.preventDefault();
  ev.stopImmediatePropagation(); // no plate/Compare arrow action or OSD pan
  const next = Math.max(0, Math.min(items.length - 1, index + step));
  if (next !== index) {
    const focusRow = !!ev.target.closest?.("#astromap-list");
    selectAstromapRoi(items[next].id);
    const row = state.astromap.rows.get(items[next].id);
    row?.el.scrollIntoView({ block: "nearest", inline: "nearest" });
    if (focusRow) row?.number.focus({ preventScroll: true });
  }
  return true;
}

function wireAstromapKeys() {
  // Register before plate/Compare handlers so one key has one navigation owner.
  window.addEventListener("keydown", navigateAstromapKey, true);
}

function panToAstromapRoi(item) {
  // Retain the displayed scale even if a previous zoom is still animating.
  // This changes only the camera center; ROI size never determines zoom.
  window.Nd2ViewerGeometry.centerOnPreservingZoom(state.viewer.viewport,
    { x: item.x + item.w / 2, y: item.y + item.h / 2 }, OpenSeadragon);
}

function postAstromapState() {
  if (window.parent === window || !state.windows?.astromap) return;
  window.parent.postMessage({ nd2wsi: "astromap-state", version: VIEWPORT_PROTOCOL_VERSION,
    sid: currentSlideSid(), paneInstanceId: state.viewportRelay.commandGate.paneInstanceId,
    open: !state.windows.astromap.isHidden(), ready: !!activeFrameContext() }, location.origin);
}

function toggleAstromap(forceOpen = false) {
  if (state.quitPreparing || !state.windows?.astromap) return false;
  const panel = state.windows.astromap;
  if (forceOpen || panel.isHidden()) panel.open();
  else { panel.close(); if (state.tool === "astromap") setTool(null); }
  refreshAstromapPanel();
  return true;
}

function requestAstromap() {
  if (state.quitPreparing) return false;
  if (window.parent === window) return toggleAstromap();
  refreshSpatialContext();
  window.parent.postMessage({ nd2wsi: "astromap-shortcut", version: VIEWPORT_PROTOCOL_VERSION,
    sid: currentSlideSid(), ...spatialIdentity() }, location.origin);
  return true;
}

function addAstromapRoi(rect) {
  if (!astromapReady()) return null;
  if (astromapItems().length >= 2000) {
    const status = typeof $ === "function" ? $("astromap-status") : null;
    if (status) status.textContent = "Astromap supports up to 2000 regions";
    showToast("Astromap supports up to 2000 regions");
    return null;
  }
  const normalized = window.Nd2Astromap.normalizeRect(rect, state.info.width, state.info.height);
  if (!normalized) { showToast("Draw a region inside the image"); return null; }
  if (astromapItems().some((a) => window.Nd2Astromap.overlaps(normalized, a))) {
    showToast("This region overlaps another Astromap region");
    return null;
  }
  const item = addAnnotation({ type: "box", ...normalized, text: "",
    astromap: true, astromapEnabled: true });
  selectAstromapRoi(item.id, false);
  state.astromap.rows.get(item.id)?.note.focus({ preventScroll: true });
  return item;
}

function clearAstromapRois() {
  if (!astromapReady() || state.astromap.importReading) return false;
  const ids = new Set(astromapItems().map((item) => item.id));
  if (!ids.size) return false;
  if (typeof pushUndoSnapshot === "function") pushUndoSnapshot(undefined, "clear Astromap ROIs");
  if (ids.has(state.editingId)) closeEditor(false);
  if (state.tool === "astromap") state.cancelToolDrag?.();
  state.annotations = state.annotations.filter((item) => item.type !== "box" || item.astromap !== true);
  state.astromap.activeId = null;
  // One revision, render and save for the whole batch; manual annotations stay.
  annotationsChanged();
  $("astromap-status").textContent = `Cleared ${ids.size} Astromap region${ids.size === 1 ? "" : "s"}.`;
  return true;
}

let astromapClearTimer = null;

function disarmAstromapClearConfirm() {
  if (astromapClearTimer !== null) {
    clearTimeout(astromapClearTimer);
    astromapClearTimer = null;
  }
  const btn = $("astromap-clear-all");
  if (!btn) return;
  if (btn.dataset?.confirmClear) {
    delete btn.dataset.confirmClear;
    btn.classList?.remove?.("confirming");
    btn.textContent = "Clear all";
  }
}

function requestClearAstromapRois() {
  if (!astromapReady() || state.astromap.importReading) return false;
  const count = astromapItems().length;
  if (!count) {
    disarmAstromapClearConfirm();
    return false;
  }
  const btn = $("astromap-clear-all");
  if (btn && btn.dataset?.confirmClear !== "true") {
    btn.dataset.confirmClear = "true";
    btn.classList?.add?.("confirming");
    btn.textContent = `Confirm clear (${count})`;
    const status = $("astromap-status");
    if (status) {
      status.textContent = `Click Confirm clear (${count}) again to remove all Astromap regions.`;
    }
    if (astromapClearTimer !== null) clearTimeout(astromapClearTimer);
    astromapClearTimer = setTimeout(() => disarmAstromapClearConfirm(), 3800);
    return false;
  }
  disarmAstromapClearConfirm();
  const cleared = clearAstromapRois();
  if (cleared && typeof showActionToast === "function") {
    showActionToast(
      `Cleared ${count} Astromap region${count === 1 ? "" : "s"}`,
      "Undo",
      () => { if (typeof undoAnnotationHistory === "function") undoAnnotationHistory(); }
    );
  }
  return cleared;
}

function refreshAstromapPanel() {
  if (!state.astromap || !state.info || !$("astromap-list")) return;
  const items = astromapItems(), ready = astromapReady();
  if (!items.some((a) => a.id === state.astromap.activeId)) state.astromap.activeId = items[0]?.id || null;
  const list = $("astromap-list"), rows = state.astromap.rows;
  // Rows follow edits and plate frames while the panel is open; opening it
  // refreshes them (makeMacWindow onOpen).
  const rowsShown = !state.windows?.astromap?.isHidden();
  const ids = new Set(items.map((a) => a.id));
  for (const [id, row] of rows) if (rowsShown && !ids.has(id)) { row.el.remove(); rows.delete(id); }
  const size = window.Nd2Astromap.exportSize(state.info.width, state.info.height);
  if (rowsShown) items.forEach((a, index) => {
    let row = rows.get(a.id);
    if (!row) {
      const el = document.createElement("div"); el.className = "astromap-item";
      const include = document.createElement("input"); include.type = "checkbox";
      const number = document.createElement("button"); number.className = "astromap-number"; number.type = "button";
      const note = document.createElement("input"); note.type = "text"; note.maxLength = 4096; note.className = "astromap-note";
      const remove = document.createElement("button"); remove.type = "button"; remove.className = "astromap-remove"; remove.textContent = "×";
      const coords = document.createElement("div"); coords.className = "astromap-coordinates";
      const find = () => state.annotations.find((item) => item.id === a.id && item.astromap === true);
      include.onchange = () => {
        const item = find(); if (!item || !astromapReady()) return;
        if (typeof pushUndoSnapshot === "function") pushUndoSnapshot(undefined, "toggle Astromap ROI");
        item.astromapEnabled = include.checked; annotationsChanged();
      };
      let noteFocusSnapshot = null;
      let noteFocusRecorded = false;
      note.onfocus = () => {
        noteFocusSnapshot = typeof captureAnnotationSnapshot === "function" ? captureAnnotationSnapshot() : null;
        noteFocusRecorded = false;
      };
      note.oninput = () => {
        const item = find(); if (!item || !astromapReady()) return;
        if (!noteFocusRecorded && item.text !== note.value && typeof pushUndoSnapshot === "function") {
          pushUndoSnapshot(noteFocusSnapshot || undefined, "edit ROI note");
          noteFocusRecorded = true;
        }
        item.text = note.value;
        // the label editor open on this region would otherwise write its
        // older text back when it closes
        if (state.editingId === item.id && !$("ann-editor").hidden) $("ann-text").value = note.value;
        annotationsChanged();
      };
      number.onclick = () => selectAstromapRoi(a.id);
      remove.onclick = () => { if (astromapReady() && find()) removeAnnotation(a.id); };
      el.append(include, number, note, remove, coords);
      row = { el, include, number, note, remove, coords };
      rows.set(a.id, row);
    }
    row.include.checked = a.astromapEnabled !== false;
    row.include.setAttribute("aria-label", `Include region ${index + 1}`);
    row.number.textContent = String(index + 1);
    row.number.title = `Go to region ${index + 1}`;
    row.number.setAttribute("aria-pressed", String(a.id === state.astromap.activeId));
    row.note.setAttribute("aria-label", `Note for region ${index + 1}`);
    row.note.placeholder = "Note";
    if (document.activeElement !== row.note) row.note.value = astromapDisplayNote(a);
    row.remove.setAttribute("aria-label", `Delete region ${index + 1}`);
    row.include.disabled = row.note.disabled = row.remove.disabled = !ready;
    const box = window.Nd2Astromap.scaledCoordinates(a, state.info.width, state.info.height, size.width, size.height);
    row.coords.textContent = `JPG px: ${box.x1}, ${box.y1} → ${box.x2}, ${box.y2}`;
    row.el.classList.toggle("excluded", a.astromapEnabled === false);
    row.el.classList.toggle("selected", a.id === state.astromap.activeId);
    // Reuse the same nodes while typing; moving existing nodes would lose IME focus in WebKit.
    if (list.children[index] !== row.el) list.insertBefore(row.el, list.children[index] || null);
  });
  $("astromap-empty").hidden = items.length > 0;
  $("astromap-size").textContent = `${fmtInt(size.width)} × ${fmtInt(size.height)} px JPG · coordinates match this image`;
  const reason = annLocked() ? "The source file is missing; annotation is locked"
    : !activeFrameContext() ? "Choose a site before adding regions"
    : !annotationOwnerReady() ? "Wait for this site's annotations to load"
    : "Shift-drag to add a rectangle. Pan and zoom as usual.";
  $("astromap-hint").textContent = reason;
  $("astromap-draw").disabled = !ready;
  $("astromap-add-current").disabled = !ready || !frameOwnsRoi();
  const exportDisabled = !ready || !window.Nd2Astromap.selectedRois(state.annotations).length;
  $("astromap-export").disabled = $("astromap-export-pdf").disabled = exportDisabled;
  $("astromap-measure").disabled = exportDisabled;
  $("astromap-export").textContent = state.astromap.exporting ? "Preparing export…" : "Export JPG + TXT";
  $("astromap-export-pdf").textContent = state.astromap.exporting ? "Preparing export…" : "Export ZIP with PDF";
  refreshAstromapImport(ready);
  postAstromapState();
}

async function exportAstromap(includePdf = false, measurements = false) {
  if (!astromapReady()) return false;
  closeEditor(true);
  const captured = activeFrameContext();
  const rois = window.Nd2Astromap.selectedRois(state.annotations, measurements);
  if (!rois.length) { showToast("Select at least one Astromap region"); return false; }
  const payload = { generation: state.info.generation || "", rois,
    channels: [...state.channels], window: lutParam() || null, frame: captured.frame };
  const customCol = typeof colorParam === "function" ? colorParam() : null;
  if (customCol) payload.col = customCol;
  const withPdf = includePdf === true;
  if (withPdf) payload.include_pdf = true;
  if (measurements) payload.measurements = true;
  state.astromap.exporting = true;
  $("astromap-status").textContent = withPdf ? "Preparing JPG, coordinates and PDF…" : "Preparing JPG and coordinates…";
  if (measurements) $("astromap-status").textContent = "Measuring native pixels…";
  refreshAstromapPanel();
  try {
    const response = await fetch("api/astromap", { method: "POST",
      headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || `Export failed (HTTP ${response.status})`);
    if (activeFrameContext()?.key !== captured.key || state.quitPreparing) {
      throw new Error("The displayed image changed. Export again from the intended image.");
    }
    const url = new URL(result.download_url, location.href);
    if (url.origin !== location.origin || url.pathname !== location.pathname + "api/astromap/download") {
      throw new Error("The export returned an invalid download location");
    }
    const a = document.createElement("a");
    a.href = url.href; a.download = result.filename || "";
    document.body.append(a); a.click(); a.remove();
    $("astromap-status").textContent = `${result.count} regions · ${fmtInt(result.width)} × ${fmtInt(result.height)} px · JPG + TXT${withPdf ? " + PDF" : ""} in ZIP`;
    if (measurements) $("astromap-status").textContent = `${result.count} ${result.count === 1 ? "region" : "regions"} measured · CSV ready`;
    showToast(measurements ? "ROI measurements ready" : "Astromap export ready — choose where to save the ZIP");
    return true;
  } catch (error) {
    $("astromap-status").textContent = error.message || "Astromap export failed";
    showToast(error.message || "Astromap export failed");
    return false;
  } finally {
    state.astromap.exporting = false;
    refreshAstromapPanel();
  }
}

function reviewAstromapImport(pending) {
  return window.Nd2AstromapImport.review(pending.text,
    { width: Number($("astromap-import-width").value), height: Number($("astromap-import-height").value) },
    { repairZeroArea: $("astromap-import-repair").checked === true });
}

function showAstromapImportReview(review) {
  $("astromap-import-review").hidden = !review?.issues.length;
  $("astromap-import-review-summary").textContent = review
    ? `${review.skippedCount} skipped · ${review.repairedCount} repaired` : "";
  // Use textContent: notes and malformed rows are user text, never HTML.
  $("astromap-import-review-details").textContent = review
    ? review.issues.map(issue => `${issue.repaired ? "Repaired" : "Skipped"}: ${issue.message}\nOriginal: ${issue.raw}`).join("\n\n") : "";
}

function refreshAstromapImport(ready = astromapReady()) {
  const pending = state.astromap.pendingImport;
  const busy = !!state.astromap.importReading;
  $("astromap-import").disabled = !ready || busy;
  const hasAstromapRois = astromapItems().length > 0;
  $("astromap-clear-all").disabled = !ready || busy || !hasAstromapRois;
  if ((!ready || busy || !hasAstromapRois) && typeof disarmAstromapClearConfirm === "function") {
    disarmAstromapClearConfirm();
  }
  $("astromap-import-options").hidden = !pending;
  if (!pending) state.astromap.importSizeError = false;
  const size = [Number($("astromap-import-width").value), Number($("astromap-import-height").value)];
  const validSize = size.every((n) => Number.isSafeInteger(n) && n > 0);
  const current = pending && pending.contextKey === activeFrameContext()?.key;
  let review = null;
  if (pending && current) {
    if (!validSize) {
      $("astromap-import-repair-row").hidden = true;
      if (typeof showAstromapImportReview === "function") showAstromapImportReview(null);
      else $("astromap-import-review").hidden = true;
      $("astromap-import-status").textContent = "Enter positive whole-number image dimensions.";
      state.astromap.importSizeError = true;
    } else {
      try {
        window.Nd2AstromapImport.checkAspectRatio?.(
          { width: size[0], height: size[1] },
          { width: state.info.width, height: state.info.height }
        );
        review = reviewAstromapImport(pending);
        if (state.astromap.importSizeError) {
          $("astromap-import-status").textContent = "";
          state.astromap.importSizeError = false;
        }
        $("astromap-import-name").textContent = `${pending.name} · ${review.count} of ${review.total} regions ready`;
        $("astromap-import-repair-row").hidden = !review.issues.some(issue => issue.repairable);
        showAstromapImportReview(review);
      } catch (error) {
        review = null;
        $("astromap-import-repair-row").hidden = true;
        if (typeof showAstromapImportReview === "function") showAstromapImportReview(null);
        else $("astromap-import-review").hidden = true;
        $("astromap-import-status").textContent = error.message;
        state.astromap.importSizeError = true;
      }
    }
  }
  if (pending && !current) {
    state.astromap.importSizeError = false;
    $("astromap-import-status").textContent = "The displayed image changed. Choose the TXT again for the intended image.";
  }
  $("astromap-import-confirm").disabled = !ready || busy || !current || !review?.count;
  $("astromap-import-confirm").textContent = review?.skippedCount ? `Import ${review.count} valid regions` : "Import regions";
  $("astromap-import-repair").disabled = busy || !current;
  $("astromap-import-jpg").disabled = !ready || busy || !current;
  $("astromap-import-width").disabled = $("astromap-import-height").disabled = busy;
}

async function readAstromapImportFile(file) {
  if (!file || !astromapReady()) return false;
  const contextKey = activeFrameContext()?.key;
  const seq = state.astromap.importSeq = (state.astromap.importSeq || 0) + 1;
  state.astromap.pendingImport = null;
  state.astromap.importReading = true;
  $("astromap-import-repair").checked = false;
  showAstromapImportReview(null);
  $("astromap-import-status").textContent = "Reading ROI coordinates…";
  refreshAstromapImport();
  try {
    if (file.size > 32 * 1024 * 1024) throw new Error("ROI TXT must be smaller than 32 MiB");
    let text;
    if (typeof file.arrayBuffer === "function") {
      const bytes = new Uint8Array(await file.arrayBuffer());
      let enc = "utf-8";
      if (bytes.length >= 2 && bytes[0] === 0xff && bytes[1] === 0xfe) enc = "utf-16le";
      else if (bytes.length >= 2 && bytes[0] === 0xfe && bytes[1] === 0xff) enc = "utf-16be";
      try {
        text = new TextDecoder(enc, { fatal: true }).decode(bytes);
      } catch (_) {
        throw new Error("Save the ROI text as UTF-8 or UTF-16");
      }
    } else {
      text = await file.text();
    }
    if (seq !== state.astromap.importSeq) return false;
    if (contextKey !== activeFrameContext()?.key || !astromapReady())
      throw new Error("The displayed image changed. Choose the TXT again for the intended image.");
    const size = state.info.raster ? { width: state.info.width, height: state.info.height }
      : window.Nd2Astromap.exportSize(state.info.width, state.info.height);
    // File-level failures remain fatal. Row-level problems are reviewed before
    // append, using the original text again whenever dimensions/options change.
    window.Nd2AstromapImport.review(text);
    state.astromap.pendingImport = { text, contextKey, name: file.name };
    $("astromap-import-width").value = size.width;
    $("astromap-import-height").value = size.height;
    state.astromap.importSizeError = false;
    $("astromap-import-status").textContent = "Confirm the coordinate image size and review any skipped regions. The original TXT stays unchanged.";
    return true;
  } catch (error) {
    if (seq === state.astromap.importSeq) $("astromap-import-status").textContent = error.message;
    return false;
  } finally {
    if (seq === state.astromap.importSeq) {
      state.astromap.importReading = false;
      refreshAstromapImport();
    }
  }
}

async function readAstromapImportJpg(file) {
  const pending = state.astromap.pendingImport;
  if (!file || !pending || !astromapReady() || state.astromap.importReading) return false;
  const seq = state.astromap.importSeq = (state.astromap.importSeq || 0) + 1;
  state.astromap.importReading = true;
  refreshAstromapImport();
  let readError = null;
  try {
    const size = await window.Nd2AstromapImport.readImageSize(file);
    if (seq !== state.astromap.importSeq) return false;
    if (state.astromap.pendingImport !== pending || pending.contextKey !== activeFrameContext()?.key)
      throw new Error("The displayed image changed. Choose the TXT again for the intended image.");
    $("astromap-import-width").value = size.width;
    $("astromap-import-height").value = size.height;
    state.astromap.importSizeError = false;
    $("astromap-import-status").textContent = `${file.name}: ${fmtInt(size.width)} × ${fmtInt(size.height)} px. Ready to import.`;
    return true;
  } catch (error) {
    readError = error?.message ?? String(error);
    return false;
  } finally {
    if (seq === state.astromap.importSeq) {
      state.astromap.importReading = false;
      refreshAstromapImport();
      if (readError !== null) $("astromap-import-status").textContent = readError;
    }
  }
}

function commitAstromapImport() {
  const pending = state.astromap.pendingImport;
  if (!pending || !astromapReady() || state.astromap.importReading) return false;
  try {
    if (pending.contextKey !== activeFrameContext()?.key)
      throw new Error("The displayed image changed. Choose the TXT again for the intended image.");
    const review = reviewAstromapImport(pending);
    showAstromapImportReview(review);
    if (!review.count) throw new Error("No valid regions to import. Check the image dimensions or review the rows below.");
    const boxes = window.Nd2AstromapImport.mapToSource(review.rows,
      { width: Number($("astromap-import-width").value), height: Number($("astromap-import-height").value) },
      { width: state.info.width, height: state.info.height });
    if (astromapItems().length + boxes.length > 2000) throw new Error("Astromap supports up to 2000 regions");
    closeEditor(true);
    // Map every accepted row before appending once. Existing annotations and
    // original TXT coordinates remain unchanged; omitted rows stay in the report.
    const imported = boxes.map((box) => ({ id: "a" + Date.now().toString(36) + annCounter++, ...box }));
    if (typeof pushUndoSnapshot === "function") pushUndoSnapshot(undefined, "import Astromap ROIs");
    state.annotations.push(...imported);
    state.astromap.activeId = imported[0]?.id || state.astromap.activeId;
    state.astromap.pendingImport = null;
    annotationsChanged();
    $("astromap-import-status").textContent = `Imported ${boxes.length} regions from ${pending.name}.` +
      (review.issues.length ? ` ${review.skippedCount} skipped; ${review.repairedCount} repaired. See row details below.` : "");
    return true;
  } catch (error) {
    $("astromap-import-status").textContent = error.message;
    return false;
  }
}

function wireAstromapImport() {
  $("astromap-import").onclick = () => { if (astromapReady()) $("astromap-import-file").click(); };
  $("astromap-import-file").onchange = async () => {
    const input = $("astromap-import-file");
    await readAstromapImportFile(input.files[0]);
    input.value = "";
  };
  $("astromap-import-jpg").onclick = () => $("astromap-import-jpg-file").click();
  $("astromap-import-jpg-file").onchange = async () => {
    const input = $("astromap-import-jpg-file");
    await readAstromapImportJpg(input.files[0]);
    input.value = "";
  };
  $("astromap-import-confirm").onclick = commitAstromapImport;
  $("astromap-import-cancel").onclick = () => {
    state.astromap.importSeq = (state.astromap.importSeq || 0) + 1;
    state.astromap.pendingImport = null;
    showAstromapImportReview(null);
    state.astromap.importReading = false;
    $("astromap-import-status").textContent = "";
    refreshAstromapImport();
  };
  for (const id of ["astromap-import-width", "astromap-import-height"])
    $(id).oninput = () => refreshAstromapImport();
  $("astromap-import-repair").onchange = () => refreshAstromapImport();
}

function wireAstromap() {
  wireAstromapImport();
  $("astromap-draw").onclick = () => { if (astromapReady()) setTool("astromap"); };
  $("astromap-add-current").onclick = () => {
    if (frameOwnsRoi()) addAstromapRoi({ ...state.roi });
  };
  $("astromap-clear-all").onclick = () => (
    typeof requestClearAstromapRois === "function" ? requestClearAstromapRois() : clearAstromapRois()
  );
  $("astromap-export").onclick = () => exportAstromap();
  $("astromap-export-pdf").onclick = () => exportAstromap(true);
  $("astromap-measure").onclick = () => exportAstromap(false, true);
  const observer = new MutationObserver(() => {
    if (state.windows.astromap.isHidden() && state.tool === "astromap") setTool(null);
    postAstromapState();
  });
  observer.observe($("win-astromap"), { attributes: true, attributeFilter: ["class"] });
  window.addEventListener("pagehide", () => observer.disconnect(), { once: true });
  refreshAstromapPanel();
}

/* ---- annotations: model, sidecar persistence, SVG rendering ---------------- */

let annCounter = 0;
const MAX_HISTORY_STEPS = 50;

function captureAnnotationSnapshot() {
  return {
    annContext: state.annContext || 0,
    annotations: JSON.parse(JSON.stringify(state.annotations || [])),
    activeAstromapId: state.astromap?.activeId || null,
  };
}

function pushUndoSnapshot(snapshot = captureAnnotationSnapshot(), label = "") {
  if (state.historyApplying || state.quitPreparing) return false;
  if (typeof annLocked === "function" && annLocked()) return false;
  if (!Array.isArray(state.undoStack)) state.undoStack = [];
  if (!Array.isArray(state.redoStack)) state.redoStack = [];
  const ctx = state.annContext || 0;
  state.undoStack = state.undoStack.filter((entry) => entry.annContext === ctx);
  const top = state.undoStack[state.undoStack.length - 1];
  const serialized = JSON.stringify(snapshot.annotations);
  if (top && JSON.stringify(top.annotations) === serialized) return false;
  state.undoStack.push({
    annContext: ctx,
    annotations: JSON.parse(serialized),
    activeAstromapId: snapshot.activeAstromapId || null,
    label: String(label || ""),
  });
  if (state.undoStack.length > MAX_HISTORY_STEPS) {
    state.undoStack.splice(0, state.undoStack.length - MAX_HISTORY_STEPS);
  }
  state.redoStack = [];
  return true;
}

function applyHistoryEntry(entry) {
  state.historyApplying = true;
  try {
    if ($("ann-editor") && !$("ann-editor").hidden && typeof closeEditor === "function") {
      closeEditor(false);
    }
    state.annotations = JSON.parse(JSON.stringify(entry.annotations));
    if (state.astromap) {
      state.astromap.activeId = entry.activeAstromapId || null;
    }
    annotationsChanged();
  } finally {
    state.historyApplying = false;
  }
}

function undoAnnotationHistory() {
  if (state.quitPreparing || (typeof annLocked === "function" && annLocked()) ||
      (typeof annotationOwnerReady === "function" && !annotationOwnerReady())) {
    return false;
  }
  if ($("ann-editor") && !$("ann-editor").hidden && typeof closeEditor === "function") {
    closeEditor(true);
  }
  const ctx = state.annContext || 0;
  if (!Array.isArray(state.undoStack)) state.undoStack = [];
  if (!Array.isArray(state.redoStack)) state.redoStack = [];
  state.undoStack = state.undoStack.filter((entry) => entry.annContext === ctx);
  state.redoStack = state.redoStack.filter((entry) => entry.annContext === ctx);
  if (!state.undoStack.length) {
    if (typeof showToast === "function") showToast("Nothing to undo");
    return false;
  }
  const current = captureAnnotationSnapshot();
  const prev = state.undoStack.pop();
  state.redoStack.push({ ...current, label: prev.label });
  if (state.redoStack.length > MAX_HISTORY_STEPS) {
    state.redoStack.splice(0, state.redoStack.length - MAX_HISTORY_STEPS);
  }
  applyHistoryEntry(prev);
  if (typeof showToast === "function") {
    showToast(prev.label ? `Undid ${prev.label}` : "Undid change");
  }
  return true;
}

function redoAnnotationHistory() {
  if (state.quitPreparing || (typeof annLocked === "function" && annLocked()) ||
      (typeof annotationOwnerReady === "function" && !annotationOwnerReady())) {
    return false;
  }
  if ($("ann-editor") && !$("ann-editor").hidden && typeof closeEditor === "function") {
    closeEditor(true);
  }
  const ctx = state.annContext || 0;
  if (!Array.isArray(state.undoStack)) state.undoStack = [];
  if (!Array.isArray(state.redoStack)) state.redoStack = [];
  state.undoStack = state.undoStack.filter((entry) => entry.annContext === ctx);
  state.redoStack = state.redoStack.filter((entry) => entry.annContext === ctx);
  if (!state.redoStack.length) {
    if (typeof showToast === "function") showToast("Nothing to redo");
    return false;
  }
  const current = captureAnnotationSnapshot();
  const next = state.redoStack.pop();
  state.undoStack.push({ ...current, label: next.label });
  if (state.undoStack.length > MAX_HISTORY_STEPS) {
    state.undoStack.splice(0, state.undoStack.length - MAX_HISTORY_STEPS);
  }
  applyHistoryEntry(next);
  if (typeof showToast === "function") {
    showToast(next.label ? `Redid ${next.label}` : "Redid change");
  }
  return true;
}

function moveAnnotation(id, dx, dy) {
  if (state.quitPreparing || (typeof annLocked === "function" && annLocked()) ||
      (typeof annotationOwnerReady === "function" && !annotationOwnerReady())) {
    return false;
  }
  const a = state.annotations.find((item) => item.id === id);
  if (!a || !Number.isFinite(dx) || !Number.isFinite(dy) || (dx === 0 && dy === 0)) return false;
  const maxW = Number(state.info?.width) || Infinity;
  const maxH = Number(state.info?.height) || Infinity;
  if (a.type === "pin") {
    const nx = clamp(a.x + dx, 0, maxW);
    const ny = clamp(a.y + dy, 0, maxH);
    if (nx === a.x && ny === a.y) return false;
    pushUndoSnapshot(undefined, "move annotation");
    a.x = nx;
    a.y = ny;
  } else if (a.type === "box") {
    const nx = clamp(a.x + dx, 0, Math.max(0, maxW - a.w));
    const ny = clamp(a.y + dy, 0, Math.max(0, maxH - a.h));
    if (nx === a.x && ny === a.y) return false;
    if (a.astromap === true && window.Nd2Astromap &&
        astromapItems().some((other) => other.id !== a.id &&
          window.Nd2Astromap.overlaps({ x: nx, y: ny, w: a.w, h: a.h }, other))) {
      if (typeof showToast === "function") showToast("This region overlaps another Astromap region");
      return false;
    }
    pushUndoSnapshot(undefined, a.astromap ? "move Astromap ROI" : "move annotation");
    a.x = nx;
    a.y = ny;
  } else if (a.type === "line") {
    const minX = Math.min(a.x1, a.x2), maxX = Math.max(a.x1, a.x2);
    const minY = Math.min(a.y1, a.y2), maxY = Math.max(a.y1, a.y2);
    const shiftX = clamp(dx, -minX, maxW - maxX);
    const shiftY = clamp(dy, -minY, maxH - maxY);
    if (shiftX === 0 && shiftY === 0) return false;
    pushUndoSnapshot(undefined, "move annotation");
    a.x1 += shiftX;
    a.x2 += shiftX;
    a.y1 += shiftY;
    a.y2 += shiftY;
  } else {
    return false;
  }
  annotationsChanged();
  return true;
}

function addAnnotation(props) {
  if (typeof pushUndoSnapshot === "function") {
    pushUndoSnapshot(undefined, props?.astromap ? "add Astromap ROI" : "add annotation");
  }
  const item = { id: "a" + Date.now().toString(36) + annCounter++, ...props };
  state.annotations.push(item);
  annotationsChanged();
  return item;
}

function removeAnnotation(id) {
  if (state.annotations.some((a) => a.id === id) && typeof pushUndoSnapshot === "function") {
    pushUndoSnapshot(undefined, "delete");
  }
  const previous = astromapItems().findIndex((a) => a.id === id);
  state.annotations = state.annotations.filter((a) => a.id !== id);
  if (state.astromap.activeId === id) {
    const remaining = astromapItems();
    state.astromap.activeId = remaining[Math.min(previous, remaining.length - 1)]?.id || null;
  }
  if (state.editingId === id) closeEditor();
  annotationsChanged();
}

function annotationsChanged() {
  if (state.quitPreparing) return;
  annotationStore.markDirty();
  renderAnnotations();
  rebuildAnnList();
  refreshAstromapPanel();
  updateAnnotationRecoveryNotice();
  scheduleAnnSave();
}

function scheduleAnnSave() {
  annotationStore.scheduleSave();
}

// The functions below keep their historical names and delegate to the store
// created next to the plate controller; see annotation-store-v1.js.

function normalizeAnnotationSite(site) {
  return annotationStore.normalizeSite(site);
}

function annotationsUrl(site) {
  return annotationStore.urlFor(site);
}

function annotationSaveEntry(site) {
  return annotationStore.saveEntry(site);
}

function annotationRecoveryDrafts() {
  return annotationStore.recoveryDrafts();
}

function annotationDraftAccepted(entry) {
  return annotationStore.draftAccepted(entry);
}

function acceptAnnotationRecoveryDrafts() {
  if (state.quitPreparing) return false;
  if (!$('ann-editor').hidden) closeEditor(true);
  return annotationStore.acceptRecoveryDrafts();
}

function updateAnnotationRecoveryNotice() {
  const notice = $('ann-recovery');
  if (!notice) return;
  const failed = annotationStore.failedSaves();
  notice.hidden = !failed.some((entry) => entry.conflict);
  if (notice.hidden) return;
  const entries = annotationRecoveryDrafts();
  const accepted = !!entries && entries.every(annotationDraftAccepted);
  $('ann-recovery-message').textContent = accepted
    ? 'Recovery drafts will be kept when you close. These edits have not been applied to the source. Close the tab or window again when ready.'
    : entries
    ? 'Another window changed the annotations. Your edits are preserved in recovery drafts and have not been applied to the source.'
    : 'Another window changed the annotations. Some edits are not yet preserved in a recovery draft. Keep this window open and retry saving or export your annotations.';
  const paths = failed.filter((entry) => entry.draftPath).map((entry) => entry.draftPath);
  $('ann-recovery-paths').textContent = paths.join('\n');
  const button = $('ann-recovery-keep');
  button.disabled = !entries || accepted || state.quitPreparing;
  button.textContent = accepted ? 'Recovery drafts kept for closing' : 'Keep recovery drafts for closing';
  button.onclick = acceptAnnotationRecoveryDrafts;
}

function queueAnnotationSave(entry) {
  return annotationStore.queueSave(entry);
}

function saveAnnotations(site) {
  return annotationStore.save(site);
}

async function flushAnnotationsForUpdate() {
  if (!$('ann-editor').hidden) closeEditor(true);
  // A mark still being dragged would land after editing froze, unsaved.
  state.cancelToolDrag?.();
  state.cancelAnnotationDrag?.();
  state.quitPreparing = true;
  await annotationStore.flushForUpdate();
}

async function acknowledgeUpdatePreparation(requestId) {
  state.quitRequestId = requestId;
  let reply;
  try {
    await flushAnnotationsForUpdate();
    await state.lutPersistence?.flush();
    reply = { ok: true };
  } catch (error) {
    reply = { ok: false, error: String(error.message || error).slice(0, 240) };
  }
  // Cancellation or a later preparation may overtake an in-flight save.
  // The save still owns its captured annotation payload, but its reply must
  // never finish a different installation attempt.
  if (!state.quitPreparing || state.quitRequestId !== requestId) return;
  window.parent.postMessage({
    nd2wsi: "quit-ready",
    version: VIEWPORT_PROTOCOL_VERSION,
    requestId,
    sid: currentSlideSid(),
    ...reply,
  }, location.origin);
}

function cancelUpdatePreparation(requestId) {
  if (!requestId || state.quitRequestId !== requestId) return false;
  state.quitRequestId = null;
  state.quitPreparing = false;
  updateAnnotationRecoveryNotice();
  // Keep in-flight saves and failed snapshots intact. If saving failed while
  // preparation had cancelled the debounce, ordinary editing can retry it.
  if (state.annDirty && !annotationRecoveryDrafts()) scheduleAnnSave();
  if (typeof postShadingState === "function") postShadingState();
  if (state.translucentSync?.launchToken && typeof displayQuery === "function" &&
      displayQuery() !== state.translucentSync.acceptedQuery &&
      typeof publishTranslucentDisplay === "function") {
    publishTranslucentDisplay();
  }
  return true;
}

function loadAnnotations(site) {
  return annotationStore.load(site);
}

function setAnnStatus(msg) {
  $("ann-status").textContent = msg || "";
}

/* ---- auto-save status: icon, tooltip, periodic retry and pagehide flush ----
   Both persistence controllers already auto-save (annotations 800 ms, LUTs
   250 ms after an edit). They report each transition to one tracker
   (save-status-v1.js) that drives the check icon beside the scale bar. */

const AUTO_SAVE_RETRY_MS = 60000; // the user allowed a once-a-minute safety retry
const SAVE_STATUS_HOVER_MS = 600;
const SAVE_STATUS_CLOSE_MS = 180;
// The icon's accessible name follows the tracker state only; the per-second
// "N s ago" count lives in the tooltip, so assistive technology is not told
// about every tick for a minute after each save.
const SAVE_STATUS_LABELS = {
  idle: "Auto-save: no changes to save",
  saved: "Auto-save: saved",
  saving: "Auto-save: saving",
  dirty: "Auto-save: unsaved changes",
  failed: "Auto-save: not saved",
  conflict: "Auto-save: conflict",
};

function wireAutoSave() {
  const tracker = window.Nd2SaveStatus.createTracker({ onRender: renderSaveStatus });
  state.saveStatus = tracker;
  const tooltip = wireSaveStatusTooltip(tracker);
  tracker.start();
  tracker.scheduleRetry(AUTO_SAVE_RETRY_MS);
  state.autoSaveRetry = setInterval(() => {
    tracker.scheduleRetry(AUTO_SAVE_RETRY_MS);
    retryAutoSave();
  }, AUTO_SAVE_RETRY_MS);
  // One listener: flush first, then stop the retry and the ticker. The
  // controllers' own dispose listeners were registered later and run after.
  window.addEventListener("pagehide", () => {
    flushAutoSaveOnPagehide();
    clearInterval(state.autoSaveRetry);
    state.autoSaveRetry = null;
    tooltip.dispose();
    tracker.dispose();
  }, { once: true });
}

// Once a minute: re-queue transient annotation failures, save a dirty snapshot
// whose debounce is idle and flush unsaved LUT edits. A 409 conflict is left
// to the recovery notice; nothing runs while the native shell is quitting.
function retryAutoSave() {
  if (state.quitPreparing) return Promise.resolve([]);
  const retries = [annotationStore.retryFailed()];
  const lut = state.lutPersistence;
  if (lut && lut.isDirty()) retries.push(lut.flush().catch(() => {}));
  return Promise.all(retries);
}

// Browser mode (nd2wsi view / reload) has no save-before-close handshake, so a
// tab close or reload hands the pending snapshot to the browser with
// keepalive; the store skips a snapshot its 409 recovery draft already holds.
// The native path (flushAnnotationsForUpdate + lutPersistence.flush) stays
// the authority: while the shell is preparing to quit, nothing happens here.
// Text still open in the note editor is committed first, as the native paths
// do, so it is part of the snapshot that leaves.
function flushAutoSaveOnPagehide() {
  if (state.quitPreparing) return;
  if (!$("ann-editor").hidden) closeEditor(true);
  annotationStore.flushOnPagehide({ keepalive: true });
  const lut = state.lutPersistence;
  if (lut && lut.isDirty()) lut.flush({ keepalive: true }).catch(() => {});
}

function saveStatusPresentation(status = {}) {
  const info = state.info;
  return {
    ...status,
    state: status.state || "idle",
    text: status.text || "No changes to save",
    visible: !!info || !!status.visible || !!status.details,
    // Tracker details describe unavailable persistence or edits that cannot
    // yet be saved. Storage and scale warnings also need an inspectable home
    // before the user makes a first edit; none of these implies a save time.
    warning: ["failed", "conflict", "invalid", "unavailable"].includes(status.state) ||
      !!status.details || !!(info && (!info.calibrated || info.storage === "overview-degraded")),
  };
}

function saveStatusTooltipText(status) {
  const text = status.text || "No changes to save";
  return status.details ? text + "\n" + status.details : text;
}

// The tracker calls this when its state or text changes (every second while a
// "N s ago" count is showing). Only the tooltip follows the text; the button's
// attributes are written when the state changes. The #ann-status hint text is
// not touched.
function renderSaveStatus(status) {
  const button = $("save-status");
  if (!button) return;
  const display = saveStatusPresentation(status);
  const dataState = display.visible ? display.state : null;
  button.hidden = !display.visible;
  if (button.getAttribute("data-state") !== dataState) {
    if (dataState) button.setAttribute("data-state", dataState);
    else button.removeAttribute("data-state");
  }
  const warning = display.warning ? "true" : null;
  if (button.getAttribute("data-warning") !== warning) {
    if (warning) button.setAttribute("data-warning", warning);
    else button.removeAttribute("data-warning");
  }
  const label = (dataState ? SAVE_STATUS_LABELS[dataState] || "Auto-save" : "Auto-save") +
    (display.warning ? "; warning, see status details" : "");
  if (button.getAttribute("aria-label") !== label) button.setAttribute("aria-label", label);
  button.saveStatusTooltip?.render(display);
}

// A read-only status popover: hover and keyboard focus reveal live save age
// alongside the existing metadata nodes. A short leave delay lets the pointer
// cross the gap to the popover without losing its text or scroll position.
function wireSaveStatusTooltip(tracker) {
  const button = $("save-status");
  const tooltip = $("save-status-tooltip");
  const summary = $("save-status-summary");
  const details = $("save-status-details");
  let hovered = false, popupHovered = false, hoverReady = false, focused = false;
  let dismissed = false, disposed = false;
  let hoverTimer = null, closeTimer = null;
  const cancelHover = () => {
    clearTimeout(hoverTimer);
    hoverTimer = null;
  };
  const cancelClose = () => {
    clearTimeout(closeTimer);
    closeTimer = null;
  };
  const within = (node) => !!node && (node === button || node === tooltip ||
    button.contains?.(node) || tooltip.contains?.(node));
  const render = (status = tracker.current()) => {
    const display = saveStatusPresentation(status);
    tooltip.hidden = disposed || dismissed || !display.visible ||
      !(hoverReady || focused || closeTimer !== null);
    const expanded = String(!tooltip.hidden);
    if (button.getAttribute("aria-expanded") !== expanded) button.setAttribute("aria-expanded", expanded);
    if (tooltip.hidden) return;
    const lines = saveStatusTooltipText(display).split("\n");
    const heading = lines.shift(), detail = lines.join("\n");
    if (summary.textContent !== heading) summary.textContent = heading;
    if (details.textContent !== detail) details.textContent = detail;
    details.hidden = !detail;
    const anchor = button.getBoundingClientRect();
    const tip = tooltip.getBoundingClientRect();
    // Layout dimensions stay stable while the entry animation scales the
    // painted rectangle. The fallback also supports non-layout test hosts.
    const width = tooltip.offsetWidth || tip.width;
    const height = tooltip.offsetHeight || tip.height;
    const left = Math.max(8, Math.min(anchor.left + (anchor.width - width) / 2,
      window.innerWidth - width - 8));
    const above = anchor.top - height - 8;
    const below = above < 8;
    const top = Math.max(8, Math.min(below ? anchor.bottom + 8 : above,
      window.innerHeight - height - 8));
    tooltip.style.left = `${left}px`;
    tooltip.style.top = `${top}px`;
    tooltip.style.setProperty("--status-origin-x", `${Math.max(0, Math.min(width,
      anchor.left + anchor.width / 2 - left))}px`);
    tooltip.style.setProperty("--status-origin-y", `${below ? 0 : height}px`);
    tooltip.style.setProperty("--status-enter-y", below ? "-6px" : "6px");
  };
  const scheduleClose = () => {
    cancelClose();
    if (disposed || tooltip.hidden) return;
    closeTimer = setTimeout(() => {
      closeTimer = null;
      if (disposed) return;
      if (!hovered && !popupHovered && !focused) hoverReady = false;
      render();
    }, SAVE_STATUS_CLOSE_MS);
  };
  const focus = () => {
    if (disposed) return;
    cancelHover();
    cancelClose();
    focused = true;
    if (hovered || popupHovered) hoverReady = true;
    dismissed = false;
    render();
  };
  const blur = (event) => {
    if (disposed) return;
    focused = within(event?.relatedTarget);
    if (focused) cancelClose();
    else scheduleClose();
    render();
  };
  const handlers = {
    pointerenter() {
      if (disposed) return;
      cancelHover();
      cancelClose();
      hovered = true;
      dismissed = false;
      if (focused) hoverReady = true;
      if (!hoverReady && !focused) hoverTimer = setTimeout(() => {
        hoverTimer = null;
        if (disposed) return;
        hoverReady = hovered;
        render();
      }, SAVE_STATUS_HOVER_MS);
      render();
    },
    pointerleave() {
      if (disposed) return;
      cancelHover();
      hovered = false;
      scheduleClose();
      render();
    },
    focus,
    blur,
  };
  const popupHandlers = {
    pointerenter() {
      if (disposed || tooltip.hidden) return;
      cancelClose();
      popupHovered = hoverReady = true;
      render();
    },
    pointerleave() {
      if (disposed) return;
      popupHovered = false;
      scheduleClose();
      render();
    },
    focusin: focus,
    focusout: blur,
  };
  for (const [event, handler] of Object.entries(handlers)) button.addEventListener(event, handler);
  for (const [event, handler] of Object.entries(popupHandlers)) tooltip.addEventListener(event, handler);
  const dismiss = (event) => {
    if (disposed || event.key !== "Escape") return;
    cancelHover();
    cancelClose();
    popupHovered = hoverReady = false;
    dismissed = true;
    render();
  };
  const reposition = () => render();
  document.addEventListener("keydown", dismiss, true);
  window.addEventListener("resize", reposition);
  window.addEventListener("scroll", reposition, true);
  const controller = {
    render,
    dispose() {
      if (disposed) return;
      disposed = true;
      cancelHover();
      cancelClose();
      render();
      for (const [event, handler] of Object.entries(handlers)) button.removeEventListener(event, handler);
      for (const [event, handler] of Object.entries(popupHandlers)) tooltip.removeEventListener(event, handler);
      document.removeEventListener("keydown", dismiss, true);
      window.removeEventListener("resize", reposition);
      window.removeEventListener("scroll", reposition, true);
      if (button.saveStatusTooltip === controller) delete button.saveStatusTooltip;
    },
  };
  button.saveStatusTooltip = controller;
  return controller;
}

function pixelSize() {
  // (py, px) in um, or null for an uncalibrated slide — every physical
  // readout must go through here and cope with null
  return state.info && state.info.pixelSizeUm ? state.info.pixelSizeUm : null;
}

function basename(p) {
  return p ? String(p).split(/[\\/]/).pop() : "";
}

function lineLengthUm(a) {
  const ps = pixelSize();
  const dpx = Math.hypot(a.x2 - a.x1, a.y2 - a.y1);
  return ps ? Math.hypot((a.x2 - a.x1) * ps[1], (a.y2 - a.y1) * ps[0]) : null;
}

function lineLengthLabel(a) {
  const um = lineLengthUm(a);
  if (um !== null) return fmtUm(um);
  return fmtInt(Math.hypot(a.x2 - a.x1, a.y2 - a.y1)) + " px";
}

function toEl(x, y) {
  return imageToViewerElementPoint({ x, y });
}

const SVG_NS = "http://www.w3.org/2000/svg";
const ACCENT = "#0a84ff";
// Apple system palette; the list dot cycles an annotation through these
const ANN_COLORS = ["#0a84ff", "#ffd60a", "#30d158", "#ff453a", "#ff9f0a", "#bf5af2"];

function annColor(a) {
  return typeof a.color === "string" && /^#[0-9a-f]{6}$/i.test(a.color) ? a.color : ACCENT;
}
function cycleAnnColor(a) {
  if (typeof pushUndoSnapshot === "function") pushUndoSnapshot(undefined, "change color");
  const i = ANN_COLORS.indexOf(annColor(a).toLowerCase());
  a.color = ANN_COLORS[(i + 1) % ANN_COLORS.length];
  annotationsChanged();
}
function hexAlpha(hex, alpha) {
  const n = parseInt(hex.slice(1), 16);
  return `rgba(${(n >> 16) & 255},${(n >> 8) & 255},${n & 255},${alpha})`;
}

function svgEl(tag, attrs, parent) {
  const el = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v);
  if (parent) parent.append(el);
  return el;
}

function chip(parent, x, y, text, id) {
  // An annotation's own label opens it through wireAnnotationPointer(); the
  // live ruler's label has no id and stays inert. The group's translation
  // places the label, so the annotation frame moves it with one write.
  const attrs = id ? { class: "hit", "data-ann-id": id } : { class: "" };
  if (x || y) attrs.transform = `translate(${x} ${y})`;
  const g = svgEl("g", attrs, parent);
  const t = svgEl("text", {
    x: 7, y: 12.5,
    fill: "rgba(255,255,255,0.9)",
    "font-size": "11",
    "font-family": "-apple-system, BlinkMacSystemFont, sans-serif",
  }, g);
  t.textContent = text;
  const w = Math.max(26, text.length * 6.2 + 14);
  g.insertBefore(
    svgEl("rect", {
      x: 0, y: 0, width: w, height: 18, rx: 9,
      fill: "rgba(28,28,30,0.85)", stroke: "rgba(255,255,255,0.25)",
      "stroke-width": "0.5",
    }),
    t
  );
  return g;
}

/* ---- annotation layer: image-space outlines and one pointer listener ------
   renderAnnotations() draws every mark into one root group of #ann-layer.
   Box outlines and imported GeoJSON shapes are drawn once, in image pixels,
   inside one image group whose matrix maps image pixels to the element the
   way toEl() does: OpenSeadragon's mapping is affine, flip and rotation
   included, so three probes give that matrix exactly up to float rounding.
   Their strokes keep a screen width (non-scaling-stroke). Labels, pins,
   imported points, measurement lines and alignment landmarks keep a screen
   size, so they sit above the image group and the frame places them at their
   image anchors.

   OpenSeadragon raises update-viewport on every animation frame. When only the
   camera centre has moved since the frame was placed, the whole picture moves
   by one screen-space offset under any rotation or flip, so
   refreshAnnotationsForViewport() translates the root group. Any other camera
   change (zoom, rotation, flip, resize) rewrites the image matrix and one
   position per screen-fixed mark, without creating nodes. Only a change of
   what is drawn rebuilds the layer. */

let annotationFrame = null; // the last full render: root and image groups, marks, signatures, mapping

const ANNOTATION_PROBE_SPAN = 1024; // image px between the mapping probes

// The camera inputs other than its centre.
function annotationViewSignature() {
  const viewport = state.viewer.viewport, size = viewport.getContainerSize();
  return [
    state.viewer, viewport, viewport.getZoom(true), viewport.getRotation(true),
    viewport.getFlip(), size.x, size.y,
  ];
}

// Everything else renderAnnotations() draws from. Annotation edits go through
// annotationsChanged(), which bumps annRevision; the identities catch replaced
// arrays and each new live-ruler position.
function annotationContentSignature() {
  const landmark = state.landmark;
  return [
    state.annotations, state.annotations.length, state.annRevision, state.annContext,
    state.annSite, state.astromap?.activeId, state.editingId, state.tempLine,
    landmark.points, landmark.points.length, landmark.pointRevision,
    state.plate?.focus, state.info, pixelSize(),
  ];
}

// Where image (0, 0) lands, and the element-space image axes. A pure pan moves
// the origin and leaves the axes unchanged up to float rounding.
function annotationMapping() {
  const span = ANNOTATION_PROBE_SPAN;
  const origin = toEl(0, 0), ex = toEl(span, 0), ey = toEl(0, span);
  return {
    origin: { x: origin.x, y: origin.y },
    axes: [ex.x - origin.x, ex.y - origin.y, ey.x - origin.x, ey.y - origin.y],
  };
}

// marks: the screen-fixed parts of a full render, each with its image anchor:
//   { node, x, y, dx, dy }  node translated to toEl(x, y) + (dx, dy)
//   { node, box, dx, dy }   the same from the box's top-left element corner
//   { line, body, ticks, label }  a measurement drawn in element pixels
// The root is built detached and shown once it is placed.
function rememberAnnotationFrame(layer, root, image, marks) {
  annotationFrame = { root, image, marks, content: annotationContentSignature(), transform: "" };
  placeAnnotationFrame(annotationFrame, annotationMapping());
  layer.append(root);
}

// Fit the image group and every screen-fixed mark to the camera; the root
// group is left untranslated.
function placeAnnotationFrame(frame, { origin, axes }) {
  const span = ANNOTATION_PROBE_SPAN;
  const xx = axes[0] / span, xy = axes[1] / span, yx = axes[2] / span, yy = axes[3] / span;
  const at = (x, y) => ({ x: origin.x + xx * x + yx * y, y: origin.y + xy * x + yy * y });
  frame.image.setAttribute("transform", `matrix(${xx} ${xy} ${yx} ${yy} ${origin.x} ${origin.y})`);
  for (const mark of frame.marks) placeAnnotationMark(mark, at);
  if (frame.transform) frame.root.removeAttribute("transform");
  Object.assign(frame, { view: annotationViewSignature(), origin, axes, transform: "" });
}

function placeAnnotationMark(mark, at) {
  if (mark.line) {
    const p1 = at(mark.line.x1, mark.line.y1), p2 = at(mark.line.x2, mark.line.y2);
    const segment = (node, x1, y1, x2, y2) => {
      node.setAttribute("x1", x1); node.setAttribute("y1", y1);
      node.setAttribute("x2", x2); node.setAttribute("y2", y2);
    };
    segment(mark.body, p1.x, p1.y, p2.x, p2.y);
    // perpendicular end ticks
    const dx = p2.x - p1.x, dy = p2.y - p1.y;
    const len = Math.hypot(dx, dy) || 1;
    const nx = (-dy / len) * 5, ny = (dx / len) * 5;
    [p1, p2].forEach((p, i) => segment(mark.ticks[i], p.x - nx, p.y - ny, p.x + nx, p.y + ny));
    const mx = (p1.x + p2.x) / 2 + (-dy / len) * 14 - 20;
    const my = (p1.y + p2.y) / 2 + (dx / len) * 14 - 9;
    mark.label.setAttribute("transform", `translate(${mx} ${my})`);
    return;
  }
  let p;
  if (mark.box) {
    const { x, y, w, h } = mark.box;
    const a = at(x, y), b = at(x + w, y), c = at(x + w, y + h), d = at(x, y + h);
    p = { x: Math.min(a.x, b.x, c.x, d.x), y: Math.min(a.y, b.y, c.y, d.y) };
  } else {
    p = at(mark.x, mark.y);
  }
  mark.node.setAttribute("transform", `translate(${p.x + mark.dx} ${p.y + mark.dy})`);
}

function sameAnnotationSignature(a, b) {
  return a.length === b.length && a.every((value, i) => value === b[i]);
}

// For the update-viewport handler only; every other caller changed what is
// drawn and calls renderAnnotations() for a full render.
function refreshAnnotationsForViewport() {
  const frame = annotationFrame;
  if (!frame || !state.viewer || frame.root.parentNode !== $("ann-layer") ||
      !sameAnnotationSignature(frame.content, annotationContentSignature())) {
    renderAnnotations();
    return;
  }
  const mapping = annotationMapping(), { origin, axes } = mapping;
  const dx = origin.x - frame.origin.x, dy = origin.y - frame.origin.y;
  const scale = Math.max(Math.hypot(frame.axes[0], frame.axes[1]), Math.hypot(frame.axes[2], frame.axes[3]));
  // Rounding-level differences only; anything larger is not a pure pan.
  if (!sameAnnotationSignature(frame.view, annotationViewSignature()) ||
      !Number.isFinite(dx) || !Number.isFinite(dy) ||
      axes.some((value, i) => !(Math.abs(value - frame.axes[i]) <= scale * 1e-9))) {
    placeAnnotationFrame(frame, mapping);
    return;
  }
  const transform = `translate(${dx} ${dy})`;
  if (transform === frame.transform) return;
  frame.root.setAttribute("transform", transform);
  frame.transform = transform;
}

// One pointerdown listener serves every annotation mark. Box, pin and GeoJSON
// shapes and their labels carry data-ann-id; the layer itself takes no pointer
// events (style.css), so presses on empty space, landmarks, measurement lines
// and the live ruler fall through to OpenSeadragon.
function wireAnnotationPointer() {
  const layer = $("ann-layer");
  let activeDragCancel = null;
  layer.addEventListener("pointerdown", (ev) => {
    if ((ev.button != null && ev.button !== 0) || state.tool) return;
    const hit = ev.target?.closest?.("[data-ann-id]");
    if (!hit || !layer.contains(hit)) return;
    ev.stopPropagation();
    const id = hit.getAttribute("data-ann-id");
    const a = state.annotations.find((item) => String(item.id) === id);
    if (!a) return;
    if (a.type === "box" && a.astromap === true) selectAstromapRoi(a.id, false);
    openEditor(a.id);
    if (!Number.isFinite(ev.clientX) || !Number.isFinite(ev.clientY) ||
        typeof window === "undefined" || typeof window.addEventListener !== "function" ||
        typeof viewerElementToImagePoint !== "function" ||
        (typeof annLocked === "function" && annLocked()) || state.quitPreparing ||
        !(a.type === "pin" || a.type === "box" || a.type === "line")) {
      return;
    }
    const stage = typeof $ === "function" ? $("stage") : null;
    if (!stage || typeof elementPoint !== "function") return;
    activeDragCancel?.();
    const pointerId = ev.pointerId;
    const startContext = state.annContext;
    const startClient = { x: ev.clientX, y: ev.clientY };
    const startImg = viewerElementToImagePoint(elementPoint(ev, stage));
    const origin = { x: a.x, y: a.y, x1: a.x1, y1: a.y1, x2: a.x2, y2: a.y2 };
    const beforeDrag = typeof captureAnnotationSnapshot === "function" ? captureAnnotationSnapshot() : null;
    let dragging = false;
    let finished = false;
    let rafId = null;
    const restoreOrigin = () => {
      if (a.type === "pin" || a.type === "box") { a.x = origin.x; a.y = origin.y; }
      else if (a.type === "line") { a.x1 = origin.x1; a.y1 = origin.y1; a.x2 = origin.x2; a.y2 = origin.y2; }
    };
    const scheduleDraw = () => {
      if (typeof requestAnimationFrame === "function") {
        if (rafId !== null) return;
        rafId = requestAnimationFrame(() => {
          rafId = null;
          annotationFrame = null;
          renderAnnotations();
        });
      } else {
        annotationFrame = null;
        renderAnnotations();
      }
    };
    const teardown = () => {
      if (rafId !== null && typeof cancelAnimationFrame === "function") {
        cancelAnimationFrame(rafId);
        rafId = null;
      }
      window.removeEventListener("pointermove", onMove, true);
      window.removeEventListener("pointerup", onUp, true);
      window.removeEventListener("pointercancel", onCancel, true);
      layer.removeEventListener?.("lostpointercapture", onCancel);
      if (pointerId != null) {
        try { layer.releasePointerCapture?.(pointerId); } catch (_) { /* optional */ }
      }
      if (activeDragCancel === abortDrag) activeDragCancel = null;
    };
    const abortDrag = () => {
      if (finished) return;
      finished = true;
      teardown();
      if (dragging && startContext === state.annContext) {
        restoreOrigin();
        annotationFrame = null;
        renderAnnotations();
      }
    };
    const onMove = (moveEv) => {
      if (finished) return;
      if (pointerId != null && moveEv.pointerId != null && moveEv.pointerId !== pointerId) return;
      if (startContext !== state.annContext || state.quitPreparing ||
          (typeof annLocked === "function" && annLocked())) {
        abortDrag();
        return;
      }
      if (Math.hypot(moveEv.clientX - startClient.x, moveEv.clientY - startClient.y) < 5 && !dragging) return;
      if (!dragging) {
        dragging = true;
        if (pointerId != null) {
          try { layer.setPointerCapture?.(pointerId); } catch (_) { /* optional */ }
        }
        const editorEl = typeof $ === "function" ? $("ann-editor") : null;
        if (editorEl && !editorEl.hidden) closeEditor(false);
      }
      const curImg = viewerElementToImagePoint(elementPoint(moveEv, stage));
      const dx = curImg.x - startImg.x;
      const dy = curImg.y - startImg.y;
      const maxW = Number(state.info?.width) || Infinity;
      const maxH = Number(state.info?.height) || Infinity;
      if (a.type === "pin") {
        a.x = clamp(origin.x + dx, 0, maxW);
        a.y = clamp(origin.y + dy, 0, maxH);
      } else if (a.type === "box") {
        const nx = a.astromap === true
          ? clamp(Math.round(origin.x + dx), 0, Math.max(0, Math.floor(maxW - a.w)))
          : clamp(origin.x + dx, 0, Math.max(0, maxW - a.w));
        const ny = a.astromap === true
          ? clamp(Math.round(origin.y + dy), 0, Math.max(0, Math.floor(maxH - a.h)))
          : clamp(origin.y + dy, 0, Math.max(0, maxH - a.h));
        if (!(a.astromap === true && window.Nd2Astromap &&
            astromapItems().some((other) => other.id !== a.id &&
              window.Nd2Astromap.overlaps({ x: nx, y: ny, w: a.w, h: a.h }, other)))) {
          a.x = nx;
          a.y = ny;
        }
      } else if (a.type === "line") {
        const minX = Math.min(origin.x1, origin.x2), maxX = Math.max(origin.x1, origin.x2);
        const minY = Math.min(origin.y1, origin.y2), maxY = Math.max(origin.y1, origin.y2);
        const sx = clamp(dx, -minX, maxW - maxX);
        const sy = clamp(dy, -minY, maxH - maxY);
        a.x1 = origin.x1 + sx;
        a.x2 = origin.x2 + sx;
        a.y1 = origin.y1 + sy;
        a.y2 = origin.y2 + sy;
      }
      scheduleDraw();
    };
    const onCancel = (cancelEv) => {
      if (pointerId != null && cancelEv?.pointerId != null && cancelEv.pointerId !== pointerId) return;
      abortDrag();
    };
    const onUp = (upEv) => {
      if (finished) return;
      if (pointerId != null && upEv?.pointerId != null && upEv.pointerId !== pointerId) return;
      finished = true;
      teardown();
      if (!dragging) return;
      if (startContext !== state.annContext || state.quitPreparing ||
          (typeof annLocked === "function" && annLocked())) {
        if (startContext === state.annContext) {
          restoreOrigin();
          annotationFrame = null;
          renderAnnotations();
        }
        return;
      }
      annotationFrame = null;
      renderAnnotations();
      if (beforeDrag && typeof pushUndoSnapshot === "function") {
        pushUndoSnapshot(beforeDrag, a.astromap ? "move Astromap ROI" : "move annotation");
      }
      annotationsChanged();
    };
    activeDragCancel = abortDrag;
    window.addEventListener("pointermove", onMove, true);
    window.addEventListener("pointerup", onUp, true);
    window.addEventListener("pointercancel", onCancel, true);
    layer.addEventListener?.("lostpointercapture", onCancel);
  });
  state.cancelAnnotationDrag = () => activeDragCancel?.();
}

function renderAnnotations() {
  const layer = $("ann-layer");
  if (!state.viewer) return;
  layer.replaceChildren();
  // A fresh root carries no pan translation (refreshAnnotationsForViewport).
  const root = svgEl("g", { "data-ann-root": "" });
  // Outlines in image pixels, below every screen-fixed mark. The screen-fixed
  // parts are drawn at the origin and listed in marks; rememberAnnotationFrame()
  // sets the image matrix and places them for the camera.
  const image = svgEl("g", { "data-ann-image": "" }, root);
  const marks = [];
  if (state.astromap && !state.annotations.some((a) => a.type === "box" && a.astromap === true && a.id === state.astromap.activeId))
    state.astromap.activeId = state.annotations.find((a) => a.type === "box" && a.astromap === true)?.id || null;

  const drawLine = (a, isTemp) => {
    const col = annColor(a);
    const g = svgEl("g", {}, root);
    // the body, then the perpendicular end ticks
    const [body, ...ticks] = [0, 1, 2].map(() => svgEl("line", { stroke: col, "stroke-width": 1.5 }, g));
    const label = lineLengthLabel(a) + (a.text ? " · " + a.text : "");
    marks.push({ line: { x1: a.x1, y1: a.y1, x2: a.x2, y2: a.y2 }, body, ticks,
      label: chip(root, 0, 0, label, isTemp ? null : a.id) });
  };

  let astromapNumber = 0;
  for (const a of state.annotations) {
    if (a.astromap === true) astromapNumber += 1;
    if (a.astromap === true && a.astromapEnabled === false) continue;
    if (a.type === "line") drawLine(a, false);
    else if (a.type === "box") {
      const g = svgEl("g", { class: "hit", "data-ann-id": a.id }, image);
      const active = a.astromap === true && a.id === state.astromap.activeId;
      svgEl("polygon", {
        points: `${a.x},${a.y} ${a.x + a.w},${a.y} ${a.x + a.w},${a.y + a.h} ${a.x},${a.y + a.h}`,
        fill: a.slacs?.kind === "laser_shot" ? "rgba(160,166,174,.16)" : a.astromap === true ? active ? "rgba(255,217,102,.35)" : "rgba(160,166,174,.15)" : hexAlpha(annColor(a), 0.08),
        stroke: a.slacs?.kind === "laser_shot" ? "#a0a6ae" : a.astromap === true ? active ? "#ffd966" : "#a0a6ae" : annColor(a), "stroke-width": 1.5,
        "stroke-linejoin": "round", "vector-effect": "non-scaling-stroke",
      }, g);
      if (a.astromap !== true || active) {
        const note = a.astromap === true ? astromapDisplayNote(a) : a.text;
        const label = chip(root, 0, 0, a.astromap === true
          ? `${astromapNumber}${note ? " · " + note : ""}` : a.text || "Box", a.id);
        marks.push({ node: label, box: { x: a.x, y: a.y, w: a.w, h: a.h }, dx: 0, dy: -22 });
      }
    } else if (a.type === "geojson") {
      renderImportedGeoJSON(a, image, null, root, marks);
    } else if (a.type === "pin") {
      const g = svgEl("g", { class: "hit", "data-ann-id": a.id }, root);
      svgEl("circle", { r: 6, fill: annColor(a), stroke: "#fff", "stroke-width": 1.5 }, g);
      svgEl("circle", { r: 1.8, fill: "#fff" }, g);
      marks.push({ node: g, x: a.x, y: a.y, dx: 0, dy: 0 });
      if (a.text) marks.push({ node: chip(root, 0, 0, a.text, a.id), x: a.x, y: a.y, dx: 10, dy: -9 });
    }
  }
  if (state.tempLine) drawLine({ ...state.tempLine, text: "" }, true);
  renderLandmarks(root, marks);
  rememberAnnotationFrame(layer, root, image, marks);
}

// One imported feature, drawn through `project` (element pixels by default).
// renderAnnotations() passes null instead: outlines stay in image pixels in its
// image group, and the screen-sized points and label go to `fixed` at the
// origin, listed in `marks` with their image anchors for the frame to place.
function renderImportedGeoJSON(item, layer, project = toEl, fixed = layer, marks = null) {
  const api = window.Nd2AnnotationGeoJSON;
  try {
    const geometry = item.geojson.geometry;
    // Image-pixel outlines do not depend on the camera, so they are cached.
    const parts = project ? api.displayParts(geometry, project) : api.imageParts(geometry);
    const color = item.slacs?.kind === "laser_shot" ? "#a0a6ae" : annColor(item);
    if (parts.paths.length) {
      const group = svgEl("g", { class: "hit", "data-ann-id": item.id }, layer);
      for (const path of parts.paths) svgEl("path", {
        d: path.d, fill: path.closed ? hexAlpha(color, item.slacs?.kind === "laser_shot" ? .16 : .08) : "none",
        "fill-rule": "evenodd", stroke: color, "stroke-width": 1.5,
        "stroke-linejoin": "round", "vector-effect": "non-scaling-stroke",
      }, group);
    }
    if (parts.points.length) {
      const group = svgEl("g", { class: "hit", "data-ann-id": item.id }, fixed);
      const dot = { r: 6, fill: color, stroke: "#fff", "stroke-width": 1.5 };
      for (const point of parts.points) {
        if (project) svgEl("circle", { transform: `translate(${point.x} ${point.y})`, ...dot }, group);
        else marks.push({ node: svgEl("circle", dot, group), x: point.x, y: point.y, dx: 0, dy: 0 });
      }
    }
    const text = api.label(item);
    if (project) {
      const rect = api.bounds(geometry), anchor = project(rect.x, rect.y);
      chip(fixed, anchor.x, anchor.y - 22, text, item.id);
    } else {
      marks.push({ node: chip(fixed, 0, 0, text, item.id), x: parts.bounds.x, y: parts.bounds.y, dx: 0, dy: -22 });
    }
  } catch (_) { /* Invalid legacy sidecar geometry must not break other annotations. */ }
}

/* ---- alignment landmarks --------------------------------------------------
   The shell asks each compared pane for numbered points on the same
   structures. The pane only places and shows them; the shell fits the
   transform. */

const LANDMARK_COLOR = "#ff9f0a";

// Drawn at the origin and listed in marks for the annotation frame to place.
function renderLandmarks(layer, marks) {
  const points = state.landmark.points;
  if (!points.length) return;
  const group = svgEl("g", { class: "landmarks" }, layer);
  points.forEach((pt, i) => {
    const g = svgEl("g", {}, group);
    svgEl("circle", { r: 9.5, fill: LANDMARK_COLOR, stroke: "#fff", "stroke-width": 1.5 }, g);
    svgEl("line", { x1: -14, y1: 0, x2: 14, y2: 0, stroke: "#fff", "stroke-width": 1, opacity: 0.7 }, g);
    svgEl("line", { x1: 0, y1: -14, x2: 0, y2: 14, stroke: "#fff", "stroke-width": 1, opacity: 0.7 }, g);
    const t = svgEl("text", {
      x: 0, y: 3.6, fill: "#1c1c1e", "text-anchor": "middle",
      "font-size": "10", "font-weight": "700",
      "font-family": "-apple-system, BlinkMacSystemFont, sans-serif",
    }, g);
    t.textContent = String(i + 1);
    marks.push({ node: g, x: pt.x, y: pt.y, dx: 0, dy: 0 });
  });
}

function landmarkHint() {
  let el = $("landmark-hint");
  if (!el) {
    el = document.createElement("div");
    el.id = "landmark-hint";
    el.hidden = true;
    $("stage-wrap").append(el);
  }
  return el;
}

function updateLandmarkHint() {
  const el = landmarkHint();
  const lm = state.landmark;
  if (!lm.active) {
    el.hidden = true;
    return;
  }
  const n = lm.points.length;
  el.textContent = n < lm.needed
    ? `Align · click point ${n + 1} of ${lm.needed} on a structure you can find on every slide · ⌫ undo · esc cancel`
    : `Align · ${lm.needed} of ${lm.needed} placed · click near a marker to move it · ⌫ undo · ⏎ done`;
  el.hidden = false;
}

function postLandmarkPoints() {
  if (window.parent === window || !spatialPaneReady() || !state.landmark.active) return;
  window.parent.postMessage({
    nd2wsi: "landmark-points",
    version: VIEWPORT_PROTOCOL_VERSION,
    sid: currentSlideSid(),
    ...landmarkEnvelope(),
    points: state.landmark.points.map((p) => ({ ...p })),
  }, location.origin);
}

function setLandmarkMode(message) {
  const lm = state.landmark;
  const viewer = state.viewer;
  const active = Boolean(message.active);
  if (active && (!spatialPaneReady() || !state.viewportRelay.commandGate.current(message) || !message.editId ||
      !Number.isSafeInteger(message.editRevision))) return;
  if (active && message.editId === lm.editId && message.editRevision < lm.editRevision) return;
  lm.frameKey = active ? message.frameKey : null;
  lm.editId = active ? message.editId : null;
  lm.editRevision = active ? message.editRevision : -1;
  if (Array.isArray(message.points)) {
    lm.points = message.points
      .map((p) => ({ ...p, id: p.id || crypto.randomUUID(), x: Number(p.x), y: Number(p.y) }))
      .filter((p) => Number.isFinite(p.x) && Number.isFinite(p.y))
      .slice(0, lm.needed);
  }
  if (message.clear) lm.points = [];
  if (Number.isFinite(Number(message.needed)) && Number(message.needed) > 0) {
    lm.needed = Math.min(8, Math.max(2, Number(message.needed)));
  }
  if (active && !lm.active) {
    if (state.tool) setTool(state.tool);
    if (viewer?.gestureSettingsMouse) {
      lm.clickToZoom = viewer.gestureSettingsMouse.clickToZoom;
      viewer.gestureSettingsMouse.clickToZoom = false;
    }
    $("stage").classList.add("placing");
  } else if (!active && lm.active) {
    if (viewer?.gestureSettingsMouse && lm.clickToZoom !== null) {
      viewer.gestureSettingsMouse.clickToZoom = lm.clickToZoom;
    }
    lm.clickToZoom = null;
    $("stage").classList.remove("placing");
  }
  lm.active = active;
  updateLandmarkHint();
  renderAnnotations();
}

function placeLandmark(screenPoint) {
  const lm = state.landmark;
  if (!lm.active || !spatialPaneReady()) return;
  if (state.plate && (!lm.frameKey || window.nd2DisplayedFrameKey() !== lm.frameKey)) {
    showToast("Return to the original frame and wait for its pixels before placing a landmark.");
    return;
  }
  const img = imgPoint(screenPoint);
  const frame = activeFrameContext()?.frame;
  const acquired = { t: frame?.t ?? null, z: frame?.z ?? null };
  if (lm.points.length < lm.needed) {
    lm.points.push({ id: crypto.randomUUID(), x: img.x, y: img.y, acquired });
  } else {
    let nearest = -1, best = 24;
    lm.points.forEach((pt, i) => {
      const p = toEl(pt.x, pt.y);
      const d = Math.hypot(p.x - screenPoint.x, p.y - screenPoint.y);
      if (d < best) { best = d; nearest = i; }
    });
    if (nearest < 0) {
      showToast(`${lm.needed} points placed · ⌫ removes the last, or click near a marker to move it`);
      return;
    }
    lm.points[nearest] = { ...lm.points[nearest], x: img.x, y: img.y, acquired };
  }
  lm.pointRevision += 1;
  renderAnnotations();
  updateLandmarkHint();
  postLandmarkPoints();
}

function undoLandmark() {
  const lm = state.landmark;
  if (!lm.active || !spatialPaneReady() || !lm.points.length) return;
  lm.points.pop();
  lm.pointRevision += 1;
  renderAnnotations();
  updateLandmarkHint();
  postLandmarkPoints();
}

/* ---- annotation editor + list ---------------------------------------------- */

function openEditor(id) {
  const a = state.annotations.find((x) => x.id === id);
  if (!a) return;
  const ed = $("ann-editor");
  // Reopening the mark being edited keeps the typed label; switching to
  // another mark, or placing a new one, saves it first.
  if (!ed.hidden && state.editingId === id) { $("ann-text").focus(); return; }
  closeEditor(true);
  state.editingId = id;
  ed.hidden = false;
  $("ann-text").value = a.text || "";
  const p =
    a.type === "pin" ? toEl(a.x, a.y)
    : a.type === "box" ? toEl(a.x + a.w, a.y)
    : a.type === "geojson" ? (() => {
      const bounds = window.Nd2AnnotationGeoJSON.bounds(a.geojson.geometry);
      return toEl(bounds.x + bounds.w, bounds.y);
    })()
    : toEl((a.x1 + a.x2) / 2, (a.y1 + a.y2) / 2);
  const wrap = $("stage-wrap");
  ed.style.left = clamp(p.x + 14, 8, wrap.clientWidth - 246) + "px";
  ed.style.top = clamp(p.y - 10, 8, wrap.clientHeight - 120) + "px";
  $("ann-text").focus();
}

function closeEditor(save = true) {
  if ($("ann-editor").hidden) return;
  if (save && state.editingId) {
    const a = state.annotations.find((x) => x.id === state.editingId);
    const text = $("ann-text").value.trim();
    if (a && (a.text || "") !== text) {
      if (typeof pushUndoSnapshot === "function") pushUndoSnapshot(undefined, "edit note");
      a.text = text;
      annotationsChanged();
    }
  }
  state.editingId = null;
  $("ann-editor").hidden = true;
}

function wireAnnotationPanel() {
  $("ann-done").onclick = () => closeEditor(true);
  $("ann-delete").onclick = () => {
    const id = state.editingId;
    closeEditor(false);
    if (id) removeAnnotation(id);
  };
  $("ann-text").addEventListener("keydown", (ev) => {
    if (ev.key === "Enter" && !ev.shiftKey) { ev.preventDefault(); closeEditor(true); }
    if (ev.key === "Escape") closeEditor(false);
    ev.stopPropagation();
  });
  document.addEventListener?.("pointerdown", (ev) => {
    const ed = $("ann-editor");
    if (!ed || ed.hidden) return;
    if (ed.contains?.(ev.target) || ev.target?.closest?.("[data-ann-id]")) return;
    closeEditor(true);
  }, true);

  $("ann-export").onclick = exportAnnotationsJSON;
  $("ann-geojson").onclick = exportAnnotationsGeoJSON;
  $("ann-open").onclick = () => {
    if (annLocked() || state.quitPreparing) showToast("Annotations are currently locked or unavailable");
    else if (!annotationOwnerReady()) showToast("Choose a site and wait for its annotations before opening a file");
    else $("ann-file").click();
  };
  $("ann-file").addEventListener("change", () => openAnnotationFile($("ann-file").files[0]));
}

async function openAnnotationFile(file) {
  if (!file) return false;
  const context = state.annContext, site = state.annSite, revision = state.annRevision;
  const request = state.annImportSeq = (state.annImportSeq || 0) + 1;
  try {
    if (!annotationOwnerReady() || annLocked() || state.quitPreparing) {
      throw new Error("annotations are unavailable or locked for this image");
    }
    const oversized = file.size > window.Nd2AnnotationGeoJSON.MAX_BYTES;
    if (oversized) {
      // Old recovery files indent every coordinate. Identify the writer's header
      // before reading a large file, then verify the envelope after parsing.
      if (file.size > 64 * 1024 * 1024 || /\.geojson$/i.test(file.name) || !file.slice ||
          !/^\s*\{\s*"format"\s*:\s*"nd2wsi-annotation-conflict\/1"\s*,/.test(await file.slice(0, 256).text())) {
        throw new Error("annotation files must be at most 8 MB, or a recovery draft up to 64 MiB");
      }
      if (request !== state.annImportSeq) return false;
    }
    const text = await file.text();
    if (request !== state.annImportSeq) return false;
    if (context !== state.annContext || site !== state.annSite || !annotationOwnerReady() ||
        annLocked() || state.quitPreparing) throw new Error("the image or annotation state changed while the file was opening");
    const data = JSON.parse(text);
    const geojson = /\.geojson$/i.test(file.name);
    const recovery = !geojson && data?.format === "nd2wsi-annotation-conflict/1" && Array.isArray(data.payload?.items);
    if (oversized && !recovery) throw new Error("oversized annotation file is not a recovery draft");
    const parsed = annotationItemsForThisSlide(data, geojson);
    const { verified, append = false } = parsed;
    if (parsed.differentAcquisition && !window.confirm(
      "The acquisition for these annotations could not be matched to this image. Attach them to the current image?"
    )) return false;
    const kept = state.annForeignItems || [];
    const makeId = () => "a" + Date.now().toString(36) + annCounter++;
    const items = recovery ? recoveryDrawableItems(parsed.items, kept, makeId)
      : window.Nd2AnnotationStore.normalizeItems(parsed.items, makeId, kept.map(item => item?.id));
    if (!append && revision !== state.annRevision) throw new Error("annotations changed while the file was opening");
    // The sidecar's items kept aside stay, for an append and a replace alike:
    // the user cannot see or edit them, and every save sends them.
    const usedIds = new Set(state.annotations.concat(kept).map(item => item && item.id));
    const imported = append ? items.map(item => {
      let id;
      do { id = "a" + Date.now().toString(36) + annCounter++; } while (usedIds.has(id));
      usedIds.add(id);
      return { ...item, id };
    }) : items;
    const combined = append ? state.annotations.concat(imported) : imported;
    const incomingSlacs = normalizedLaserState(parsed.slacs, imported);
    // The isolation high-water mark only rises: an Open (append or replace) never lowers or clears it.
    const nextLaserState = mergeLaserStates(state.annLaserState, incomingSlacs, combined);
    const saveBody = {
      items: combined.concat(kept),
      ...(nextLaserState ? { slacs: nextLaserState } : {}),
    };
    if (recovery && typeof state.annServerRevision === "string") saveBody.expected_revision = state.annServerRevision;
    const byteLimit = recovery ? 10_000_000 : window.Nd2AnnotationGeoJSON.MAX_BYTES;
    if (new Blob([JSON.stringify(saveBody)]).size > byteLimit) {
      throw new Error(recovery ? "the recovery draft exceeds the 10 MB save limit" :
        "the combined annotations exceed the 8 MB import limit");
    }
    if (!append) closeEditor(false);
    if (typeof pushUndoSnapshot === "function") pushUndoSnapshot(undefined, "import annotations");
    state.annotations = combined;
    state.annLaserState = nextLaserState;
    annotationsChanged();
    setAnnStatus((append ? "Imported " : "Opened ") + file.name + " (" + imported.length + ")" +
      (append ? " · added to existing annotations" : "") +
      (verified ? "" : " · source not verified") +
      (kept.length ? " · " + kept.length + " item(s) this viewer cannot draw stay in the sidecar" : ""));
    return true;
  } catch (error) {
    showToast("could not open annotations: " + error.message);
    return false;
  } finally { if (request === state.annImportSeq) $("ann-file").value = ""; }
}

function recoveryDrawableItems(items, kept, makeId) {
  const store = window.Nd2AnnotationStore;
  const draft = store.splitItems(items, makeId);
  if (!draft.foreign.length) {
    return kept.length ? store.normalizeItems(draft.items, makeId, kept.map(item => item?.id)) : draft.items;
  }
  // Sidecar writers may reorder object members or unsupported marks. Compare
  // their full JSON values, including duplicate entries.
  const values = list => list.map(item => JSON.stringify(item, (_, value) => {
    if (!value || typeof value !== "object" || Array.isArray(value)) return value;
    return Object.fromEntries(Object.keys(value).sort().map(key => [key, value[key]]));
  })).sort();
  const saved = values(draft.foreign), current = values(kept);
  if (saved.length !== current.length || saved.some((item, i) => item !== current[i])) {
    throw new Error("Unsupported marks differ between the draft and this sidecar. Both files are preserved; reconcile their marks manually.");
  }
  return draft.items;
}

function downloadJsonFile(data, filename, mime, blob = new Blob([JSON.stringify(data)], { type: mime })) {
  const context = state.info?.window;
  if (context?.role === "agent") filename = `agent-${context.id.slice(0, 12)}_${filename}`;
  if (
    typeof fetch === "function"
    && typeof location === "object"
    && /^https?:$/i.test(String(location.protocol || ""))
  ) {
    Promise.resolve(typeof blob?.text === "function" ? blob.text() : JSON.stringify(data))
      .then(async (content) => {
        const response = await fetch("api/json-export", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ filename, mime: mime || "application/json", content }),
        });
        const result = await response.json().catch(() => ({}));
        if (!response.ok || typeof result?.download_url !== "string") {
          throw new Error(result?.error || `Export failed (HTTP ${response.status})`);
        }
        const url = new URL(result.download_url, location.href);
        if (url.origin !== location.origin || url.pathname !== location.pathname + "api/json-export/download") {
          throw new Error("The export returned an invalid download location");
        }
        const a = document.createElement("a");
        a.href = url.href;
        a.download = result.filename || filename;
        document.body.append(a);
        a.click();
        a.remove();
      })
      .catch((error) => {
        const msg = "Could not export file: " + (error?.message || error);
        const statusEl = typeof $ === "function" ? $("bookmark-status") : null;
        if (statusEl && filename.endsWith(".view.json")) statusEl.textContent = msg;
        if (typeof showToast === "function") showToast(msg);
      });
    return;
  }
  const a = document.createElement("a");
  const url = URL.createObjectURL(blob);
  a.href = url;
  a.download = filename;
  document.body.append(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

let bookmarkRequest = 0;
let restoredBookmarkLuts = null;

function bookmarkLutPlan(payload) {
  const info = state.info;
  const plan = window.Nd2LutTransfer.planPaste(JSON.stringify(payload), info.channels, info.dtype);
  if (plan.skipped || !plan.updates.length || plan.updates.length !== info.channels.length) {
    throw new Error("Saved LUTs require a compatible value range and a unique name for each channel.");
  }
  return plan.updates;
}

function bookmarkStatus(message) {
  $("bookmark-status").textContent = message;
  showToast(message);
}

async function restoreViewBookmark(bookmark, request) {
  const api = window.Nd2ViewBookmarks;
  try {
    api.checkSource(bookmark, state.info);
    if (state.quitPreparing || state.sceneSwitching || state.viewportRelay.compare?.enabled) {
      throw new Error("Restore bookmarks in an independent slide pane.");
    }
    if (api.sceneIndex(state.info) !== bookmark.seriesIndex) {
      if (!await selectScene(bookmark.seriesIndex, bookmark)) throw new Error("The bookmarked series could not be opened.");
      return;
    }
    api.checkTarget(bookmark, state.info);
    if (state.plate) {
      pausePlatePlayback();
      setPlateFocus(bookmark.plane.p);
      if (state.plate.focus !== bookmark.plane.p) throw new Error("Could not select the bookmarked site.");
      setPlateT(bookmark.plane.t);
      setPlateZ(bookmark.plane.z);
    }
    const owner = activeFrameContext()?.key;
    const deadline = Date.now() + 10000;
    while (!frameImageReady() && Date.now() < deadline && request === bookmarkRequest) {
      await new Promise(resolve => setTimeout(resolve, 50));
    }
    if (request !== bookmarkRequest) return;
    if (!frameImageReady() || activeFrameContext()?.key !== owner || state.sceneSwitching ||
        state.quitPreparing || state.viewportRelay.compare?.enabled) {
      throw new Error("The displayed image changed or is still loading. Restore the bookmark again.");
    }
    api.checkTarget(bookmark, state.info);
    const vp = state.viewer.viewport;
    const zoom = vp.imageToViewportZoom(bookmark.zoom);
    if (!Number.isFinite(zoom) || zoom <= 0) throw new Error("The bookmarked magnification is unavailable.");
    state.viewportRelay.displayRotation = normalizedRotation(bookmark.rotation);
    state.viewportRelay.displayFlipped = bookmark.flipped;
    applyDesiredDisplayTransform();
    vp.zoomTo(zoom, null, true);
    vp.panTo(vp.imageToViewportCoordinates(new OpenSeadragon.Point(...bookmark.center)), true);
    $("bookmark-name").value = bookmark.name;
    restoredBookmarkLuts = bookmark.luts ? { bookmark, owner } : null;
    $("bookmark-apply-luts").hidden = !restoredBookmarkLuts;
    bookmarkStatus("Restored view: " + bookmark.name + (restoredBookmarkLuts ? " · saved LUTs available in Annotations" : ""));
  } catch (error) {
    if (request === bookmarkRequest) bookmarkStatus(error.message);
  }
}

function wireViewBookmarks() {
  const name = $("bookmark-name"), file = $("bookmark-file");
  $("bookmark-save").onclick = () => {
    try {
      if (!name.value.trim()) { name.focus(); throw new Error("Enter a bookmark name."); }
      if (!frameImageReady() || state.quitPreparing || state.sceneSwitching) throw new Error("Wait for the current frame to finish drawing.");
      const bookmark = window.Nd2ViewBookmarks.capture(name.value, state.info, activeFrameParams(), state.viewer.viewport);
      if ($("bookmark-include-luts").checked) {
        bookmark.luts = JSON.parse(window.Nd2LutTransfer.encode(state.info.channels, state.luts, state.info.dtype));
        bookmarkLutPlan(bookmark.luts);
      }
      downloadJsonFile(bookmark, safeFilenamePart(bookmark.name, "view") + ".view.json", "application/json");
      bookmarkStatus("Exported view: " + bookmark.name);
    } catch (error) { bookmarkStatus(error.message); }
  };
  $("bookmark-apply-luts").onclick = () => {
    try {
      if (!restoredBookmarkLuts || state.quitPreparing || state.sceneSwitching || state.viewportRelay.compare?.enabled ||
          activeFrameContext()?.key !== restoredBookmarkLuts.owner) throw new Error("Restore the bookmarked view first.");
      window.Nd2ViewBookmarks.checkTarget(restoredBookmarkLuts.bookmark, state.info);
      const updates = bookmarkLutPlan(restoredBookmarkLuts.bookmark.luts);
      for (const { index, lut } of updates) state.lutWidgets[index].setLut(lut);
      applyLuts.flush();
      bookmarkStatus("Applied saved LUTs: " + restoredBookmarkLuts.bookmark.name);
    } catch (error) { bookmarkStatus(error.message); }
  };
  $("bookmark-open").onclick = () => file.click();
  file.onchange = async () => {
    const selected = file.files[0], request = ++bookmarkRequest;
    file.value = "";
    if (!selected) return;
    try {
      if (selected.size > 256 * 1024) throw new Error("Choose a view bookmark under 256 KiB.");
      const bookmark = JSON.parse(await selected.text());
      if (request === bookmarkRequest) await restoreViewBookmark(bookmark, request);
    } catch (error) { if (request === bookmarkRequest) bookmarkStatus(error.message); }
  };
  if (window.parent === window && location.hash.startsWith("#bookmark=")) {
    const fragment = location.hash.slice(10);
    history.replaceState(history.state, "", location.pathname + location.search);
    try {
      if (!/^[0-9a-f-]{36}$/i.test(fragment)) throw new Error("Invalid view bookmark.");
      const key = "nd2wsi.bookmark." + fragment, raw = sessionStorage.getItem(key);
      sessionStorage.removeItem(key);
      if (!raw) throw new Error("Reopen the bookmark file to restore this view.");
      restoreViewBookmark(JSON.parse(raw), ++bookmarkRequest);
    } catch (error) { bookmarkStatus(error.message); }
  }
}

function annotationFeature(item) {
  if (!item || typeof item !== "object") return null;
  if (item.geojson) return window.Nd2AnnotationGeoJSON.featureForAnnotation(item);
  const finite = (...values) => values.every((value) =>
    value !== null && value !== "" && value !== undefined && Number.isFinite(Number(value))
  );
  let geometry = null;
  if (item.type === "pin" && finite(item.x, item.y)) {
    geometry = { type: "Point", coordinates: [Number(item.x), Number(item.y)] };
  } else if (item.type === "line" && finite(item.x1, item.y1, item.x2, item.y2)) {
    geometry = {
      type: "LineString",
      coordinates: [
        [Number(item.x1), Number(item.y1)],
        [Number(item.x2), Number(item.y2)],
      ],
    };
  } else if (item.type === "box" && finite(item.x, item.y, item.w, item.h)) {
    const x1 = Number(item.x);
    const y1 = Number(item.y);
    const x2 = x1 + Number(item.w);
    const y2 = y1 + Number(item.h);
    geometry = {
      type: "Polygon",
      coordinates: [[
        [x1, y1], [x2, y1], [x2, y2], [x1, y2], [x1, y1],
      ]],
    };
  }
  if (!geometry) return null;
  return {
    type: "Feature",
    geometry,
    properties: {
      objectType: "annotation",
      name: item.text === null || item.text === undefined ? "" : String(item.text),
      ...(/^#[0-9a-f]{6}$/i.test(item.color || "")
        ? { color: [1, 3, 5].map(start => parseInt(item.color.slice(start, start + 2), 16)) } : {}),
    },
  };
}

// Pure serializer: level-0 viewer coordinates are already QuPath image pixels.
function annotationsToGeoJSON(items) {
  return {
    type: "FeatureCollection",
    features: (Array.isArray(items) ? items : [])
      .map(annotationFeature)
      .filter((feature) => feature !== null),
  };
}

function safeFilenamePart(value, fallback) {
  const safe = String(value ?? "")
    .replace(/[\\/:*?"<>|\x00-\x1f]+/g, "_")
    .replace(/[. ]+$/g, "")
    .trim();
  return safe || fallback;
}

function selectionFilenameTag(selection) {
  const source = selection || {};
  const z = source.z_resolved !== undefined
    ? source.z_resolved
    : source.z === undefined ? "mid" : source.z;
  return [
    "t" + safeFilenamePart(source.t === undefined ? 0 : source.t, "0"),
    "p" + safeFilenamePart(source.p === undefined ? 0 : source.p, "0"),
    "z" + safeFilenamePart(z, "mid"),
  ].join("-");
}

function geojsonFilename(info) {
  const name = basename(info && info.name);
  const stem = name
    .replace(/\.ome\.zarr$/i, "")
    .replace(/\.(?:ome\.tiff?|qptiff|tiff?|nd2|czi|lif|svs|sdpc|nd2svs|jpe?g|png)$/i, "");
  const selection = info === state.info ? currentSelection() : info && info.selection;
  return safeFilenamePart(stem, "slide") + "--" +
    selectionFilenameTag(selection) + ".geojson";
}

function exportAnnotationsGeoJSON() {
  if (!annotationOwnerReady()) {
    showToast("Choose a site before exporting annotations");
    return;
  }
  if (!$("ann-editor").hidden) closeEditor(true); // include the label being typed
  const doc = annotationsToGeoJSON(state.annotations);
  const owner = annotationDocument();
  doc.coordinate_space = owner.coordinate_space;
  doc.source = owner.source;
  doc.selection = owner.selection;
  const geo = window.Nd2AnnotationGeoJSON, mime = "application/geo+json";
  const blob = new Blob([JSON.stringify(doc)], { type: mime });
  try {
    if (blob.size > geo.MAX_BYTES) throw new Error("The file exceeds 8 MB.");
    const reopened = geo.parse(doc, state.info);
    const idPrefix = "a" + Date.now().toString(36);
    reopened.forEach((item, i) => { item.id = idPrefix + (reopened.length + i); });
    if (new Blob([JSON.stringify({ items: reopened })]).size > geo.MAX_BYTES) {
      throw new Error("Reopening these features would exceed the 8 MB annotation limit.");
    }
  } catch (error) {
    const alternative = new Blob([JSON.stringify(owner)]).size <= geo.MAX_BYTES
      ? "Use Export .json or split the marks into smaller sets." : "Split the marks into smaller sets before exporting.";
    showToast("Could not export GeoJSON: " + error.message + " " + alternative);
    return;
  }
  downloadJsonFile(doc, geojsonFilename(state.info), mime, blob);
  showToast("exported " + doc.features.length + " annotation" + (doc.features.length === 1 ? "" : "s") + " as GeoJSON" +
    keptItemsExportNote());
}

function exportAnnotationsJSON() {
  if (!annotationOwnerReady()) {
    showToast("Choose a site before exporting annotations");
    return;
  }
  if (!$("ann-editor").hidden) closeEditor(true); // include the label being typed
  const stem = String(state.info.name || "").split(/[\\/]/).pop()
    .replace(/\.ome\.zarr$/i, "")
    .replace(/\.(?:ome\.tiff?|qptiff|tiff?|nd2|czi|lif|svs|sdpc|nd2svs|jpe?g|png)$/i, "");
  const safeStem = typeof safeFilenamePart === "function"
    ? safeFilenamePart(stem, "slide")
    : (stem.replace(/[\\/:*?"<>|\x00-\x1f]+/g, "_").replace(/[. ]+$/g, "").trim() || "slide");
  downloadJsonFile(
    annotationDocument(),
    safeStem + ".annotations.json",
    "application/json"
  );
  const note = keptItemsExportNote();
  if (note) showToast("exported " + state.annotations.length + " annotation" + (state.annotations.length === 1 ? "" : "s") + note);
}

// Exports hold the marks this viewer draws. A sidecar's items it cannot draw
// (state.annForeignItems) are left out: opening a file that holds them is
// refused. The viewer never changes or drops them, opening a file included,
// so they stay in the sidecar. Say so, so nobody takes the file for all.
function keptItemsExportNote() {
  const kept = (state.annForeignItems || []).length;
  return kept ? " · " + kept + " item(s) this viewer cannot draw are not included; the sidecar keeps them" : "";
}

function annotationDocument() {
  const ps = pixelSize();
  return {
    format: "nd2wsi-annotations/2",
    coordinate_space: "level-0-pixels",
    source: {
      name: state.info.name,
      width: state.info.width,
      height: state.info.height,
      ...(state.info.source_identity ? { identity: state.info.source_identity } : {}),
      ...(state.info.seriesCount > 1 ? { seriesIndex: state.info.seriesIndex } : {}),
    },
    calibration: ps
      ? {
          status: "calibrated",
          source: "viewer-metadata",
          y_um_per_px: ps[0],
          x_um_per_px: ps[1],
        }
      : { status: "unknown", source: "unknown" },
    selection: currentSelection(),
    ...(state.annLaserState ? { slacs: state.annLaserState } : {}),
    items: state.annotations,
  };
}

function currentSelection() {
  // the T/P/Z plane the annotations belong to: a plate's sidecar is per
  // site, an ordinary slide's is the plane the cache was built from
  if (state.plate) {
    const frame = activeFrameParams();
    if (state.info?.plate?.annotationScope === "plane") {
      if (!annotationStore.ownsFrame(frame)) return null;
      const series = state.info.selection?.p;
      const p = frame.p === 0 && state.info.plate.P === 1 && Number.isInteger(series)
        ? series : frame.p;
      return { t: frame.t, p, z: frame.z };
    }
    return frame && frame.p === state.annSite ? { p: frame.p } : null;
  }
  return state.info.selection || {};
}

function normalizedSelection(selection) {
  const source = selection || {};
  return {
    t: Number(source.t || 0),
    p: Number(source.p || 0),
    z: String(source.z === undefined ? "mid" : source.z),
  };
}

function selectionMatchesCurrent(current, fileSelection) {
  if (!current || !fileSelection || typeof fileSelection !== "object" || Array.isArray(fileSelection)) {
    return false;
  }
  if (Number(current.p || 0) !== Number(fileSelection.p || 0)) return false;
  if (fileSelection.t !== undefined && fileSelection.t !== null) {
    if (Number(current.t || 0) !== Number(fileSelection.t || 0)) return false;
  }
  if (fileSelection.z !== undefined && fileSelection.z !== null) {
    if (Number.isInteger(current.z_resolved) && Number.isInteger(fileSelection.z_resolved)) {
      return current.z_resolved === fileSelection.z_resolved;
    }
    const zMatches =
      String(current.z === undefined ? "mid" : current.z) === String(fileSelection.z) ||
      (Number.isInteger(fileSelection.z_resolved) && String(current.z) === String(fileSelection.z_resolved)) ||
      (Number.isInteger(current.z_resolved) && String(current.z_resolved) === String(fileSelection.z));
    if (!zMatches) return false;
  }
  return true;
}

function normalizedLaserState(raw, items) {
  return typeof window.Nd2SlacsLaser?.normalizeState === "function"
    ? window.Nd2SlacsLaser.normalizeState(raw, items)
    : null;
}

function mergeLaserStates(previous, incoming, items) {
  const prev = normalizedLaserState(previous, []);
  const next = normalizedLaserState(incoming, []);
  if (!prev && !next) return normalizedLaserState(null, items);
  const presses = { ...(prev?.presses || {}) };
  for (const [receiver, press] of Object.entries(next?.presses || {})) {
    presses[receiver] = Math.max(presses[receiver] || 0, press);
  }
  const highwater = Math.max(prev?.isolation_highwater || 0, next?.isolation_highwater || 0);
  return normalizedLaserState({ isolation_highwater: highwater, presses }, items);
}

function annotationItemsForThisSlide(data, geojsonFile = false) {
  if (!geojsonFile && data?.format === "nd2wsi-annotation-conflict/1") {
    const draft = data;
    data = draft.payload;
    const owner = data?.source?.identity;
    // Drafts from versions that recorded only identity and mtime can contain
    // the replacement's dimensions. Recover from the original acquisition.
    const previous = typeof draft.expected_revision === "string" ? draft.expected_revision.split("@").pop() : "";
    const current = typeof draft.current_revision === "string" ? draft.current_revision.split("@").pop().split(":")[0] : "";
    if (owner && owner === state.info.source_identity && current && current !== owner &&
        /^[a-f0-9]{64}:-?\d+$/.test(previous) && previous.startsWith(owner + ":")) {
      data = { ...data, source: { ...data.source, width: state.info.width, height: state.info.height } };
    }
  }
  if (geojsonFile || window.Nd2AnnotationGeoJSON.isGeoJSON(data)) {
    const items = window.Nd2AnnotationGeoJSON.parse(data, state.info);
    const owner = annotationItemsForThisSlide({ items: [], source: data.source,
      coordinate_space: data.coordinate_space, selection: data.selection });
    return { ...owner, items, append: true, slacs: normalizedLaserState(data?.slacs, items) };
  }
  if (Array.isArray(data)) return { items: data, verified: false, slacs: normalizedLaserState(null, data) };
  if (!data || !Array.isArray(data.items)) throw new Error("no items array");

  const source = data.source;
  if (typeof source === "string") {
    if (source !== state.info.name) {
      throw new Error("this file belongs to " + source);
    }
  } else if (source && typeof source === "object") {
    if (source.name && source.name !== state.info.name) {
      throw new Error("this file belongs to " + source.name);
    }
    if (Number(source.width) !== Number(state.info.width) || Number(source.height) !== Number(state.info.height)) {
      throw new Error("source dimensions do not match this slide");
    }
    const series = state.info.seriesIndex ?? state.info.selection?.p ?? 0;
    if (source.seriesIndex !== undefined && source.seriesIndex !== series) {
      throw new Error("annotations belong to a different series");
    }
  }
  if (data.coordinate_space && data.coordinate_space !== "level-0-pixels") {
    throw new Error("unsupported annotation coordinate space");
  }
  let selection = data.selection;
  if (selection) {
    const current = currentSelection();
    if (!current) throw new Error("choose a plate site first");
    // Older stack exports wrote local site zero for every series. Dimensions
    // can still identify a unique scene, but equal-sized stacks are ambiguous.
    if (source?.name && source.seriesIndex === undefined && selection.p === 0 &&
        Number.isInteger(selection.t) && Number.isInteger(selection.z) && state.info.seriesCount > 1) {
      const candidates = (state.info.seriesList || []).filter(scene =>
        scene.width === source.width && scene.height === source.height &&
        (scene.index === 0 || scene.zCount > 1 || scene.tCount > 1) &&
        selection.z < scene.zCount && selection.t < scene.tCount);
      if (candidates.length > 1) {
        throw new Error("this older annotation file could belong to several series; re-export it from its original series");
      }
      if (candidates.length === 1) selection = { ...selection, p: candidates[0].index };
    }
    if (state.plate && state.info?.plate?.annotationScope === "plane") {
      if (!selectionMatchesCurrent(current, selection)) {
        throw new Error("annotations belong to a different T/P/Z plane");
      }
    } else {
      const expected = normalizedSelection(current);
      const actual = normalizedSelection(selection);
      if (expected.t !== actual.t || expected.p !== actual.p || expected.z !== actual.z) {
        throw new Error("annotations belong to a different T/P/Z plane");
      }
    }
  }
  const differentAcquisition = typeof source?.identity === "string" && source.identity !== state.info.source_identity;
  return {
    items: data.items,
    differentAcquisition,
    verified: !differentAcquisition && !!source && (typeof source === "string" || typeof source === "object"),
    slacs: normalizedLaserState(data.slacs, data.items),
  };
}

function rebuildAnnList() {
  // A closed list is rebuilt when its window opens.
  if (state.windows?.annot?.isHidden()) return;
  const list = $("ann-list");
  list.replaceChildren();
  $("ann-empty").style.display = state.annotations.length ? "none" : "";
  for (const a of state.annotations) {
    const row = document.createElement("div");
    row.className = "ann-item";
    row.tabIndex = 0;
    row.setAttribute("role", "button");
    const g = document.createElement("button");
    g.className = "glyph";
    g.type = "button";
    g.textContent = "●";
    g.title = "Change color";
    g.setAttribute("aria-label", "Change annotation color");
    g.style.color = annColor(a);
    g.onclick = (ev) => { ev.stopPropagation(); cycleAnnColor(a); };
    const txt = document.createElement("span");
    txt.className = "txt";
    txt.textContent =
      a.slacs?.kind === "laser_shot" ? window.Nd2SlacsLaser.listLabel(a) :
      a.type === "geojson" ? window.Nd2AnnotationGeoJSON.label(a) :
      a.type === "line" ? (a.text || "Measurement") : (a.text || (a.type === "pin" ? "Pin" : "Box"));
    const meta = document.createElement("span");
    meta.className = "meta";
    meta.textContent = a.type === "line" ? lineLengthLabel(a) : "";
    const del = document.createElement("button");
    del.className = "del";
    del.type = "button";
    del.title = "Delete";
    del.setAttribute("aria-label", "Delete annotation");
    del.textContent = "×";
    del.onclick = (ev) => { ev.stopPropagation(); removeAnnotation(a.id); };
    row.append(g, txt, meta, del);
    row.onclick = () => flyToAnnotation(a);
    row.addEventListener?.("keydown", (ev) => {
      if (ev.target !== row) return;
      if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); flyToAnnotation(a); }
    });
    list.append(row);
  }
}

function flyToAnnotation(a) {
  const vp = state.viewer.viewport;
  if (a.type === "pin") {
    vp.panTo(vp.imageToViewportCoordinates(new OpenSeadragon.Point(a.x, a.y)));
  } else {
    const r =
      a.type === "box"
        ? new OpenSeadragon.Rect(a.x, a.y, a.w, a.h)
        : a.type === "geojson" ? (() => {
          const bounds = window.Nd2AnnotationGeoJSON.bounds(a.geojson.geometry);
          return new OpenSeadragon.Rect(bounds.x, bounds.y, bounds.w || 1, bounds.h || 1);
        })()
        : new OpenSeadragon.Rect(
            Math.min(a.x1, a.x2), Math.min(a.y1, a.y2),
            Math.abs(a.x2 - a.x1) || 1, Math.abs(a.y2 - a.y1) || 1
          );
    const m = Math.max(r.width, r.height) * 0.6;
    vp.fitBounds(
      vp.imageToViewportRectangle(
        new OpenSeadragon.Rect(r.x - m, r.y - m, r.width + 2 * m, r.height + 2 * m)
      )
    );
  }
}

const roiExport = window.Nd2RoiExport.createController({
  state, $, document, activeFrameContext, frameOwnsRoi, pixelSize,
  dtypeBytes, fmtBytes, drawRoiOverlay, updateScaleStrip,
  syncFrameScopedControls, refreshAstromapPanel, showToast,
});

function finishSelection(box) {
  setTool(null);
  if (!box || box.w < 4 || box.h < 4) return; // treat as an aborted drag
  applyRoi(box.x, box.y, box.w, box.h);
}

function applyRoi(x, y, w, h) { return roiExport.applyRoi(x, y, w, h); }

function roiOverlayPoints(r) {
  if (!r) return [];
  return [
    imageToViewerElementPoint({ x: r.x, y: r.y }),
    imageToViewerElementPoint({ x: r.x + r.w, y: r.y }),
    imageToViewerElementPoint({ x: r.x + r.w, y: r.y + r.h }),
    imageToViewerElementPoint({ x: r.x, y: r.y + r.h }),
  ];
}

function ensureRoiOverlayLayer() {
  let layer = $("roi-layer");
  if (layer) return layer;
  layer = document.createElementNS(SVG_NS, "svg");
  layer.id = "roi-layer";
  layer.setAttribute("aria-hidden", "true");
  Object.assign(layer.style, {
    position: "absolute",
    inset: "0",
    zIndex: "21",
    width: "100%",
    height: "100%",
    overflow: "hidden",
    pointerEvents: "none",
  });
  // This layer is deliberately separate: annotation redraws replace every
  // child of #ann-layer, while a selected ROI must remain on screen.
  $("ann-layer").before(layer);
  return layer;
}

function drawRoiOverlay() {
  if (state.roiOverlayEl) {
    state.roiOverlayEl.remove();
    state.roiOverlayEl = null;
  }
  if (!state.roi || !frameOwnsRoi()) return;
  const polygon = document.createElementNS(SVG_NS, "polygon");
  polygon.classList.add("roi-overlay");
  polygon.setAttribute("fill", "rgba(10, 132, 255, 0.10)");
  polygon.setAttribute("stroke", "var(--accent-soft)");
  polygon.setAttribute("stroke-width", "1.5");
  polygon.setAttribute("vector-effect", "non-scaling-stroke");
  ensureRoiOverlayLayer().append(polygon);
  state.roiOverlayEl = polygon;
  moveRoiOverlay();
}

function moveRoiOverlay() {
  const r = state.roi;
  if (!r || !frameOwnsRoi()) {
    if (state.roiOverlayEl) {
      state.roiOverlayEl.remove();
      state.roiOverlayEl = null;
    }
    return;
  }
  if (!state.roiOverlayEl) return drawRoiOverlay();
  state.roiOverlayEl.setAttribute(
    "points",
    roiOverlayPoints(r).map((p) => p.x + "," + p.y).join(" ")
  );
}

function restoreRoiOverlay() {
  if (frameOwnsRoi()) drawRoiOverlay();
}

function clearRoi() {
  state.roi = null;
  state.roiSite = null;
  state.renderScale = null;
  // with no region the strip empties: its pending refresh and requests stop,
  // and its preview images are released
  updateScaleStrip();
  if (state.roiOverlayEl) {
    state.roiOverlayEl.remove();
    state.roiOverlayEl = null;
  }
  $("roi-detail").classList.remove("active");
  $("roi-hint").style.display = "";
  $("roi-move").disabled = true;
  if (state.tool === "move") setTool("move"); // toggles the mode off
  syncFrameScopedControls();
}

function updateRoiPanel() { return roiExport.updateRoiPanel(); }

/* ---- export scale: how TIFF, PNG and JPEG leave -------------------------
   Each option is one pyramid level. The strip shows the same field at every
   scale so the pixel cost is visible, the dims line shows what the file
   will hold, and the size is measured from one real 512 px sample at that
   level rather than guessed. TIFF preserves raw channels at the selected
   scale. ND2 always streams native-resolution pixels. */
function scaleOptions() {
  const r = state.roi;
  if (!r) return [];
  const out = [];
  for (const lv of state.info.levels) {
    const d = lv.downsample;
    const w = Math.max(1, Math.floor(r.w / d));
    const h = Math.max(1, Math.floor(r.h / d));
    if ((w * h) / 1e6 <= state.info.maxRenderMpx) out.push({ d, w, h });
    if (out.length >= 4) break;
  }
  return out;
}

function roiScale() {
  const opts = scaleOptions();
  if (!opts.length) return null;
  const pick = opts.find((o) => o.d === state.renderScale);
  return pick || opts[0]; // finest that fits, unless the user chose coarser
}

let scaleSeq = 0;
let scaleRequests = null; // aborts the strip's preview and size requests
let scaleUrls = []; // object URLs of the previews on screen
const scaleStripRest = debounce(() => updateScaleStrip(), 300);
if (typeof window !== "undefined" && typeof window.addEventListener === "function") {
  window.addEventListener("pagehide", () => {
    scaleStripRest.cancel();
    scaleRequests?.abort();
    scaleRequests = null;
    for (const url of scaleUrls) URL.revokeObjectURL(url);
    scaleUrls = [];
  }, { once: true });
}

// A frame step (playback, wheel z-scrubbing): what the strip still loads for
// the old frame stops now and can no longer land, and the strip refreshes
// once the frame has rested for 300 ms, as the histograms do.
function scheduleScaleStrip() {
  ++scaleSeq;
  scaleRequests?.abort();
  scaleRequests = null;
  scaleStripRest();
}

function updateScaleStrip() {
  scaleStripRest.cancel();
  syncScaleBarExportControls();
  const strip = $("roi-scales");
  const dims = $("roi-scale-dims");
  const context = activeFrameContext();
  const r = state.roi ? { ...state.roi } : null;
  const opts = scaleOptions();
  const seq = ++scaleSeq;
  scaleRequests?.abort();
  const requests = new AbortController();
  scaleRequests = requests;
  for (const url of scaleUrls) URL.revokeObjectURL(url);
  scaleUrls = [];
  strip.innerHTML = "";
  if (!r || !opts.length || !frameOwnsRoi(context)) {
    dims.textContent = "–";
    return;
  }
  const sel = roiScale();
  const extra = renderParams(new URLSearchParams());
  appendFrameParams(extra, context.frame);
  const winQ = extra.toString() ? "&" + extra.toString() : "";
  // one shared field, sized to the coarsest scale so every patch is honest
  const dMax = opts[opts.length - 1].d;
  const field = Math.min(64 * dMax, r.w, r.h); // native px on a side
  const fx = Math.round(r.x + r.w / 2 - field / 2);
  const fy = Math.round(r.y + r.h / 2 - field / 2);

  for (const o of opts) {
    const btn = document.createElement("button");
    btn.className = "scale-opt" + (o.d === sel.d ? " sel" : "");
    const img = document.createElement("img");
    const pw = Math.max(1, Math.round(field / o.d));
    loadScalePreview(img, "api/roi?" + new URLSearchParams({
      level: levelPathFor(o.d), x: Math.max(0, Math.floor(fx / o.d)),
      y: Math.max(0, Math.floor(fy / o.d)), w: pw, h: pw, format: "jpg",
    }) + winQ, requests.signal);
    img.alt = "";
    const tag = document.createElement("span");
    tag.className = "tag";
    tag.textContent = o.d === 1 ? "1×" : "1/" + o.d;
    btn.append(img, tag);
    btn.onclick = () => {
      state.renderScale = o.d;
      updateScaleStrip();
    };
    strip.append(btn);
  }

  dims.textContent = fmtInt(sel.w) + " × " + fmtInt(sel.h) + " px";
  const note = $("roi-scale-note");
  note.textContent = "TIFF uses this scale; ND2 stays native.";
  estimateRenderBytes(sel, winQ, r, requests.signal).then((t) => {
    if (seq === scaleSeq && activeFrameContext()?.key === context.key && t) {
      note.textContent = t + " · TIFF keeps raw channels at this scale; ND2 stays native.";
    }
  });
}

// The previews are fetched rather than set as <img src> so a superseded
// strip can cancel them; an image load cannot be aborted.
function loadScalePreview(img, url, signal) {
  fetch(url, { cache: "no-store", signal })
    .then((res) => (res.ok ? res.blob() : null))
    .then((blob) => {
      if (!blob || signal.aborted) return;
      const src = URL.createObjectURL(blob);
      scaleUrls.push(src);
      img.src = src;
    })
    .catch(() => {}); // superseded, or the preview failed: the button still works
}

function levelPathFor(d) {
  const lv = state.info.levels.find((l) => l.downsample === d);
  return lv ? lv.path : 0;
}

// Bytes per pixel of one real sample, by pyramid level, format, channel set
// and where the sample sits. The frame and the LUT stay out of the key: the
// estimate is approximate, and it should survive playback and contrast edits
// rather than re-render two samples for every frame.
const sizeSamples = new Map();
const SIZE_SAMPLE_LIMIT = 64;
async function estimateRenderBytes(o, winQ, r = state.roi, signal = undefined) {
  if (!r) return "";
  const side = Math.min(512, o.w, o.h);
  const sx = Math.max(0, Math.floor((r.x + r.w / 2) / o.d) - side / 2);
  const sy = Math.max(0, Math.floor((r.y + r.h / 2) / o.d) - side / 2);
  const level = levelPathFor(o.d);
  const channels = channelQuery(new URLSearchParams()).get("c") || "all";
  const parts = [];
  for (const fmt of ["jpg", "png"]) {
    if (signal?.aborted) return "";
    const key = [level, fmt, channels, state.info.generation || "",
      Math.round(sx / 512), Math.round(sy / 512)].join(":");
    let bpp = sizeSamples.get(key);
    if (bpp === undefined) {
      try {
        const res = await fetch("api/roi?" + new URLSearchParams({
          level, x: sx, y: sy, w: side, h: side, format: fmt,
        }) + winQ, { cache: "no-store", signal });
        if (!res.ok) throw new Error("HTTP " + res.status);
        const blob = await res.blob();
        bpp = blob.size / (side * side);
        if (sizeSamples.size >= SIZE_SAMPLE_LIMIT) sizeSamples.delete(sizeSamples.keys().next().value);
        sizeSamples.set(key, bpp);
      } catch (e) { bpp = null; }
    }
    if (bpp) parts.push("≈ " + fmtBytes(bpp * o.w * o.h) + " " + (fmt === "jpg" ? "JPEG" : "PNG"));
  }
  return parts.join(" · ") || "";
}

/* The calibration for the µm fields is the file's own: ND2 voxel_size() /
   Aperio MPP, carried through the store as pixelSizeUm. Typing a size keeps
   the region's top-left corner, clamps to the slide, and syncs both rows. */
function applyRoiDims(unit) { return roiExport.applyRoiDims(unit); }

function wireRoiDims() { return roiExport.wireRoiDims(); }

function scaleBarExportIssue() {
  const ps = pixelSize();
  if (!ps || ps.length !== 2 || !ps.every((v) => Number.isFinite(v) && v > 0)) {
    return "Scale bar needs valid pixel calibration";
  }
  const sel = roiScale();
  if (!sel || sel.w < 96 || sel.h < 64) {
    return "Choose a larger export size for the scale bar (at least 96 × 64 px)";
  }
  return "";
}

function syncScaleBarExportControls() {
  const context = activeFrameContext();
  const issue = !frameOwnsRoi(context)
    ? context ? "Mark a region first" : "Choose a site first"
    : scaleBarExportIssue();
  for (const id of ["roi-dl-svg-scale", "roi-dl-jpg-scale"]) scopedButton(id, !!issue, issue);
}

function downloadRoi(fmt, scaleBar = false) {
  const context = activeFrameContext();
  const r = state.roi ? { ...state.roi } : null;
  if (!r || !frameOwnsRoi(context)) {
    showToast("Choose a site and mark a region before exporting");
    return;
  }
  // The screen shows no channel. An omitted channel set would mean all of
  // them, so no format may silently export what is not on screen.
  if (!state.channels.length) {
    showToast("Turn on at least one channel to export");
    return;
  }
  scaleBar = scaleBar || fmt === "svg";
  if (scaleBar) {
    const issue = scaleBarExportIssue();
    if (issue) { showToast(issue); return; }
  }
  // TIFF streams raw channels at the selected scale; ND2 stays native.
  // Rendered images use the same selection, bounded by the raster limit.
  let level = 0;
  let d = 1;
  const rendered = fmt === "png" || fmt === "jpg" || fmt === "svg";
  if (rendered) {
    const sel = roiScale();
    if (!sel) {
      showToast(
        "rendered export capped at " + state.info.maxRenderMpx +
        " MPx — use ND2/TIFF (they stream any size)"
      );
      return;
    }
    d = sel.d;
    level = Number(levelPathFor(d));
  } else if (fmt === "tiff") {
    const sel = roiScale();
    if (sel) {
      d = sel.d;
      level = Number(levelPathFor(d));
    } else {
      const base = state.info?.levels?.[0];
      if (base && base.downsample === 1) {
        d = 1;
        level = Number(levelPathFor(1));
      } else if (base && state.info?.storage === "overview-degraded") {
        d = base.downsample || 1;
        level = Number(levelPathFor(d));
      }
    }
  }
  const q = new URLSearchParams({
    level,
    x: Math.floor(r.x / d),
    y: Math.floor(r.y / d),
    w: Math.max(1, Math.floor(r.w / d)),
    h: Math.max(1, Math.floor(r.h / d)),
    format: fmt,
  });
  // Rendered exports match the screen LUTs and name the committed pyramid;
  // ND2 and TIFF carry the channel set alone and keep the source values.
  if (rendered) renderParams(q);
  else channelQuery(q);
  if (scaleBar) q.set("scalebar", "1");
  appendFrameParams(q, context.frame); // explicit active frame; never hidden P0
  let job = null;
  if (fmt === "nd2" || fmt === "tiff") {
    job = Math.random().toString(36).slice(2, 10);
    q.set("job", job);
  }
  const a = document.createElement("a");
  a.href = "api/roi?" + q.toString();
  a.download = "";
  document.body.append(a);
  a.click();
  a.remove();
  if (job) trackExport(job, fmt.toUpperCase());
  else if (d > 1) {
    showToast("export started at 1/" + d + " scale (" +
      Math.round((r.w / d) * (r.h / d) / 1e6) + " MPx) — check your downloads");
  } else showToast("export started — check your downloads");
}

/* Poll the server's write progress and fill the status popover export gauge.
   Every export polls on its own timeout chain with one request in flight,
   so a second export never stops tracking the first and each failure is
   reported. The gauge follows the newest export that is writing. */
const exportJobs = new Map(); // job id -> { label, shown }, in start order
let exportGaugeDone = null; // holds a finished export's "done" for a moment

function exportGaugeOwner() {
  let owner = null;
  for (const [job, entry] of exportJobs) if (entry.shown) owner = job;
  return owner;
}

function releaseExportGauge() {
  if (exportGaugeOwner() === null) $("export-cell").hidden = true;
}

let exportPageHidden = false;
if (typeof window !== "undefined" && typeof window.addEventListener === "function") {
  window.addEventListener("pagehide", () => {
    exportPageHidden = true;
    clearTimeout(exportGaugeDone);
    exportGaugeDone = null;
    for (const entry of exportJobs.values()) {
      if (entry.timer) clearTimeout(entry.timer);
    }
    exportJobs.clear();
  }, { once: true });
}

function trackExport(job, label) {
  if (exportPageHidden) return;
  const cell = $("export-cell");
  const fill = $("export-fill");
  const pct = $("export-pct");
  const entry = { label, shown: false, timer: null };
  const t0 = Date.now();
  exportJobs.set(job, entry);
  const poll = () => {
    entry.timer = null;
    if (exportPageHidden || !exportJobs.has(job)) return;
    fetch("api/roi/progress?job=" + job, { cache: "no-store" })
      .then((r) => (r.ok ? r.json() : {}))
      .catch(() => ({})) // a missed poll is retried by the next one
      .then((d) => {
        if (exportPageHidden || !exportJobs.has(job)) return;
        const elapsed = Date.now() - t0;
        if (d.state === "writing" || d.state === "streaming") {
          entry.shown = true;
          if (exportGaugeOwner() === job && exportGaugeDone === null) {
            const p = d.pct || 0;
            cell.hidden = false;
            cell.classList.remove("done");
            fill.style.width = p + "%";
            pct.textContent =
              d.state === "writing" ? label + " " + p + " %" : label + " saving…";
          }
        } else if (d.state === "done") {
          // an export that finished before its first poll still says it is done
          entry.shown = true;
          const owned = exportGaugeOwner() === job;
          exportJobs.delete(job);
          if (owned) {
            cell.hidden = false;
            fill.style.width = "100%";
            cell.classList.add("done");
            pct.textContent = label + " done";
            clearTimeout(exportGaugeDone);
            exportGaugeDone = setTimeout(() => {
              exportGaugeDone = null;
              releaseExportGauge();
            }, 2000);
          }
          return;
        } else if (d.state === "error") {
          exportJobs.delete(job);
          releaseExportGauge();
          showToast("export failed: " + (d.error || "unknown error"));
          return;
        } else if (!entry.shown && elapsed > 30000) {
          // the request never started writing (refused, or the slide closed)
          exportJobs.delete(job);
          return;
        }
        if (elapsed > 15 * 60 * 1000) {
          exportJobs.delete(job);
          releaseExportGauge();
          return;
        }
        entry.timer = setTimeout(poll, 350);
      });
  };
  entry.timer = setTimeout(poll, 350);
}

/* ---- slide inspector ------------------------------------------------------- */

const slideInspector = window.Nd2SlideInspector.createInspector({
  state, $, document,
  fetch: (url, init) => fetch(url, init),
  rawValueLabel, fmtBytes, fmtInt,
  plateInspectionRows: (plate) => plateInspectionRows(plate),
  platePlaneLabel: () => platePlaneLabel(),
  renderAssociatedImages, copyPlainText,
});
const {
  wireSlideInspector, loadSlideInspector, renderSlideInspector, updateSlideInspectorPlane,
} = slideInspector;
Object.assign(window, slideInspector);

function renderAssociatedImages(names) {
  const section = $("info-associated-section");
  const container = $("info-associated");
  container.replaceChildren();
  const available = new Set((Array.isArray(names) ? names : []).map((name) => String(name).toLowerCase()));
  const namesInOrder = ["thumbnail", "label", "macro",
    ...Array.from({ length: 16 }, (_, i) => "associated-" + (i + 1))];
  for (const name of namesInOrder) {
    if (!available.has(name)) continue;
    const figure = document.createElement("figure");
    const button = document.createElement("button");
    const image = document.createElement("img");
    const caption = document.createElement("figcaption");
    const label = name.startsWith("associated-")
      ? "Embedded image " + name.split("-")[1]
      : name[0].toUpperCase() + name.slice(1);
    button.type = "button";
    button.className = "info-image-toggle";
    button.setAttribute("aria-expanded", "false");
    button.setAttribute("aria-label", "Enlarge " + label.toLowerCase() + " image");
    image.alt = label + " associated image";
    image.loading = "lazy";
    const imageUrl = "api/associated/" + name + ".jpg";
    const query = new URLSearchParams();
    if (state.info.generation) query.set("g", state.info.generation);
    image.src = imageUrl + "?" + query.toString();
    caption.textContent = label + " · Enlarge";
    let expanded = false;
    button.addEventListener("click", () => {
      expanded = !expanded;
      figure.classList.toggle("expanded", expanded);
      button.setAttribute("aria-expanded", String(expanded));
      button.setAttribute("aria-label", (expanded ? "Reduce " : "Enlarge ") +
        label.toLowerCase() + " image");
      caption.textContent = label + (expanded ? " · Reduce" : " · Enlarge");
      if (expanded) {
        query.set("detail", "1");
        image.src = imageUrl + "?" + query.toString();
      }
      state.windows?.info?.fitContent();
    });
    image.addEventListener("error", () => {
      figure.remove();
      if (!container.children.length) section.hidden = true;
    });
    button.append(image);
    figure.append(button, caption);
    container.append(figure);
  }
  section.hidden = !container.children.length;
}

async function copyPlainText(text) {
  if (navigator.clipboard && navigator.clipboard.writeText) {
    try {
      await navigator.clipboard.writeText(text);
      return;
    } catch (_) { /* fall through to the WebKit-compatible copy path */ }
  }
  const field = document.createElement("textarea");
  field.value = text;
  field.style.position = "fixed";
  field.style.opacity = "0";
  document.body.append(field);
  field.select();
  const copied = document.execCommand("copy");
  field.remove();
  if (!copied) throw new Error("clipboard unavailable");
}

/* ---- linked compare viewport relay ---------------------------------------
   The tab shell owns pairing and alignment. Each persistent slide iframe
   reports its current image-space field of view and accepts an immediate
   image-space fit. Physical mapping is possible when both slides report
   calibration; otherwise the shell uses normalized slide coordinates. */

const VIEWPORT_PROTOCOL_VERSION = 2;
const VIEWPORT_EMIT_MS = 16;

function spatialIdentity() {
  const gate = state.viewportRelay.commandGate;
  return { ...gate.envelope(), spatialContext: gate.spatialContext };
}

function spatialImageReady() {
  const viewer = state.viewer;
  return Boolean(viewer?.viewport && viewer.world?.getItemCount() &&
    !state.viewportRelay.reopening && !state.viewportRelay.contextChanging);
}

function frameImageReady() {
  return spatialImageReady() && (!state.plate || Boolean(state.tileRefreshGate?.isPainted(tileQuery())));
}

function spatialPaneReady() {
  refreshSpatialContext();
  const gate = state.viewportRelay.commandGate;
  return gate.enabled && gate.spatialEnabled && Boolean(gate.spatialContext) && spatialImageReady();
}

function clearPaneSpatialWork(resetPose = true) {
  const relay = state.viewportRelay;
  relay.commandGate.pendingViewportCommand = null;
  relay.alignmentDrag = null;
  relay.suppressAlignmentDragEnd = false;
  clearTimeout(relay.timer);
  relay.timer = null;
  if (state.landmark.active || state.landmark.points.length) {
    setLandmarkMode({ active: false, clear: true });
  }
  if (resetPose) {
    relay.displayRotation = 0;
    relay.displayFlipped = false;
    applyDesiredDisplayTransform(false);
  }
}

function refreshSpatialContext(preservePose = false) {
  if (!state.info) return false;
  const context = window.Nd2SpatialPane.spatialContext(activeFrameContext(), Boolean(state.plate));
  const changed = state.viewportRelay.commandGate.setContext(context);
  if (changed) {
    clearPaneSpatialWork(!preservePose);
    postSpatialReadiness();
  }
  return changed;
}

function postSpatialReadiness() {
  state.shading?.syncContext();
  if (window.parent === window) return;
  window.parent.postMessage({
    nd2wsi: "viewport-ready", version: VIEWPORT_PROTOCOL_VERSION,
    sid: currentSlideSid(), seq: ++state.viewportRelay.seq, ...viewportSnapshot(),
  }, location.origin);
}

function landmarkEnvelope() {
  return {
    ...spatialIdentity(),
    editId: state.landmark.editId,
    editRevision: state.landmark.editRevision,
    pointRevision: state.landmark.pointRevision,
  };
}

function receiveCompareLifecycle(message) {
  refreshSpatialContext();
  const relay = state.viewportRelay;
  const oldSession = relay.commandGate.groupSessionId;
  const oldEpoch = relay.commandGate.groupEpoch;
  if (!relay.commandGate.bind(message)) return;
  if (oldSession !== message.groupSessionId || oldEpoch !== message.groupEpoch || !message.enabled) {
    clearPaneSpatialWork(!message.enabled || oldSession !== message.groupSessionId);
  }
  relay.compare = {
    enabled: Boolean(message.enabled), linked: Boolean(message.linked),
    frameLinked: message.frameLinked === undefined ? Boolean(message.linked) : Boolean(message.frameLinked),
    linkMode: message.linkMode || "scale-frame",
    moving: Boolean(message.moving), role: message.role === "anchor" ? "anchor" : "member",
    committedRevision: message.committedRevision,
    nudgeBusy: Boolean(message.nudgeBusy),
  };
}

function receiveSpatialCommand(message) {
  refreshSpatialContext();
  if (!state.viewportRelay.commandGate.receive(message)) return;
  flushPendingSpatialCommand();
}

function flushPendingSpatialCommand() {
  refreshSpatialContext();
  const message = state.viewportRelay.commandGate.takeReady(spatialImageReady());
  if (!message) return;
  // One latest slot, revalidated here even when an old OSD-open callback runs.
  if (message.nd2wsi === "viewport-request") {
    const requestId = String(message.requestId || "");
    if (requestId) postViewportState("request", { requestId });
  } else if (message.nd2wsi === "viewport-apply") applyLinkedViewport(message);
  else if (message.nd2wsi === "viewport-nudge") nudgeView(message.dxPx, message.dyPx, message);
  else if (message.nd2wsi === "display-transform") applyDisplayTransform(message);
  else if (message.nd2wsi === "landmark-mode") setLandmarkMode(message);
}

function normalizedRotation(value) {
  return ((Number(value) % 360) + 360) % 360;
}

function angleDifference(a, b) {
  return ((normalizedRotation(a) - normalizedRotation(b) + 540) % 360) - 180;
}

function applyDesiredDisplayTransform(announce = true) {
  const viewer = state.viewer;
  if (!viewer?.viewport || !viewer.world || !viewer.world.getItemCount()) return false;
  const degrees = state.viewportRelay.displayRotation;
  const flipped = state.viewportRelay.displayFlipped;
  const rotationChanged = Math.abs(angleDifference(viewer.viewport.getRotation(), degrees)) > 0.01;
  const flipChanged = viewer.viewport.getFlip() !== flipped;
  const changed = rotationChanged || flipChanged;
  clearTimeout(state.viewportRelay.timer);
  state.viewportRelay.timer = null;
  state.viewportRelay.suppressUntil = state.viewportRelay.reopening
    ? Number.POSITIVE_INFINITY
    : Date.now() + 180;
  if (changed) {
    if (!$("ann-editor").hidden) closeEditor(true);
    if (rotationChanged) viewer.viewport.setRotation(degrees, true);
    if (flipChanged) viewer.viewport.setFlip(flipped);
    const cursor = state.pixel.cursor;
    if (cursor?.point) {
      state.pixel.result = null;
      state.pixel.failed = false;
      const imagePoint = viewerElementToImagePoint(cursor.point);
      updateCursor(imagePoint, cursor.point);
    }
  }
  renderAnnotations();
  if (state.roiOverlayEl) moveRoiOverlay();
  if (announce) {
    postViewportState("transform", {
      displayRotation: degrees,
      displayFlipped: flipped,
    });
  }
  return true;
}

function applyDisplayTransform(message) {
  if (!state.viewportRelay.commandGate.current(message) || !spatialImageReady()) return;
  const degrees = Number(message.degrees);
  if (!Number.isFinite(degrees) || typeof message.flipped !== "boolean") return;
  state.viewportRelay.displayRotation = normalizedRotation(degrees);
  state.viewportRelay.displayFlipped = message.flipped;
  applyDesiredDisplayTransform();
}

function currentSlideSid() {
  const match = location.pathname.match(/\/s\/([0-9a-f]{8})\//);
  return match ? match[1] : null;
}

function physicalViewportScale() {
  const viewport = state.viewer?.viewport, ps = pixelSize();
  if (!viewport || !ps || ps.length !== 2 ||
      !ps.every((v) => Number.isFinite(v) && v > 0)) return null;
  const size = viewport.getContainerSize();
  if (!(size.x > 0 && size.y > 0)) return null;
  const origin = {x: size.x / 2, y: size.y / 2};
  const a = viewerElementToImagePoint(origin);
  const b = viewerElementToImagePoint({x: origin.x + 100, y: origin.y});
  const c = viewerElementToImagePoint({x: origin.x, y: origin.y + 100});
  const u = {x: (b.x - a.x) * ps[1] / 100, y: (b.y - a.y) * ps[0] / 100};
  const v = {x: (c.x - a.x) * ps[1] / 100, y: (c.y - a.y) * ps[0] / 100};
  const x = Math.hypot(u.x, u.y), y = Math.hypot(v.x, v.y);
  if (![x, y].every((n) => Number.isFinite(n) && n > 0)) return null;
  const result = {x, y, cosine: (u.x * v.x + u.y * v.y) / (x * y)};
  // OSD zoom and screen coordinates use CSS pixels, regardless of Retina DPR.
  const zoom = viewport.viewportToImageZoom(viewport.getZoom(true));
  const minZoom = viewport.viewportToImageZoom(viewport.getMinZoom());
  const maxZoom = viewport.viewportToImageZoom(viewport.getMaxZoom());
  if ([zoom, minZoom, maxZoom].every((n) => Number.isFinite(n) && n > 0)) {
    result.min = x * zoom / maxZoom;
    result.max = x * zoom / minZoom;
  }
  return result;
}

function viewportSnapshot() {
  const viewer = state.viewer;
  const pixelSize = state.info?.pixelSizeUm;
  const calibrated = Array.isArray(pixelSize) && pixelSize.length >= 2 &&
    pixelSize.every((v) => Number.isFinite(v) && v > 0);
  const identity = {
    ...spatialIdentity(), imageReady: spatialImageReady(),
    imagePx: { x: state.info?.width, y: state.info?.height },
    translucentAvailable: !!state.info,
    translucentOpening: !!state.translucentOpening,
    infoOpen: !!state.windows?.info && !state.windows.info.isHidden(),
    plateGrid: Boolean(state.plate && state.plate.focus === null),
    pixelSizeUm: calibrated ? { x: Number(pixelSize[1]), y: Number(pixelSize[0]) } : null,
  };
  if (!identity.imageReady) return identity;
  // The unrotated bounds describe the field independently of any display
  // rotation or mirror: OSD turns the view about this rectangle's center,
  // and a rotated Rect's corners would fold the angle into the span.
  const bounds = viewer.viewport.getBoundsNoRotate(true);
  const topLeft = viewer.viewport.viewportToImageCoordinates(
    new OpenSeadragon.Point(bounds.x, bounds.y)
  );
  const bottomRight = viewer.viewport.viewportToImageCoordinates(
    new OpenSeadragon.Point(bounds.x + bounds.width, bounds.y + bounds.height)
  );
  const numbers = [topLeft.x, topLeft.y, bottomRight.x, bottomRight.y];
  if (!numbers.every(Number.isFinite)) return { ...identity, imageReady: false };
  return {
    ...identity,
    centerPx: {
      x: (topLeft.x + bottomRight.x) / 2,
      y: (topLeft.y + bottomRight.y) / 2,
    },
    spanPx: {
      x: Math.max(1e-6, Math.abs(bottomRight.x - topLeft.x)),
      y: Math.max(1e-6, Math.abs(bottomRight.y - topLeft.y)),
    },
    imagePx: { x: state.info.width, y: state.info.height },
    plateGrid: Boolean(state.plate && state.plate.focus === null),
    containerPx: (() => {
      const size = viewer.viewport.getContainerSize();
      return { x: Math.max(1, size.x), y: Math.max(1, size.y) };
    })(),
    physicalScale: physicalViewportScale(),
    pixelSizeUm: calibrated
      ? { x: Number(pixelSize[1]), y: Number(pixelSize[0]) }
      : null,
  };
}

function postViewportState(reason, extra = {}) {
  if (window.parent === window) return;
  refreshSpatialContext();
  const snapshot = viewportSnapshot();
  if (!snapshot) return;
  window.parent.postMessage({
    nd2wsi: "viewport-state",
    version: VIEWPORT_PROTOCOL_VERSION,
    sid: currentSlideSid(),
    seq: ++state.viewportRelay.seq,
    reason,
    ...extra,
    ...snapshot,
  }, location.origin);
}

function scheduleViewportState() {
  if (window.parent === window || Date.now() < state.viewportRelay.suppressUntil) return;
  if (state.viewportRelay.alignmentDrag) return;
  if (state.viewportRelay.timer) return;
  state.viewportRelay.timer = setTimeout(() => {
    state.viewportRelay.timer = null;
    if (Date.now() < state.viewportRelay.suppressUntil) return;
    if (state.viewportRelay.alignmentDrag) return;
    postViewportState("user");
  }, VIEWPORT_EMIT_MS);
}

function panByScreenDelta(dxPx, dyPx) {
  const viewer = state.viewer;
  if (!viewer?.viewport || !viewer.world || !viewer.world.getItemCount()) return null;
  const dx = Number(dxPx), dy = Number(dyPx);
  if (!Number.isFinite(dx) || !Number.isFinite(dy) || (!dx && !dy)) return null;
  const viewport = viewer.viewport;
  const size = viewport.getContainerSize();
  const origin = { x: size.x / 2, y: size.y / 2 };
  const a = viewerElementToImagePoint(origin);
  const b = viewerElementToImagePoint({ x: origin.x + dx, y: origin.y + dy });
  const center = viewport.viewportToImageCoordinates(viewport.getCenter(true));
  const target = new OpenSeadragon.Point(center.x - (b.x - a.x), center.y - (b.y - a.y));
  clearTimeout(state.viewportRelay.timer);
  state.viewportRelay.timer = null;
  state.viewportRelay.suppressUntil = Date.now() + 180;
  viewport.panTo(viewport.imageToViewportCoordinates(target), true);
  return {x: target.x - center.x, y: target.y - center.y};
}

function nudgeView(dxPx, dyPx, command = {}) {
  if (!spatialPaneReady() || !state.viewportRelay.commandGate.current(command)) return;
  const delta = panByScreenDelta(dxPx, dyPx);
  if (!delta) return;
  postViewportState("user", {
    nudge: true, nudgeCommandId: command.commandId || null,
    commandSeq: command.commandSeq, nudgeDeltaPx: delta,
    committedRevision: command.committedRevision,
  });
}

function beginAlignmentDrag(event) {
  const relay = state.viewportRelay;
  relay.suppressAlignmentDragEnd = false;
  const shiftPan = event.shiftKey && !event.altKey && !event.metaKey && !event.ctrlKey &&
    event.pointerType !== "touch";
  if (event.button !== 0 || (!event.altKey && !shiftPan) || !spatialPaneReady() ||
      !relay.compare?.frameLinked || relay.compare.nudgeBusy ||
      (state.tool && !(shiftPan && state.tool === "astromap")) || state.landmark.active) return;
  clearTimeout(relay.timer);
  relay.timer = null;
  relay.suppressAlignmentDragEnd = true;
  // Like Option-drag, Shift-drag keeps ownership until pointerup even if the
  // modifier changes during the gesture. Commit its offset exactly once.
  relay.alignmentDrag = {
    ...spatialIdentity(), dragId: crypto.randomUUID(),
    committedRevision: relay.compare.committedRevision,
    deltaPx: {x: 0, y: 0},
  };
}

function updateAlignmentDrag(event) {
  const drag = state.viewportRelay.alignmentDrag;
  if (!drag || !state.viewportRelay.commandGate.valid(drag)) return;
  event.preventDefaultAction = true;
  const delta = panByScreenDelta(event.delta?.x, event.delta?.y);
  if (!delta) return;
  drag.deltaPx.x += delta.x;
  drag.deltaPx.y += delta.y;
}

function finishAlignmentDrag(cancelled = false) {
  const relay = state.viewportRelay, drag = relay.alignmentDrag;
  relay.alignmentDrag = null;
  if (!drag || !spatialPaneReady() || !relay.commandGate.valid(drag)) return;
  if (!drag.deltaPx.x && !drag.deltaPx.y) return;
  postViewportState("user", {
    nudge: true, nudgeSource: "drag", dragId: drag.dragId,
    nudgeDeltaPx: drag.deltaPx, nudgeCancelled: cancelled,
    committedRevision: drag.committedRevision,
  });
}

function finiteViewportPoint(value, positive = false) {
  if (!value || !Number.isFinite(Number(value.x)) || !Number.isFinite(Number(value.y))) {
    return null;
  }
  const point = { x: Number(value.x), y: Number(value.y) };
  return positive && (point.x <= 0 || point.y <= 0) ? null : point;
}

function applyLinkedViewport(message) {
  if (!state.viewportRelay.commandGate.current(message) || !spatialImageReady()) return;
  if (state.viewportRelay.alignmentDrag) return; // the user's precise drag owns this pane
  const center = finiteViewportPoint(message.centerPx);
  const span = finiteViewportPoint(message.spanPx, true);
  const commandId = String(message.commandId || "");
  if (!center || !span || !commandId) return;

  {
    clearTimeout(state.viewportRelay.timer);
    state.viewportRelay.timer = null;
    // OSD may emit several update events while fitBounds applies constraints.
    // Keep all of those out of the user-event route, then send one explicit
    // acknowledgement carrying the shell command id.
    state.viewportRelay.suppressUntil = Date.now() + 180;
    // fitBounds would fit the bounding box of a rotated field and zoom out
    // under any display rotation, so set the zoom for the field width and
    // the center directly. Both are independent of rotation and mirror.
    const viewport = state.viewer.viewport;
    const independentCenter = message.scaleOnly ? viewport.getCenter(true) : null;
    const screenPerImage = viewport.getContainerSize().x / span.x;
    viewport.zoomTo(viewport.imageToViewportZoom(screenPerImage), null, true);
    if (!independentCenter) viewport.panTo(
      viewport.imageToViewportCoordinates(new OpenSeadragon.Point(center.x, center.y)), true);
    viewport.applyConstraints(true);
    // Keep the live centre, not a possibly stale centre from the shell's snapshot.
    if (independentCenter) viewport.panTo(independentCenter, true);
    postViewportState("apply", { echoOf: commandId });
  }
}

function receiveSlacsLaserBox(box) {
  let sid, outcome = {token: box?.token, press: box?.press, decision: "skipped", reason: "pane_unavailable"};
  try {
    sid = currentSlideSid();
    const api = window.Nd2SlacsLaser;
    if (api) {
      const frame = state.plate
        ? (typeof activeFrameParams === "function" ? activeFrameParams()
          : (typeof activeFrameContext === "function" ? activeFrameContext()?.frame : state.annFrame))
        : null;
      const annotationScope = typeof plateAnnotationScope === "function"
        ? plateAnnotationScope()
        : (state.plate && state.info?.plate?.annotationScope === "plane" ? "plane" : "site");
      const owner = {
        sid, g: state.info.generation, annotationScope,
        t: frame ? frame.t : null, p: state.plate ? state.annSite : null, z: frame ? frame.z : null,
        ready: annotationOwnerReady(), locked: annLocked(), loadFailed: state.annLoadFailed,
        quitPreparing: state.quitPreparing, width: state.info.width, height: state.info.height,
        items: state.annotations, meta: state.annLaserState,
        add(item) { state.annLaserState = this.meta; return addAnnotation(item); },
        update(previous, item) {
          state.annLaserState = this.meta;
          state.annotations[state.annotations.indexOf(previous)] = item;
          annotationsChanged();
        },
      };
      outcome = api.receive(box, owner);
    }
  } catch (_) { outcome.reason = "pane_error"; }
  try {
    const promise = (window.parent !== window ? window.parent : window).pywebview?.api?.report_slacs_laser_box?.({ ...outcome, sid });
    promise?.catch?.(() => {});
  } catch (_) { /* A failed acknowledgement cannot overwrite the pane's sidecar. */ }
}

function wireCompareRelay() {
  window.addEventListener("message", (event) => {
    if (
      window.parent === window || event.source !== window.parent ||
      event.origin !== location.origin || !event.data ||
      event.data.version !== VIEWPORT_PROTOCOL_VERSION
    ) return;
    if (event.data.nd2wsi === "slacs-laser-box") {
      receiveSlacsLaserBox(event.data.box);
    } else if (event.data.nd2wsi === "restore-bookmark" && event.data.sid === currentSlideSid()) {
      restoreViewBookmark(event.data.bookmark, ++bookmarkRequest);
    } else if (event.data.nd2wsi === "astromap-toggle") {
      refreshSpatialContext();
      if (event.data.sid === currentSlideSid() &&
          state.viewportRelay.commandGate.matchesLocal(event.data)) toggleAstromap(event.data.open === true);
    } else if (["shading-status-request", "shading-command"].includes(event.data.nd2wsi)) {
      receiveShadingCommand(event.data);
    } else if (event.data.nd2wsi === "prepare-quit") {
      const requestId = String(event.data.requestId || "");
      if (requestId) acknowledgeUpdatePreparation(requestId);
    } else if (event.data.nd2wsi === "cancel-quit") {
      cancelUpdatePreparation(String(event.data.requestId || ""));
    } else if (["viewport-request", "viewport-apply", "viewport-nudge", "display-transform", "landmark-mode"].includes(event.data.nd2wsi)) {
      receiveSpatialCommand(event.data);
    } else if (event.data.nd2wsi === "compare-state") {
      receiveCompareLifecycle(event.data);
    } else if (event.data.nd2wsi === "tab-shortcut-state") {
      state.tabCount = Math.max(0, Math.floor(Number(event.data.count) || 0));
    } else if (event.data.nd2wsi === "pane-visibility") {
      if (event.data.visible === false) pausePlatePlayback();
    } else if (event.data.nd2wsi === "pane-translucent-open") {
      refreshSpatialContext();
      if (event.data.sid === currentSlideSid() &&
          state.viewportRelay.commandGate.matchesLocal(event.data)) openTranslucentViewer();
    } else if (event.data.nd2wsi === "pane-panel-shortcut") {
      refreshSpatialContext();
      // A shell key belongs to the pane/site selected when it was pressed,
      // including a plate grid, not a later reload or site selection.
      if (state.viewportRelay.commandGate.matchesLocal(event.data)) {
        togglePanelForShortcut(event.data.panel);
      }
    } else if (event.data.nd2wsi === "pane-orientation-shortcut") {
      refreshSpatialContext();
      // A shell-focused shortcut captures one pane/site. Never replay it on a
      // new site, a reloaded pane, or a newly established Compare group.
      if (!state.viewportRelay.compare?.enabled &&
          state.viewportRelay.commandGate.matchesLocal(event.data)) {
        applyOrientationShortcut(event.data.action);
      }
    } else if (event.data.nd2wsi === "scene-select-rejected") {
      if (!event.data.sid || event.data.sid === currentSlideSid()) {
        state.sceneSwitching = false;
        renderScenePicker(state.info);
      }
    }
  });
  for (const kind of ["pointerdown", "keydown", "beforeinput"]) {
    if (state.quitBlockersWired) break;
    window.addEventListener(kind, (event) => {
      if (!state.quitPreparing && !state.sceneSwitching) return;
      event.preventDefault();
      event.stopImmediatePropagation();
    }, true);
  }
  if (!state.quitBlockersWired) {
    state.quitBlockersWired = true;
    window.addEventListener("wheel", (event) => {
      if (!state.quitPreparing && !state.sceneSwitching) return;
      event.preventDefault();
      event.stopImmediatePropagation();
    }, true);
  }
  // Under the tab strip the toolbar reads as part of the window chrome, so
  // a double-click on its empty space zooms the window too. The shell owns
  // the window and decides; buttons keep their own double-clicks.
  $("toolbar").addEventListener("dblclick", (ev) => {
    if (window.parent === window) return;
    const target = ev.target;
    const empty = target.id === "toolbar" || target.classList.contains("tb-spacer") || target.classList.contains("tb-group");
    if (!empty) return;
    ev.preventDefault();
    window.parent.postMessage({ nd2wsi: "window-zoom", version: VIEWPORT_PROTOCOL_VERSION }, location.origin);
  });
  window.addEventListener("keydown", (ev) => {
    if (!state.landmark.active || window.parent === window || !spatialPaneReady()) return;
    if (/^(INPUT|SELECT|TEXTAREA)$/.test(ev.target.tagName)) return;
    if (ev.target.closest?.("#tb-plate-view, #plate-view-menu, #scene-picker, #scene-picker-menu")) return;
    if (ev.metaKey || ev.ctrlKey || ev.altKey) return;
    let kind = null;
    if (ev.key === "Backspace" || ev.key === "Delete") { undoLandmark(); ev.preventDefault(); ev.stopPropagation(); return; }
    if (ev.key === "Escape") kind = "landmark-cancel";
    else if (ev.key === "Enter") kind = "landmark-done";
    if (!kind) return;
    ev.preventDefault();
    ev.stopPropagation();
    window.parent.postMessage({ nd2wsi: kind, version: VIEWPORT_PROTOCOL_VERSION,
      sid: currentSlideSid(), ...landmarkEnvelope() }, location.origin);
  }, true);
  // Arrow keys nudge the alignment while linked. This runs in the capture
  // phase so OpenSeadragon's own arrow-key panning never sees the event.
  window.addEventListener("keydown", (ev) => {
    const compare = state.viewportRelay.compare;
    if (window.parent === window || !compare?.enabled || !compare.frameLinked) return;
    if (/^(INPUT|SELECT|TEXTAREA)$/.test(ev.target.tagName)) return;
    if (ev.target.closest?.("#tb-plate-view, #plate-view-menu, #scene-picker, #scene-picker-menu")) return;
    if (ev.metaKey || ev.ctrlKey || ev.altKey) return;
    const step = ev.shiftKey ? 10 : 1;
    const delta = {
      ArrowLeft: [-step, 0], ArrowRight: [step, 0],
      ArrowUp: [0, -step], ArrowDown: [0, step],
    }[ev.key];
    if (!delta) return;
    ev.preventDefault();
    ev.stopPropagation();
    if (state.viewportRelay.alignmentDrag) return;
    if (!spatialPaneReady()) return; // grid has no hidden-P0 spatial target
    window.parent.postMessage({
      nd2wsi: "compare-nudge",
      version: VIEWPORT_PROTOCOL_VERSION,
      sid: currentSlideSid(), ...spatialIdentity(),
      dxPx: delta[0],
      dyPx: delta[1],
    }, location.origin);
  }, true);
  // Exactly one listener, never a closure holding an old command or viewport.
  state.viewer.addHandler("open", () => queueMicrotask(() => {
    flushPendingSpatialCommand();
    postSpatialReadiness();
  }));
  refreshSpatialContext();
  postSpatialReadiness();
}

/* ---- appearance ------------------------------------------------------------
   Auto follows the system for fluorescence and opens RGB brightfield in light
   mode. An explicit light or dark choice is never overwritten by the slide. */

const THEME_MODES = ["auto", "light", "dark"];
function currentTheme() {
  return document.documentElement.classList.contains("light") ? "light" : "dark";
}

function resolveTheme(mode) {
  if (mode === "light" || mode === "dark") return mode;
  // Auto follows the slide, not the OS: brightfield color slides (SVS,
  // RGB ND2) read best on light chrome, fluorescence on dark
  return state.info && state.info.rgb ? "light" : "dark";
}

function themeGlyph(mode) {
  if (mode === "light") {
    return '<svg viewBox="0 0 16 16" aria-hidden="true">' +
      '<circle cx="8" cy="8" r="2.7"></circle>' +
      '<path d="M8 1.5v1.4M8 13.1v1.4M1.5 8h1.4M13.1 8h1.4' +
      'M3.4 3.4l1 1M11.6 11.6l1 1M12.6 3.4l-1 1M4.4 11.6l-1 1"></path></svg>';
  }
  if (mode === "dark") {
    return '<svg viewBox="0 0 16 16" aria-hidden="true">' +
      '<path d="M12.9 10.1A5.6 5.6 0 0 1 5.9 3.1 5.6 5.6 0 1 0 12.9 10.1Z"></path></svg>';
  }
  return '<svg viewBox="0 0 16 16" aria-hidden="true">' +
    '<circle cx="8" cy="8" r="5.25"></circle>' +
    '<path d="M8 2.75v10.5a5.25 5.25 0 0 0 0-10.5Z" class="icon-fill"></path></svg>';
}

function applyThemeMode(mode, resolved = null) {
  if (!THEME_MODES.includes(mode)) mode = "auto";
  const theme = resolved || resolveTheme(mode);
  document.documentElement.classList.toggle("light", theme === "light");
  document.documentElement.dataset.themeMode = mode;

  const button = $("tb-theme");
  const icon = button && button.querySelector(".tb-ico");
  if (icon) icon.innerHTML = themeGlyph(mode);
  if (button) {
    const next = THEME_MODES[(THEME_MODES.indexOf(mode) + 1) % THEME_MODES.length];
    const title = "Appearance: " + mode[0].toUpperCase() + mode.slice(1) +
      " · click for " + next[0].toUpperCase() + next.slice(1);
    button.title = title;
    button.setAttribute("aria-label", title);
    button.dataset.mode = mode;
  }

  if (state.lutWidgets && state.lutWidgets.length) relayoutLuts();
  return theme;
}

function announceTheme(mode, theme) {
  if (window.parent !== window) {
    window.parent.postMessage({ nd2wsi: "theme", mode, theme }, location.origin);
  }
}

function uiSettingsEndpoint() {
  const path = typeof location !== "undefined" ? String(location.pathname || "") : "";
  const idx = path.indexOf("/s/");
  return (idx >= 0 ? path.slice(0, idx) : "") + "/api/ui-settings";
}

function wireTheme() {
  let userSelected = false;
  let mode = (() => {
    try {
      const cached = localStorage.getItem("nd2wsi.theme");
      if (THEME_MODES.includes(cached)) return cached;
    } catch (_) { /* private mode */ }
    return "auto";
  })();
  let theme = applyThemeMode(mode);
  announceTheme(mode, theme);

  if (typeof fetch === "function") {
    fetch(uiSettingsEndpoint(), { cache: "no-store" })
      .then((res) => (res && res.ok && typeof res.json === "function" ? res.json() : null))
      .then((data) => {
        if (userSelected || !data) return;
        const root = data.settings && typeof data.settings === "object" ? data.settings : data;
        if (THEME_MODES.includes(root?.theme)) {
          mode = root.theme;
          try { localStorage.setItem("nd2wsi.theme", mode); } catch (_) { /* ignore */ }
          theme = applyThemeMode(mode);
          announceTheme(mode, theme);
        }
      })
      .catch(() => {});
  }

  $("tb-theme").onclick = () => {
    userSelected = true;
    mode = THEME_MODES[(THEME_MODES.indexOf(mode) + 1) % THEME_MODES.length];
    try { localStorage.setItem("nd2wsi.theme", mode); } catch (_) { /* ignore */ }
    theme = applyThemeMode(mode);
    announceTheme(mode, theme);
    if (typeof fetch === "function") {
      fetch(uiSettingsEndpoint(), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ theme: mode }),
      }).catch(() => {});
    }
  };

  window.addEventListener("focus", () => {
    // Preserve explicit user-chosen "light" or "dark" mode across focus changes;
    // never reset an explicit appearance choice back to "auto".
    theme = applyThemeMode(mode);
    announceTheme(mode, theme);
  });

  window.addEventListener("message", (ev) => {
    if (ev.origin !== location.origin || ev.source !== window.parent || !ev.data) return;
    if (ev.data.nd2wsi === "theme-request") {
      // Preserve explicit user-chosen "light" or "dark" mode when switching tabs.
      theme = applyThemeMode(mode);
      announceTheme(mode, theme);
    }
  });
}

function inkColor(a) {
  return currentTheme() === "light"
    ? "rgba(0,0,0," + a + ")"
    : "rgba(255,255,255," + a + ")";
}

/* ---- floating mac windows --------------------------------------------------
   Each panel is a small macOS-style window over the slide: draggable by its
   title bar, resizable from every edge and corner, with working traffic
   lights (close / minimize-to-titlebar / zoom) and remembered geometry. */

let floatingWindows = null;

function buildWindows() {
  const stage = $("stage-wrap");
  floatingWindows = window.Nd2FloatingWindows.createManager({
    stage, document,
    storage: {
      getItem: (key) => localStorage.getItem(key),
      setItem: (key, value) => localStorage.setItem(key, value),
    },
    fetch: typeof fetch === "function" ? (...args) => fetch(...args) : null,
    uiSettingsUrl: uiSettingsEndpoint(),
  });
  state.windows = {
    channels: makeMacWindow($("win-channels"), {
      key: "channels",
      def: () => ({ x: 14, y: 14, w: 256, h: null }),
      minW: 232,
      minH: 150,
      maxW: 600,
      zoomW: 480,
      toolbarBtn: $("tb-channels"),
      onResize: debounce(() => relayoutLuts(), 50),
      onClose: () => closeChannelColorPopover(false),
      onMove: () => closeChannelColorPopover(false),
    }),
    region: makeMacWindow($("win-region"), {
      key: "region",
      def: () => ({
        x: stage.clientWidth - 270,
        y: Math.max(14, stage.clientHeight - 300),
        w: 256,
        h: null,
      }),
      minW: 232,
      minH: 120,
      maxW: 420,
      zoomW: 340,
      toolbarBtn: $("tb-region"),
      startClosed: true, // a slide opens with the channels alone
    }),
    annot: makeMacWindow($("win-annot"), {
      key: "annot",
      def: () => ({
        x: stage.clientWidth - 270,
        y: 180,
        w: 256,
        h: null,
      }),
      minW: 232,
      minH: 150,
      maxW: 420,
      zoomW: 340,
      toolbarBtn: $("tb-annot"),
      startClosed: true,
      onOpen: () => rebuildAnnList(),
    }),
    astromap: makeMacWindow($("win-astromap"), {
      key: "astromap",
      def: () => ({ x: Math.max(14, stage.clientWidth - 330), y: 68, w: 312, h: null }),
      minW: 280, minH: 180, maxW: 500, zoomW: 400, startClosed: true,
      onOpen: () => refreshAstromapPanel(),
    }),
    info: makeMacWindow($("win-info"), {
      key: "info",
      def: () => ({
        x: Math.max(14, stage.clientWidth - 414),
        y: 14,
        w: 400,
        h: null,
      }),
      minW: 340,
      minH: 220,
      maxW: 720,
      zoomW: 560,
      startClosed: true,
      onOpen: () => loadSlideInspector(),
    }),
  };
  window.addEventListener("resize", () => {
    Object.values(state.windows).forEach((w) => w.clampToStage());
  });
  $("win-channels")?.querySelector?.(".win-body")?.addEventListener?.("scroll", () => {
    closeChannelColorPopover(false);
  });
  floatingWindows.hydrate?.();
}

function makeMacWindow(el, opts) {
  return floatingWindows.createWindow(el, opts);
}

/* ---- plate mode ------------------------------------------------------------
   A time series of camera fields over sites and z planes (info.kind ===
   "plate"). Grid mode shows every site at the current t and z as a reduced
   frame in the stage arrangement; focus mode hands one site to the deep
   zoom viewer, whose tile URLs carry t, p and z through tileQuery(). A t or
   z change swaps the frames in place, the view never rebuilds. Nothing here
   runs for an ordinary slide. */

function plateZText() {
  const pl = state.plate;
  const info = state.info.plate;
  const summary = currentFocusSummary();
  const range = summary.min === summary.max ? String(summary.min + 1) : (summary.min + 1) + "–" + (summary.max + 1);
  return "Z " + range + "/" + info.Z + (pl.auto
    ? " · AF " + summary.ready + "/" + summary.total + " ready" : "");
}

function platePlaneNote() { return plateMode.platePlaneNote(); }

function plateArrange() {
  // rows and columns of the grid. The stage arrangement puts dilutions in
  // rows; transposed, the conditions become the rows, which reads better
  // in a landscape window and is the default. The choice is remembered.
  const pl = state.plate;
  const info = state.info.plate;
  const tr = pl.transposed;
  pl.rows = Math.max(1, tr ? info.cols : info.rows);
  pl.cols = Math.max(1, tr ? info.rows : info.cols);
  pl.placed = (info.sites || [])
    .map((s) => ({ ...s, row: tr ? s.col : s.row, col: tr ? s.row : s.col }))
    .sort((a, b) => a.row - b.row || a.col - b.col);
  const assay = pl.placed.length > 0 &&
    pl.placed.every((s) => { const l = siteLabel(s.name); return l.exp && l.cond; });
  const plateUI = window.Nd2PlateUI;
  pl.wellHeaders = plateUI && typeof plateUI.wellHeaders === "function"
    ? plateUI.wellHeaders(pl.placed, pl.rows, pl.cols)
    : null;
  pl.headerKind = pl.wellHeaders ? "well" : assay ? "assay" : null;
  pl.structured = !!pl.headerKind;
  if (pl.view.siteLabels === null) pl.view.siteLabels = pl.headerKind !== "well";
}

function applyPlateView(relayout = true) {
  const pl = state.plate;
  if (!pl) return;
  const wrap = $("stage-wrap");
  wrap.classList.toggle("plate-labels-hidden", !pl.view.siteLabels);
  wrap.classList.toggle("plate-time-hidden", !pl.view.timeline);
  wrap.classList.toggle("plate-z-hidden", !pl.view.zAxis);
  $("time-line").hidden = !pl.view.timeline;
  $("z-slider").hidden = !pl.view.zAxis;
  renderPlateViewMenu();
  if (relayout) layoutPlate();
}

function wirePlateViewMenu() {
  const pl = state.plate;
  const btn = $("tb-plate-view");
  const menu = $("plate-view-menu");
  if (!pl || !btn || !menu) return;
  btn.hidden = false;
  btn.onclick = () => setPlateViewMenuOpen(menu.hidden);
  menu.querySelectorAll("[data-plate-view]").forEach((item) => {
    item.onclick = () => {
      const key = item.dataset.plateView;
      pl.view[key] = !pl.view[key];
      applyPlateView();
    };
  });
  menu.addEventListener("keydown", (ev) => {
    const items = [...menu.querySelectorAll("[data-plate-view]")];
    const current = Math.max(0, items.indexOf(document.activeElement));
    let next = null;
    if (ev.key === "ArrowDown") next = (current + 1) % items.length;
    else if (ev.key === "ArrowUp") next = (current + items.length - 1) % items.length;
    else if (ev.key === "Home") next = 0;
    else if (ev.key === "End") next = items.length - 1;
    if (next === null) return;
    ev.preventDefault();
    items.forEach((item, i) => { item.tabIndex = i === next ? 0 : -1; });
    items[next].focus({ preventScroll: true });
  });
  menu.addEventListener("focusout", (ev) => {
    if (!menu.contains(ev.relatedTarget) && ev.relatedTarget !== btn) {
      setPlateViewMenuOpen(false);
    }
  });
  document.addEventListener("pointerdown", (ev) => {
    if (!menu.hidden && !menu.contains(ev.target) && ev.target !== btn && !btn.contains(ev.target)) {
      setPlateViewMenuOpen(false);
    }
  });
  window.addEventListener("keydown", (ev) => {
    if (ev.key !== "Escape" || menu.hidden) return;
    ev.preventDefault();
    ev.stopImmediatePropagation();
    setPlateViewMenuOpen(false);
    btn.focus({ preventScroll: true });
  });
  window.addEventListener("resize", positionPlateViewMenu);
  window.addEventListener("blur", () => setPlateViewMenuOpen(false));
  renderPlateViewMenu();
}

function buildPlate() {
  const pl = state.plate;
  wireNativeGestureScope();
  if (!pl) return;
  const info = state.info.plate;
  plateMode.buildPlate(() => {
    if (info.Z > 1) loadPlateFocus();
  });
}

// Whether the plate shows the current frame in full: every visible site image
// (the grid, or the strip beside a focused site) has loaded or failed, and a
// focused site's own tiles have arrived. Playback waits for this.
function plateFrameShown() {
  const pl = state.plate;
  if (!pl || !pl.gridEls) return true;
  for (const cell of pl.focus === null ? pl.gridEls : pl.stripEls) {
    const img = cell?.querySelector("img");
    if (img && !img.complete) return false;
  }
  const item = pl.focus === null ? null : state.viewer?.world?.getItemAt(0);
  return !item || typeof item.getFullyLoaded !== "function" || item.getFullyLoaded();
}

function paintPlate() {
  // the 8x reduction comes from the store beside the file, so a scrub
  // shows every site at once; a wide cell then gets the sharper 4x pass
  // once the hand rests, the way a photo app sharpens after a swipe
  const pl = state.plate;
  if (!pl || !pl.gridEls) return;
  const sites = state.info.plate.sites || [];
  const quick = pl.k === 8 ? null : 8;
  const group = pl.t + "/" + plateGroupKey();
  sites.forEach((site) => {
    const z = plateZFor(site.i);
    const ready = window.Nd2PlateUI.focusReady(pl.focusMap, pl.t, site.i);
    const detail = siteLabelText(site.name) + " · Z " + (z + 1) + "/" + state.info.plate.Z
      + (pl.auto ? ready ? " · Autofocus" : " · Manual, autofocus pending" : "");
    [pl.gridEls[site.i], pl.stripEls[site.i]].forEach((cell) => {
      cell.setAttribute("aria-label", detail);
      cell.title = detail;
    });
    const url = plateFrameUrl(pl.t, site.i, z, quick || pl.k);
    // only the set on screen is loaded: the grid in the overview, the strip
    // in focus. Loading both doubled every step's requests, half of them
    // into elements the stylesheet has hidden
    const shown = pl.focus === null ? pl.gridEls[site.i] : pl.stripEls[site.i];
    const img = shown.querySelector("img");
    img.dataset.frame = pl.t + "/" + site.i + "/" + z;
    img.dataset.group = group;
    shown.dataset.shown = img.dataset.frame;
    shown.classList.remove("failed");
    const stripHidden = pl.focus !== null && Number(state.info.plate.P) === 1 && Number(state.info.plate.T) <= 1;
    if (!stripHidden && img.getAttribute("src") !== url) img.src = url;
    pl.stripEls[site.i].classList.toggle("current", pl.focus === site.i);
    pl.gridEls[site.i].classList.toggle("current", pl.focus === site.i);
  });
  clearTimeout(pl.sharpenTimer);
  pl.sharpenTimer = null;
  if (quick && pl.focus === null) {
    const t = pl.t, z = pl.z, auto = pl.auto;
    const sharpen = () => {
      pl.sharpenTimer = null;
      if (pl.t !== t || pl.z !== z || pl.auto !== auto || pl.focus !== null) return;
      // Playback that waits for a slow frame is not a hand at rest. Look
      // again later, so a pause during that wait still gets the sharper pass.
      if (pl.playing) {
        pl.sharpenTimer = setTimeout(sharpen, 350);
        return;
      }
      sites.forEach((site) => {
        const img = pl.gridEls[site.i].querySelector("img");
        const url = plateFrameUrl(t, site.i, plateZFor(site.i), pl.k);
        if (img.getAttribute("src") !== url) img.src = url;
      });
    };
    pl.sharpenTimer = setTimeout(sharpen, 350);
  }
}

function plateFrameChanged() {
  // every t, z or focus change: frames, readouts, histogram, status bar
  if (annotationStore.needsFrameLoad()) {
    closeEditor(true);
    if (state.tool === "pin" || state.tool === "box" || state.tool === "measure" || state.tool === "astromap") {
      setTool(null);
    } else {
      state.cancelToolDrag?.();
    }
    state.cancelAnnotationDrag?.();
    // Save the departing owner's captured T/P/Z, then clear the marks
    // synchronously while the new plane loads (including autofocus).
    annotationStore.switchOwner();
  }
  invalidatePixelProbe(true);
  if (state.roi) {
    if (frameOwnsRoi()) scheduleScaleStrip();
    else clearRoi();
  }
  refreshTiles();
  renderZSlider();
  renderTimeLine();
  refreshHistograms();
  syncFrameScopedControls();
  $("plane-note").textContent = platePlaneNote();
  if (state.inspect && !state.windows.info.isHidden()) {
    if (!updateSlideInspectorPlane()) renderSlideInspector(state.inspect);
  }
}

function setPlateFocus(p) {
  if (state.quitPreparing || state.sceneSwitching) return;
  const pl = state.plate;
  const info = state.info.plate;
  const numeric = p === null || p === undefined ? null : Number(p);
  if (numeric !== null && !Number.isInteger(numeric)) return;
  const next = info.P === 1
    ? 0
    : numeric === null ? null : clamp(numeric, 0, info.P - 1);
  if (next === pl.focus) return;
  // an open text edit belongs to the site being left, so it is committed
  // first. The debounced save is then called off, because it would fire
  // after the switch and write these marks into the next site's sidecar
  if (state.editingId) closeEditor(true);
  if (!annotationStore.saveDeparting()) return;
  if (state.tool) setTool(state.tool); // every tool belongs to the site being left
  if (state.roi) clearRoi();
  annotationStore.resetOwner();
  state.viewportRelay.contextChanging = true;
  pl.focus = next;
  refreshSpatialContext(); // invalidate old P commands before any asynchronous work
  const wrap = $("stage-wrap");
  wrap.classList.toggle("plate-grid", next === null);
  wrap.classList.toggle("plate-focus", next !== null);
  if (next !== null) {
    state.tileRefreshGate?.resetState?.(typeof tileQuery === "function" ? tileQuery() : "", { painted: false });
    if (!pl.everFocused) {
      pl.everFocused = true;
      state.viewer.viewport.goHome(true);
    }
    if (state.viewer.navigator && typeof state.viewer.navigator.update === "function") {
      state.viewer.navigator.update(state.viewer.viewport);
    }
  } else {
    state.tileRefreshGate?.resetState?.(typeof tileQuery === "function" ? tileQuery() : "", { painted: false });
    setPlatePlaying(false);
    layoutPlate();
  }
  loadAnnotations(next);
  if (pl.resetWheel) pl.resetWheel(); // the two levels do not share a stroke
  paintPlate(); // the set that just became visible carries older frames
  plateFrameChanged();
  updateReadout();
  state.viewportRelay.contextChanging = false;
  postSpatialReadiness();
}

const NATIVE_GESTURE_EXCLUSIONS = "#time-line, #plate-strip, #plate-back, .mac-window, #plate-view-menu, #scene-picker-menu, #shortcuts-modal, .swatch-popover, #ann-editor, #ann-recovery, #z-slider, #plate-transpose, #zoom-cluster, #zoom-max-popover, #enhance-progress, #enhance-confirm";

function wireNativeGestureScope() {
  let pending = false;
  let previous = "";
  let closed = false;
  const rect = (el) => {
    if (!el || !el.getClientRects().length) return null;
    const style = getComputedStyle(el);
    if (style.display === "none" || style.visibility === "hidden") return null;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0 ? { left: r.left, top: r.top, right: r.right, bottom: r.bottom } : null;
  };
  const report = () => {
    if (pending || closed) return;
    pending = true;
    requestAnimationFrame(() => {
      pending = false;
      if (closed) return;
      const selectors = NATIVE_GESTURE_EXCLUSIONS + (state.plate?.focus !== null ? ", #plate-block" : "");
      const stageRect = rect($("stage-wrap"));
      const channelBody = rect(document.querySelector("#win-channels .win-body"));
      const lutRects = channelBody ? [...document.querySelectorAll(".lut-canvas")].map(rect)
        .filter(Boolean).map((r) => window.Nd2NativeScope.rect({
          left: Math.max(r.left, channelBody.left), top: Math.max(r.top, channelBody.top),
          right: Math.min(r.right, channelBody.right), bottom: Math.min(r.bottom, channelBody.bottom),
        })).filter(Boolean) : [];
      const plateEnabled = !!state.plate && Number(state.info?.plate?.T) > 1;
      let exclusions = plateEnabled ? [] : window.Nd2NativeScope.subtractRects(stageRect, lutRects);
      for (const element of document.querySelectorAll(selectors)) {
        const bounds = rect(element);
        if (!bounds) continue;
        exclusions.push(...(element.id === "win-channels"
          ? window.Nd2NativeScope.subtractRects(bounds, lutRects) : [bounds]));
      }
      const payload = {
        nd2wsi: "native-gesture-scope", version: VIEWPORT_PROTOCOL_VERSION,
        enabled: plateEnabled || lutRects.length > 0, include: stageRect,
        exclude: exclusions,
      };
      const key = JSON.stringify(payload);
      if (key !== previous) { previous = key; window.parent.postMessage(payload, location.origin); }
    });
  };
  // Inspector moves and View/focus changes are DOM style/class changes.
  const observer = new MutationObserver(report);
  const observed = [...document.querySelectorAll(NATIVE_GESTURE_EXCLUSIONS + ", #stage-wrap, #plate, #plate-block")];
  observed.forEach((el) => observer.observe(el, { attributes: true, attributeFilter: ["style", "class", "hidden"] }));
  const sizes = typeof ResizeObserver === "function" ? new ResizeObserver(report) : null;
  observed.forEach((el) => sizes?.observe(el));
  window.addEventListener("resize", report);
  document.addEventListener("scroll", report, true);
  window.addEventListener("pagehide", () => {
    closed = true;
    state.plate?.focusRequest?.abort();
    observer.disconnect();
    sizes?.disconnect();
    window.removeEventListener("resize", report);
    document.removeEventListener("scroll", report, true);
    window.parent.postMessage({ nd2wsi: "native-gesture-scope", version: VIEWPORT_PROTOCOL_VERSION, enabled: false }, location.origin);
  }, { once: true });
  report();
}

function wirePlateWheel() {
  // two levels. Over the grid a vertical scroll turns the z knob and a
  // horizontal swipe scrubs time. Over a focused site the vertical scroll
  // belongs to the deep zoom, a horizontal swipe still scrubs time, and
  // option with a vertical scroll moves z.
  const pl = state.plate;
  const GestureSession = window.Nd2AxisLatch && window.Nd2AxisLatch.WheelGestureSession;
  if (!GestureSession) {
    console.error("Plate gestures are unavailable: axis latch did not load");
    return;
  }
  const gridGesture = new GestureSession({ mode: "grid", idleMs: 100 });
  const focusGesture = new GestureSession({ mode: "focus", idleMs: 100 });
  // Native horizontal input has already passed an AppKit axis latch. Give its
  // first movement a short threshold so a deliberate, modest swipe advances
  // immediately instead of needing a full scroll-wheel notch.
  const nativeGridGesture = new GestureSession({ mode: "grid", idleMs: 100, threshold: 0.05, timeStartStep: 0.05 });
  const nativeFocusGesture = new GestureSession({ mode: "focus", idleMs: 100, threshold: 0.05, timeStartStep: 0.05 });
  const handle = (input, gesture, ev = null) => {
    const result = gesture.feed({
      deltaX: input.deltaX,
      deltaY: input.deltaY,
      deltaMode: input.deltaMode,
      pagePixels: $("stage-wrap").clientHeight || window.innerHeight || 800,
      altKey: input.altKey,
      at: performance.now(),
    });
    if (result.timeSteps) setPlateT(pl.t + result.timeSteps);
    if (result.zSteps) stepPlateZ(result.zSteps);
    if (result.consume && ev) {
      ev.preventDefault();
      ev.stopPropagation();
    }
    return result.consume;
  };
  const route = (target, input, gestures, ev = null) => {
    if (!(target instanceof Element) || !$("stage-wrap").contains(target)) return false;
    if (target.closest(NATIVE_GESTURE_EXCLUSIONS)) return false;
    if (pl.focus === null) return handle(input, gestures.grid, ev);
    if (target.closest("#plate-block")) return false;
    return handle(input, gestures.focus, ev);
  };
  pl.resetWheel = () => {
    gridGesture.reset();
    focusGesture.reset();
    nativeGridGesture.reset();
    nativeFocusGesture.reset();
  };
  $("stage-wrap").addEventListener("wheel", (ev) => {
    route(ev.target, ev, { grid: gridGesture, focus: focusGesture }, ev);
  }, { passive: false, capture: true });

  const onNativeTrackpad = (ev) => {
    if (ev.origin !== location.origin || ev.source !== window.parent) return;
    const data = ev.data;
    if (!data || data.nd2wsi !== "native-trackpad" || data.version !== VIEWPORT_PROTOCOL_VERSION) return;
    const x = Number(data.clientX);
    const y = Number(data.clientY);
    const target = Number.isFinite(x) && Number.isFinite(y)
      ? document.elementFromPoint(x, y)
      : $("plate");
    if (data.gestureStart) {
      nativeGridGesture.reset();
      nativeFocusGesture.reset();
    }
    route(target, {
      deltaX: Number(data.deltaX) || 0,
      deltaY: 0,
      deltaMode: 0,
      altKey: !!data.altKey,
    }, { grid: nativeGridGesture, focus: nativeFocusGesture });
  };
  window.addEventListener("message", onNativeTrackpad);
  window.addEventListener("pagehide", () => {
    window.removeEventListener("message", onNativeTrackpad);
  }, { once: true });
}

function wirePlateKeys() {
  // arrows step z and t, space plays, digits open a site. Capture phase so
  // OpenSeadragon's own arrow panning never sees the keys; text fields, the
  // command keys, alignment and a linked compare (whose arrows nudge) keep
  // their meaning.
  window.addEventListener("keydown", (ev) => {
    if (state.quitPreparing || state.sceneSwitching) return;
    const pl = state.plate;
    if (!pl) return;
    if (typeof $ === "function" && ($("lut-dialog")?.open || $("enhance-confirm")?.open || ($("shortcuts-modal") && !$("shortcuts-modal").hidden))) {
      return;
    }
    const shortcuts = window.Nd2ShortcutRouter;
    if (shortcuts && shortcuts.isTypingEvent(ev)) return;
    if (!shortcuts && /^(INPUT|SELECT|TEXTAREA)$/.test(ev.target.tagName)) return;
    if (ev.target.closest?.("#tb-plate-view, #plate-view-menu, #scene-picker, #scene-picker-menu")) return;
    if (ev.target.closest?.("#plate-grid .site, #t-track, #z-knob")) return;
    if (ev.metaKey || ev.ctrlKey || ev.altKey) return;
    if (state.landmark.active) return;
    const compare = state.viewportRelay.compare;
    if (compare && compare.enabled && compare.frameLinked) return;
    const info = state.info.plate;
    let handled = true;
    if (ev.key === "ArrowUp" && info.Z > 1) stepPlateZ(1);
    else if (ev.key === "ArrowDown" && info.Z > 1) stepPlateZ(-1);
    else if (ev.key === "ArrowLeft" && info.T > 1) setPlateT(pl.t - 1);
    else if (ev.key === "ArrowRight" && info.T > 1) setPlateT(pl.t + 1);
    else if (ev.key === " " && info.T > 1) {
      // Native buttons activate on Space release, including the transport controls.
      if (ev.target.closest?.("button, summary, a[href], [role='button']")) return;
      if (!ev.repeat) setPlatePlaying(!pl.playing);
    }
    else if ((shortcuts ? shortcuts.letterCode(ev) === "KeyF" : ev.code === "KeyF") &&
        !ev.shiftKey && info.Z > 1) {
      if (!ev.repeat && !$("t-auto").disabled) setPlateAuto(!pl.auto);
    }
    else if (/^[1-9]$/.test(ev.key) && !ev.shiftKey) {
      const site = pl.placed[Number(ev.key) - 1];
      if (site) setPlateFocus(site.i);
      else handled = false;
    } else handled = false;
    if (handled) {
      ev.preventDefault();
      ev.stopPropagation();
    }
  }, true);
}

/* ---- keys / misc ---------------------------------------------------------- */

function wireDragForward() {
  // a Finder drag that starts over the slide lands in this iframe's
  // document; hand it to the shell, whose overlay (and the app's Python
  // drop handler) can actually open the file
  window.addEventListener("dragenter", (ev) => {
    const types = ev.dataTransfer ? Array.from(ev.dataTransfer.types || []) : [];
    if (types.includes("Files") && window.parent !== window) {
      window.parent.postMessage({ nd2wsi: "file-drag" }, location.origin);
    }
  });
  window.addEventListener("dragover", (ev) => ev.preventDefault());
  window.addEventListener("drop", (ev) => ev.preventDefault());
  document.addEventListener("dragover", (ev) => ev.preventDefault(), true);
  document.addEventListener("drop", (ev) => ev.preventDefault(), true);
}

function applyOrientationShortcut(action) {
  if (!["rotate-right", "flip-horizontal"].includes(action) || state.quitPreparing) return false;
  refreshSpatialContext();
  const relay = state.viewportRelay;
  if (relay.compare?.enabled && window.parent !== window) {
    if (!spatialPaneReady()) {
      showToast("Focus a ready site in every linked pane before changing orientation");
      return false;
    }
    // The shell owns alignment and the Active linked slide selection. Never
    // rotate this viewport behind a committed fit or independently of its pair.
    window.parent.postMessage({
      nd2wsi: "compare-orientation-shortcut", version: VIEWPORT_PROTOCOL_VERSION,
      sid: currentSlideSid(), action, ...spatialIdentity(),
    }, location.origin);
    return true;
  }
  if (!relay.commandGate.spatialContext || !spatialImageReady()) {
    showToast(state.plate?.focus === null
      ? "Open a site before rotating or flipping the image"
      : "Wait for the image to finish opening");
    return false;
  }
  if (action === "flip-horizontal") relay.displayFlipped = !relay.displayFlipped;
  else {
    // OSD displays F * R(theta): a clockwise screen turn reverses the
    // rotation increment when the viewport is already reflected.
    relay.displayRotation = normalizedRotation(relay.displayRotation +
      (relay.displayFlipped ? -90 : 90));
  }
  return applyDesiredDisplayTransform();
}

function setShortcutModalOpen(open) {
  const modal = $("shortcuts-modal");
  const trigger = $("tb-shortcuts");
  if (!modal) return false;
  const shown = Boolean(open) && !state.quitPreparing;
  modal.hidden = !shown;
  trigger?.classList?.toggle?.("active", shown);
  trigger?.setAttribute?.("aria-expanded", String(shown));
  if (shown) {
    $("shortcuts-close")?.focus?.({ preventScroll: true });
  } else {
    trigger?.focus?.({ preventScroll: true });
  }
  return shown;
}

function toggleShortcutModal() {
  const modal = $("shortcuts-modal");
  if (!modal) return false;
  return setShortcutModalOpen(modal.hidden);
}

function wireShortcutModal() {
  const modal = $("shortcuts-modal");
  const trigger = $("tb-shortcuts");
  if (!modal) return;
  const router = window.Nd2ShortcutRouter;
  if (router && typeof modal.querySelectorAll === "function") {
    for (const kbd of modal.querySelectorAll("[data-shortcut]")) {
      if (kbd.hasAttribute?.("data-redo-shortcut") && !router.isMac()) {
        kbd.textContent = "Ctrl+Shift+Z / Ctrl+Y";
      } else {
        kbd.textContent = router.formatShortcutText(kbd.textContent);
      }
    }
  }
  if (trigger) trigger.onclick = () => toggleShortcutModal();
  const closeBtn = $("shortcuts-close");
  if (closeBtn) closeBtn.onclick = () => setShortcutModalOpen(false);
  modal.addEventListener?.("click", (ev) => {
    if (ev.target === modal) setShortcutModalOpen(false);
  });
}

function togglePanelForShortcut(panel) {
  if (state.quitPreparing) return false;
  if (panel === "shortcuts") {
    return typeof toggleShortcutModal === "function" ? toggleShortcutModal() : false;
  }
  if (panel === "info") {
    const inspector = state.windows?.info;
    if (!inspector) return false;
    if (inspector.isHidden()) inspector.open();
    else inspector.close(false);
    return true;
  }
  const buttons = { channels: "tb-channels", region: "tb-region", annot: "tb-annot" };
  const button = Object.hasOwn(buttons, panel) ? $(buttons[panel]) : null;
  if (!button || button.disabled) return false;
  button.click();
  return true;
}

function wireKeys() {
  window.addEventListener("keydown", (ev) => {
    const shortcuts = window.Nd2ShortcutRouter;
    if (ev.defaultPrevented) return;
    const lutDialog = typeof $ === "function" ? $("lut-dialog") : null;
    if (lutDialog?.open || (typeof $ === "function" && $("enhance-confirm")?.open)) return;
    const shortcutModal = typeof $ === "function" ? $("shortcuts-modal") : null;
    if (shortcutModal && !shortcutModal.hidden) {
      if (ev.key === "Escape" || shortcuts?.isShortcutHelpEvent?.(ev)) {
        ev.preventDefault();
        ev.stopImmediatePropagation?.();
        ev.stopPropagation?.();
        if (typeof setShortcutModalOpen === "function") setShortcutModalOpen(false);
        else shortcutModal.hidden = true;
        return;
      }
      if (ev.key === "Tab") {
        ev.preventDefault();
        ev.stopPropagation?.();
        $("shortcuts-close")?.focus?.({ preventScroll: true });
        return;
      }
      if ((ev.key === "Enter" || ev.key === " ") &&
          ev.target?.closest?.("#shortcuts-modal button, #shortcuts-modal a")) {
        ev.stopPropagation?.();
        return;
      }
      if (["ArrowUp", "ArrowDown", "PageUp", "PageDown", "Home", "End"].includes(ev.key)) {
        ev.stopPropagation?.();
        return;
      }
      if (!shortcuts?.isNewWindowShortcut?.(ev)) {
        ev.preventDefault();
        ev.stopPropagation?.();
        return;
      }
    }
    if (shortcuts && !shortcuts.isMac() && shortcuts.isNewWindowShortcut(ev) &&
        window.parent !== window && window.parent.pywebview?.api?.new_window) {
      const role = shortcuts.newWindowRoleForEvent(ev);
      ev.preventDefault(); ev.stopPropagation();
      if (role) window.parent.postMessage({ nd2wsi: "new-window-shortcut",
        version: VIEWPORT_PROTOCOL_VERSION, sid: currentSlideSid(), role,
        ...spatialIdentity() }, location.origin);
      return;
    }
    if (shortcuts && shortcuts.isTypingEvent(ev)) return;
    if (!shortcuts && /^(INPUT|SELECT|TEXTAREA)$/.test(ev.target.tagName)) return;
    if (ev.target.closest?.("#tb-plate-view, #plate-view-menu, #scene-picker, #scene-picker-menu")) return;
    if (shortcuts?.isShortcutHelpEvent?.(ev)) {
      ev.preventDefault();
      ev.stopPropagation();
      if (typeof toggleShortcutModal === "function") toggleShortcutModal();
      return;
    }
    if (ev.shiftKey && !ev.altKey && !ev.metaKey && !ev.ctrlKey && shortcuts?.letterCode(ev) === "KeyB") {
      ev.preventDefault();
      ev.stopPropagation();
      if (!ev.repeat) $("bookmark-open").click();
      return;
    }
    if (shortcuts?.isHistoryShortcut?.(ev)) {
      const action = shortcuts.historyActionForEvent(ev);
      ev.preventDefault();
      ev.stopPropagation();
      if (action === "undo" && typeof undoAnnotationHistory === "function") undoAnnotationHistory();
      else if (action === "redo" && typeof redoAnnotationHistory === "function") redoAnnotationHistory();
      return;
    }
    const command = ev.metaKey || ev.ctrlKey;
    const letterCode = shortcuts ? shortcuts.letterCode(ev) : ev.code;
    if (shortcuts?.isAstromapShortcut(ev)) {
      ev.preventDefault();
      ev.stopPropagation();
      if (!ev.repeat) requestAstromap();
      return;
    }
    if (shortcuts?.isOrientationShortcut(ev)) {
      const action = shortcuts.orientationForEvent(ev);
      ev.preventDefault(); // reserve Reload/Find, including held-key repeats
      ev.stopPropagation();
      if (action) applyOrientationShortcut(action);
      return;
    }
    if (command && !ev.shiftKey && ev.code === "Backslash") {
      if (window.parent !== window && !ev.repeat) {
        ev.preventDefault();
        window.parent.postMessage(
          { nd2wsi: "compare-toggle", version: VIEWPORT_PROTOCOL_VERSION },
          location.origin
        );
      }
      return;
    }
    if (command && ev.shiftKey && letterCode === "KeyE") {
      ev.preventDefault();
      $("ann-geojson").click();
      return;
    }
    const tabIndex = shortcuts ? shortcuts.tabIndexForEvent(ev) : null;
    if (tabIndex !== null) {
      // ⌘1 to ⌘9 pick a tab; the shell owns the tabs
      if (window.parent !== window && tabIndex < state.tabCount) {
        ev.preventDefault();
        window.parent.postMessage(
          { nd2wsi: "tab-select", version: VIEWPORT_PROTOCOL_VERSION, index: tabIndex },
          location.origin
        );
      }
      return;
    }
    const panel = shortcuts ? shortcuts.panelForEvent(ev) : null;
    if (command) {
      if (shortcuts?.isPanelShortcut(ev)) {
        ev.preventDefault();
        ev.stopPropagation();
        if (panel) togglePanelForShortcut(panel);
      }
      return; // preserve native copy/select-all when the router yields ownership
    }
    // Own these letters before the target OSD canvas sees them. In particular
    // OSD's R rotates, A pans and F flips before a bubble listener can react.
    // Plain C/E/A toggle panels before OSD can use A to pan. R remains
    // reserved so it cannot unexpectedly rotate the image.
    // Repeats/Shift variants stay reserved but do not repeatedly toggle tools.
    const ownedLetter = !ev.altKey &&
      ["KeyC", "KeyR", "KeyA", "KeyE", "KeyV", "KeyM", "KeyP", "KeyB", "KeyI", "KeyF"].includes(letterCode);
    if (ownedLetter) {
      ev.preventDefault();
      ev.stopPropagation();
      if (ev.repeat || ev.shiftKey) return;
      if (panel) {
        togglePanelForShortcut(panel);
      } else if (letterCode === "KeyV") { if (state.roi) setTool("move"); }
      else if (letterCode === "KeyM") setTool("measure");
      else if (letterCode === "KeyP") setTool("pin");
      else if (letterCode === "KeyB") setTool("box");
      else if (letterCode === "KeyI") togglePixelInspector();
      // Plain F is reserved for plate autofocus, handled by wirePlateKeys in
      // an earlier capture listener. It must never fall through to OSD flip.
      return;
    }
    const plain = !ev.altKey && !ev.shiftKey && !ev.repeat;
    if (plain && letterCode === "KeyL" && window.parent !== window) {
      if (!ev.repeat) {
        ev.preventDefault();
        ev.stopPropagation();
        if (!spatialPaneReady()) return;
        window.parent.postMessage(
          { nd2wsi: "compare-link-toggle", version: VIEWPORT_PROTOCOL_VERSION,
            sid: currentSlideSid(), ...spatialIdentity() },
          location.origin
        );
      }
    }
    else if (ev.key === "Escape") {
      if (!$("ann-editor").hidden) closeEditor(false);
      else if (state.tool) setTool(state.tool); // toggles off
      else if (state.plate && state.plate.focus !== null) setPlateFocus(null);
    } else if (plain && ["Digit0", "Numpad0"].includes(ev.code)) {
      ev.preventDefault();
      ev.stopPropagation();
      state.viewer.viewport.goHome();
    }
  }, true);
}

function elementPoint(ev, el) {
  const r = el.getBoundingClientRect();
  return { x: ev.clientX - r.left, y: ev.clientY - r.top };
}
function fmtUm(um) {
  if (um >= 10000) return (um / 1000).toFixed(2) + " mm";
  if (um >= 100) return Math.round(um) + " µm";
  return um.toFixed(1) + " µm";
}
function fmtBytes(n) {
  const u = ["B", "KB", "MB", "GB", "TB"];
  let i = 0;
  while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
  return n.toFixed(n >= 10 || i === 0 ? 0 : 1) + " " + u[i];
}
function dtypeBytes(dt) {
  const m = /(\d+)$/.exec(dt);
  return m ? Math.max(1, parseInt(m[1], 10) / 8) : 1;
}

let toastTimer = null;
function showToast(msg) {
  const t = $("toast");
  t.textContent = msg;
  t.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => t.classList.remove("show"), 3600);
}
function showActionToast(msg, actionLabel, onAction) {
  const t = $("toast");
  if (!t || typeof t.replaceChildren !== "function") {
    showToast(msg);
    return;
  }
  const text = document.createElement("span");
  text.textContent = msg;
  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = "toast-action";
  btn.textContent = actionLabel;
  btn.onclick = (ev) => {
    ev?.stopPropagation?.();
    t.classList.remove("show");
    clearTimeout(toastTimer);
    onAction?.();
  };
  t.replaceChildren(text, btn);
  t.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => t.classList.remove("show"), 5200);
}
function debounceToast(msg) {
  let last = 0;
  return () => {
    const now = Date.now();
    if (now - last > 5000) { last = now; showToast(msg); }
  };
}
