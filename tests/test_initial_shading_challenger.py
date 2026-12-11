"""Adversarial Gate 2 challenger regression & boundary tests for Issue #18 initial shading prompt."""
from __future__ import annotations

import concurrent.futures
import http.client
import json
import os
import re
import threading
import time
from pathlib import Path

import numpy as np
import pytest
from http_fixture import serving
from nd2_fixture import write_synthetic_nd2
from node_host import NODE, run_node

from nd2wsi import app
from nd2wsi import h_correction as hc
from nd2wsi import h_persistence as hp
from nd2wsi.cache import (
    CORRECTED_SINGLE_FILE_FORMAT,
    SINGLE_FILE_FORMAT,
    CacheFromNewerApp,
    cache_container,
    read_manifest,
)
from nd2wsi.convert import ensure_cache, open_store
from nd2wsi.reader import PlaneSelection
from nd2wsi.server import create_server
from nd2wsi.server_registry import SlideRegistry
from nd2wsi.storage.single_file import SQLiteStore
from nd2wsi.window_sessions import create_window_session

pytest.importorskip("limnd2")
nd2 = pytest.importorskip("nd2")

STATIC = Path(__file__).resolve().parents[1] / "nd2wsi" / "static"


def _periodic_img(height: int, width: int, channels: int = 4, dtype=np.uint16) -> np.ndarray:
    rng = np.random.default_rng(19)
    x = np.arange(width, dtype=np.float64)[None, :]
    y = np.arange(height, dtype=np.float64)[:, None]
    planes = []
    for ci in range(channels):
        period = 512.0 + 128.0 * ci
        gain = 1.0 + 0.16 * np.cos(2 * np.pi * x / period + 0.3 * (ci + 1))
        base = (1400.0 - 200.0 * ci) if dtype == np.uint16 else (140.0 - 20.0 * ci)
        noise = 4.0 if dtype == np.uint16 else 1.0
        planes.append(base * gain + rng.normal(0.0, noise, (height, width)) + 0.0 * y)
    maxv = 65535 if dtype == np.uint16 else 255
    return np.clip(np.rint(np.stack(planes, axis=-1)), 0, maxv).astype(dtype)


def _flat_img(height: int, width: int, channels: int = 1, dtype=np.uint16) -> np.ndarray:
    rng = np.random.default_rng(7)
    return rng.integers(300, 320, size=(height, width, channels), dtype=dtype)


def _http_post_json(port: int, token: str, subpath: str, payload: object) -> tuple[int, dict]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        body = json.dumps(payload).encode("utf-8")
        conn.request(
            "POST",
            f"/{token}{subpath}",
            body=body,
            headers={"Content-Type": "application/json"},
        )
        resp = conn.getresponse()
        return resp.status, json.loads(resp.read().decode("utf-8"))
    finally:
        conn.close()


@pytest.mark.parametrize(
    "height,width,expected",
    [
        (224, 224, False),
        (224, 512, False),
        (224, 600, False),
        (600, 224, False),
        (225, 225, False),
        (512, 512, False),
        (512, 513, True),
        (513, 512, True),
        (225, 513, True),
    ],
)
def test_challenger_dimension_boundaries(tmp_path, height, width, expected):
    slide = tmp_path / f"dim_{height}x{width}.nd2"
    write_synthetic_nd2(
        slide,
        _flat_img(height, width, 1),
        [("FITC", "#00FF00")],
        pixel_um=0.5,
    )
    res = hc.initial_shading_eligibility(slide)
    assert res["eligible"] is expected


@pytest.mark.parametrize(
    "channels,expected",
    [
        ([("FITC", "#00FF00")], True),
        ([("CY3", "#FF0000")], True),
        ([(" fitc ", "#00FF00"), ("Cy3", "#FF0000")], True),
        ([("FITC", "#00FF00"), ("GFP/FITC", "#00FF00")], True),
        ([("FITC", "#00FF00"), (" fitc ", "#00FF00")], False),
        ([("CY3", "#FF0000"), ("Cy3", "#FF0000")], False),
        ([("DAPI", "#0000FF")], False),
        ([("BF", "#FFFFFF")], False),
        ([("CY5", "#FF00FF")], False),
    ],
)
def test_challenger_channel_variants(tmp_path, channels, expected):
    slide = tmp_path / "channels.nd2"
    write_synthetic_nd2(
        slide,
        _flat_img(256, 600, len(channels)),
        channels,
        pixel_um=0.5,
    )
    assert hc.initial_shading_eligibility(slide)["eligible"] is expected


