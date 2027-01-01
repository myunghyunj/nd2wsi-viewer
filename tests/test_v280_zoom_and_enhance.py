"""Tests for v2.8.0: Zoom Max ceiling popover/settings, Level-0 4:4:4 chroma, and display-only Enhance 2x."""

from __future__ import annotations

import io
import json
import urllib.error
import urllib.request
from pathlib import Path

import numpy as np
import pytest
from node_host import run_node
from PIL import Image

from nd2wsi import render, server, ui_settings

STATIC = Path(__file__).resolve().parents[1] / "nd2wsi/static"


def _jpeg_sof0_sampling_factors(jpeg_bytes: bytes) -> list[tuple[int, int]]:
    """Parse SOF0/SOF2 marker from JPEG bytes and return [(h_samp, v_samp), ...] per component."""
    assert jpeg_bytes[:2] == b"\xff\xd8", "not a JPEG"
    i = 2
    n = len(jpeg_bytes)
    while i + 4 <= n:
        if jpeg_bytes[i] != 0xFF:
            i += 1
            continue
        while i < n and jpeg_bytes[i] == 0xFF:
            i += 1
        if i >= n:
            break
        marker = jpeg_bytes[i]
        i += 1
        if marker in (0xD8, 0xD9) or (0xD0 <= marker <= 0xD7):
            continue
        seg_len = (jpeg_bytes[i] << 8) | jpeg_bytes[i + 1]
        seg = jpeg_bytes[i + 2 : i + seg_len]
        if marker in (0xC0, 0xC1, 0xC2):
            num_comp = seg[5]
            factors = []
            for c in range(num_comp):
                hv = seg[6 + c * 3 + 1]
                factors.append((hv >> 4, hv & 0x0F))
            return factors
        i += seg_len
    raise AssertionError("No SOF marker found in JPEG")


