"""Digital zoom parity across macOS Retina and Windows displays."""

import json
from pathlib import Path

import pytest
from node_host import run_node

STATIC = Path(__file__).resolve().parents[1] / "nd2wsi/static"

BUILD_VIEWER_SCRIPT = r"""
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const root = process.argv[1];
const config = JSON.parse(process.argv[2]);
const app = fs.readFileSync(path.join(root, "app.js"), "utf8").replace(/\r\n/g, "\n");
const vendor = fs.readFileSync(
  path.join(root, "vendor/openseadragon/openseadragon.min.js"),
  "utf8"
);

function production(name) {
  const start = app.indexOf("function " + name + "(");
  if (start < 0) throw new Error("Missing production function: " + name);
  return app.slice(start, app.indexOf("\n}", start) + 2);
}

let osdConfig = null;
const viewerStub = {
  world: {
    getItemAt: () => null,
    addHandler() {},
    removeHandler() {},
  },
  viewport: {
    zoomBy() { return this; },
    applyConstraints() {},
    goHome() {},
  },
  addHandler() {},
  addOnceHandler() {},
};
const nodes = new Map();
const $ = (id) => {
  if (!nodes.has(id)) {
    nodes.set(id, {
      onclick: null,
      style: {},
      addEventListener() {},
      removeEventListener() {},
    });
  }
  return nodes.get(id);
};
const state = {
  info: {
    kind: config.kind,
    width: config.width,
    height: config.height,
    tileSize: 256,
    levels: [
      { path: "0", width: config.width, height: config.height, downsample: 1 },
      { path: "1", width: Math.ceil(config.width / 2), height: Math.ceil(config.height / 2), downsample: 2 },
    ],
  },
  viewer: null,
  plate: config.kind === "plate" ? { focus: 0 } : null,
  viewportRelay: {},
  tileRefreshGate: null,
  navRefreshPending: false,
};
const win = {
  devicePixelRatio: config.dpr,
  Nd2ViewerGeometry: {
    createTileRefreshGate() {
      return { init() {}, onFullyLoadedChange() {}, onTileLoaded() {}, onTileDrawn() {}, onTileLoadFailed() {} };
    },
  },
  addEventListener() {},
};
const ctx = vm.createContext({
  state,
  window: win,
  $,
  setTimeout,
  clearTimeout,
  OpenSeadragon: (cfg) => {
    osdConfig = cfg;
    return viewerStub;
  },
  makeTileSource: () => ({}),
  tileQuery: () => "",
  flushNavigatorTiles() {},
  debounceToast: () => () => {},
  renderAnnotations() {},
  updateAlignmentDrag() {},
  finishAlignmentDrag() {},
  beginAlignmentDrag() {},
  elementPoint() {},
  viewerElementToImagePoint() {},
  updateCursor() {},
  updateScalebar() {},
  moveRoiOverlay() {},
  refreshAnnotationsForViewport() {},
  scheduleViewportState() {},
  updateReadout() {},
  restoreRoiOverlay() {},
  postViewportState() {},
  refreshAstromapPanel() {},
  applyDesiredDisplayTransform() {},
});
vm.runInContext(production("buildViewer"), ctx);
ctx.buildViewer();

// Verify the configured maxZoomPixelRatio against the bundled OpenSeadragon Viewport.
let clock = 1000;
const osd = {
  console,
  now: () => clock,
  positiveModulo: (x, y) => ((x % y) + y) % y,
  extend(...args) {
    if (typeof args[0] === "boolean") args.shift();
    return Object.assign(...args);
  },
  DEFAULT_SETTINGS: {
    springStiffness: 6.5,
    animationTime: 1.2,
    minZoomImageRatio: 0.9,
    maxZoomPixelRatio: 1.1,
    visibilityRatio: 0.5,
    wrapHorizontal: false,
    wrapVertical: false,
    defaultZoomLevel: 0,
    minZoomLevel: null,
    maxZoomLevel: null,
    homeFillsViewer: false,
    degrees: 0,
    flipped: false,
    silenceMultiImageWarnings: true,
    constrainDuringPan: false,
  },
};
const osdCtx = vm.createContext({ OpenSeadragon: osd });
for (const name of ["Point", "Rect", "Spring", "Viewport"]) {
  const marker = vendor.indexOf("." + name + "=function(");
  const start = vendor.lastIndexOf("!function(", marker);
  const end = vendor.indexOf("}(OpenSeadragon);", marker);
  if (marker < 0 || start < 0 || end < 0) {
    throw new Error("Bundled OSD component changed: " + name);
  }
  vm.runInContext(vendor.slice(start, end + "}(OpenSeadragon);".length), osdCtx);
}

const viewport = new osd.Viewport({
  containerSize: new osd.Point(1200, 800),
  contentSize: new osd.Point(config.width, config.height),
  springStiffness: osdConfig.springStiffness,
  animationTime: osdConfig.animationTime,
  minZoomImageRatio: osdConfig.minZoomImageRatio,
  maxZoomPixelRatio: osdConfig.maxZoomPixelRatio,
  margins: { left: 0, right: 0, top: 0, bottom: 0 },
});
viewport.resetContentSize(new osd.Point(config.width, config.height));
viewport.goHome(true);

const maxImageZoom = viewport.viewportToImageZoom(viewport.getMaxZoom());
const achieved = {};
for (const target of [1.5, 3, 4, 6, 8, 16]) {
  viewport.zoomTo(viewport.imageToViewportZoom(target), null, true);
  viewport.applyConstraints(true);
  achieved[String(target)] = viewport.viewportToImageZoom(viewport.getZoom(true));
}

process.stdout.write(JSON.stringify({
  maxZoomPixelRatio: osdConfig.maxZoomPixelRatio,
  maxImageZoom,
  achieved,
}));
"""