def test_challenger_relative_paths_and_container_formats(tmp_path, monkeypatch):
    import limnd2

    sub = tmp_path / "sub"
    sub.mkdir()
    target = tmp_path / "rel_slide.nd2"
    write_synthetic_nd2(target, _flat_img(256, 600, 1), [("FITC", "#00FF00")], pixel_um=0.5)

    monkeypatch.chdir(sub)
    dotdot = hc.initial_shading_eligibility(Path("../rel_slide.nd2"))
    assert dotdot["eligible"] is True
    assert dotdot["resolved_path"] == str(target.resolve())

    monkeypatch.chdir(tmp_path)
    dot = hc.initial_shading_eligibility(Path("./rel_slide.nd2"))
    assert dot["eligible"] is True
    assert dot["resolved_path"] == str(target.resolve())

    # 0-byte .nd2 and .nd2svs
    zero_nd2 = tmp_path / "zero.nd2"
    zero_nd2.write_bytes(b"")
    assert hc.initial_shading_eligibility(zero_nd2)["eligible"] is False

    svs_container = tmp_path / "cache.nd2svs"
    svs_container.write_bytes(b"SQLite format 3\x00")
    assert hc.initial_shading_eligibility(svs_container)["eligible"] is False

    # T-series (T=2)
    t_nd2 = tmp_path / "tseries.nd2"
    attrs_t = limnd2.ImageAttributes.create(
        width=600, height=256, component_count=1, bits=16, sequence_count=2
    )
    with limnd2.Nd2Writer(str(t_nd2)) as f:
        f.imageAttributes = attrs_t
        f.setImage(0, np.zeros((256, 600, 1), dtype=np.uint16))
        f.setImage(1, np.zeros((256, 600, 1), dtype=np.uint16))
        f.experiment = limnd2.ExperimentFactory(t={"count": 2, "step": 1.0}).createExperiment()
        mf = limnd2.MetadataFactory(pixel_calibration=0.5)
        mf.addPlane(name="FITC", color="#00FF00")
        f.pictureMetadata = mf.createMetadata()
    assert hc.initial_shading_eligibility(t_nd2)["eligible"] is False

    # Plate file (M=2)
    p_nd2 = tmp_path / "plate.nd2"
    attrs_p = limnd2.ImageAttributes.create(
        width=600, height=256, component_count=1, bits=16, sequence_count=2
    )
    with limnd2.Nd2Writer(str(p_nd2)) as f:
        f.imageAttributes = attrs_p
        f.setImage(0, np.zeros((256, 600, 1), dtype=np.uint16))
        f.setImage(1, np.zeros((256, 600, 1), dtype=np.uint16))
        f.experiment = limnd2.ExperimentFactory(
            m={"count": 2, "xcoords": [0.0, 1000.0], "ycoords": [0.0, 0.0]}
        ).createExperiment()
        mf = limnd2.MetadataFactory(pixel_calibration=0.5)
        mf.addPlane(name="FITC", color="#00FF00")
        f.pictureMetadata = mf.createMetadata()
    assert hc.initial_shading_eligibility(p_nd2)["eligible"] is False


def test_challenger_newer_app_cache_rejects_preflight_and_raises_on_ensure_cache(tmp_path):
    slide = tmp_path / "newer_cache.nd2"
    write_synthetic_nd2(slide, _flat_img(256, 600, 1), [("FITC", "#00FF00")], pixel_um=0.5)
    container = cache_container(slide.resolve(), PlaneSelection())
    container.parent.mkdir(parents=True, exist_ok=True)
    with SQLiteStore.create_exclusive(container) as st:
        st.write_bytes("manifest.json", b'{"format":"nd2wsi-cache/99","complete":true}')

    assert hc.initial_shading_eligibility(slide)["eligible"] is False
    with pytest.raises(CacheFromNewerApp):
        ensure_cache(slide, tile=512, shadow_correction=True)