def _synthetic_fluorescence_store():
    """Return a 2-level synthetic 3-channel (CY3, FITC, BF) uint16 store."""
    h, w = 128, 128
    lv0 = np.zeros((3, h, w), dtype=np.uint16)
    # Background shot noise around 200 on CY3 (below window start=200 + 3% of span)
    rng = np.random.default_rng(42)
    lv0[0] = rng.integers(195, 212, size=(h, w), dtype=np.uint16)
    lv0[1] = rng.integers(195, 212, size=(h, w), dtype=np.uint16)
    # Brightfield background around 10,000
    lv0[2] = np.full((h, w), 10000, dtype=np.uint16)

    # Sharp sub-cellular structure crossing the x=64 tile seam!
    yy, xx = np.ogrid[:h, :w]
    spot1 = np.exp(-((xx - 62) ** 2 + (yy - 64) ** 2) / (2 * 2.2**2))
    spot2 = np.exp(-((xx - 67) ** 2 + (yy - 64) ** 2) / (2 * 2.2**2))
    lv0[0] = np.clip(lv0[0].astype(np.float32) + 1800.0 * spot1, 0, 65535).astype(np.uint16)
    lv0[1] = np.clip(lv0[1].astype(np.float32) + 2200.0 * spot2, 0, 65535).astype(np.uint16)

    lv1 = lv0[:, ::2, ::2].copy()
    root = {"0": lv0, "1": lv1}
    attrs = {
        "nd2wsi": {
            "rgb": False,
            "source": "synth_exm.nd2",
            "dtype": "uint16",
            "tile": 64,
            "pixel_size_um": [0.66, 0.66],
            "calibration": {"status": "calibrated", "source": "nd2-voxel-size"},
            "levels": [
                {"path": "0", "width": w, "height": h, "downsample": 1},
                {"path": "1", "width": w // 2, "height": h // 2, "downsample": 2},
            ],
            "generation": "gen-v280",
        },
        "omero": {
            "channels": [
                {"label": "CY3", "color": "FF0000", "active": True, "window": {"start": 200.0, "end": 2000.0, "min": 0.0, "max": 65535.0}},
                {"label": "FITC", "color": "00FF00", "active": True, "window": {"start": 200.0, "end": 2400.0, "min": 0.0, "max": 65535.0}},
                {"label": "BF", "color": "FFFFFF", "active": True, "window": {"start": 4000.0, "end": 40000.0, "min": 0.0, "max": 65535.0}},
            ]
        },
    }
    return root, attrs


def test_ui_settings_zoom_max_validation_persistence_and_agent_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(ui_settings, "ui_settings_root", lambda: tmp_path)

    # Valid presets & rounded numbers in [100, 800]
    saved = ui_settings.save_ui_settings({"panels": {"zoom": {"maxZoomPct": 600}}})
    assert saved["panels"]["zoom"]["maxZoomPct"] == 600
    assert ui_settings.load_ui_settings()["panels"]["zoom"]["maxZoomPct"] == 600

    saved_float = ui_settings.save_ui_settings({"panels": {"zoom": {"maxZoomPct": 449.6}}})
    assert saved_float["panels"]["zoom"]["maxZoomPct"] == 450

    # Invalid maxZoomPct values rejected without corrupting existing file
    for bad in (99, 801, 0, -200, True, False, "600", float("nan"), float("inf")):
        with pytest.raises(ValueError):
            ui_settings.save_ui_settings({"panels": {"zoom": {"maxZoomPct": bad}}})
    assert ui_settings.load_ui_settings()["panels"]["zoom"]["maxZoomPct"] == 450

    # Agent window cannot overwrite user's saved maxZoomPct
    agent_res = ui_settings.save_ui_settings(
        {"panels": {"zoom": {"maxZoomPct": 800}}}, window_role="agent"
    )
    assert agent_res["panels"]["zoom"]["maxZoomPct"] == 800
    assert ui_settings.load_ui_settings()["panels"]["zoom"]["maxZoomPct"] == 450

    # Corrupt on-disk zoom entry drops only the corrupt zoom panel while keeping valid panels
    ui_settings.save_ui_settings({"panels": {"channels": {"collapsed": True}}})
    raw = json.loads(ui_settings.ui_settings_path().read_text(encoding="utf-8"))
    raw["panels"]["zoom"]["maxZoomPct"] = 9999
    ui_settings.ui_settings_path().write_text(json.dumps(raw), encoding="utf-8")
    reloaded = ui_settings.load_ui_settings()
    assert "zoom" not in reloaded["panels"]
    assert reloaded["panels"]["channels"] == {"collapsed": True}


def test_finest_level_uses_444_chroma_and_enhance_2x_upscales_seamlessly():
    root, attrs = _synthetic_fluorescence_store()

    # Finest level (Level 0) defaults to 4:4:4 full chroma [(1,1), (1,1), (1,1)] at 1x size (64x64)
    tile_l0 = render.render_tile(root, attrs, 0, 0, 0, [0, 1, 2], fmt="jpg")
    assert _jpeg_sof0_sampling_factors(tile_l0) == [(1, 1), (1, 1), (1, 1)]
    im_l0 = Image.open(io.BytesIO(tile_l0))
    assert im_l0.size == (64, 64)

    # Coarser overview level (Level 1) keeps compact 4:2:0 subsampling [(2,2), (1,1), (1,1)]
    tile_l1 = render.render_tile(root, attrs, 1, 0, 0, [0, 1, 2], fmt="jpg")
    assert _jpeg_sof0_sampling_factors(tile_l1) == [(2, 2), (1, 1), (1, 1)]
    # Even if enhance="2x" is passed on an overview level, overview stays 1x compact
    tile_l1_enh = render.render_tile(root, attrs, 1, 0, 0, [0, 1, 2], fmt="jpg", enhance="2x")
    assert Image.open(io.BytesIO(tile_l1_enh)).size == (64, 64)

    # Level 0 with enhance="2x" outputs 128x128 (2x) 4:4:4 full chroma without background noise blowup
    tile_l0_enh_left = render.render_tile(root, attrs, 0, 0, 0, [0, 1, 2], fmt="jpg", enhance="2x")
    tile_l0_enh_right = render.render_tile(root, attrs, 0, 1, 0, [0, 1, 2], fmt="jpg", enhance="2x")
    assert _jpeg_sof0_sampling_factors(tile_l0_enh_left) == [(1, 1), (1, 1), (1, 1)]
    arr_left = np.asarray(Image.open(io.BytesIO(tile_l0_enh_left)))
    arr_right = np.asarray(Image.open(io.BytesIO(tile_l0_enh_right)))
    assert arr_left.shape == (128, 128, 3)
    assert arr_right.shape == (128, 128, 3)

    # Dark background corner (top-left 24x24) stays clean low-variance BF gray without noise spikes
    bg_patch = arr_left[:24, :24].astype(np.float32)
    assert float(bg_patch.std()) < 4.0

    # Halo stitching across the x=64 tile boundary keeps adjacent columns continuous (no dark seam jump)
    seam_diff = np.abs(arr_left[:, -1].astype(np.float32) - arr_right[:, 0].astype(np.float32)).mean()
    assert seam_diff < 18.0


def test_http_tile_enhance_parameter_isolated_from_raw_pixel_and_roi_exports(tmp_path: Path):
    import zarr

    root_data, attrs = _synthetic_fluorescence_store()
    store_dir = tmp_path / "synth.ome.zarr"
    grp = zarr.open_group(str(store_dir), mode="w", zarr_format=2)
    for lv_name in ("0", "1"):
        arr = grp.create_array(
            lv_name, shape=root_data[lv_name].shape, chunks=(1, 64, 64), dtype=np.uint16
        )
        arr[:] = root_data[lv_name]
    grp.attrs["multiscales"] = [{"datasets": [{"path": "0"}, {"path": "1"}]}]
    grp.attrs["nd2wsi"] = attrs["nd2wsi"]
    grp.attrs["omero"] = attrs["omero"]

    httpd = server.create_server([store_dir], host="127.0.0.1", port=0)
    base = server.server_url(httpd, "127.0.0.1")
    import threading

    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    try:
        slides = json.loads(urllib.request.urlopen(base + "api/slides", timeout=5).read())["slides"]
        sid = slides[0]["sid"]
        sbase = f"{base}s/{sid}/"

        # Standard Level-0 tile vs Enhance 2x Level-0 tile
        b_std = urllib.request.urlopen(sbase + "api/tile/0/0/0.jpg?c=0,1,2", timeout=5).read()
        b_enh = urllib.request.urlopen(sbase + "api/tile/0/0/0.jpg?c=0,1,2&enhance=2x", timeout=5).read()
        assert Image.open(io.BytesIO(b_std)).size == (64, 64)
        assert Image.open(io.BytesIO(b_enh)).size == (128, 128)

        # Invalid enhance mode returns HTTP 400
        with pytest.raises(urllib.error.HTTPError) as exc_info:
            urllib.request.urlopen(sbase + "api/tile/0/0/0.jpg?enhance=4x", timeout=5)
        assert exc_info.value.code == 400

        # Raw pixel probe and native ROI export remain 100% raw & unaffected
        px = json.loads(urllib.request.urlopen(sbase + "api/pixel?x=62&y=64", timeout=5).read())
        assert px["values"][0]["value"] == int(root_data["0"][0, 64, 62])
        roi_png = urllib.request.urlopen(
            sbase + "api/roi?level=0&x=0&y=0&w=64&h=64&format=png&c=0,1,2", timeout=5
        ).read()
        assert Image.open(io.BytesIO(roi_png)).size == (64, 64)
    finally:
        httpd.shutdown()
        httpd.server_close()


FRONTEND_V280_SCRIPT = r"""
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const root = process.argv[1];
const app = fs.readFileSync(path.join(root, "app.js"), "utf8").replace(/\r\n/g, "\n");
const html = fs.readFileSync(path.join(root, "index.html"), "utf8");

assert.ok(html.includes('id="zoom-enhance"'), "missing #zoom-enhance in index.html");
assert.ok(html.includes('id="zoom-cell"'), "missing #zoom-cell in index.html");
assert.ok(html.includes('id="zoom-max-popover"'), "missing #zoom-max-popover in index.html");

function sliceBetween(startMarker, endMarker) {
  const s = app.indexOf(startMarker);
  const e = app.indexOf(endMarker, s);
  if (s < 0 || e < 0) throw new Error("Could not slice " + startMarker);
  return app.slice(s, e);
}

function makeEl(id, extra = {}) {
  const attrs = new Map();
  const listeners = new Map();
  return {
    id,
    hidden: extra.hidden ?? false,
    value: extra.value ?? "",
    title: "",
    textContent: "",
    style: {},
    onclick: null,
    onsubmit: null,
    classList: {
      set: new Set(),
      toggle(cls, on) {
        if (on) this.set.add(cls);
        else this.set.delete(cls);
      },
      contains(cls) { return this.set.has(cls); },
    },
    setAttribute(k, v) { attrs.set(k, String(v)); },
    getAttribute(k) { return attrs.has(k) ? attrs.get(k) : (extra.attrs?.[k] ?? null); },
    removeAttribute(k) { attrs.delete(k); },
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(fn);
    },
    dispatch(type, ev = {}) {
      for (const fn of listeners.get(type) || []) fn(ev);
    },
    contains(target) { return target === this; },
    focus() {},
    select() {},
    getBoundingClientRect: () => ({ left: 12, top: 720, width: 82, height: 22 }),
    ...extra,
  };
}

const presets = [400, 600, 800].map((v) => makeEl("preset-" + v, { attrs: { "data-max-zoom": String(v) } }));
const nodes = new Map([
  ["zoom-in", makeEl("zoom-in")],
  ["zoom-out", makeEl("zoom-out")],
  ["zoom-fit", makeEl("zoom-fit")],
  ["zoom-enhance", makeEl("zoom-enhance")],
  ["zoom-cell", makeEl("zoom-cell")],
  ["zoom-max-input", makeEl("zoom-max-input")],
  ["zoom-max-form", makeEl("zoom-max-form")],
  ["zoom-max-error", makeEl("zoom-max-error", { hidden: true })],
  ["stage", makeEl("stage")],
  ["boot", makeEl("boot")],
  ["zoom-max-popover", makeEl("zoom-max-popover", {
    hidden: true,
    offsetWidth: 228,
    querySelectorAll(sel) { return sel === ".zoom-max-preset" ? presets : []; },
  })],
]);
const $ = (id) => {
  if (!nodes.has(id)) nodes.set(id, makeEl(id));
  return nodes.get(id);
};

let osdConfig = null;
let constraintsApplied = 0;
let refreshCalls = 0;
const postedSettings = [];
const storage = new Map();
const toasts = [];

const viewerStub = {
  world: { getItemAt: () => null, addHandler() {}, removeHandler() {} },
  viewport: {
    maxZoomPixelRatio: 4,
    defaultOptions: { maxZoomPixelRatio: 4 },
    zoomBy() { return this; },
    applyConstraints() { constraintsApplied += 1; },
    goHome() {},
  },
  addHandler() {},
  addOnceHandler() {},
};

const state = {
  info: {
    kind: "slide",
    width: 20351,
    height: 27842,
    tileSize: 512,
    generation: "g1",
    levels: [{ path: "0", width: 20351, height: 27842, downsample: 1 }],
  },
  viewer: null,
  plate: null,
  viewportRelay: {},
  tileRefreshGate: null,
  navRefreshPending: false,
  enhance2x: false,
  maxZoomPct: null,
};

const winListeners = new Map();
const docListeners = new Map();
const win = {
  devicePixelRatio: 2, // Retina macOS display
  innerWidth: 1440,
  innerHeight: 900,
  Nd2ViewerGeometry: null,
  addEventListener(type, fn) {
    if (!winListeners.has(type)) winListeners.set(type, []);
    winListeners.get(type).push(fn);
  },
};
const doc = {
  activeElement: null,
  getElementById: (id) => nodes.get(id) || null,
  addEventListener(type, fn) {
    if (!docListeners.has(type)) docListeners.set(type, []);
    docListeners.get(type).push(fn);
  },
};

const ctx = vm.createContext({
  state,
  window: win,
  document: doc,
  localStorage: {
    getItem: (k) => (storage.has(k) ? storage.get(k) : null),
    setItem: (k, v) => storage.set(k, String(v)),
  },
  URLSearchParams,
  $,
  setTimeout,
  clearTimeout,
  fetch: (url, opts) => {
    if (opts && opts.method === "POST") {
      postedSettings.push({ url, body: JSON.parse(opts.body) });
      return Promise.resolve({ ok: true, json: () => Promise.resolve({}) });
    }
    return Promise.resolve({ ok: true, json: () => Promise.resolve({ panels: {} }) });
  },
  uiSettingsEndpoint: () => "/api/ui-settings",
  OpenSeadragon: (cfg) => {
    osdConfig = cfg;
    viewerStub.viewport.maxZoomPixelRatio = cfg.maxZoomPixelRatio;
    return viewerStub;
  },
  displayParams: (q = new URLSearchParams()) => { q.set("c", "0,1,2"); return q; },
  backingFrameParams: () => null,
  appendFrameParams: (q) => q,
  makeTileSource: () => ({}),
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
  refreshTiles: () => { refreshCalls += 1; },
  showToast: (m) => toasts.push(m),
});

vm.runInContext(sliceBetween("function renderParams(", "function activeFrameParams("), ctx);
vm.runInContext(sliceBetween("function tileQuery(", "function makeTileSource("), ctx);
vm.runInContext(sliceBetween("function buildViewer(", "function reopenPreservingView("), ctx);

ctx.hydrateMaxZoomSetting();
ctx.buildViewer();
ctx.wireZoomMaxPopover();

// 1. Default state: enhance2x off, Retina dpr=2 maxZoomPixelRatio = 4 (800 % displayed)
assert.equal(osdConfig.maxZoomPixelRatio, 4);
assert.equal(ctx.tileQuery(), "?c=0%2C1%2C2&g=g1");

// 2. Toggle #zoom-enhance diamond ON -> tileQuery gets enhance=2x, renderParams stays pure!
$("zoom-enhance").onclick();
assert.equal(state.enhance2x, true);
assert.equal($("zoom-enhance").getAttribute("aria-pressed"), "true");
assert.equal($("zoom-enhance").classList.contains("active"), true);
assert.equal(refreshCalls, 1);
assert.ok(ctx.tileQuery().includes("enhance=2x"));
assert.ok(!ctx.renderParams(new URLSearchParams()).has("enhance"));

// Toggle OFF -> enhance removed
$("zoom-enhance").onclick();
assert.equal(state.enhance2x, false);
assert.ok(!ctx.tileQuery().includes("enhance"));

// 3. Open Zoom Max popover, click 600 % preset on Retina (dpr=2) -> ratio becomes 3.0!
$("zoom-cell").onclick({});
assert.equal($("zoom-max-popover").hidden, false);
presets[1].dispatch("click", {}); // 600 %
assert.equal(state.maxZoomPct, 600);
assert.equal(viewerStub.viewport.maxZoomPixelRatio, 3.0);
assert.equal($("zoom-max-popover").hidden, true);
assert.equal(storage.get("nd2wsi.maxZoomPct"), "600");
assert.deepEqual(postedSettings.at(-1).body, { panels: { zoom: { maxZoomPct: 600 } } });
assert.equal($("zoom-cell").getAttribute("data-custom-max"), "true");

// 4. Custom form rejects >800 % and accepts 500 %
$("zoom-cell").onclick({});
$("zoom-max-input").value = "950";
$("zoom-max-form").onsubmit({ preventDefault() {} });
assert.equal($("zoom-max-error").hidden, false);
assert.equal(state.maxZoomPct, 600);

$("zoom-max-input").value = "500";
$("zoom-max-form").onsubmit({ preventDefault() {} });
assert.equal(state.maxZoomPct, 500);
assert.equal(viewerStub.viewport.maxZoomPixelRatio, 2.5);

// 5. Escape closes popover cleanly
$("zoom-cell").onclick({});
assert.equal($("zoom-max-popover").hidden, false);
for (const fn of winListeners.get("keydown") || []) {
  fn({ key: "Escape", defaultPrevented: false, preventDefault() {}, stopPropagation() {}, stopImmediatePropagation() {} });
}
assert.equal($("zoom-max-popover").hidden, true);

process.stdout.write(JSON.stringify({ ok: true, toasts }));
"""


def test_frontend_zoom_max_popover_and_enhance_diamond_toggle():
    res = run_node(FRONTEND_V280_SCRIPT, STATIC, check=True, timeout=15)
    payload = json.loads(res.stdout)
    assert payload["ok"] is True