READOUT_SCRIPT = r"""
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const root = process.argv[1];
const config = JSON.parse(process.argv[2]);
const app = fs.readFileSync(path.join(root, "app.js"), "utf8").replace(/\r\n/g, "\n");

function makeEl() {
  return {
    textContent: "",
    style: {},
    classList: {
      values: new Set(),
      toggle(name, on) {
        if (on) this.values.add(name);
        else this.values.delete(name);
      },
    },
  };
}

const nodes = Object.fromEntries(
  ["zoom-val", "lamp-0", "lamp-1", "scalebar", "scalebar-label"].map((id) => [id, makeEl()])
);
const state = {
  info: {
    kind: "slide",
    width: 40000,
    height: 30000,
    pixelSizeUm: config.pixelSizeUm,
    levels: [
      { path: "0", downsample: 1 },
      { path: "1", downsample: 2 },
    ],
  },
  plate: null,
  viewer: {
    viewport: {
      getZoom: () => config.imageZoom,
      viewportToImageZoom: (z) => z,
      getContainerSize: () => ({ x: 1200, y: 800 }),
    },
  },
};
const ctx = vm.createContext({
  state,
  window: { devicePixelRatio: config.dpr },
  $: (id) => nodes[id],
  pixelSize: () => state.info.pixelSizeUm,
  viewerElementToImagePoint: (p) => ({ x: p.x / config.imageZoom, y: p.y / config.imageZoom }),
});
const readoutStart = app.indexOf("function currentImageZoom(");
const readoutEnd = app.indexOf("function updateCursor(", readoutStart);
vm.runInContext(app.slice(readoutStart, readoutEnd), ctx);

const scaleStart = app.indexOf("function screenHorizontalUmPerCssPixel(");
const scaleEnd = app.indexOf("/* ---- tools: ROI select", scaleStart);
vm.runInContext(app.slice(scaleStart, scaleEnd), ctx);

ctx.updateReadout();
process.stdout.write(JSON.stringify({
  zoomLabel: nodes["zoom-val"].textContent,
  activeL0: nodes["lamp-0"].classList.values.has("active"),
  activeL1: nodes["lamp-1"].classList.values.has("active"),
  scaleDisplay: nodes.scalebar.style.display,
  scaleWidth: nodes.scalebar.style.width,
  scaleLabel: nodes["scalebar-label"].textContent,
}));
"""


@pytest.mark.parametrize("kind,expected_max", [("slide", 4.0), ("plate", 8.0)])
@pytest.mark.parametrize("dpr", [1, 1.25, 1.5, 2, 3])
def test_build_viewer_allows_dpr_independent_moderate_digital_zoom(kind, expected_max, dpr):
    result = run_node(
        BUILD_VIEWER_SCRIPT,
        STATIC,
        json.dumps({"kind": kind, "dpr": dpr, "width": 40000, "height": 30000}),
        check=True,
        timeout=15,
    )
    out = json.loads(result.stdout)
    assert out["maxZoomPixelRatio"] == expected_max
    assert out["maxImageZoom"] == pytest.approx(expected_max)
    assert out["achieved"]["1.5"] == pytest.approx(1.5)
    assert out["achieved"]["3"] == pytest.approx(3.0)
    assert out["achieved"]["4"] == pytest.approx(4.0)
    assert out["achieved"]["6"] == pytest.approx(min(6.0, expected_max))
    assert out["achieved"]["8"] == pytest.approx(min(8.0, expected_max))
    assert out["achieved"]["16"] == pytest.approx(expected_max)


@pytest.mark.parametrize(
    "dpr,image_zoom,pixel_size_um,expected_zoom,expected_unit",
    [
        (1, 4, [0.16, 0.16], "400 %", "µm"),
        (2, 4, [0.16, 0.16], "800 %", "µm"),
        (2, 4, [0.003, 0.003], "800 %", "nm"),
    ],
)
def test_readout_and_scalebar_work_at_max_slide_digital_zoom(
    dpr, image_zoom, pixel_size_um, expected_zoom, expected_unit
):
    result = run_node(
        READOUT_SCRIPT,
        STATIC,
        json.dumps({"dpr": dpr, "imageZoom": image_zoom, "pixelSizeUm": pixel_size_um}),
        check=True,
        timeout=15,
    )
    out = json.loads(result.stdout)
    assert out["zoomLabel"] == expected_zoom
    assert out["activeL0"] is True
    assert out["activeL1"] is False
    assert out["scaleDisplay"] == ""
    assert out["scaleLabel"].endswith(" " + expected_unit)
    assert float(out["scaleWidth"].removesuffix("px")) > 0