def test_challenger_concurrent_ensure_cache_builds_once_under_lock(tmp_path, monkeypatch):
    slide = tmp_path / "concurrent.nd2"
    write_synthetic_nd2(
        slide,
        _periodic_img(256, 6144, 2),
        [("FITC", "#00FF00"), ("CY3", "#FF0000")],
        pixel_um=0.5,
    )

    build_calls = 0
    count_lock = threading.Lock()
    orig_build = hp.build_initial_corrected_single_file

    def counted_build(*args, **kwargs):
        nonlocal build_calls
        with count_lock:
            build_calls += 1
        return orig_build(*args, **kwargs)

    monkeypatch.setattr(hp, "build_initial_corrected_single_file", counted_build)
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        futs = [
            pool.submit(ensure_cache, slide, tile=512, shadow_correction=True)
            for _ in range(4)
        ]
        stores = [f.result() for f in futs]

    assert len(set(stores)) == 1
    assert build_calls == 1
    manifest = read_manifest(stores[0])
    assert manifest is not None
    assert manifest["format"] == CORRECTED_SINGLE_FILE_FORMAT
    assert hc.initial_shading_eligibility(slide)["eligible"] is False


def test_challenger_reference_differential_odd_dims_aliases_unicode_uint8_and_revoke(tmp_path):
    ref_dir = tmp_path / "ref"
    sp_dir = tmp_path / "sp"
    ref_dir.mkdir()
    sp_dir.mkdir()

    arr = _periodic_img(257, 6145, 4, dtype=np.uint16)
    chs = [(" fitc ", "#00FF00"), ("Cy3", "#FF0000"), ("DAPI", "#0000FF"), ("BF", "#FFFFFF")]
    ref_nd2 = ref_dir / "slide odd 한국어.nd2"
    sp_nd2 = sp_dir / "slide odd 한국어.nd2"
    write_synthetic_nd2(ref_nd2, arr, chs, pixel_um=0.5)
    write_synthetic_nd2(sp_nd2, arr, chs, pixel_um=0.5)

    ref_store = ensure_cache(ref_nd2, tile=512, shadow_correction=False)
    reg = SlideRegistry()
    sid = reg.add_store(ref_store)
    try:
        ctrl = hc.ShadingCorrectionController(reg.get(sid))
        ctrl.start(method="bffree")
        deadline = time.monotonic() + 30.0
        while time.monotonic() < deadline:
            st = ctrl.status()
            if st["state"] in ("ready", "error"):
                break
            time.sleep(0.05)
        assert ctrl.status()["state"] == "ready"
        ctrl.close()
    finally:
        reg.remove(sid)

    sp_store = ensure_cache(sp_nd2, tile=512, shadow_correction=True)
    ref_mf = read_manifest(ref_store)
    sp_mf = read_manifest(sp_store)
    assert ref_mf["format"] == CORRECTED_SINGLE_FILE_FORMAT
    assert sp_mf["format"] == CORRECTED_SINGLE_FILE_FORMAT
    assert sp_mf["h_correction"]["channel_indices"] == ref_mf["h_correction"]["channel_indices"]

    rz, _ = open_store(ref_store)
    sz, _ = open_store(sp_store)
    try:
        for lv in ("1", "2", "3", "4"):
            if lv == "1":
                np.testing.assert_allclose(sz[lv][:], rz[lv][:], rtol=0, atol=0)
            else:
                # Corrected channels must match bit-for-bit across all levels.
                np.testing.assert_allclose(sz[lv][:2], rz[lv][:2], rtol=0, atol=0)
                # Uncorrected channels differ at most by integer rounding accumulated over halving levels.
                np.testing.assert_allclose(sz[lv][2:], rz[lv][2:], rtol=0, atol=1.5)
    finally:
        rz.close()
        sz.close()

    # uint8 periodic slide + clean revocation back to nd2wsi-cache/4
    u8_nd2 = tmp_path / "u8.nd2"
    u8_arr = _periodic_img(256, 6144, 2, dtype=np.uint8)
    write_synthetic_nd2(u8_nd2, u8_arr, [("FITC", "#00FF00"), ("CY3", "#FF0000")], pixel_um=0.5)
    u8_store = ensure_cache(u8_nd2, tile=512, shadow_correction=True)
    u8_mf = read_manifest(u8_store)
    assert u8_mf["format"] == CORRECTED_SINGLE_FILE_FORMAT
    assert u8_mf["h_correction"]["raw_dtype"] == "uint8"

    reg2 = SlideRegistry()
    sid2 = reg2.add_store(u8_store)
    try:
        st2 = reg2.get(sid2)
        rep = hp.prepare_revoke(st2, threading.Event(), lambda _: None)
        st2.replace_pyramid(rep)
        rep.close()
        assert read_manifest(u8_store)["format"] == SINGLE_FILE_FORMAT
        assert "h_correction" not in read_manifest(u8_store)
    finally:
        reg2.remove(sid2)


