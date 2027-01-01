"""Regression tests for v2.7.0 histogram, tile cache, and UI performance paths."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pytest
import zarr
from node_host import run_node

from nd2wsi import contrast, convert, render

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "nd2wsi/static/app.js"
VIEWER_GEOM = ROOT / "nd2wsi/static/viewer-geometry-v1.js"


def _reference_float64_auto_window(
    channel: np.ndarray, *, dtype=None, background_mode: bool = True, rgb: bool = False
) -> tuple[float, float]:
    """Float64 reference implementation of contrast.auto_window."""
    values = np.asarray(channel).ravel()
    target_dtype = np.dtype(dtype if dtype is not None else values.dtype)
    values = values[np.isfinite(values)].astype(np.float64, copy=False)
    discrete = np.issubdtype(target_dtype, np.integer) or np.issubdtype(target_dtype, np.bool_)
    limits = np.iinfo(target_dtype) if np.issubdtype(target_dtype, np.integer) else None
    if not values.size:
        return 0.0, 1.0
    minimum = float(values.min())
    sample = values[values > 0] if minimum == 0 and np.any(values > 0) else values
    low, high = (float(v) for v in np.percentile(sample, [0.1, 99.5]))
    origin = float(sample.min())
    if rgb and minimum >= 0:
        low = 0.0
    elif minimum == 0 and origin == float(sample.max()):
        low = 0.0
    elif background_mode and high > origin:
        inside = sample[(sample >= origin) & (sample <= high)]
        counts, edges = np.histogram((inside - origin) / (high - origin), bins=256, range=(0.0, 1.0))
        mode = origin + float(edges[int(np.argmax(counts))]) * (high - origin)
        if mode < low + 0.70 * (high - low):
            low = max(low, mode)
    min_span = 1.0 if discrete else max(abs(high), abs(low), 1.0) * 1e-6
    if high - low < min_span:
        high = low + min_span
    if limits is not None:
        high = min(float(limits.max), high)
        low = max(float(limits.min), min(low, high - min_span))
    return low, high


@pytest.mark.parametrize("dtype", [np.uint8, np.uint16])
@pytest.mark.parametrize("background_mode", [True, False])
@pytest.mark.parametrize("rgb", [False, True])
def test_bincount_auto_window_matches_float64_reference(
    dtype, background_mode: bool, rgb: bool
) -> None:
    rng = np.random.default_rng(20270101)
    max_val = int(np.iinfo(dtype).max)
    cases = [
        np.zeros((32, 32), dtype=dtype),
        np.full((32, 32), 42, dtype=dtype),
        np.pad(np.full((16, 16), 120, dtype=dtype), 8, mode="constant"),
        rng.integers(0, max_val + 1, size=(127, 131), dtype=dtype),
        np.pad(rng.integers(15, max(20, max_val // 3), size=(80, 90), dtype=dtype), 20),
    ]
    for arr in cases:
        expected = _reference_float64_auto_window(
            arr, dtype=dtype, background_mode=background_mode, rgb=rgb
        )
        actual = contrast.auto_window(arr, dtype=dtype, background_mode=background_mode, rgb=rgb)
        assert actual == pytest.approx(expected, rel=1e-12, abs=1e-12)


@pytest.mark.parametrize("dtype", [np.uint8, np.uint16])
@pytest.mark.parametrize("rgb", [False, True])
def test_compute_histograms_bincount_matches_legacy_path(
    monkeypatch: pytest.MonkeyPatch, dtype, rgb: bool
) -> None:
    rng = np.random.default_rng(77)
    max_val = int(np.iinfo(dtype).max)
    plane0 = np.pad(rng.integers(10, max(20, max_val // 2), size=(96, 96), dtype=dtype), 16)
    plane1 = np.zeros_like(plane0)
    plane2 = np.full_like(plane0, min(max_val, 200))
    data = np.stack([plane0, plane1, plane2], axis=0)
    h, w = int(plane0.shape[0]), int(plane0.shape[1])

    root = {"0": data}
    attrs = {
        "nd2wsi": {
            "channels": ["R", "G", "B"],
            "dtype": np.dtype(dtype).str,
            "rgb": rgb,
            "levels": [{"level": 0, "path": "0", "width": w, "height": h, "downsample": 1}],
        },
        "omero": {
            "channels": [
                {"label": name, "color": "FFFFFF", "window": {"start": 0, "end": max_val}}
                for name in ("R", "G", "B")
            ]
        },
    }
    fast = render.compute_histograms(root, attrs, bins=128)
    monkeypatch.setattr(render, "_GAMMA_LUT_DTYPES", ())
    monkeypatch.setattr(contrast, "_FAST_BINCOUNT_DTYPES", ())
    ref = render.compute_histograms(root, attrs, bins=128)
    assert len(fast) == len(ref) == 3
    for got_ch, exp_ch in zip(fast, ref, strict=True):
        assert got_ch["bins"] == exp_ch["bins"]
        assert got_ch["vmin"] == exp_ch["vmin"]
        assert got_ch["vmax"] == exp_ch["vmax"]
        assert got_ch["detail"] == exp_ch["detail"]
        assert got_ch["autoWindow"]["lo"] == pytest.approx(exp_ch["autoWindow"]["lo"], rel=1e-12, abs=1e-12)
        assert got_ch["autoWindow"]["hi"] == pytest.approx(exp_ch["autoWindow"]["hi"], rel=1e-12, abs=1e-12)
        assert got_ch["autoHistogram"]["bins"] == exp_ch["autoHistogram"]["bins"]


def test_directory_ome_zarr_hits_per_channel_raw_chunk_cache(tmp_path: Path) -> None:
    store_dir = tmp_path / "slide.ome.zarr"
    grp = zarr.open_group(str(store_dir), mode="w", zarr_format=2)
    rng = np.random.default_rng(99)
    pixels = rng.integers(0, 4095, size=(4, 256, 256), dtype=np.uint16)
    arr = grp.create_array("0", shape=pixels.shape, chunks=(1, 128, 128), dtype=np.uint16)
    arr[:] = pixels
    grp.attrs["multiscales"] = [{"datasets": [{"path": "0"}]}]
    grp.attrs["nd2wsi"] = {
        "channels": ["FITC", "CY3", "DAPI", "BF"],
        "dtype": "<u2",
        "rgb": False,
        "tile": 256,
        "levels": [{"level": 0, "path": "0", "width": 256, "height": 256, "downsample": 1}],
    }
    grp.attrs["omero"] = {
        "channels": [
            {"label": name, "color": col, "window": {"start": 0, "end": 4095}}
            for name, col in zip(
                ("FITC", "CY3", "DAPI", "BF"),
                ("00FF00", "FF00FF", "0080FF", "FFFFFF"),
                strict=True,
            )
        ]
    }

    render._RAW_CHUNK_CACHE.clear()
    root, attrs = convert.open_store(store_dir)
    try:
        before = render._RAW_CHUNK_CACHE.stats()
        tile_a = render.render_tile(root, attrs, 0, 0, 0, channels=[1], fmt="png", win="0:4095,0:2000")
        mid = render._RAW_CHUNK_CACHE.stats()
        assert mid["entries"] == 1
        assert mid["misses"] - before["misses"] == 1

        # Adjusting LUT window on the same enabled channel hits _RAW_CHUNK_CACHE
        tile_b = render.render_tile(root, attrs, 0, 0, 0, channels=[1], fmt="png", win="0:4095,200:3500:1.2")
        after = render._RAW_CHUNK_CACHE.stats()
        assert after["hits"] - mid["hits"] == 1
        assert after["entries"] == 1
        assert tile_a != tile_b
    finally:
        root.close()


def test_pixel_probe_stays_idle_when_hud_hidden_and_backdrop_bridges_lut_reset() -> None:
    script = r"""
    const fs = require('fs');
    const vm = require('vm');
    const geomSrc = fs.readFileSync(process.argv[2], 'utf8');
    const source = fs.readFileSync(process.argv[1], 'utf8');
    function production(name) {
      const start = source.indexOf('function ' + name + '(');
      if (start < 0) throw Error('Missing function ' + name);
      return source.slice(start, source.indexOf('\n}', start) + 2);
    }

    const queued = [];
    const invalidated = [];
    const toasts = [];
    let rendered = 0;

    const backdropCtx = {
      cleared: 0,
      drawn: 0,
      clearRect() { this.cleared += 1; },
      drawImage() { this.drawn += 1; },
    };
    const backdropEl = {
      hidden: true,
      width: 0,
      height: 0,
      getContext(kind) { return kind === '2d' ? backdropCtx : null; },
    };
    const elements = new Map([['stage-backdrop', backdropEl]]);
    const handlers = new Map();
    let poseCenter = { x: 0.5, y: 0.5 };
    let viewerDestroyed = 0;
    const item = {
      tilesMatrix: {},
      lastDrawn: [{ level: 0, x: 0, y: 0 }],
      resetCalls: 0,
      reset() { this.resetCalls += 1; },
    };
    const viewerMock = {
      drawer: { canvas: { width: 800, height: 600 } },
      world: { getItemAt: (i) => (i === 0 ? item : null) },
      viewport: {
        getCenter: () => poseCenter,
        getZoom: () => 1,
        getRotation: () => 0,
        getFlip: () => false,
        getContainerSize: () => ({ x: 800, y: 600 }),
        minZoomLevel: 0.5,
      },
      addHandler(name, fn) {
        if (!handlers.has(name)) handlers.set(name, []);
        handlers.get(name).push(fn);
      },
      forceRedraw() {},
      destroy() { viewerDestroyed += 1; },
    };
    let osdOptions = null;
    const windowObj = {
      devicePixelRatio: 2,
      listeners: new Map(),
      addEventListener(name, fn) { this.listeners.set(name, fn); },
    };
    const ctx = vm.createContext({
      window: windowObj,
      document: { getElementById: (id) => (id === 'stage-backdrop' ? backdropEl : null) },
      setTimeout,
      clearTimeout,
      $: (id) => {
        if (!elements.has(id)) elements.set(id, { style: {}, addEventListener() {}, onclick: null });
        return elements.get(id);
      },
      OpenSeadragon: (opts) => { osdOptions = opts; return viewerMock; },
      debounceToast: () => () => {},
      makeTileSource: () => ({}),
      tileQuery: () => '?g=1&c=0',
      maxZoomPixelRatioForInfo: () => 4,
      flushNavigatorTiles: () => {},
      renderAnnotations() {}, updateAlignmentDrag() {}, finishAlignmentDrag() {},
      beginAlignmentDrag() {}, elementPoint() {}, viewerElementToImagePoint() {},
      updateCursor() {}, updateScalebar() {}, moveRoiOverlay() {},
      refreshAnnotationsForViewport() {}, scheduleViewportState() {},
      updateReadout() {}, restoreRoiOverlay() {}, postViewportState() {},
      refreshAstromapPanel() {}, applyDesiredDisplayTransform() {},
      onViewport: () => {},
      syncDigitalZoomClamp: () => {},
      captureCurrentCamera: () => null,
      restorePendingCamera: () => {},
      markSpatialImageReady: () => {},
      activeFrameContext: () => ({ key: '0:0:0' }),
      renderPixelInspector: () => { rendered += 1; },
      showToast: (msg) => { toasts.push(msg); },
      frameRequests: {
        pixels: {
          queue(x, y) { queued.push([x, y]); },
          invalidate(requeue) { invalidated.push(requeue); },
        },
      },
      state: {
        info: { kind: 'nd2' },
        plate: null,
        viewer: null,
        tileRefreshGate: null,
        navRefreshPending: false,
        pixel: { hudVisible: false, cursor: { x: 42, y: 84 } },
      },
    });
    vm.runInContext(geomSrc, ctx);
    windowObj.Nd2ViewerGeometry = ctx.Nd2ViewerGeometry;
    vm.runInContext(
      production('queuePixelProbe') + '\n' +
      production('invalidatePixelProbe') + '\n' +
      production('togglePixelInspector') + '\n' +
      production('buildViewer'),
      ctx
    );

    // 1) Hidden HUD must never queue /api/pixel probes or requeue on invalidate.
    ctx.queuePixelProbe(10, 20);
    ctx.invalidatePixelProbe(true);
    const queuedWhileHidden = queued.length;
    const invalidatedWhileHidden = invalidated.slice();

    // 2) Toggling Pixel Inspector on probes current cursor immediately; off aborts.
    ctx.togglePixelInspector();
    const queuedAfterToggleOn = queued.slice();
    ctx.togglePixelInspector();
    const invalidatedAfterToggleOff = invalidated.slice();

    // 3) Stage backdrop captures canvas before LUT tile reset and clears on paint complete.
    ctx.buildViewer();
    ctx.state.tileRefreshGate.request('?g=1&c=0,1');
    const backdropShownDuringReset = !backdropEl.hidden && backdropCtx.drawn === 1;
    const drawnTile = { level: 0, x: 0, y: 0 };
    item.tilesMatrix = { 0: { 0: { 0: drawnTile } } };
    handlers.get('tiled-image-drawn').forEach((fn) => fn({ tiledImage: item, tiles: [drawnTile] }));
    const backdropHiddenAfterPaint = backdropEl.hidden;

    // 4) pagehide destroys viewer cleanly.
    windowObj.listeners.get('pagehide')?.();

    process.stdout.write(JSON.stringify({
      queuedWhileHidden,
      invalidatedWhileHidden,
      queuedAfterToggleOn,
      invalidatedAfterToggleOff,
      backdropShownDuringReset,
      backdropHiddenAfterPaint,
      maxImageCacheCount: osdOptions.maxImageCacheCount,
      maxTilesPerFrame: osdOptions.maxTilesPerFrame,
      viewerDestroyed,
      rendered,
      toasts,
    }));
    """
    out = json.loads(run_node(script, APP, str(VIEWER_GEOM), check=True, timeout=10).stdout)
    assert out["queuedWhileHidden"] == 0
    assert out["invalidatedWhileHidden"] == [False]
    assert out["queuedAfterToggleOn"] == [[42, 84]]
    assert out["invalidatedAfterToggleOff"] == [False, False]
    assert out["backdropShownDuringReset"] is True
    assert out["backdropHiddenAfterPaint"] is True
    assert out["maxImageCacheCount"] == 400
    assert out["maxTilesPerFrame"] == 16
    assert out["viewerDestroyed"] == 1


@pytest.mark.skipif(sys.platform == "win32", reason="macOS .app bundle uses POSIX relative symlinks")
def test_prune_macos_bundle_preserves_cross_symlinks_and_refuses_external_links(
    tmp_path: Path,
) -> None:
    import importlib.util
    import os

    spec = importlib.util.spec_from_file_location(
        "prune_macos_bundle", ROOT / "packaging/prune_macos_bundle.py"
    )
    assert spec and spec.loader
    pruner = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(pruner)

    app = tmp_path / "nd2wsi-viewer.app"
    fw = app / "Contents/Frameworks"
    res = app / "Contents/Resources"
    (fw / "scipy/stats").mkdir(parents=True)
    (res / "scipy/stats/tests").mkdir(parents=True)
    (fw / "scipy/io").mkdir(parents=True)
    (res / "scipy/io").mkdir(parents=True)

    keep_so = fw / "scipy/stats/_stats.so"
    keep_so.write_bytes(b"macho")
    os.symlink("../../../Frameworks/scipy/stats/_stats.so", res / "scipy/stats/_stats.so")

    (res / "scipy/stats/tests/test_a.py").write_bytes(b"x")
    os.symlink("../../../Resources/scipy/stats/tests", fw / "scipy/stats/tests")

    (fw / "scipy/io/_mio.so").write_bytes(b"macho")
    os.symlink("../../../Frameworks/scipy/io/_mio.so", res / "scipy/io/_mio.so")

    removed = pruner.prune_macos_app(app)
    assert removed >= 4
    assert keep_so.is_file()
    assert (res / "scipy/stats/_stats.so").exists()
    assert not (res / "scipy/stats/tests").exists()
    assert not (fw / "scipy/stats/tests").exists()
    assert not (fw / "scipy/io").exists()
    assert not (res / "scipy/io").exists()
    # Zero dangling symlinks remain anywhere inside Contents/
    dangling = [p for p in (app / "Contents").rglob("*") if p.is_symlink() and not p.exists()]
    assert dangling == []

    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_bytes(b"keep")
    os.symlink(outside, fw / "scipy/stats/tests")
    with pytest.raises(RuntimeError, match="external symlink"):
        pruner.prune_macos_app(app)
    assert (outside / "secret.txt").is_file()