def test_challenger_source_mutation_during_tile_build_raises_without_fallback(tmp_path, monkeypatch):
    slide = tmp_path / "mut_tiles.nd2"
    write_synthetic_nd2(
        slide,
        _periodic_img(256, 6144, 2),
        [("FITC", "#00FF00"), ("CY3", "#FF0000")],
        pixel_um=0.5,
    )

    orig_build_tiles = hp._build_tiles

    def mutating_tiles(guard, build_fn, tiles, done, workers=1):
        cur = slide.stat()
        os.utime(slide, ns=(cur.st_atime_ns + 5_000_000_000, cur.st_mtime_ns + 5_000_000_000))
        return orig_build_tiles(guard, build_fn, tiles, done, workers)

    monkeypatch.setattr(hp, "_build_tiles", mutating_tiles)
    with pytest.raises(RuntimeError, match="changed while building"):
        ensure_cache(slide, tile=512, shadow_correction=True)

    container = cache_container(slide.resolve(), PlaneSelection())
    assert not container.exists()
    assert not list(container.parent.glob("*.building-*"))


def test_challenger_server_malformed_requests_direct_loopback(tmp_path):
    user_session = create_window_session("user", tmp_path / "user-sessions")
    httpd = create_server([], port=0, window_session=user_session)
    port = httpd.server_address[1]
    try:
        with serving(httpd):
            for bad_payload in (None, [], {}, {"paths": "/tmp/a.nd2"}, {"paths": [123]}):
                st, body = _http_post_json(port, httpd.token, "/api/open/preflight", bad_payload)
                assert st == 400 and "error" in body

            st_empty, body_empty = _http_post_json(port, httpd.token, "/api/open/preflight", {"paths": []})
            assert st_empty == 200 and body_empty == {"items": []}

            for bad_shadow in ("true", 1, None):
                st_open, body_open = _http_post_json(
                    port,
                    httpd.token,
                    "/api/open",
                    {"path": str(tmp_path / "missing.nd2"), "shadow_correction": bad_shadow},
                )
                assert st_open == 400 and "shadow_correction" in body_open["error"]
    finally:
        user_session.mark_closed()


def test_challenger_api_duplicate_paths_non_dict_and_non_bool_values(tmp_path, monkeypatch):
    a = tmp_path / "a.nd2"
    write_synthetic_nd2(a, _flat_img(256, 600, 1), [("FITC", "#00FF00")], pixel_um=0.5)

    api = app.Api(None)
    with monkeypatch.context() as m:
        m.setattr(api, "_launch_many", lambda paths: [str(p) for p in paths])
        assert api.open_paths([str(a)], shadow_choices=["not", "dict"]) == [str(a)]

    calls: list[tuple[Path, dict]] = []
    monkeypatch.setattr(
        api,
        "_open_registered",
        lambda path, note, frac, **kw: (calls.append((path, dict(kw))), "http://127.0.0.1:9999/")[1],
    )
    dotted_a = str(a.parent / "." / a.name)
    api.open_paths([str(a), dotted_a], shadow_choices={str(a.resolve()): True})
    assert len(calls) == 2
    assert calls[0][1] == {"shadow_correction": True}
    assert calls[1][1] == {"shadow_correction": True}

    calls.clear()
    api.open_paths([str(a)], shadow_choices={str(a.resolve()): 1})
    assert calls == [(a, {})]


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_challenger_js_overlapping_queues_rapid_drop_and_mixed_batch_dismissal():
    boot_html = (STATIC / "boot.html").read_text(encoding="utf-8")
    boot_code = re.search(r"<script>([\s\S]*?)</script>", boot_html).group(1)

    script = r"""
const fs = require('node:fs');
const path = require('node:path');
const vm = require('vm');
const assert = require('node:assert/strict');
const staticDir = process.argv[1];
const bootCode = process.argv[2];
const Prompt = require(path.join(staticDir, 'initial-shading-prompt-v1.js'));
const shell = fs.readFileSync(path.join(staticDir, 'shell-v1.js'), 'utf8');

(async () => {

// 1. Overlapping resolveChoices + showModal error recovery must not wedge queue
await (async () => {
  const byId = new Map();
  let throwNextShowModal = false;
  const makeNode = (tag, id = '') => {
    const h = {};
    const n = {
      tag, id, open: false, hidden: false, textContent: '', children: [],
      setAttribute() {}, append(...xs) { this.children.push(...xs); },
      addEventListener(k, fn) { (h[k] = h[k] || []).push(fn); },
      dispatch(k, ev = {}) {
        const e = { target: this, preventDefault() {}, stopPropagation() {}, ...ev };
        for (const fn of h[k] || []) fn(e);
      },
      showModal() { if (throwNextShowModal) { throwNextShowModal = false; throw new Error('detached'); } this.open = true; },
      close() { this.open = false; this.dispatch('close'); },
      focus() {},
      getBoundingClientRect: () => ({ left: 100, right: 480, top: 100, bottom: 320 }),
    };
    if (id) byId.set(id, n);
    return n;
  };
  for (const [id, tag] of [
    ['initial-shading-prompt', 'dialog'], ['initial-shading-prompt-title', 'h2'],
    ['initial-shading-prompt-count', 'span'], ['initial-shading-prompt-close', 'button'],
    ['initial-shading-prompt-file', 'div'], ['initial-shading-prompt-body', 'p'],
    ['initial-shading-prompt-estimate', 'p'], ['initial-shading-prompt-no', 'button'],
    ['initial-shading-prompt-yes', 'button'],
  ]) makeNode(tag, id);
  const doc = { body: makeNode('body'), getElementById: id => byId.get(id) || null, createElement: t => makeNode(t) };
  const mgr = Prompt.createPromptManager();
  const dialog = byId.get('initial-shading-prompt');
  const yes = byId.get('initial-shading-prompt-yes');

  throwNextShowModal = true;
  const pErr = mgr.resolveChoices([{ path: '/broken.nd2', resolved_path: '/broken.nd2', eligible: true }], { doc });
  const pOk = mgr.resolveChoices([{ path: '/ok.nd2', resolved_path: '/ok.nd2', eligible: true }], { doc });
  for (let i = 0; i < 20; i++) await Promise.resolve();
  assert.equal(dialog.open, true);
  yes.dispatch('click');
  const [rErr, rOk] = await Promise.all([pErr, pOk]);
  assert.deepEqual(rErr.choices, { '/broken.nd2': false });
  assert.deepEqual(rOk.choices, { '/ok.nd2': true });
})();

// 2. boot.html: rapid #drop clicks + __pydrop_multi while prompt is open + cancelled pick_paths drains queued drops
await (async () => {
  const nodes = new Map();
  const makeNode = (id = '') => {
    const h = {};
    const n = {
      id, hidden: id === 'recent-files', disabled: false, textContent: '', dataset: {}, style: {},
      classList: { add() {}, remove() {} }, append() {}, replaceChildren() {},
      addEventListener(k, fn) { (h[k] = h[k] || []).push(fn); },
      dispatch(k, ev = {}) { for (const fn of h[k] || []) fn({ stopPropagation() {}, ...ev }); },
    };
    if (id) nodes.set(id, n);
    return n;
  };
  for (const id of ['drop', 'status', 'bar', 'fill', 'pct', 'update', 'recent-files', 'recent-list']) makeNode(id);

  let pickCalls = 0, resolvePick;
  const openCalls = [];
  const winHandlers = {};
  const ctx = vm.createContext({
    document: { getElementById: id => nodes.get(id) || null, createElement: t => makeNode(t), addEventListener() {} },
    window: {
      Nd2InitialShadingPrompt: {
        resolveChoices: async items => {
          const choices = {};
          for (const it of items) if (it.eligible) choices[it.resolved_path || it.path] = true;
          return { choices };
        },
      },
      pywebview: {
        api: {
          pick_paths: () => { pickCalls += 1; return new Promise(r => { resolvePick = r; }); },
          inspect_open_paths: async paths => paths.map(p => ({ path: p, resolved_path: p, eligible: p.endsWith('.nd2') })),
          open_paths: async (paths, sc) => { openCalls.push(sc !== undefined ? [paths, sc] : [paths]); return '/s/1/'; },
          pending: async () => false, recent_files: async () => ({ ok: true, items: [] }),
          update_status: async () => ({ available: false }), status: async () => '', progress: async () => -1,
        },
      },
      addEventListener(k, fn) { (winHandlers[k] = winHandlers[k] || []).push(fn); },
    },
    location: { pathname: '/', replace() {} },
    setInterval: () => 1, clearInterval() {}, setTimeout() {}, Promise, JSON, Array, Object, String, Boolean,
  });
  ctx.window.window = ctx.window;
  ctx.pywebview = ctx.window.pywebview;
  vm.runInContext(bootCode, ctx);

  nodes.get('drop').dispatch('click');
  nodes.get('drop').dispatch('click');
  nodes.get('drop').dispatch('click');
  assert.equal(pickCalls, 1);
  ctx.window.__pydrop_multi(['/dropped_during_cancel.nd2']);
  resolvePick([]); // User cancels file dialog -> queued drops still drain through prompt!
  for (let i = 0; i < 30; i++) await Promise.resolve();
  assert.deepEqual(JSON.parse(JSON.stringify(openCalls)), [
    [['/dropped_during_cancel.nd2'], { '/dropped_during_cancel.nd2': true }],
  ]);
})();

// 3. shell-v1.js: mixed batch [cached, ineligible, eligible1, duplicate_of_eligible1, eligible2] with dismissal on eligible2 + quitTornDown
await (async () => {
  const openSection = shell.slice(shell.indexOf('function openMany('), shell.indexOf('let tabClosePending ='));
  const openedPayloads = [];
  const ctx = vm.createContext({
    quitTornDown: false,
    busyTabs: [], busyTab: null, busyTimer: null,
    render() {}, updateBusyTabNode() { return false; },
    showError(m) { throw new Error(m); },
    refresh: async () => {},
    document: {},
    window: {
      Nd2InitialShadingPrompt: {
        canonicalKey: item => item.resolved_path || item.path,
        resolveChoices: async () => ({ choices: { '/canon/e1.nd2': true, '/canon/e2.nd2': false } }),
      },
    },
    fetch: async (url, opts = {}) => {
      const body = opts.body ? JSON.parse(opts.body) : null;
      if (url === 'api/open/preflight') {
        return {
          ok: true,
          json: async () => ({
            items: [
              { path: '/d/cached.nd2', resolved_path: '/canon/cached.nd2', eligible: false },
              { path: '/d/ineligible.svs', resolved_path: '/canon/ineligible.svs', eligible: false },
              { path: '/d/e1.nd2', resolved_path: '/canon/e1.nd2', eligible: true },
              { path: '/d/./e1.nd2', resolved_path: '/canon/e1.nd2', eligible: true },
              { path: '/d/e2.nd2', resolved_path: '/canon/e2.nd2', eligible: true },
            ],
          }),
        };
      }
      if (url === 'api/open') {
        openedPayloads.push(body);
        return { ok: true, json: async () => ({ sid: 's' + openedPayloads.length }) };
      }
      return { ok: true, json: async () => ({}) };
    },
    Math, String, Array, Object, Promise, JSON, setInterval: () => 1, clearInterval() {},
  });
  vm.runInContext(openSection, ctx);
  await ctx.openMany(['/d/cached.nd2', '/d/ineligible.svs', '/d/e1.nd2', '/d/./e1.nd2', '/d/e2.nd2']);
  assert.deepEqual(
    JSON.parse(JSON.stringify(openedPayloads.map(p => [p.path, p.shadow_correction ?? false]))),
    [
      ['/d/cached.nd2', false],
      ['/d/ineligible.svs', false],
      ['/d/e1.nd2', true],
      ['/d/./e1.nd2', true],
      ['/d/e2.nd2', false],
    ]
  );

  // Guard against rapid + (#newtab) double-clicks is present in shell-v1.js
  assert.ok(shell.includes('let shellPicking = false;'));
  assert.ok(shell.includes('if (shellPicking) return;'));
})();

process.stdout.write(JSON.stringify({ ok: true }));
})().catch(e => { console.error(e); process.exit(1); });
"""
    res = run_node(script, STATIC, boot_code, check=True)
    assert json.loads(res.stdout) == {"ok": True}
