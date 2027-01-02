"""60 Hz native WKWebView telemetry, bookmark export, multi-plane, and raw pixel fidelity check in an isolated Agent window."""

from __future__ import annotations

import contextlib
import importlib.util
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
import traceback
import urllib.parse
import urllib.request
from pathlib import Path

os.environ["ND2WSI_DISABLE_UPDATES"] = "1"
os.environ["ND2WSI_APP_NAME"] = "nd2wsi-viewer Enhance2x Beta QA"

if importlib.util.find_spec("nd2wsi") is None:
    _ROOT = Path(__file__).resolve().parents[1]
    if str(_ROOT) not in sys.path:
        sys.path.insert(0, str(_ROOT))

import numpy as np  # noqa: E402
import tifffile  # noqa: E402
import webview  # noqa: E402

import nd2wsi  # noqa: E402
from nd2wsi import app  # noqa: E402
from nd2wsi.convert import ensure_cache, existing_cache_store  # noqa: E402
from nd2wsi.window_sessions import create_window_session  # noqa: E402

qa = Path(os.environ["ASTROMAP_QA_ROOT"]).resolve()
report_path = qa / os.environ.get("ASTROMAP_QA_REPORT", "native-enhance2x-beta.json")
session = create_window_session("agent", qa / "sessions")
cleanroom_support = session.root / "cleanroom_app_support"
cleanroom_support.mkdir(parents=True, exist_ok=False)
os.environ["ND2WSI_APP_SUPPORT_DIR"] = str(cleanroom_support)
os.environ["ND2WSI_UI_SETTINGS_ROOT"] = str(cleanroom_support / "ui-settings")
os.environ["ND2WSI_UI_SETTINGS_PATH"] = str(cleanroom_support / "ui-settings" / "ui-settings.json")
os.environ["ND2WSI_LUT_SETTINGS_ROOT"] = str(cleanroom_support / "lut-settings")
os.environ["ND2WSI_RENDERER_STATE_ROOT"] = str(cleanroom_support / "renderer-state")
os.environ["ND2WSI_LOG_FILE"] = str(cleanroom_support / "viewer.log")
api, window = app.create_app_window(None, window_session=session)
report: dict = {
    "ok": False,
    "package_version": nd2wsi.__version__,
    "module": nd2wsi.__file__,
    "session": session.as_dict(),
    "cleanroom_isolation": {
        "fresh_empty_app_support": True,
        "app_support_dir": str(cleanroom_support),
    },
}
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def check(value, message: str) -> None:
    if not value:
        raise AssertionError(message)


def wait_js(expression: str, timeout: float = 60.0):
    start = time.monotonic()
    last = None
    while time.monotonic() - start < timeout:
        try:
            last = window.evaluate_js(expression)
            if last:
                return last
        except Exception as exc:
            last = str(exc)
        time.sleep(0.08)
    raise TimeoutError(f"{expression}: {last}")


def _clone_file(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if sys.platform == "darwin":
        res = subprocess.run(["cp", "-c", str(src), str(dst)], capture_output=True)
        if res.returncode == 0:
            return
    shutil.copy2(src, dst)


def _clone_tree(src_dir: Path, dst_dir: Path) -> None:
    if sys.platform == "darwin":
        res = subprocess.run(["cp", "-Rc", str(src_dir), str(dst_dir)], capture_output=True)
        if res.returncode == 0:
            return
    shutil.copytree(src_dir, dst_dir, dirs_exist_ok=True)


def _prepare_private_slide(raw_input: Path | None) -> Path:
    slides_dir = session.exports_root / "slides"
    slides_dir.mkdir(parents=True, exist_ok=True)
    if raw_input is None or not raw_input.is_file():
        private_slide = slides_dir / "synthetic_enhance2x.ome.tif"
        if not private_slide.is_file():
            rng = np.random.default_rng(20270102)
            yy, xx = np.mgrid[0:1535, 0:1823].astype(np.float32)
            haze0 = 2600.0 * np.exp(-((xx - 960.0) ** 2 + (yy - 760.0) ** 2) / (2.0 * 540.0**2))
            haze1 = 2200.0 * np.exp(-((xx - 1024.0) ** 2 + (yy - 512.0) ** 2) / (2.0 * 480.0**2))
            p0 = 180.0 + haze0
            p1 = 150.0 + haze1
            cx_list = rng.uniform(120.0, 1703.0, size=220).astype(np.float32)
            cy_list = rng.uniform(120.0, 1415.0, size=220).astype(np.float32)
            amp0_list = rng.uniform(8000.0, 34000.0, size=220).astype(np.float32)
            amp1_list = rng.uniform(6000.0, 30000.0, size=220).astype(np.float32)
            sig_list = rng.uniform(1.7, 4.8, size=220).astype(np.float32)
            for cx_i, cy_i, a0, a1, sg in zip(cx_list, cy_list, amp0_list, amp1_list, sig_list):
                rad = int(np.ceil(sg * 4.0)) + 2
                x_lo, x_hi = max(0, int(cx_i) - rad), min(1823, int(cx_i) + rad + 1)
                y_lo, y_hi = max(0, int(cy_i) - rad), min(1535, int(cy_i) + rad + 1)
                sy, sx = np.mgrid[y_lo:y_hi, x_lo:x_hi].astype(np.float32)
                g = np.exp(-((sx - cx_i) ** 2 + (sy - cy_i) ** 2) / (2.0 * sg**2))
                p0[y_lo:y_hi, x_lo:x_hi] += a0 * g
                p1[y_lo:y_hi, x_lo:x_hi] += a1 * g
            ch0 = np.clip(np.rint(p0), 0, 62000).astype(np.uint16)
            ch1 = np.clip(np.rint(p1), 0, 62000).astype(np.uint16)
            tifffile.imwrite(
                private_slide,
                np.stack([ch0, ch1], axis=0),
                ome=True,
                tile=(256, 256),
                photometric="minisblack",
                metadata={
                    "axes": "CYX",
                    "PhysicalSizeX": 0.325,
                    "PhysicalSizeXUnit": "µm",
                    "PhysicalSizeY": 0.325,
                    "PhysicalSizeYUnit": "µm",
                    "Channel": {"Name": ["DAPI", "GFP"]},
                },
            )
        return private_slide

    resolved = raw_input.resolve()
    exports_resolved = session.exports_root.resolve()
    if resolved.is_relative_to(exports_resolved):
        private_slide = resolved
    else:
        private_slide = slides_dir / resolved.name
        if not private_slide.exists():
            _clone_file(resolved, private_slide)
        # Only reuse an already-isolated temp cache tree (never copy from user research folders).
        sibling_cache = resolved.parent / "nd2wsi"
        if (
            str(resolved).startswith(("/tmp/", "/private/tmp/", "/var/folders/"))
            and sibling_cache.is_dir()
            and not (slides_dir / "nd2wsi").exists()
        ):
            _clone_tree(sibling_cache, slides_dir / "nd2wsi")
    if private_slide.suffix.lower() in (".nd2", ".czi", ".lif"):
        if existing_cache_store(private_slide, read_only=True) is None:
            ensure_cache(private_slide)
    return private_slide


def run_checks_on_window() -> None:
    from nd2wsi.enhance_cache import managed_enhance2x_dir

    # 1. T1 — Empty-boot BOOT_HTML Agent session & visual identity gate (before opening any slide)
    context = api.window_context()
    check(context["role"] == "agent" and context["id"] == session.id, "wrong window role")
    window.show()
    wait_js("!!window.pywebview?.api")
    boot_gate = wait_js(
        """(() => {
  const menu = document.getElementById('window-menu');
  const badge = document.getElementById('window-identity');
  if (!menu || !badge || menu.hidden || !badge.textContent.startsWith('Agent · ')) return null;
  const r = badge.getBoundingClientRect();
  return {
  label: badge.textContent,
  hidden: menu.hidden,
  docTitle: document.title,
  dpr: window.devicePixelRatio || 1,
  rect: [Math.round(r.width), Math.round(r.height), Math.round(r.top), Math.round(window.innerWidth - r.right)],
  };
  })()
""",
        timeout=15.0,
    )
    check(
        boot_gate["label"] == f"Agent · {session.id[:6]}" and boot_gate["rect"][0] > 40,
        f"boot.html Agent badge not visibly rendered: {boot_gate}",
    )
    deadline = time.monotonic() + 15.0
    session_rec = {}
    while time.monotonic() < deadline:
        session_rec = json.loads((session.root / "session.json").read_text(encoding="utf-8"))
        if session_rec.get("state") == "ready" and session_rec.get("endpoint"):
            break
        time.sleep(0.1)
    check(
        session_rec.get("state") == "ready" and str(session_rec.get("endpoint", "")).startswith("http://127.0.0.1:"),
        f"Empty-boot Agent session did not reach ready endpoint: {session_rec}",
    )
    boot_endpoint = session_rec["endpoint"]
    with opener.open(boot_endpoint + "api/slides", timeout=5) as resp:
        check(json.load(resp) == {"slides": []}, "Expected empty slide list at boot")
    report["t1_boot_gate"] = {
        "badge": boot_gate,
        "state": session_rec["state"],
        "endpoint": boot_endpoint,
        "displays_tested_dpr": boot_gate["dpr"],
    }

    # 2. Open private slide copy inside session.exports_root
    raw_env = os.environ.get("ASTROMAP_QA_INPUT")
    raw_source = Path(raw_env) if raw_env else (qa.parent / "docs/example_tissue.nd2")
    private_slide = _prepare_private_slide(raw_source if raw_source.is_file() else None)
    t_open0 = time.monotonic()
    url = api.open_path(str(private_slide))
    check(url == boot_endpoint, f"Agent server endpoint changed on open: {url} != {boot_endpoint} ({api._status})")
    window.load_url(url)
    wait_js(
        """(() => {
  const f = document.querySelector('#frames iframe.active');
  const s = f?.contentWindow?.nd2ViewerState;
  const item = s?.viewer?.world?.getItemAt(0);
  return !!(s && s.info && s.annReady && item && item.getFullyLoaded());
  })()
""",
        timeout=90.0,
    )
    open_ms = round((time.monotonic() - t_open0) * 1000, 1)
    window.evaluate_js(
        """(() => {
          const bind = (w, key) => {
            if (!w || w[key]) return;
            w[key] = [];
            w.addEventListener('error', (e) => w[key].push({ kind: 'error', message: String(e?.message || e), stack: String(e?.error?.stack || '') }));
            w.addEventListener('unhandledrejection', (e) => {
              const r = e?.reason;
              w[key].push({ kind: 'unhandledrejection', message: String(r?.message || r), stack: String(r?.stack || '') });
            });
          };
          bind(window, '__qaShellErrors');
          bind(document.querySelector('#frames iframe.active')?.contentWindow, '__qaPaneErrors');
          return true;
        })()"""
    )
    slides = json.load(opener.open(url + "api/slides", timeout=5))["slides"]
    sid = slides[0]["sid"]
    slide_base = f"{url}s/{urllib.parse.quote(sid, safe='')}/"
    info = json.load(opener.open(slide_base + "api/info", timeout=5))
    check(info.get("window", {}).get("id") == session.id, "Slide info window ID mismatch")
    report["slide"] = {
        "name": info["name"],
        "dimensions": [info["width"], info["height"]],
        "channels": len(info["channels"]),
        "dtype": info["dtype"],
        "levels": len(info["levels"]),
        "open_ms": open_ms,
    }

    # 3. T2 — Enhance 2x v2 lifecycle (cancel cleanliness if cold, full bake, SQLite meta, rapid double-toggle)
    enh_status = json.load(opener.open(slide_base + "api/enhance2x/status", timeout=5))
    check(enh_status.get("supported") is True, f"Enhance 2x unsupported: {enh_status}")
    check(enh_status.get("write_allowed") is True, f"Private exports_root cache denied write_allowed: {enh_status}")
    enh_dir = managed_enhance2x_dir(private_slide)
    cancel_verified = False
    bake_sec = 0.0
    if not enh_status.get("baked"):
        # Exercise cancel mid-build and verify zero .tmp-*.part leftovers
        start_req = urllib.request.Request(
            slide_base + "api/enhance2x/start",
            data=json.dumps({"generation": enh_status["generation"]}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        opener.open(start_req, timeout=10).read()
        time.sleep(0.25)
        cancel_req = urllib.request.Request(
            slide_base + "api/enhance2x/cancel",
            data=json.dumps({"generation": enh_status["generation"]}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        opener.open(cancel_req, timeout=10).read()
        cancel_deadline = time.monotonic() + 20.0
        while time.monotonic() < cancel_deadline:
            st_c = json.load(opener.open(slide_base + "api/enhance2x/status", timeout=5))
            if st_c.get("state") in ("cancelled", "idle"):
                break
            time.sleep(0.1)
        leftover_parts = list(enh_dir.glob("*.part")) if enh_dir.is_dir() else []
        check(not leftover_parts, f"Cancelled Enhance 2x build left partial files: {leftover_parts}")
        cancel_verified = True

        # Now run full bake to 100%
        t_bake0 = time.monotonic()
        start_req2 = urllib.request.Request(
            slide_base + "api/enhance2x/start",
            data=json.dumps({"generation": enh_status["generation"]}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        opener.open(start_req2, timeout=10).read()
        bake_deadline = time.monotonic() + 360.0
        while time.monotonic() < bake_deadline:
            enh_status = json.load(opener.open(slide_base + "api/enhance2x/status", timeout=5))
            if enh_status.get("baked") and enh_status.get("state") in ("ready", "idle"):
                break
            if enh_status.get("state") == "failed":
                raise RuntimeError(f"Enhance 2x build failed: {enh_status}")
            time.sleep(0.35)
        bake_sec = round(time.monotonic() - t_bake0, 2)
    check(enh_status.get("baked") is True, f"Enhance 2x did not finish baking: {enh_status}")

    # Inspect read-only SQLite meta schema & size
    enh_files = sorted(enh_dir.glob("*.enhance2x")) if enh_dir.is_dir() else []
    check(len(enh_files) >= 1, f"Expected .enhance2x SQLite file under {enh_dir}")
    enh_db = enh_files[0]
    cache_mb = round(enh_db.stat().st_size / (1024 * 1024), 2)
    with contextlib.closing(
        sqlite3.connect(f"file:{urllib.parse.quote(str(enh_db))}?mode=ro", uri=True)
    ) as conn:
        meta_rows = dict(conn.execute("SELECT key, value FROM meta").fetchall())
        tile_rows = int(conn.execute("SELECT COUNT(*) FROM tiles").fetchone()[0])
    check(meta_rows.get("schema") == "nd2wsi-enhance2x/2", f"Unexpected Enhance 2x schema: {meta_rows}")
    check(meta_rows.get("complete") in ("true", "1") and tile_rows > 0, f"Incomplete Enhance 2x SQLite DB: {meta_rows}, tiles={tile_rows}")

    # Sync viewer pane to current Enhance 2x status and verify rapid back-to-back toggle consistency
    window.evaluate_js(
        """(() => {
          const v = document.querySelector('#frames iframe.active').contentWindow;
          v.__qaEnhSync = null;
          Promise.resolve().then(() => v.syncEnhance2xStatus(true)).then(
            (st) => { v.__qaEnhSync = { ok: true, state: st?.state || null }; },
            (err) => { v.__qaEnhSync = { ok: false, error: String(err?.stack || err) }; }
          );
          return true;
        })()"""
    )
    enh_sync = wait_js("document.querySelector('#frames iframe.active').contentWindow.__qaEnhSync", timeout=15.0)
    check(enh_sync.get("ok") is True, f"syncEnhance2xStatus rejected: {enh_sync}")
    rapid_toggle = window.evaluate_js(
        """(() => {
  const v = document.querySelector('#frames iframe.active').contentWindow;
  const before = Boolean(v.nd2ViewerState.enhance2x);
  const t0 = v.performance.now();
  v.toggleEnhance2xBaked();
  v.toggleEnhance2xBaked();
  const dtMs = Number((v.performance.now() - t0).toFixed(3));
  return { before, after: Boolean(v.nd2ViewerState.enhance2x), dt_ms: dtMs };
  })()
"""
    )
    check(rapid_toggle["before"] == rapid_toggle["after"], f"Rapid double-toggle drifted state: {rapid_toggle}")
    time.sleep(0.25)
    report["t2_enhance2x_lifecycle"] = {
        "status": enh_status,
        "cancel_clean_verified": cancel_verified,
        "bake_sec": bake_sec,
        "cache_mb": cache_mb,
        "schema": meta_rows.get("schema"),
        "complete": meta_rows.get("complete") in ("true", "1"),
        "sqlite_tile_rows": tile_rows,
        "rapid_double_toggle": rapid_toggle,
    }

    def set_enhance_mode(enabled: bool) -> dict:
        cur = json.load(opener.open(slide_base + "api/enhance2x/status", timeout=5))
        tog_req = urllib.request.Request(
            slide_base + "api/enhance2x/toggle",
            data=json.dumps({"generation": cur["generation"], "enabled": enabled}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        st_after = json.load(opener.open(tog_req, timeout=10))
        window.evaluate_js(
            f"""(() => {{
  const v = document.querySelector('#frames iframe.active').contentWindow;
  v.__qaModeDone = false;
  v.applyEnhance2xPayload({json.dumps(st_after)}, {{ silent: true, wasBuilding: false }});
  const start = v.performance.now();
  let stable = 0;
  const poll = () => {{
  const item = v.nd2ViewerState.viewer.world.getItemAt(0);
  if (item && item.getFullyLoaded() && !v.nd2ViewerState.viewer.isAnimating()) stable++;
  else stable = 0;
  if (stable >= 4 || v.performance.now() - start > 15000) {{
  v.__qaModeDone = {{ settle_ms: Math.round(v.performance.now() - start), stable }};
  }} else {{
  v.requestAnimationFrame(poll);
  }}
  }};
  v.requestAnimationFrame(poll);
  return true;
  }})()
"""
        )
        return wait_js("document.querySelector('#frames iframe.active').contentWindow.__qaModeDone", timeout=20.0)

    # 4. T3 — Calibrated Post-Draw Sub-Pixel Registration Across 6-Reversal 20%<->363%<->400% Seam Trajectory (OFF vs ON)
    set_enhance_mode(False)
    window.evaluate_js(
        """(() => {
          const v = document.querySelector('#frames iframe.active').contentWindow;
          v.__qaAnchor = null;
          (async () => {
            const state = v.nd2ViewerState;
            const viewer = state.viewer;
            const vp = viewer.viewport;
            const info = state.info;
            const W0 = info.width, H0 = info.height, tileSz = info.tileSize || 512;
            const dpr = v.devicePixelRatio || 1;
            const pdr = v.OpenSeadragon.pixelDensityRatio || dpr;
            const raf = () => new Promise(r => v.requestAnimationFrame(r));
            const waitLoaded = async (maxFrames = 300) => {
              let stable = 0;
              for (let k = 0; k < maxFrames; k++) {
                await raf();
                const it = viewer.world.getItemAt(0);
                if (it && it.getFullyLoaded() && !viewer.isAnimating()) stable++; else stable = 0;
                if (stable >= 4) break;
              }
            };
            vp.setRotation(0, true);
            vp.setFlip(false);
            vp.goHome(true);
            await waitLoaded(300);

            const canvas = viewer.drawer?.canvas || v.document.querySelector('.openseadragon-canvas canvas');
            const ctx = canvas.getContext('2d');
            const marginX = Math.min(Math.round(W0 * 0.12), Math.max(96, Math.round(W0 * 0.08)));
            const marginY = Math.min(Math.round(H0 * 0.12), Math.max(96, Math.round(H0 * 0.08)));
            const clampX = x => Math.max(marginX, Math.min(W0 - marginX, Math.round(x)));
            const clampY = y => Math.max(marginY, Math.min(H0 - marginY, Math.round(y)));
            const seamDist = (x, y) => {
              let dx = 999999, dy = 999999;
              if (W0 > tileSz + 2 * marginX) {
                const kx = Math.max(1, Math.min(Math.floor((W0 - 1) / tileSz), Math.round(x / tileSz)));
                dx = Math.abs(x - kx * tileSz);
              }
              if (H0 > tileSz + 2 * marginY) {
                const ky = Math.max(1, Math.min(Math.floor((H0 - 1) / tileSz), Math.round(y / tileSz)));
                dy = Math.abs(y - ky * tileSz);
              }
              return Math.min(dx, dy);
            };

            const candMap = new Map();
            const addCand = (x, y) => {
              const cx = clampX(x), cy = clampY(y);
              candMap.set(cx + ',' + cy, [cx, cy]);
            };
            for (let gy = 0; gy <= 12; gy++) {
              for (let gx = 0; gx <= 12; gx++) {
                const ix = marginX + (W0 - 2 * marginX) * (gx / 12);
                const iy = marginY + (H0 - 2 * marginY) * (gy / 12);
                addCand(ix, iy);
                if (W0 > tileSz + 2 * marginX) {
                  const kx = Math.max(1, Math.min(Math.floor((W0 - 1) / tileSz), Math.round(ix / tileSz)));
                  addCand(kx * tileSz + 18, iy);
                  addCand(kx * tileSz - 18, iy);
                }
                if (H0 > tileSz + 2 * marginY) {
                  const ky = Math.max(1, Math.min(Math.floor((H0 - 1) / tileSz), Math.round(iy / tileSz)));
                  addCand(ix, ky * tileSz + 18);
                }
              }
            }

            const ovScratch = v.document.createElement('canvas');
            ovScratch.width = canvas.width;
            ovScratch.height = canvas.height;
            const ovCtx = ovScratch.getContext('2d', { willReadFrequently: true });
            ovCtx.drawImage(canvas, 0, 0);
            const ovRgba = ovCtx.getImageData(0, 0, canvas.width, canvas.height).data;
            const cw = canvas.width, ch = canvas.height;

            const overviewScored = [];
            for (const [ix, iy] of candMap.values()) {
              const pt = vp.pixelFromPoint(vp.imageToViewportCoordinates(new v.OpenSeadragon.Point(ix, iy)), true).times(pdr);
              const px0 = Math.round(pt.x) - 10, py0 = Math.round(pt.y) - 10;
              if (px0 < 0 || py0 < 0 || px0 + 21 > cw || py0 + 21 > ch) continue;
              const patchL = new Float32Array(21 * 21);
              let lumSum = 0, nb = 0, sat = 0;
              for (let py = 0; py < 21; py++) {
                const rowBase = ((py0 + py) * cw + px0) * 4;
                for (let px = 0; px < 21; px++) {
                  const o = rowBase + px * 4;
                  const lum = 0.2126 * ovRgba[o] + 0.7152 * ovRgba[o + 1] + 0.0722 * ovRgba[o + 2];
                  patchL[py * 21 + px] = lum;
                  if (lum > 2) nb++;
                  if (lum >= 248 || ovRgba[o] >= 252 || ovRgba[o + 1] >= 252 || ovRgba[o + 2] >= 252) sat++;
                  lumSum += lum;
                }
              }
              if (nb < 12) continue;
              let sxx = 0, syy = 0, sxy = 0;
              for (let py = 1; py < 20; py++) {
                for (let px = 1; px < 20; px++) {
                  const gx = patchL[py * 21 + (px + 1)] - patchL[py * 21 + (px - 1)];
                  const gy = patchL[(py + 1) * 21 + px] - patchL[(py - 1) * 21 + px];
                  sxx += gx * gx; syy += gy * gy; sxy += gx * gy;
                }
              }
              const tr = sxx + syy;
              const detTerm = Math.sqrt(Math.max(0, (sxx - syy) * (sxx - syy) + 4 * sxy * sxy));
              const lambdaMin = 0.5 * Math.max(0, tr - detTerm) / (19 * 19);
              const sd = seamDist(ix, iy);
              const seamBonus = sd <= 32 ? 1.35 : 1.0;
              const satFracOv = sat / (21 * 21);
              const satWeightOv = satFracOv > 0.12 ? 0.08 : (1.0 - 0.5 * satFracOv);
              const ovScore = satWeightOv * seamBonus * (Math.sqrt(lambdaMin) * 400 + nb * 8 + lumSum / (21 * 21));
              overviewScored.push({ cx: ix, cy: iy, ovScore, sd });
            }
            overviewScored.sort((a, b) => b.ovScore - a.ovScore);
            const probeList = [];
            for (const c of overviewScored) {
              if (probeList.every(p => Math.hypot(p.cx - c.cx, p.cy - c.cy) >= 48)) {
                probeList.push(c);
                if (probeList.length >= 8) break;
              }
            }
            if (!probeList.length) probeList.push({ cx: clampX(W0 * 0.51), cy: clampY(H0 * 0.49), ovScore: 0, sd: seamDist(W0 * 0.51, H0 * 0.49) });

            // Verify 2D structure-tensor trackability, 1px drop & global [-12..+12]^2 sidelobe uniqueness at settled 363% L0
            const P_CHK = 64, R_CHK = 12, W_CHK = P_CHK + 2 * R_CHK;
            const chkScratch = v.document.createElement('canvas');
            chkScratch.width = W_CHK;
            chkScratch.height = W_CHK;
            const chkCtx = chkScratch.getContext('2d', { willReadFrequently: true });
            let best = null;
            for (const cand of probeList) {
              vp.panTo(vp.imageToViewportCoordinates(new v.OpenSeadragon.Point(cand.cx, cand.cy)), true);
              vp.zoomTo(vp.imageToViewportZoom(3.63 / dpr), null, true);
              await waitLoaded(240);
              let pt = vp.pixelFromPoint(vp.imageToViewportCoordinates(new v.OpenSeadragon.Point(cand.cx, cand.cy)), true).times(pdr);
              let x0 = Math.round(pt.x) - (W_CHK >> 1), y0 = Math.round(pt.y) - (W_CHK >> 1);
              if (x0 < 0 || y0 < 0 || x0 + W_CHK > canvas.width || y0 + W_CHK > canvas.height) continue;
              chkCtx.clearRect(0, 0, W_CHK, W_CHK);
              chkCtx.drawImage(canvas, x0, y0, W_CHK, W_CHK, 0, 0, W_CHK, W_CHK);
              let rgba = chkCtx.getImageData(0, 0, W_CHK, W_CHK).data;
              const lum = new Float32Array(W_CHK * W_CHK);
              let nb = 0;
              for (let i = 0, j = 0; i < rgba.length; i += 4, j++) {
                const val = 0.2126 * rgba[i] + 0.7152 * rgba[i + 1] + 0.0722 * rgba[i + 2];
                lum[j] = val;
                if (val > 2) nb++;
              }
              let gSumW = 0, gSumX = 0, gSumY = 0;
              for (let y = 1; y < W_CHK - 1; y++) {
                for (let x = 1; x < W_CHK - 1; x++) {
                  const gx = lum[y * W_CHK + (x + 1)] - lum[y * W_CHK + (x - 1)];
                  const gy = lum[(y + 1) * W_CHK + x] - lum[(y - 1) * W_CHK + x];
                  const gw = gx * gx + gy * gy;
                  gSumW += gw;
                  gSumX += gw * x;
                  gSumY += gw * y;
                }
              }
              if (gSumW > 1e-2) {
                const offBx = (gSumX / gSumW) - (W_CHK * 0.5);
                const offBy = (gSumY / gSumW) - (W_CHK * 0.5);
                if (Math.hypot(offBx, offBy) >= 1.5) {
                  cand.cx = clampX(cand.cx + offBx / 3.63);
                  cand.cy = clampY(cand.cy + offBy / 3.63);
                  cand.sd = seamDist(cand.cx, cand.cy);
                  vp.panTo(vp.imageToViewportCoordinates(new v.OpenSeadragon.Point(cand.cx, cand.cy)), true);
                  await waitLoaded(60);
                  pt = vp.pixelFromPoint(vp.imageToViewportCoordinates(new v.OpenSeadragon.Point(cand.cx, cand.cy)), true).times(pdr);
                  x0 = Math.round(pt.x) - (W_CHK >> 1);
                  y0 = Math.round(pt.y) - (W_CHK >> 1);
                  if (x0 < 0 || y0 < 0 || x0 + W_CHK > canvas.width || y0 + W_CHK > canvas.height) continue;
                  chkCtx.clearRect(0, 0, W_CHK, W_CHK);
                  chkCtx.drawImage(canvas, x0, y0, W_CHK, W_CHK, 0, 0, W_CHK, W_CHK);
                  rgba = chkCtx.getImageData(0, 0, W_CHK, W_CHK).data;
                  nb = 0;
                  for (let i = 0, j = 0; i < rgba.length; i += 4, j++) {
                    const val = 0.2126 * rgba[i] + 0.7152 * rgba[i + 1] + 0.0722 * rgba[i + 2];
                    lum[j] = val;
                    if (val > 2) nb++;
                  }
                }
              }
              let sum = 0, satL0 = 0;
              const tpl = new Float32Array(P_CHK * P_CHK);
              for (let y = 0; y < P_CHK; y++) {
                for (let x = 0; x < P_CHK; x++) {
                  const idxW = (y + R_CHK) * W_CHK + (x + R_CHK);
                  const val = lum[idxW];
                  tpl[y * P_CHK + x] = val;
                  sum += val;
                  const ro = idxW * 4;
                  if (val >= 248 || rgba[ro] >= 252 || rgba[ro + 1] >= 252 || rgba[ro + 2] >= 252) satL0++;
                }
              }
              const satFracL0 = satL0 / (P_CHK * P_CHK);
              const mean = sum / (P_CHK * P_CHK);
              let varSum = 0;
              for (let i = 0; i < tpl.length; i++) {
                const dv = tpl[i] - mean;
                varSum += dv * dv;
              }
              const stdLum = Math.sqrt(varSum / (P_CHK * P_CHK));
              let sxx = 0, syy = 0, sxy = 0;
              for (let y = 1; y < P_CHK - 1; y++) {
                for (let x = 1; x < P_CHK - 1; x++) {
                  const gx = tpl[y * P_CHK + (x + 1)] - tpl[y * P_CHK + (x - 1)];
                  const gy = tpl[(y + 1) * P_CHK + x] - tpl[(y - 1) * P_CHK + x];
                  sxx += gx * gx; syy += gy * gy; sxy += gx * gy;
                }
              }
              const nGrad = (P_CHK - 2) * (P_CHK - 2);
              const tr = (sxx + syy) / nGrad;
              const detT = Math.sqrt(Math.max(0, ((sxx - syy) / nGrad) ** 2 + 4 * (sxy / nGrad) ** 2));
              const lambdaMinL0 = 0.5 * Math.max(0, tr - detT);
              const corrAt = (dx, dy) => {
                if (!(varSum > 1e-3)) return 0;
                let sSum = 0;
                for (let y = 0; y < P_CHK; y++) {
                  const rOff = (y + R_CHK + dy) * W_CHK + (R_CHK + dx);
                  for (let x = 0; x < P_CHK; x++) sSum += lum[rOff + x];
                }
                const sMean = sSum / (P_CHK * P_CHK);
                let num = 0, den = 0;
                for (let y = 0; y < P_CHK; y++) {
                  const rOff = (y + R_CHK + dy) * W_CHK + (R_CHK + dx);
                  const tOff = y * P_CHK;
                  for (let x = 0; x < P_CHK; x++) {
                    const dv = lum[rOff + x] - sMean;
                    num += (tpl[tOff + x] - mean) * dv;
                    den += dv * dv;
                  }
                }
                return den > 1e-3 ? num / Math.sqrt(varSum * den) : 0;
              };
              const max1PxNeighborCorr = Math.max(corrAt(1, 0), corrAt(-1, 0), corrAt(0, 1), corrAt(0, -1));
              const drop1Px = Math.max(0, 1.0 - max1PxNeighborCorr);
              let maxSidelobeCorr = -1;
              for (let dy = -R_CHK; dy <= R_CHK; dy++) {
                for (let dx = -R_CHK; dx <= R_CHK; dx++) {
                  if (dx * dx + dy * dy < 16) continue;
                  const cVal = corrAt(dx, dy);
                  if (cVal > maxSidelobeCorr) maxSidelobeCorr = cVal;
                }
              }
              const sidelobeMargin = Math.max(0, 1.0 - maxSidelobeCorr);
              const seamWeight = cand.sd <= 32 ? 1.35 : 1.0;
              const uniqWeight = sidelobeMargin >= 0.015 ? 1.0 : 0.01;
              const satWeightL0 = satFracL0 > 0.10 ? 0.05 : (1.0 - 0.6 * satFracL0);
              const l0Score = (nb >= 64 && stdLum >= 1.5 ? 1 : 0.01) * satWeightL0 * uniqWeight * seamWeight * (
                Math.sqrt(lambdaMinL0) * 200 + stdLum * 5 + drop1Px * 500 + sidelobeMargin * 300
              );
              if (!best || l0Score > best.score) {
                best = {
                  cx: cand.cx,
                  cy: cand.cy,
                  score: Number(l0Score.toFixed(3)),
                  non_black: nb,
                  std_lum: Number(stdLum.toFixed(3)),
                  lambda_min_l0: Number(lambdaMinL0.toFixed(4)),
                  zncc_1px_drop: Number(drop1Px.toFixed(6)),
                  zncc_sidelobe_margin: Number(sidelobeMargin.toFixed(5)),
                  nearest_tile_seam_dist_l0_px: Number(cand.sd.toFixed(1)),
                };
              }
            }
            v.__qaAnchor = best || { error: 'No trackable L0 tissue anchor found' };
          })().catch(err => { v.__qaAnchor = { error: String(err?.stack || err) }; });
          return true;
        })()"""
    )
    anchor = wait_js("document.querySelector('#frames iframe.active').contentWindow.__qaAnchor", timeout=45.0)
    check(
        "error" not in anchor
        and anchor.get("non_black", 0) >= 64
        and anchor.get("std_lum", 0.0) >= 1.5
        and anchor.get("lambda_min_l0", 0.0) > 0.05
        and anchor.get("zncc_1px_drop", 0.0) >= 0.0005
        and anchor.get("zncc_sidelobe_margin", 0.0) >= 0.015,
        f"Failed to validate globally unique 2D-trackable L0 tissue anchor texture before T3 registration: {anchor}",
    )
    anchor_cx, anchor_cy = float(anchor["cx"]), float(anchor["cy"])

    sweep_js = """(modeLabel, anchorCx, anchorCy) => {
  const v = document.querySelector('#frames iframe.active').contentWindow;
  v.__qaSweepResult = null;
  (async () => {
  const state = v.nd2ViewerState;
  const viewer = state.viewer;
  const vp = viewer.viewport;
  const info = state.info;
  const W0 = info.width, H0 = info.height, tileSz = info.tileSize;
  const dpr = v.devicePixelRatio || 1;
  const raf = () => new Promise(r => v.requestAnimationFrame(r));
  const waitSettled = async (limitMs = 10000) => {
  const t0 = v.performance.now();
  let stable = 0;
  while (v.performance.now() - t0 < limitMs) {
  await raf();
  const it = viewer.world.getItemAt(0);
  if (it && it.getFullyLoaded() && !viewer.isAnimating()) stable++;
  else stable = 0;
  if (stable >= 3) return Math.round(v.performance.now() - t0);
  }
  return Math.round(v.performance.now() - t0);
  };
  const devZoomToVp = dz => vp.imageToViewportZoom(dz / dpr);
  v.applyMaxZoomLimit(400, { persist: false, toast: false });
  vp.setRotation(0, true);
  vp.setFlip(false);
  const cx = anchorCx, cy = anchorCy;
  vp.panTo(vp.imageToViewportCoordinates(new v.OpenSeadragon.Point(cx, cy)), true);
  vp.zoomTo(devZoomToVp(0.21), null, true);
  await waitSettled(10000);
  const getOsdCanvas = () => viewer.drawer?.canvas || v.document.querySelector('.openseadragon-canvas canvas');
  const sampleCenterLum = () => {
  const canvas = getOsdCanvas();
  const ctx2d = canvas.getContext('2d');
  const h = 48;
  const pcx = Math.floor(canvas.width / 2), pcy = Math.floor(canvas.height / 2);
  const d = ctx2d.getImageData(Math.max(0, pcx - h), Math.max(0, pcy - h), h * 2, h * 2).data;
  let sumW = 0, sumX = 0, sumY = 0, nonBlack = 0;
  for (let py = 0; py < h * 2; py++) {
  for (let px = 0; px < h * 2; px++) {
  const o = (py * h * 2 + px) * 4;
  const lum = 0.2126 * d[o] + 0.7152 * d[o + 1] + 0.0722 * d[o + 2];
  if (lum > 2) nonBlack++;
  sumW += lum;
  sumX += lum * (px - h);
  sumY += lum * (py - h);
  }
  }
  return {
  mean_lum: Number((sumW / (h * 2 * h * 2)).toFixed(2)),
  centroid: sumW > 0 ? [Number((sumX / sumW).toFixed(3)), Number((sumY / sumW).toFixed(3))] : [0, 0],
  non_black: nonBlack,
  };
  };
  vp.zoomTo(devZoomToVp(0.95), null, true);
  await waitSettled(8000);
  const lum95 = sampleCenterLum().mean_lum;
  vp.zoomTo(devZoomToVp(1.05), null, true);
  await waitSettled(8000);
  const lum105 = sampleCenterLum().mean_lum;
  vp.zoomTo(devZoomToVp(1.40), null, true);
  const canvas140 = getOsdCanvas();
  const pdr140 = v.OpenSeadragon.pixelDensityRatio || dpr;
  const ew140 = canvas140.width / pdr140, eh140 = canvas140.height / pdr140;
  const dImg140 = vp.viewerElementToImageCoordinates(new v.OpenSeadragon.Point(ew140 * 0.80, eh140 * 0.80))
    .minus(vp.viewerElementToImageCoordinates(new v.OpenSeadragon.Point(ew140 * 0.50, eh140 * 0.50)));
  vp.panTo(vp.imageToViewportCoordinates(new v.OpenSeadragon.Point(cx - dImg140.x, cy - dImg140.y)), true);
  await waitSettled(8000);
  const ctx140 = canvas140.getContext('2d');
  const rw = Math.max(16, Math.min(80, Math.floor(canvas140.width * 0.2)));
  const rh = Math.max(16, Math.min(80, Math.floor(canvas140.height * 0.2)));
  const rx0 = Math.max(0, Math.min(canvas140.width - rw, Math.round(canvas140.width * 0.80 - rw / 2)));
  const ry0 = Math.max(0, Math.min(canvas140.height - rh, Math.round(canvas140.height * 0.80 - rh / 2)));
  const brData = ctx140.getImageData(rx0, ry0, rw, rh).data;
  let brMax = 0, brNonBlack = 0;
  for (let i = 0; i < brData.length; i += 4) {
  const m = Math.max(brData[i], brData[i + 1], brData[i + 2]);
  if (m > 2) brNonBlack++;
  if (m > brMax) brMax = m;
  }
  vp.panTo(vp.imageToViewportCoordinates(new v.OpenSeadragon.Point(cx, cy)), true);
  vp.zoomTo(devZoomToVp(0.21), null, true);
  await waitSettled(8000);
  const seamDx = Math.min(W0 * 0.22, tileSz * 0.65);
  const seamDy = Math.min(H0 * 0.22, tileSz * 0.65);
  const keyframes = [
  [0.20, cx, cy, 2],
  [3.63, cx + seamDx, cy - seamDy, 4],
  [4.00, cx + seamDx * 0.5, cy - seamDy * 0.5, 2],
  [0.20, cx - seamDx, cy + seamDy, 4],
  [3.63, cx + seamDx * 0.8, cy + seamDy * 0.7, 4],
  [4.00, cx - seamDx * 0.4, cy + seamDy * 0.6, 2],
  [0.20, cx + seamDx * 0.6, cy - seamDy * 0.8, 4],
  [4.00, cx - seamDx * 0.7, cy - seamDy * 0.5, 4],
  [0.20, cx - seamDx * 0.5, cy + seamDy * 0.5, 4],
  [3.63, cx, cy, 6],
  ];
  let totalFrames = 0;
  let visibleTilesSampled = 0;
  let drawListSource = 'empty';
  let mixedLevelFrames = 0;
  let levelTransitionFrames = 0;
  let prevLevelsSig = '';
  const distinctLevelsSet = new Set();
  let maxTilePosErrBackingPx = 0;
  let maxTileSizeErrBackingPx = 0;
  let worstFrame = null;
  let sketchUsedCount = 0;
  const measureFrame = (stepIdx) => {
  const item = viewer.world.getItemAt(0);
  const useUnderscore = !!(item?._lastDrawn?.length);
  const rawDrawn = (useUnderscore ? item._lastDrawn : item?.lastDrawn) || [];
  const drawn = rawDrawn.map(entry => entry?.tile || entry).filter(Boolean);
  if (!drawn.length) return [];
  if (drawListSource === 'empty') drawListSource = useUnderscore ? '_lastDrawn' : 'lastDrawn';
  totalFrames++;
  visibleTilesSampled += drawn.length;
  const pdr = v.OpenSeadragon.pixelDensityRatio || dpr;
  const levels = [...new Set(drawn.map(t => t.level))].sort((a, b) => a - b);
  for (const lv of levels) distinctLevelsSet.add(lv);
  const sig = levels.join(',');
  if (prevLevelsSig && sig !== prevLevelsSig) levelTransitionFrames++;
  prevLevelsSig = sig;
  if (levels.length > 1) mixedLevelFrames++;
  if (typeof viewer.drawer?._useSketch === 'function') {
  for (const t of drawn) {
  if (viewer.drawer._useSketch(t)) sketchUsedCount++;
  }
  }
  for (const t of drawn) {
  if (!t.position || !t.size) continue;
  const b = t.bounds;
  const tl = vp.pixelFromPoint(new v.OpenSeadragon.Point(b.x, b.y), true).times(pdr);
  const br = vp.pixelFromPoint(new v.OpenSeadragon.Point(b.x + b.width, b.y + b.height), true).times(pdr);
  const posErr = Math.hypot(t.position.x * pdr - tl.x, t.position.y * pdr - tl.y);
  const sizeErr = Math.hypot(t.size.x * pdr - (br.x - tl.x), t.size.y * pdr - (br.y - tl.y));
  const osdMax = item.source.maxLevel;
  const lvIdx = osdMax - t.level;
  const lvMeta = info.levels[lvIdx];
  if (lvMeta) {
  const ds = lvMeta.downsample;
  const x0 = (t.x * tileSz * ds) / W0;
  const y0 = (t.y * tileSz * ds) / W0;
  const x1 = (Math.min(lvMeta.width, (t.x + 1) * tileSz) * ds) / W0;
  const y1 = (Math.min(lvMeta.height, (t.y + 1) * tileSz) * ds) / W0;
  const l0Tl = vp.pixelFromPoint(new v.OpenSeadragon.Point(x0, y0), true).times(pdr);
  const l0Br = vp.pixelFromPoint(new v.OpenSeadragon.Point(x1, y1), true).times(pdr);
  const l0PosErr = Math.hypot(t.position.x * pdr - l0Tl.x, t.position.y * pdr - l0Tl.y);
  const l0SizeErr = Math.hypot(t.size.x * pdr - (l0Br.x - l0Tl.x), t.size.y * pdr - (l0Br.y - l0Tl.y));
  if (l0PosErr > maxTilePosErrBackingPx) {
  maxTilePosErrBackingPx = l0PosErr;
  worstFrame = { stepIdx, levels, tile: [t.level, t.x, t.y], l0PosErr: Number(l0PosErr.toFixed(4)), l0SizeErr: Number(l0SizeErr.toFixed(4)) };
  }
  if (l0SizeErr > maxTileSizeErrBackingPx) maxTileSizeErrBackingPx = l0SizeErr;
  }
  if (posErr > maxTilePosErrBackingPx) maxTilePosErrBackingPx = posErr;
  if (sizeErr > maxTileSizeErrBackingPx) maxTileSizeErrBackingPx = sizeErr;
  }
  return levels;
  };
  let postDrawCapturesCount = 0;
  let maxPostDrawLagBackingPx = 0;
  const captureCostsMs = [];
  const samplePostDrawLag = () => {
    const item = viewer.world.getItemAt(0);
    const useUnderscore = !!(item?._lastDrawn?.length);
    const rawDrawn = (useUnderscore ? item._lastDrawn : item?.lastDrawn) || [];
    const drawn = rawDrawn.map(entry => entry?.tile || entry).filter(Boolean);
    const pdr = v.OpenSeadragon.pixelDensityRatio || dpr;
    let frameMaxLag = 0;
    for (const t of drawn) {
      if (!t.position || !t.bounds) continue;
      const tl = vp.pixelFromPoint(new v.OpenSeadragon.Point(t.bounds.x, t.bounds.y), true).times(pdr);
      const lag = Math.hypot(t.position.x * pdr - tl.x, t.position.y * pdr - tl.y);
      if (lag > frameMaxLag) frameMaxLag = lag;
    }
    if (frameMaxLag > maxPostDrawLagBackingPx) maxPostDrawLagBackingPx = frameMaxLag;
    postDrawCapturesCount++;
    return frameMaxLag;
  };
  const runInNextPostDraw = (mutateFn, captureFn, timeoutMs = 5000) => new Promise((resolve, reject) => {
    let done = false;
    const timer = v.setTimeout(() => {
      if (done) return;
      done = true;
      viewer.removeHandler('update-viewport', handler);
      reject(new Error('Timed out waiting for OpenSeadragon update-viewport post-draw event'));
    }, timeoutMs);
    const handler = () => {
      if (done) return;
      done = true;
      v.clearTimeout(timer);
      viewer.removeHandler('update-viewport', handler);
      try {
        samplePostDrawLag();
        resolve(captureFn ? captureFn() : true);
      } catch (err) {
        reject(err);
      }
    };
    viewer.addHandler('update-viewport', handler);
    if (mutateFn) mutateFn();
    viewer.forceRedraw();
  });

  let settle20To363Ms = 0;
  for (let s = 0; s < keyframes.length; s++) {
    const [targetDevZ, tx, ty, frames] = keyframes[s];
    const z0 = v.deviceZoom();
    const c0 = vp.viewportToImageCoordinates(vp.getCenter(true));
    const tStart = v.performance.now();
    for (let f = 1; f <= frames; f++) {
      const u = f / frames;
      const zCur = z0 * Math.pow(targetDevZ / z0, u);
      const xCur = c0.x + (tx - c0.x) * u;
      const yCur = c0.y + (ty - c0.y) * u;
      await runInNextPostDraw(
        () => {
          vp.zoomTo(devZoomToVp(zCur), null, true);
          vp.panTo(vp.imageToViewportCoordinates(new v.OpenSeadragon.Point(xCur, yCur)), true);
        },
        () => measureFrame(s),
      );
    }
    if (s === keyframes.length - 1) {
      await waitSettled(10000);
      settle20To363Ms = Math.round(v.performance.now() - tStart);
      await runInNextPostDraw(null, () => measureFrame(s));
    }
  }
  const patch363 = sampleCenterLum();

  // Calibrated temporal rendered image-content tracking via 2D zero-mean normalized cross-correlation (ZNCC)
  // captured strictly inside OpenSeadragon's synchronous post-draw 'update-viewport' event (zero rAF lag,
  // zero PNG encoding stall, offline ZNCC evaluation) with explicit sync, positive-injection, and 1:1
  // matched-scale OFF-vs-ON resampling-deconfounded controls.
  const P = 64, R = 12, W_CAP = P + 2 * R;
  const pdrTrack = v.OpenSeadragon.pixelDensityRatio || dpr;
  const scratchCapCanvas = v.document.createElement('canvas');
  scratchCapCanvas.width = W_CAP;
  scratchCapCanvas.height = W_CAP;
  const scratchCapCtx = scratchCapCanvas.getContext('2d', { willReadFrequently: true });
  const captureLumWindowAtBackingPt = (ptX, ptY) => {
    const t0 = v.performance.now();
    const c = getOsdCanvas();
    const ix = Math.round(ptX), iy = Math.round(ptY);
    const x0 = ix - (W_CAP >> 1), y0 = iy - (W_CAP >> 1);
    if (x0 < 0 || y0 < 0 || x0 + W_CAP > c.width || y0 + W_CAP > c.height) return null;
    scratchCapCtx.clearRect(0, 0, W_CAP, W_CAP);
    scratchCapCtx.drawImage(c, x0, y0, W_CAP, W_CAP, 0, 0, W_CAP, W_CAP);
    const rgba = scratchCapCtx.getImageData(0, 0, W_CAP, W_CAP).data;
    const lum = new Float32Array(W_CAP * W_CAP);
    let nb = 0;
    for (let i = 0, j = 0; i < rgba.length; i += 4, j++) {
      const val = 0.2126 * rgba[i] + 0.7152 * rgba[i + 1] + 0.0722 * rgba[i + 2];
      lum[j] = val;
      if (val > 2) nb++;
    }
    captureCostsMs.push(v.performance.now() - t0);
    return { lum, fx: ptX - ix, fy: ptY - iy, pt_x: ptX, pt_y: ptY, non_black: nb };
  };
  const anchorBackingPt = (imgX, imgY) =>
    vp.pixelFromPoint(vp.imageToViewportCoordinates(new v.OpenSeadragon.Point(imgX, imgY)), true).times(pdrTrack);
  const captureLumWindow = (imgX, imgY, offBackingX = 0, offBackingY = 0) => {
    const pt = anchorBackingPt(imgX, imgY);
    return captureLumWindowAtBackingPt(pt.x + offBackingX, pt.y + offBackingY);
  };
  const makeZnccEvaluator = (P_SZ, R_SZ, refLumArr, refFx = 0, refFy = 0) => {
    const W_SZ = P_SZ + 2 * R_SZ;
    const refT = new Float32Array(P_SZ * P_SZ);
    let rSum = 0;
    if (refLumArr) {
      for (let y = 0; y < P_SZ; y++) {
        for (let x = 0; x < P_SZ; x++) {
          const val = refLumArr[(y + R_SZ) * W_SZ + (x + R_SZ)];
          refT[y * P_SZ + x] = val;
          rSum += val;
        }
      }
    }
    const rMean = rSum / (P_SZ * P_SZ);
    let rVar = 0;
    for (let i = 0; i < P_SZ * P_SZ; i++) {
      refT[i] -= rMean;
      rVar += refT[i] * refT[i];
    }
    return (cap) => {
      if (!cap || cap.non_black < 24 || !(rVar > 1e-3)) return null;
      const W_S = 2 * R_SZ + 1;
      const scores = new Float32Array(W_S * W_S);
      let bestDx = 0, bestDy = 0, bestScore = -2;
      for (let dy = -R_SZ; dy <= R_SZ; dy++) {
        for (let dx = -R_SZ; dx <= R_SZ; dx++) {
          let sSum = 0;
          for (let y = 0; y < P_SZ; y++) {
            const rowOff = (y + R_SZ + dy) * W_SZ + (R_SZ + dx);
            for (let x = 0; x < P_SZ; x++) sSum += cap.lum[rowOff + x];
          }
          const sMean = sSum / (P_SZ * P_SZ);
          let num = 0, den = 0;
          for (let y = 0; y < P_SZ; y++) {
            const rowOff = (y + R_SZ + dy) * W_SZ + (R_SZ + dx);
            const refOff = y * P_SZ;
            for (let x = 0; x < P_SZ; x++) {
              const dv = cap.lum[rowOff + x] - sMean;
              num += refT[refOff + x] * dv;
              den += dv * dv;
            }
          }
          const sc = den > 1e-3 ? num / Math.sqrt(rVar * den) : 0;
          scores[(dy + R_SZ) * W_S + (dx + R_SZ)] = sc;
          if (sc > bestScore) { bestScore = sc; bestDx = dx; bestDy = dy; }
        }
      }
      let subDx = bestDx, subDy = bestDy;
      if (bestDx > -R_SZ && bestDx < R_SZ) {
        const c0 = scores[(bestDy + R_SZ) * W_S + (bestDx + R_SZ)];
        const cl = scores[(bestDy + R_SZ) * W_S + (bestDx - 1 + R_SZ)];
        const cr = scores[(bestDy + R_SZ) * W_S + (bestDx + 1 + R_SZ)];
        const denom = cl - 2 * c0 + cr;
        if (Math.abs(denom) > 1e-6) subDx += Math.max(-0.5, Math.min(0.5, 0.5 * (cl - cr) / denom));
      }
      if (bestDy > -R_SZ && bestDy < R_SZ) {
        const c0 = scores[(bestDy + R_SZ) * W_S + (bestDx + R_SZ)];
        const cu = scores[(bestDy - 1 + R_SZ) * W_S + (bestDx + R_SZ)];
        const cd = scores[(bestDy + 1 + R_SZ) * W_S + (bestDx + R_SZ)];
        const denom = cu - 2 * c0 + cd;
        if (Math.abs(denom) > 1e-6) subDy += Math.max(-0.5, Math.min(0.5, 0.5 * (cu - cd) / denom));
      }
      const netDx = subDx - ((cap.fx || 0) - refFx);
      const netDy = subDy - ((cap.fy || 0) - refFy);
      return { dx: netDx, dy: netDy, shift: Math.hypot(netDx, netDy), corr: bestScore };
    };
  };

  const tileExactBackingPt = (imgX, imgY) => {
    const item = viewer.world.getItemAt(0);
    const useUnderscore = !!(item?._lastDrawn?.length);
    const rawDrawn = (useUnderscore ? item?._lastDrawn : item?.lastDrawn) || [];
    const drawn = rawDrawn.map(entry => entry?.tile || entry).filter(Boolean);
    const vpPt = vp.imageToViewportCoordinates(new v.OpenSeadragon.Point(imgX, imgY));
    let bestTile = null, bestLevel = -1;
    for (const t of drawn) {
      if (!t.bounds || !t.position || !t.size) continue;
      const b = t.bounds;
      if (vpPt.x >= b.x - 1e-9 && vpPt.x <= b.x + b.width + 1e-9 &&
          vpPt.y >= b.y - 1e-9 && vpPt.y <= b.y + b.height + 1e-9) {
        if (t.level > bestLevel) {
          bestLevel = t.level;
          bestTile = t;
        }
      }
    }
    if (!bestTile) return anchorBackingPt(imgX, imgY);
    const b = bestTile.bounds;
    const ux = b.width > 0 ? (vpPt.x - b.x) / b.width : 0;
    const uy = b.height > 0 ? (vpPt.y - b.y) / b.height : 0;
    return new v.OpenSeadragon.Point(
      (bestTile.position.x + ux * bestTile.size.x) * pdrTrack,
      (bestTile.position.y + uy * bestTile.size.y) * pdrTrack,
    );
  };
  const tilePadVecAt = (imgX, imgY) => {
    const rawPt = anchorBackingPt(imgX, imgY);
    const exactPt = tileExactBackingPt(imgX, imgY);
    return { dx: exactPt.x - rawPt.x, dy: exactPt.y - rawPt.y };
  };
  const pointTileDownsampleAt = (imgX, imgY) => {
    const item = viewer.world.getItemAt(0);
    const useUnderscore = !!(item?._lastDrawn?.length);
    const rawDrawn = (useUnderscore ? item?._lastDrawn : item?.lastDrawn) || [];
    const drawn = rawDrawn.map(entry => entry?.tile || entry).filter(Boolean);
    const vpPt = vp.imageToViewportCoordinates(new v.OpenSeadragon.Point(imgX, imgY));
    let bestTile = null, bestLevel = -1;
    for (const t of drawn) {
      if (!t.bounds) continue;
      const b = t.bounds;
      if (vpPt.x >= b.x - 1e-9 && vpPt.x <= b.x + b.width + 1e-9 &&
          vpPt.y >= b.y - 1e-9 && vpPt.y <= b.y + b.height + 1e-9) {
        if (t.level > bestLevel) {
          bestLevel = t.level;
          bestTile = t;
        }
      }
    }
    if (!bestTile || !item?.source) return 1;
    const osdMax = item.source.maxLevel;
    const lvIdx = Math.max(0, Math.min(info.levels.length - 1, osdMax - bestTile.level));
    return info.levels[lvIdx]?.downsample || 1;
  };
  const tileDownsampleAt = (imgX, imgY) => {
    const dz = Math.max(0.05, v.deviceZoom() || 1.0);
    const halfL0 = ((W_CAP >> 1) - 2) / dz;
    const xL = Math.max(1, imgX - halfL0), xR = Math.min(W0 - 1, imgX + halfL0);
    const yT = Math.max(1, imgY - halfL0), yB = Math.min(H0 - 1, imgY + halfL0);
    return Math.max(
      pointTileDownsampleAt(imgX, imgY),
      pointTileDownsampleAt(xL, yT),
      pointTileDownsampleAt(xR, yT),
      pointTileDownsampleAt(xL, yB),
      pointTileDownsampleAt(xR, yB),
    );
  };

  let refCap = null;
  let refPadVec = { dx: 0, dy: 0 };
  let zeroShiftCap = null;
  let prevPanPt = null;
  const injected1PxGt = [
    [0, 0], [1.0, 0.0], [-1.0, 0.0], [1.0, 0.0], [-1.0, 0.0], [0.0, 1.0], [0.0, -1.0], [0, 0],
  ];
  const injected1PxCaps = [];
  const injectedGt = [[0, 0], [3.0, -2.0], [-3.0, 2.0], [3.0, -2.0], [-3.0, 2.0], [0, 0]];
  const injectedCaps = [];
  await runInNextPostDraw(
    () => {
      vp.zoomTo(devZoomToVp(3.63), null, true);
      vp.panTo(vp.imageToViewportCoordinates(new v.OpenSeadragon.Point(cx, cy)), true);
    },
    () => {
      refCap = captureLumWindow(cx, cy);
      refPadVec = tilePadVecAt(cx, cy);
      prevPanPt = anchorBackingPt(cx, cy);
      for (const [gx, gy] of injected1PxGt) {
        const ic1 = captureLumWindow(cx, cy, gx, gy);
        if (ic1) injected1PxCaps.push(ic1);
      }
      for (const [gx, gy] of injectedGt) {
        const ic = captureLumWindow(cx, cy, gx, gy);
        if (ic) injectedCaps.push(ic);
      }
    },
  );
  // Independent post-draw frame zero-shift calibration check
  await runInNextPostDraw(null, () => {
    zeroShiftCap = captureLumWindow(cx, cy, 0, 0);
  });
  const znccShift = makeZnccEvaluator(P, R, refCap ? refCap.lum : null, refCap ? refCap.fx : 0, refCap ? refCap.fy : 0);

  // Compute explicit 2D structure-tensor & autocorrelation sharpness on the live 363% reference patch
  const evaluatePatchTrackability = (cap) => {
    if (!cap) return { non_black: 0, std_lum: 0, structure_tensor_lambda_min: 0, zncc_self_corr: 0, zncc_min_1px_neighbor_drop: 0, zncc_sidelobe_margin: 0 };
    const tpl = new Float32Array(P * P);
    let sum = 0;
    for (let y = 0; y < P; y++) {
      for (let x = 0; x < P; x++) {
        const val = cap.lum[(y + R) * W_CAP + (x + R)];
        tpl[y * P + x] = val;
        sum += val;
      }
    }
    const mean = sum / (P * P);
    let varSum = 0;
    for (let i = 0; i < tpl.length; i++) {
      const dv = tpl[i] - mean;
      varSum += dv * dv;
    }
    const stdLum = Math.sqrt(varSum / (P * P));
    let sxx = 0, syy = 0, sxy = 0;
    for (let y = 1; y < P - 1; y++) {
      for (let x = 1; x < P - 1; x++) {
        const gx = tpl[y * P + (x + 1)] - tpl[y * P + (x - 1)];
        const gy = tpl[(y + 1) * P + x] - tpl[(y - 1) * P + x];
        sxx += gx * gx; syy += gy * gy; sxy += gx * gy;
      }
    }
    const nG = (P - 2) * (P - 2);
    const tr = (sxx + syy) / nG;
    const detT = Math.sqrt(Math.max(0, ((sxx - syy) / nG) ** 2 + 4 * (sxy / nG) ** 2));
    const lambdaMin = 0.5 * Math.max(0, tr - detT);
    const corrShift = (dx, dy) => {
      if (!(varSum > 1e-3)) return 0;
      let sSum = 0;
      for (let y = 0; y < P; y++) {
        const rOff = (y + R + dy) * W_CAP + (R + dx);
        for (let x = 0; x < P; x++) sSum += cap.lum[rOff + x];
      }
      const sMean = sSum / (P * P);
      let num = 0, den = 0;
      for (let y = 0; y < P; y++) {
        const rOff = (y + R + dy) * W_CAP + (R + dx);
        const tOff = y * P;
        for (let x = 0; x < P; x++) {
          const dv = cap.lum[rOff + x] - sMean;
          num += (tpl[tOff + x] - mean) * dv;
          den += dv * dv;
        }
      }
      return den > 1e-3 ? num / Math.sqrt(varSum * den) : 0;
    };
    const selfCorr = corrShift(0, 0);
    const max1Px = Math.max(corrShift(1, 0), corrShift(-1, 0), corrShift(0, 1), corrShift(0, -1));
    let maxSidelobe = -1;
    for (let dy = -R; dy <= R; dy++) {
      for (let dx = -R; dx <= R; dx++) {
        if (dx * dx + dy * dy < 16) continue;
        const sc = corrShift(dx, dy);
        if (sc > maxSidelobe) maxSidelobe = sc;
      }
    }
    return {
      non_black: cap.non_black,
      std_lum: Number(stdLum.toFixed(4)),
      structure_tensor_lambda_min: Number(lambdaMin.toFixed(4)),
      zncc_self_corr: Number(selfCorr.toFixed(5)),
      zncc_min_1px_neighbor_drop: Number(Math.max(0, selfCorr - max1Px).toFixed(6)),
      zncc_sidelobe_margin: Number(Math.max(0, selfCorr - maxSidelobe).toFixed(5)),
    };
  };
  const textureControl = evaluatePatchTrackability(refCap);

  // (a1) Post-draw synchronized pan-reversal at fixed 363% (zero zoom/level resampling confound)
  //      + simulated 1-frame viewport/canvas desync negative control
  const panCaps = [];
  const lag1FrameCaps = [];
  for (let k = 1; k <= 20; k++) {
    const tri = k <= 10 ? (k / 10) : ((20 - k) / 10);
    const panX = cx + 24 * tri, panY = cy - 18 * tri;
    await runInNextPostDraw(
      () => {
        vp.panTo(vp.imageToViewportCoordinates(new v.OpenSeadragon.Point(panX, panY)), true);
      },
      () => {
        measureFrame(100 + k);
        const ptCurr = anchorBackingPt(cx, cy);
        const cap = captureLumWindowAtBackingPt(ptCurr.x, ptCurr.y);
        if (cap) panCaps.push(cap);
        if (prevPanPt) {
          const lagCap = captureLumWindowAtBackingPt(prevPanPt.x, prevPanPt.y);
          if (lagCap) lag1FrameCaps.push(lagCap);
        }
        prevPanPt = ptCurr;
      },
    );
  }

  // (a2) Native OpenSeadragon spring pan-reversal (immediately=false) captured passively inside update-viewport
  const springPanCaps = [];
  const runNativeSpringPan = (targetImgX, targetImgY, maxMs = 2200) => new Promise((resolve) => {
    let settledCount = 0;
    const t0 = v.performance.now();
    const finish = () => {
      viewer.removeHandler('update-viewport', onSpringDraw);
      v.clearInterval(poller);
      resolve();
    };
    const onSpringDraw = () => {
      samplePostDrawLag();
      measureFrame(150);
      const sc = captureLumWindow(cx, cy);
      if (sc && springPanCaps.length < 60) springPanCaps.push(sc);
      if (!viewer.isAnimating()) {
        settledCount++;
        if (settledCount >= 2) finish();
      } else {
        settledCount = 0;
      }
    };
    const poller = v.setInterval(() => {
      if (v.performance.now() - t0 > maxMs || (!viewer.isAnimating() && springPanCaps.length >= 2)) {
        finish();
      }
    }, 60);
    viewer.addHandler('update-viewport', onSpringDraw);
    vp.panTo(vp.imageToViewportCoordinates(new v.OpenSeadragon.Point(targetImgX, targetImgY)), false);
    viewer.forceRedraw();
  });
  await runNativeSpringPan(cx + 22, cy - 16);
  await runNativeSpringPan(cx - 18, cy + 14);
  await runNativeSpringPan(cx, cy);
  await waitSettled(5000);

  // Deterministic mixed-level seam straddle: load overview at 21%, load L0 strictly left of x=tileSz seam,
  // then pan across x=tileSz and draw synchronously while right-hand L0 tile is still uncached so both
  // coarse fallback and L0 tiles render simultaneously in a single verified frame.
  const osdMaxLevel = viewer.world.getItemAt(0).source.maxLevel;
  if (W0 > tileSz + 64) {
    vp.zoomTo(devZoomToVp(0.21), null, true);
    vp.panTo(vp.imageToViewportCoordinates(new v.OpenSeadragon.Point(cx, cy)), true);
    v.resetTiledImage(viewer.world.getItemAt(0), { clearImageLoader: true });
    viewer.forceRedraw();
    await waitSettled(8000);
    const cSeam = getOsdCanvas();
    const halfVisL0 = (cSeam.width / 3.63) * 0.5;
    const leftCenterX = Math.min(tileSz - halfVisL0 - 16, Math.max(-halfVisL0 + 32, tileSz - halfVisL0 - 24));
    vp.zoomTo(devZoomToVp(3.63), null, true);
    vp.panTo(vp.imageToViewportCoordinates(new v.OpenSeadragon.Point(leftCenterX, cy)), true);
    await waitSettled(8000);
    vp.panTo(vp.imageToViewportCoordinates(new v.OpenSeadragon.Point(tileSz, cy)), true);
    vp.update();
    viewer.world.update(true);
    viewer.world.draw();
    samplePostDrawLag();
    measureFrame(190);
    await waitSettled(8000);
  }

  // (b) Non-vacuous zoom-reversal fallback-to-L0 handoff tracking at fixed 363% target zoom
  //     (synchronous Frame-0 coarse fallback + post-draw update-viewport L0 settle)
  vp.zoomTo(devZoomToVp(0.21), null, true);
  vp.panTo(vp.imageToViewportCoordinates(new v.OpenSeadragon.Point(cx, cy)), true);
  v.resetTiledImage(viewer.world.getItemAt(0), { clearImageLoader: true });
  viewer.forceRedraw();
  await waitSettled(8000);
  measureFrame(199);
  vp.zoomTo(devZoomToVp(3.63), null, true);
  vp.panTo(vp.imageToViewportCoordinates(new v.OpenSeadragon.Point(cx, cy)), true);
  vp.update();
  viewer.world.update(true);
  viewer.world.draw();
  samplePostDrawLag();
  const handoffCaps = [];
  const handoffPadVecs = [];
  const handoffDsList = [];
  let sawCoarseFallback = false, sawSettledL0 = false;
  const lvs0 = measureFrame(200);
  if (lvs0.some(lv => lv < osdMaxLevel)) sawCoarseFallback = true;
  const cap0 = captureLumWindow(cx, cy);
  if (cap0) {
    handoffCaps.push(cap0);
    handoffPadVecs.push(tilePadVecAt(cx, cy));
    handoffDsList.push(tileDownsampleAt(cx, cy));
  }
  const fallbackFrame0Cap = cap0;
  let handoffStable = 0;
  for (let k = 1; k <= 90; k++) {
    await runInNextPostDraw(null, () => {
      const lvsK = measureFrame(200 + k);
      if (lvsK.some(lv => lv < osdMaxLevel)) sawCoarseFallback = true;
      if (lvsK.length > 0 && lvsK.every(lv => lv === osdMaxLevel)) sawSettledL0 = true;
      const cap = captureLumWindow(cx, cy);
      if (cap) {
        handoffCaps.push(cap);
        handoffPadVecs.push(tilePadVecAt(cx, cy));
        handoffDsList.push(tileDownsampleAt(cx, cy));
      }
    });
    const it = viewer.world.getItemAt(0);
    if (it && it.getFullyLoaded() && !viewer.isAnimating()) handoffStable++; else handoffStable = 0;
    if (handoffStable >= 5 && k >= 7) break;
  }

  // Helper to resample a fixed-step L0-space patch around (imgCx, imgCy) using exact drawn-tile backing coordinates
  const P_L0 = 48, R_L0 = 8, W_L0 = P_L0 + 2 * R_L0, HALF_L0 = W_L0 >> 1;
  const scaledCapCanvas = v.document.createElement('canvas');
  scaledCapCanvas.width = 512;
  scaledCapCanvas.height = 512;
  const scaledCapCtx = scaledCapCanvas.getContext('2d', { willReadFrequently: true });
  const captureScaledSpaceWindow = (imgCx, imgCy, stepL0 = 1.0, useTileExact = false) => {
    const t0 = v.performance.now();
    const c = getOsdCanvas();
    const mapPt = useTileExact ? tileExactBackingPt : anchorBackingPt;
    const span = (HALF_L0 + 2) * stepL0;
    const tl = mapPt(imgCx - span, imgCy - span);
    const br = mapPt(imgCx + span, imgCy + span);
    const bx0 = Math.max(0, Math.floor(Math.min(tl.x, br.x)));
    const by0 = Math.max(0, Math.floor(Math.min(tl.y, br.y)));
    const bx1 = Math.min(c.width, Math.ceil(Math.max(tl.x, br.x)) + 1);
    const by1 = Math.min(c.height, Math.ceil(Math.max(tl.y, br.y)) + 1);
    const bw = bx1 - bx0, bh = by1 - by0;
    if (bw < 4 || bh < 4) return null;
    if (bw > scaledCapCanvas.width || bh > scaledCapCanvas.height) {
      scaledCapCanvas.width = Math.max(scaledCapCanvas.width, bw);
      scaledCapCanvas.height = Math.max(scaledCapCanvas.height, bh);
    }
    scaledCapCtx.clearRect(0, 0, bw, bh);
    scaledCapCtx.drawImage(c, bx0, by0, bw, bh, 0, 0, bw, bh);
    const rgba = scaledCapCtx.getImageData(0, 0, bw, bh).data;
    const lumAt = (ix, iy) => {
      const cxClamped = Math.max(0, Math.min(bw - 1, ix - bx0));
      const cyClamped = Math.max(0, Math.min(bh - 1, iy - by0));
      const o = (cyClamped * bw + cxClamped) * 4;
      return 0.2126 * rgba[o] + 0.7152 * rgba[o + 1] + 0.0722 * rgba[o + 2];
    };
    const out = new Float32Array(W_L0 * W_L0);
    let nb = 0;
    for (let j = 0; j < W_L0; j++) {
      const ly = imgCy + (j - HALF_L0) * stepL0;
      for (let i = 0; i < W_L0; i++) {
        const lx = imgCx + (i - HALF_L0) * stepL0;
        const p = mapPt(lx, ly);
        const xFloor = Math.floor(p.x), yFloor = Math.floor(p.y);
        const tx = p.x - xFloor, ty = p.y - yFloor;
        const v00 = lumAt(xFloor, yFloor), v10 = lumAt(xFloor + 1, yFloor);
        const v01 = lumAt(xFloor, yFloor + 1), v11 = lumAt(xFloor + 1, yFloor + 1);
        const val = (1 - ty) * ((1 - tx) * v00 + tx * v10) + ty * ((1 - tx) * v01 + tx * v11);
        out[j * W_L0 + i] = val;
        if (val > 2) nb++;
      }
    }
    captureCostsMs.push(v.performance.now() - t0);
    const backingPerSample = Math.abs(br.x - tl.x) / (W_L0 + 4);
    return { lum: out, fx: 0, fy: 0, non_black: nb, scale_to_backing: backingPerSample, step_l0: stepL0 };
  };
  const captureL0SpaceWindow = (imgCx, imgCy) => captureScaledSpaceWindow(imgCx, imgCy, 1.0, false);

  // (c1) Adjacent Pyramid-Seam Phase Check across exact OpenSeadragon minPixelRatio level-switch boundaries
  //      (e.g. L1<->L0 around 50%, L2<->L1 around 25%, L3<->L2 around 12.5%, L4<->L3 around 6.25%)
  //      at ~1.0 backing-px native sampling across a 64x64 backing-px FOV (zero overview blur confound)
  const itemForMpr = viewer.world.getItemAt(0);
  const osdMpr = itemForMpr?.minPixelRatio || viewer.minPixelRatio || 0.5;
  const seamPairsSpec = [];
  for (let k = 1; k < Math.min(5, info.levels.length); k++) {
    const dsFine = info.levels[k - 1]?.downsample || Math.pow(2, k - 1);
    const zSwitch = osdMpr / dsFine;
    const zLo = Number((zSwitch * 0.92).toFixed(4));
    const zHi = Number((zSwitch * 1.08).toFixed(4));
    const stepEst = 1.0 / zSwitch;
    const spanEst = (HALF_L0 + 4) * stepEst;
    if (W0 > 2 * spanEst + 64 && H0 > 2 * spanEst + 64) {
      seamPairsSpec.push([zLo, zHi]);
    }
  }
  const adjacentSeamChecks = [];
  let maxSeamPhaseBackingPx = 0, maxSeamPhaseSourceL0Px = 0;
  for (const [zLo, zHi] of seamPairsSpec) {
    const stepL0 = 1.0 / ((zLo + zHi) * 0.5);
    const spanReq = Math.ceil((HALF_L0 + 4) * stepL0) + 16;
    const sCx = Math.max(spanReq, Math.min(W0 - spanReq, cx));
    const sCy = Math.max(spanReq, Math.min(H0 - spanReq, cy));
    let capLo = null, capHi = null, lvsLo = [], lvsHi = [];
    vp.zoomTo(devZoomToVp(zLo), null, true);
    vp.panTo(vp.imageToViewportCoordinates(new v.OpenSeadragon.Point(sCx, sCy)), true);
    await waitSettled(8000);
    await runInNextPostDraw(null, () => {
      lvsLo = measureFrame(280);
      capLo = captureScaledSpaceWindow(sCx, sCy, stepL0, true);
    });
    vp.zoomTo(devZoomToVp(zHi), null, true);
    vp.panTo(vp.imageToViewportCoordinates(new v.OpenSeadragon.Point(sCx, sCy)), true);
    await waitSettled(8000);
    await runInNextPostDraw(null, () => {
      lvsHi = measureFrame(281);
      capHi = captureScaledSpaceWindow(sCx, sCy, stepL0, true);
    });
    if (capLo && capHi) {
      const evSeam = makeZnccEvaluator(P_L0, R_L0, capHi.lum, 0, 0);
      const rSeam = evSeam(capLo);
      if (rSeam) {
        const shiftBacking = rSeam.shift * (capLo.scale_to_backing || 1.0);
        const shiftL0 = rSeam.shift * stepL0;
        if (shiftBacking > maxSeamPhaseBackingPx) maxSeamPhaseBackingPx = shiftBacking;
        if (shiftL0 > maxSeamPhaseSourceL0Px) maxSeamPhaseSourceL0Px = shiftL0;
        adjacentSeamChecks.push({
          zooms: [zLo, zHi],
          levels_lo: lvsLo,
          levels_hi: lvsHi,
          crossed_pyramid_level: lvsLo.join(',') !== lvsHi.join(','),
          shift_backing_px: Number(shiftBacking.toFixed(4)),
          shift_source_l0_px: Number(shiftL0.toFixed(4)),
          zncc: Number(rSeam.corr.toFixed(4)),
        });
      }
    }
  }
  const adjacentPyramidSeamPhase = {
    seams_checked: adjacentSeamChecks.length,
    crossed_levels_count: adjacentSeamChecks.filter(s => s.crossed_pyramid_level).length,
    max_seam_phase_shift_backing_px: Number(maxSeamPhaseBackingPx.toFixed(4)),
    max_seam_phase_shift_source_l0_px: Number(maxSeamPhaseSourceL0Px.toFixed(4)),
    details: adjacentSeamChecks,
  };

  // (c2) 16-step Cross-Level Reversal & Specified-Pause Ladder covering 100% of prompt pauses
  //      (45%, 95%, 125%, 140%, 175%, 210%, 363%, 400%) interleaved with 20%/38% overview reversals
  const ladderZooms = [
    3.63, 0.20, 4.00, 0.45, 3.63, 0.95, 1.25, 0.38,
    1.40, 1.75, 2.10, 0.38, 3.63, 0.45, 4.00, 3.63,
  ];
  const requiredPauses = [45, 95, 125, 140, 175, 210, 363, 400];
  const visitedPauseSet = new Set();
  const ladderCaps = [];
  const ladderNativeCaps = [];
  const ladderLevels = [];
  let seamCrossings = 0, prevLadderSig = '';
  for (let idx = 0; idx < ladderZooms.length; idx++) {
    vp.zoomTo(devZoomToVp(ladderZooms[idx]), null, true);
    vp.panTo(vp.imageToViewportCoordinates(new v.OpenSeadragon.Point(cx, cy)), true);
    await waitSettled(8000);
    await runInNextPostDraw(null, () => {
      const actualPct = Math.round(v.deviceZoom() * 100);
      for (const rp of requiredPauses) {
        if (Math.abs(actualPct - rp) <= 1) visitedPauseSet.add(rp);
      }
      const lvs = measureFrame(300 + idx);
      const sig = lvs.join(',');
      if (prevLadderSig && sig && sig !== prevLadderSig) seamCrossings++;
      if (sig) prevLadderSig = sig;
      for (const lv of lvs) ladderLevels.push(lv);
      const l0Cap = captureL0SpaceWindow(cx, cy);
      if (l0Cap) ladderCaps.push(l0Cap);
      ladderNativeCaps.push(captureLumWindow(cx, cy));
    });
  }
  const verifiedPausePcts = requiredPauses.filter(rp => visitedPauseSet.has(rp));

  // (d) Unified 48-frame unpaused 6-reversal (20% <-> 363% <-> 400%) diagonal tile-seam trajectory:
  //     Phase 1 (cold): Clear fine tiles at settled 20% overview, then run all 48 frames unpaused (zero waitSettled)
  //              across diagonal tile seams while capturing post-draw live canvas & exact viewport state.
  //     Phase 2 (settled oracle): Replay the exact 48 post-draw (vpZoom, vpCenter) states once settled in the SAME mode.
  //     Phase 3 (cached): Without clearing TileCache (matching user 'Enhance 2x (on, cached)' zoom-reversal playback),
  //              rerun all 48 frames unpaused (zero waitSettled) across the 6 reversals & diagonal tile seams and
  //              verify sub-pixel (<= 0.35 backing px, 0 reversals > 0.50 backing px) frame-by-frame registration.
  const cDyn = getOsdCanvas();
  const panAmpX = Math.max(20, Math.min(Math.round(W0 * 0.25), Math.floor((cDyn.width * 0.5 - 60) / 4.05)));
  const panAmpY = Math.max(16, Math.min(Math.round(H0 * 0.25), Math.floor((cDyn.height * 0.5 - 60) / 4.05)));
  const clampPanX = x => Math.max(64, Math.min(W0 - 64, x));
  const clampPanY = y => Math.max(64, Math.min(H0 - 64, y));

  vp.zoomTo(devZoomToVp(0.20), null, true);
  vp.panTo(vp.imageToViewportCoordinates(new v.OpenSeadragon.Point(cx, cy)), true);
  v.resetTiledImage(viewer.world.getItemAt(0), { clearImageLoader: true });
  viewer.forceRedraw();
  await waitSettled(8000);

  const dynSegments = [
    [3.63, clampPanX(cx + panAmpX * 0.85), clampPanY(cy - panAmpY * 0.80), 6],
    [4.00, clampPanX(cx + panAmpX), clampPanY(cy - panAmpY), 2],
    [0.20, clampPanX(cx - panAmpX), clampPanY(cy + panAmpY), 6],              // reversal 1
    [3.63, clampPanX(cx + panAmpX * 0.80), clampPanY(cy + panAmpY * 0.75), 6], // reversal 2
    [4.00, clampPanX(cx + panAmpX * 0.95), clampPanY(cy + panAmpY * 0.90), 2],
    [0.20, clampPanX(cx - panAmpX * 0.90), clampPanY(cy - panAmpY * 0.85), 6], // reversal 3
    [4.00, clampPanX(cx + panAmpX * 0.85), clampPanY(cy - panAmpY * 0.80), 6], // reversal 4
    [0.20, clampPanX(cx - panAmpX * 0.85), clampPanY(cy + panAmpY * 0.85), 6], // reversal 5
    [3.63, clampPanX(cx + panAmpX * 0.65), clampPanY(cy - panAmpY * 0.60), 5], // reversal 6
    [4.00, cx, cy, 3],
  ];
  const dynFrames = [];
  let dynPrevDir = 0, dynReversals = 0, dynReached400 = false;
  let dynZPrev = 0.20, dynXPrev = cx, dynYPrev = cy;
  let prevCenterTileKey = '', viewportTileSeamCrossings = 0, multiTileSeamFrames = 0, dynLevelTransitions = 0, prevDynLvSig = '';
  for (let sg = 0; sg < dynSegments.length; sg++) {
    const [zTgt, xTgt, yTgt, nFr] = dynSegments[sg];
    const dir = zTgt > dynZPrev * 1.02 ? 1 : (zTgt < dynZPrev * 0.98 ? -1 : 0);
    if (dir !== 0 && dynPrevDir !== 0 && dir !== dynPrevDir) dynReversals++;
    if (dir !== 0) dynPrevDir = dir;
    for (let f = 1; f <= nFr; f++) {
      const u = f / nFr;
      const zCur = dynZPrev * Math.pow(zTgt / dynZPrev, u);
      const xCur = dynXPrev + (xTgt - dynXPrev) * u;
      const yCur = dynYPrev + (yTgt - dynYPrev) * u;
      await runInNextPostDraw(
        () => {
          vp.zoomTo(devZoomToVp(zCur), null, true);
          vp.panTo(vp.imageToViewportCoordinates(new v.OpenSeadragon.Point(xCur, yCur)), true);
        },
        () => {
          const lvs = measureFrame(400 + dynFrames.length);
          const lvSig = lvs.join(',');
          if (prevDynLvSig && lvSig && lvSig !== prevDynLvSig) dynLevelTransitions++;
          if (lvSig) prevDynLvSig = lvSig;
          const item = viewer.world.getItemAt(0);
          const rawDrawn = (item?._lastDrawn?.length ? item._lastDrawn : item?.lastDrawn) || [];
          const drawnTiles = rawDrawn.map(e => e?.tile || e).filter(Boolean);
          const tileCoordsAtTopLv = new Set(drawnTiles.map(t => `${t.level}:${t.x}:${t.y}`));
          if (tileCoordsAtTopLv.size >= 2) multiTileSeamFrames++;
          const vpC = vp.getCenter(true);
          const imgC = vp.viewportToImageCoordinates(vpC);
          const cKey = `${Math.floor(imgC.x / tileSz)},${Math.floor(imgC.y / tileSz)}`;
          if (prevCenterTileKey && cKey !== prevCenterTileKey) viewportTileSeamCrossings++;
          prevCenterTileKey = cKey;
          const curDz = v.deviceZoom();
          if (curDz >= 3.95) dynReached400 = true;
          dynFrames.push({
            zoom: curDz,
            vp_zoom: vp.getZoom(true),
            vp_center: new v.OpenSeadragon.Point(vpC.x, vpC.y),
            levels: lvs,
            levels_sig: lvSig,
            tile_ds: tileDownsampleAt(cx, cy),
            pad_vec: tilePadVecAt(cx, cy),
            cap: captureLumWindow(cx, cy),
          });
        },
      );
    }
    dynZPrev = zTgt;
    dynXPrev = xTgt;
    dynYPrev = yTgt;
  }

  // Phase 2 of (d): Same-mode settled oracle replay at exact post-draw (vp_zoom, vp_center)
  const dynSettledFrames = [];
  for (let f = 0; f < dynFrames.length; f++) {
    const fr = dynFrames[f];
    vp.zoomTo(fr.vp_zoom, null, true);
    vp.panTo(fr.vp_center, true);
    const itCheck = viewer.world.getItemAt(0);
    if (!itCheck || !itCheck.getFullyLoaded() || viewer.isAnimating()) {
      await waitSettled(6000);
    }
    await runInNextPostDraw(null, () => {
      const sLvs = measureFrame(500 + f);
      dynSettledFrames.push({
        zoom: v.deviceZoom(),
        levels_sig: sLvs.join(','),
        tile_ds: tileDownsampleAt(cx, cy),
        pad_vec: tilePadVecAt(cx, cy),
        cap: captureLumWindow(cx, cy),
      });
    });
  }

  // Phase 3 of (d): Cached 48-frame unpaused 6-reversal (20% <-> 363% <-> 400%) diagonal tile-seam sweep
  //                 (no clearImageLoader, zero waitSettled between frames)
  vp.zoomTo(devZoomToVp(0.20), null, true);
  vp.panTo(vp.imageToViewportCoordinates(new v.OpenSeadragon.Point(cx, cy)), true);
  await waitSettled(4000);
  const dynCachedFrames = [];
  let cachedLevelTransitions = 0, prevCachedLvSig = '';
  for (let f = 0; f < dynFrames.length; f++) {
    const fr = dynFrames[f];
    await runInNextPostDraw(
      () => {
        vp.zoomTo(fr.vp_zoom, null, true);
        vp.panTo(fr.vp_center, true);
      },
      () => {
        const cLvs = measureFrame(600 + f);
        const cSig = cLvs.join(',');
        if (prevCachedLvSig && cSig && cSig !== prevCachedLvSig) cachedLevelTransitions++;
        if (cSig) prevCachedLvSig = cSig;
        dynCachedFrames.push({
          zoom: v.deviceZoom(),
          levels_sig: cSig,
          tile_ds: tileDownsampleAt(cx, cy),
          pad_vec: tilePadVecAt(cx, cy),
          cap: captureLumWindow(cx, cy),
        });
      },
    );
  }

  // Return cleanly to settled 363% at (cx, cy)
  vp.zoomTo(devZoomToVp(3.63), null, true);
  vp.panTo(vp.imageToViewportCoordinates(new v.OpenSeadragon.Point(cx, cy)), true);
  await waitSettled(8000);

  if (modeLabel === 'off') {
    v.__qaOffMatchedStore = {
      ladderNativeCaps,
      fallbackFrame0Cap,
      dynSettledFrames,
    };
  }
  const evalL0Zncc = makeZnccEvaluator(P_L0, R_L0, ladderCaps[0] ? ladderCaps[0].lum : null, 0, 0);
  const evalL0BackingZncc = (cap) => {
    const r = evalL0Zncc(cap);
    if (!r) return null;
    const sc = cap.scale_to_backing || 1;
    return {
      dx: r.dx * sc,
      dy: r.dy * sc,
      shift: r.shift * sc,
      corr: r.corr,
    };
  };

  const analyzeMotion = (caps, evaluator, jumpThresh = 0.50) => {
    let valid = 0, maxShift = 0, maxStepJump = 0, oscillations = 0;
    let prev = null, prevDeltaX = 0, prevDeltaY = 0;
    let minCorr = 1;
    for (const c of caps) {
      const r = evaluator(c);
      if (!r || r.corr < 0.25) continue;
      valid++;
      if (r.shift > maxShift) maxShift = r.shift;
      if (r.corr < minCorr) minCorr = r.corr;
      if (prev) {
        const ddx = r.dx - prev.dx, ddy = r.dy - prev.dy;
        const step = Math.hypot(ddx, ddy);
        if (step > maxStepJump) maxStepJump = step;
        if ((Math.abs(ddx) > jumpThresh && Math.abs(prevDeltaX) > jumpThresh && ddx * prevDeltaX < 0) ||
            (Math.abs(ddy) > jumpThresh && Math.abs(prevDeltaY) > jumpThresh && ddy * prevDeltaY < 0)) {
          oscillations++;
        }
        prevDeltaX = ddx;
        prevDeltaY = ddy;
      }
      prev = r;
    }
    return {
      frames_sampled: valid,
      reversal_threshold_px: jumpThresh,
      max_shift_px: Number(maxShift.toFixed(4)),
      max_frame_to_frame_jump_px: Number(maxStepJump.toFixed(4)),
      oscillation_reversals: oscillations,
      min_zncc: Number(minCorr.toFixed(4)),
    };
  };

  // Evaluate Calibration Controls with strict 0.50-backing-px reversal sensitivity
  const panRaw = analyzeMotion(panCaps, znccShift, 0.50);
  const lag1FrameRaw = analyzeMotion(lag1FrameCaps, znccShift, 0.50);
  const springPanRaw = analyzeMotion(springPanCaps, znccShift, 0.50);
  const zeroShiftRes = zeroShiftCap ? znccShift(zeroShiftCap) : null;
  const zeroShiftErrPx = zeroShiftRes ? zeroShiftRes.shift : 999;

  const injected1PxRaw = analyzeMotion(injected1PxCaps, znccShift, 0.50);
  let max1PxRecoveryErrPx = 0;
  for (let i = 0; i < injected1PxCaps.length && i < injected1PxGt.length; i++) {
    const r = znccShift(injected1PxCaps[i]);
    const [gx, gy] = injected1PxGt[i];
    const err = r ? Math.hypot(r.dx + gx, r.dy + gy) : 999;
    if (err > max1PxRecoveryErrPx) max1PxRecoveryErrPx = err;
  }

  const injectedRaw = analyzeMotion(injectedCaps, znccShift, 0.50);
  let maxInjectedRecoveryErrPx = 0;
  for (let i = 0; i < injectedCaps.length && i < injectedGt.length; i++) {
    const r = znccShift(injectedCaps[i]);
    const [gx, gy] = injectedGt[i];
    const err = r ? Math.hypot(r.dx + gx, r.dy + gy) : 999;
    if (err > maxInjectedRecoveryErrPx) maxInjectedRecoveryErrPx = err;
  }
  const sortedCosts = [...captureCostsMs].sort((a, b) => a - b);
  const medianCaptureMs = sortedCosts.length ? sortedCosts[Math.floor(sortedCosts.length * 0.5)] : 0;
  const p95CaptureMs = sortedCosts.length ? sortedCosts[Math.min(sortedCosts.length - 1, Math.floor(sortedCosts.length * 0.95))] : 0;

  // Evaluate Same-Mode Live-vs-Settled across all 48 frames of the 6-reversal 20%<->363%<->400% seam trajectory
  // for both Phase 1 (cold-cache unpaused) and Phase 3 (cached unpaused, matching 'Enhance 2x (on, cached)').
  const evalSameModeTrajectory = (liveArr, setArr, lvTransitions) => {
    const allRaw = [];
    const allPadCal = [];
    const allCss = [];
    const sameLvRaw = [];
    let fbOrMixedCount = 0;
    let maxFbCoarseTilePx = 0;
    for (let f = 0; f < liveArr.length && f < setArr.length; f++) {
      const liveF = liveArr[f], setF = setArr[f];
      if (!liveF?.cap || !setF?.cap) continue;
      const ev = makeZnccEvaluator(P, R, setF.cap.lum, setF.cap.fx, setF.cap.fy);
      const r = ev(liveF.cap);
      if (!r) continue;
      allRaw.push(r);
      allCss.push({
        dx: r.dx / pdrTrack,
        dy: r.dy / pdrTrack,
        shift: r.shift / pdrTrack,
        corr: r.corr,
      });
      const pdx = r.dx - ((liveF.pad_vec?.dx || 0) - (setF.pad_vec?.dx || 0));
      const pdy = r.dy - ((liveF.pad_vec?.dy || 0) - (setF.pad_vec?.dy || 0));
      const pShift = Math.hypot(pdx, pdy);
      allPadCal.push({
        dx: pdx,
        dy: pdy,
        shift: pShift,
        corr: r.corr,
      });
      if (liveF.levels_sig === setF.levels_sig) {
        sameLvRaw.push(r);
      } else {
        fbOrMixedCount++;
        const coarserDs = Math.max(1, liveF.tile_ds || 1, setF.tile_ds || 1);
        const zF = Math.max(0.05, liveF.zoom || 1.0);
        const coarseBackingPx = Math.hypot(coarserDs * zF, 1.0);
        const fbCoarsePx = pShift / coarseBackingPx;
        if (fbCoarsePx > maxFbCoarseTilePx) maxFbCoarseTilePx = fbCoarsePx;
      }
    }
    const rawSum = analyzeMotion(allRaw, x => x, 0.50);
    const padSum = analyzeMotion(allPadCal, x => x, 0.50);
    const cssSum = analyzeMotion(allCss, x => x, 0.50);
    const sameLvSum = analyzeMotion(sameLvRaw, x => x, 0.50);
    return {
      frames_compared: rawSum.frames_sampled,
      same_level_frames_compared: sameLvSum.frames_sampled,
      fallback_or_mixed_frames_compared: fbOrMixedCount,
      reversals_exercised: dynReversals,
      reached_400pct: dynReached400,
      pan_amplitude_l0_px: [panAmpX, panAmpY],
      viewport_tile_seam_crossings: viewportTileSeamCrossings,
      multi_tile_seam_frames: multiTileSeamFrames,
      level_transitions: lvTransitions,
      reversal_threshold_backing_px: 0.50,
      max_same_level_shift_backing_px: sameLvSum.max_shift_px,
      same_level_oscillation_reversals_gt_0p5_px: sameLvSum.oscillation_reversals,
      max_fallback_shift_coarse_tile_px: Number(maxFbCoarseTilePx.toFixed(4)),
      max_pad_calibrated_shift_backing_px: padSum.max_shift_px,
      pad_calibrated_oscillation_reversals_gt_0p5_px: padSum.oscillation_reversals,
      max_raw_shift_backing_px: rawSum.max_shift_px,
      max_raw_shift_css_px: cssSum.max_shift_px,
      min_zncc: rawSum.min_zncc,
    };
  };
  const sameMode6ReversalSeam = evalSameModeTrajectory(dynFrames, dynSettledFrames, dynLevelTransitions);
  const cached6ReversalSeam = evalSameModeTrajectory(dynCachedFrames, dynSettledFrames, cachedLevelTransitions);

  let matchedOnVsOff = null;
  let dynamic6ReversalOnVsOff = null;
  if (modeLabel === 'on' && v.__qaOffMatchedStore) {
    const offLadder = v.__qaOffMatchedStore.ladderNativeCaps || [];
    const pairResults = [];
    const pairL0Results = [];
    for (let i = 0; i < ladderNativeCaps.length && i < offLadder.length; i++) {
      const offC = offLadder[i], onC = ladderNativeCaps[i];
      if (!offC || !onC) continue;
      const ev = makeZnccEvaluator(P, R, offC.lum, offC.fx, offC.fy);
      const r = ev(onC);
      if (r) {
        const zStep = Math.max(1.0, ladderZooms[i] || 1.0);
        pairResults.push({ ...r, l0_equiv_shift: r.shift / zStep });
        pairL0Results.push({ dx: r.dx / zStep, dy: r.dy / zStep, shift: r.shift / zStep, corr: r.corr });
      }
    }
    const pairSummary = analyzeMotion(pairResults, x => x, 0.50);
    const pairL0Summary = analyzeMotion(pairL0Results, x => x, 0.35);
    let fbShift = null, fbShiftL0 = null, fbCorr = null;
    if (v.__qaOffMatchedStore.fallbackFrame0Cap && fallbackFrame0Cap) {
      const offFb = v.__qaOffMatchedStore.fallbackFrame0Cap;
      const evFb = makeZnccEvaluator(P, R, offFb.lum, offFb.fx, offFb.fy);
      const rFb = evFb(fallbackFrame0Cap);
      if (rFb) {
        fbShift = Number(rFb.shift.toFixed(4));
        fbShiftL0 = Number((rFb.shift / 3.63).toFixed(4));
        fbCorr = Number(rFb.corr.toFixed(4));
      }
    }
    matchedOnVsOff = {
      steps_compared: pairSummary.frames_sampled,
      pause_pcts_verified: verifiedPausePcts,
      level_seam_crossings: seamCrossings,
      reversal_threshold_source_l0_px: 0.35,
      max_on_vs_off_shift_backing_px: pairSummary.max_shift_px,
      max_on_vs_off_shift_source_l0_px: pairL0Summary.max_shift_px,
      max_step_jump_backing_px: pairSummary.max_frame_to_frame_jump_px,
      on_vs_off_l0_oscillation_reversals: pairL0Summary.oscillation_reversals,
      min_zncc: pairSummary.min_zncc,
      fallback_frame0_on_vs_off_shift_backing_px: fbShift,
      fallback_frame0_on_vs_off_shift_source_l0_px: fbShiftL0,
      fallback_frame0_on_vs_off_zncc: fbCorr,
    };

    // Compare settled ON vs settled OFF at the exact 48 6-reversal trajectory viewports
    const offDynSettled = v.__qaOffMatchedStore.dynSettledFrames || [];
    const dynPairs = [];
    const dynPairsL0 = [];
    for (let f = 0; f < dynSettledFrames.length && f < offDynSettled.length; f++) {
      const offF = offDynSettled[f]?.cap, onF = dynSettledFrames[f]?.cap;
      if (!offF || !onF) continue;
      const ev = makeZnccEvaluator(P, R, offF.lum, offF.fx, offF.fy);
      const r = ev(onF);
      if (r) {
        const zF = Math.max(1.0, dynFrames[f]?.zoom || 1.0);
        dynPairs.push({ ...r, l0_equiv_shift: r.shift / zF });
        dynPairsL0.push({ dx: r.dx / zF, dy: r.dy / zF, shift: r.shift / zF, corr: r.corr });
      }
    }
    const dynSummary = analyzeMotion(dynPairs, x => x, 0.50);
    const dynL0Summary = analyzeMotion(dynPairsL0, x => x, 0.35);
    dynamic6ReversalOnVsOff = {
      frames_compared: dynSummary.frames_sampled,
      reversals_exercised: dynReversals,
      reached_400pct: dynReached400,
      viewport_tile_seam_crossings: viewportTileSeamCrossings,
      reversal_threshold_source_l0_px: 0.35,
      max_on_vs_off_shift_backing_px: dynSummary.max_shift_px,
      max_on_vs_off_shift_source_l0_px: dynL0Summary.max_shift_px,
      max_frame_to_frame_jump_backing_px: dynSummary.max_frame_to_frame_jump_px,
      on_vs_off_l0_oscillation_reversals: dynL0Summary.oscillation_reversals,
      min_zncc: dynSummary.min_zncc,
    };
  }

  const handoffRaw = analyzeMotion(handoffCaps, znccShift, 0.50);
  const handoffPadCalResults = [];
  const handoffSettledL0Results = [];
  let maxHandoffFallbackCoarseTilePx = 0;
  for (let i = 0; i < handoffCaps.length; i++) {
    const r = znccShift(handoffCaps[i]);
    if (!r) continue;
    const pv = handoffPadVecs[i] || { dx: 0, dy: 0 };
    const ds = Math.max(1, handoffDsList[i] || 1);
    const pdx = r.dx - (pv.dx - refPadVec.dx);
    const pdy = r.dy - (pv.dy - refPadVec.dy);
    const pShift = Math.hypot(pdx, pdy);
    handoffPadCalResults.push({ dx: pdx, dy: pdy, shift: pShift, corr: r.corr });
    if (ds === 1) {
      handoffSettledL0Results.push(r);
    } else {
      const fbCoarsePx = pShift / (ds * 3.63);
      if (fbCoarsePx > maxHandoffFallbackCoarseTilePx) maxHandoffFallbackCoarseTilePx = fbCoarsePx;
    }
  }
  const handoffPadCal = analyzeMotion(handoffPadCalResults, x => x, 0.50);
  const handoffSettledL0 = analyzeMotion(handoffSettledL0Results, x => x, 0.50);
  const crossLevelL0Raw = analyzeMotion(ladderCaps, evalL0Zncc, 0.50);
  const crossLevelBackingRaw = analyzeMotion(ladderCaps, evalL0BackingZncc, 0.50);

  const calibrationControls = {
    draw_viewport_sync_control: {
      capture_hook: 'OpenSeadragon.Viewer:update-viewport (synchronous post-world.draw)',
      post_draw_frames_captured: postDrawCapturesCount,
      max_draw_viewport_lag_backing_px: Number(maxPostDrawLagBackingPx.toFixed(5)),
      png_encoding_calls: 0,
      median_capture_cost_ms: Number(medianCaptureMs.toFixed(3)),
      p95_capture_cost_ms: Number(p95CaptureMs.toFixed(3)),
      synced_postdraw_max_shift_backing_px: panRaw.max_shift_px,
      simulated_1frame_desync_max_shift_backing_px: lag1FrameRaw.max_shift_px,
    },
    texture_trackability_control: textureControl,
    zero_and_positive_shift_calibration: {
      reversal_threshold_backing_px: 0.50,
      zero_shift_err_backing_px: Number(zeroShiftErrPx.toFixed(5)),
      injected_1px_sequence: injected1PxGt,
      max_1px_recovery_err_backing_px: Number(max1PxRecoveryErrPx.toFixed(4)),
      detected_1px_max_shift_backing_px: injected1PxRaw.max_shift_px,
      detected_1px_oscillation_reversals: injected1PxRaw.oscillation_reversals,
      injected_multi_px_sequence: injectedGt,
      max_multi_px_recovery_err_backing_px: Number(maxInjectedRecoveryErrPx.toFixed(4)),
      detected_multi_px_oscillation_reversals: injectedRaw.oscillation_reversals,
      min_zncc: Math.min(injected1PxRaw.min_zncc, injectedRaw.min_zncc),
    },
    positive_injection_control: {
      injected_backing_px_sequence: injectedGt,
      max_recovery_err_backing_px: Number(maxInjectedRecoveryErrPx.toFixed(4)),
      detected_max_shift_backing_px: injectedRaw.max_shift_px,
      detected_oscillation_reversals: injectedRaw.oscillation_reversals,
      min_zncc: injectedRaw.min_zncc,
    },
    native_spring_pan_control: {
      frames_sampled: springPanRaw.frames_sampled,
      reversal_threshold_backing_px: 0.50,
      max_shift_backing_px: springPanRaw.max_shift_px,
      oscillation_reversals: springPanRaw.oscillation_reversals,
      min_zncc: springPanRaw.min_zncc,
    },
  };

  const panMotion = {
    frames_sampled: panRaw.frames_sampled,
    reversal_threshold_backing_px: 0.50,
    max_shift_backing_px: panRaw.max_shift_px,
    max_frame_to_frame_jump_backing_px: panRaw.max_frame_to_frame_jump_px,
    oscillation_reversals: panRaw.oscillation_reversals,
    min_zncc: panRaw.min_zncc,
  };
  const handoffMotion = {
    frames_sampled: handoffRaw.frames_sampled,
    saw_coarse_fallback_frame: sawCoarseFallback,
    saw_settled_l0_frame: sawSettledL0,
    reversal_threshold_backing_px: 0.50,
    settled_l0_frames_sampled: handoffSettledL0.frames_sampled,
    max_settled_l0_shift_backing_px: handoffSettledL0.max_shift_px,
    settled_l0_oscillation_reversals_gt_0p5_px: handoffSettledL0.oscillation_reversals,
    max_fallback_shift_coarse_tile_px: Number(maxHandoffFallbackCoarseTilePx.toFixed(4)),
    max_pad_calibrated_shift_backing_px: handoffPadCal.max_shift_px,
    max_pad_calibrated_shift_source_l0_px: Number((handoffPadCal.max_shift_px / 3.63).toFixed(4)),
    pad_calibrated_oscillation_reversals_gt_0p5_px: handoffPadCal.oscillation_reversals,
    max_shift_backing_px: handoffRaw.max_shift_px,
    max_raw_shift_css_px: Number((handoffRaw.max_shift_px / pdrTrack).toFixed(4)),
    max_shift_source_l0_px: Number((handoffRaw.max_shift_px / 3.63).toFixed(4)),
    max_frame_to_frame_jump_backing_px: handoffRaw.max_frame_to_frame_jump_px,
    oscillation_reversals: handoffRaw.oscillation_reversals,
    min_zncc: handoffRaw.min_zncc,
  };
  const crossLevelMotion = {
    steps_sampled: crossLevelBackingRaw.frames_sampled,
    pause_pcts_verified: verifiedPausePcts,
    distinct_levels_sampled: [...new Set(ladderLevels)].length,
    level_seam_crossings: seamCrossings,
    max_landmark_shift_backing_px: crossLevelBackingRaw.max_shift_px,
    max_step_jump_backing_px: crossLevelBackingRaw.max_frame_to_frame_jump_px,
    max_landmark_shift_l0_px: crossLevelL0Raw.max_shift_px,
    max_step_jump_l0_px: crossLevelL0Raw.max_frame_to_frame_jump_px,
    oscillation_reversals: crossLevelBackingRaw.oscillation_reversals,
    min_zncc: crossLevelBackingRaw.min_zncc,
  };

  v.__qaSweepResult = {
  mode: modeLabel,
  dpr,
  anchor_l0_px: [cx, cy],
  displayed_zoom_text: v.document.getElementById('zoom-val')?.textContent || '',
  draw_list_source: drawListSource,
  total_raf_frames: totalFrames,
  visible_tiles_sampled: visibleTilesSampled,
  distinct_drawn_levels_count: distinctLevelsSet.size,
  level_transition_frames: levelTransitionFrames,
  mixed_level_frames: mixedLevelFrames,
  sketch_canvas_tiles_used: sketchUsedCount,
  max_tile_l0_pos_err_backing_px: Number(maxTilePosErrBackingPx.toFixed(4)),
  max_tile_l0_size_err_backing_px: Number(maxTileSizeErrBackingPx.toFixed(4)),
  worst_frame: worstFrame,
  calibration_controls: calibrationControls,
  cached_6reversal_seam_registration: cached6ReversalSeam,
  same_mode_6reversal_seam_registration: sameMode6ReversalSeam,
  adjacent_pyramid_seam_phase: adjacentPyramidSeamPhase,
  matched_on_vs_off_registration: matchedOnVsOff,
  dynamic_6reversal_on_vs_off: dynamic6ReversalOnVsOff,
  pan_reversal_content_motion: panMotion,
  zoom_handoff_content_motion: handoffMotion,
  cross_level_landmark_motion: crossLevelMotion,
  zoom_20_to_363_settle_ms: settle20To363Ms,
  l1_95pct_mean_lum: lum95,
  l0_105pct_mean_lum: lum105,
  l1_vs_l0_abs_lum_diff: Number(Math.abs(lum105 - lum95).toFixed(2)),
  zoom_140pct_bottom_right_max_rgb: brMax,
  zoom_140pct_bottom_right_nonblack_px: brNonBlack,
  center_patch_centroid_px: patch363.centroid,
  center_patch_mean_lum: patch363.mean_lum,
  center_patch_nonblack_px: patch363.non_black,
  };
  })().catch(err => {
  v.__qaSweepResult = { error: err?.stack || err?.message || String(err) };
  });
  return true;
  }
"""

    window.evaluate_js(f"({sweep_js})('off', {anchor_cx}, {anchor_cy})")
    sweep_off = wait_js("document.querySelector('#frames iframe.active').contentWindow.__qaSweepResult", timeout=240.0)
    check("error" not in sweep_off, f"T3 OFF sweep error: {sweep_off}")

    set_enhance_mode(True)
    window.evaluate_js(f"({sweep_js})('on', {anchor_cx}, {anchor_cy})")
    sweep_on = wait_js("document.querySelector('#frames iframe.active').contentWindow.__qaSweepResult", timeout=240.0)
    check("error" not in sweep_on, f"T3 ON sweep error: {sweep_on}")

    min_expected_levels = min(3, len(info["levels"]))
    check(
        sweep_on["total_raf_frames"] >= 180
        and sweep_off["total_raf_frames"] >= 180
        and sweep_on["visible_tiles_sampled"] >= 180
        and sweep_off["visible_tiles_sampled"] >= 180,
        f"Expected >= 180 sampled post-draw frames and visible tiles: ON={sweep_on} OFF={sweep_off}",
    )
    check(
        sweep_on["mixed_level_frames"] >= 1
        and sweep_off["mixed_level_frames"] >= 1
        and sweep_on["distinct_drawn_levels_count"] >= min_expected_levels
        and sweep_off["distinct_drawn_levels_count"] >= min_expected_levels
        and sweep_on["level_transition_frames"] >= 12
        and sweep_off["level_transition_frames"] >= 12,
        f"T3 did not exercise non-vacuous mixed-level and multi-level pyramid transitions: ON={sweep_on} OFF={sweep_off}",
    )
    check(
        sweep_on["center_patch_nonblack_px"] >= 32
        and sweep_off["center_patch_nonblack_px"] >= 32
        and sweep_on["center_patch_mean_lum"] > 0.5
        and sweep_off["center_patch_mean_lum"] > 0.5,
        f"T3 center patch lacked actual rendered image content: ON={sweep_on} OFF={sweep_off}",
    )
    check(
        sweep_on["l1_95pct_mean_lum"] > 0.5
        and sweep_on["l0_105pct_mean_lum"] > 0.5
        and sweep_off["l1_95pct_mean_lum"] > 0.5
        and sweep_off["l0_105pct_mean_lum"] > 0.5,
        f"T3 L1/L0 seam patches lacked rendered image content: ON={sweep_on} OFF={sweep_off}",
    )
    check(
        sweep_on["zoom_140pct_bottom_right_max_rgb"] > 0
        and sweep_off["zoom_140pct_bottom_right_max_rgb"] > 0
        and sweep_on["zoom_140pct_bottom_right_nonblack_px"] > 0,
        f"140% zoom bottom-right canvas region was clipped black: ON={sweep_on} OFF={sweep_off}",
    )
    check(
        sweep_on["sketch_canvas_tiles_used"] == 0 and sweep_off["sketch_canvas_tiles_used"] == 0,
        f"sketchCanvas remained active: ON={sweep_on} OFF={sweep_off}",
    )
    check(
        sweep_on["max_tile_l0_pos_err_backing_px"] <= 0.50
        and sweep_off["max_tile_l0_pos_err_backing_px"] <= 0.50,
        f"Tile-to-L0 position error exceeded 0.50 backing px: ON={sweep_on} OFF={sweep_off}",
    )
    expected_pauses = [45, 95, 125, 140, 175, 210, 363, 400]
    has_interior_tile_seam = info["width"] > info["tileSize"] + 160 or info["height"] > info["tileSize"] + 160
    for label, sw in (("OFF", sweep_off), ("ON", sweep_on)):
        cal = sw["calibration_controls"]
        sync_c = cal["draw_viewport_sync_control"]
        tex_c = cal["texture_trackability_control"]
        zp_c = cal["zero_and_positive_shift_calibration"]
        spr_c = cal["native_spring_pan_control"]
        check(
            sync_c["post_draw_frames_captured"] >= 180
            and sync_c["max_draw_viewport_lag_backing_px"] <= 0.05
            and sync_c["png_encoding_calls"] == 0
            and sync_c["median_capture_cost_ms"] <= 60.0
            and sync_c["p95_capture_cost_ms"] <= 160.0
            and sync_c["simulated_1frame_desync_max_shift_backing_px"] >= 4.0,
            f"T3 {label} draw/viewport sync calibration control failed: {sync_c}",
        )
        check(
            tex_c["non_black"] >= 64
            and tex_c["std_lum"] >= 1.5
            and tex_c["structure_tensor_lambda_min"] > 0.05
            and tex_c["zncc_self_corr"] >= 0.999
            and tex_c["zncc_min_1px_neighbor_drop"] >= 0.0005
            and tex_c["zncc_sidelobe_margin"] >= 0.015,
            f"T3 {label} globally unique 2D trackable texture calibration control failed: {tex_c}",
        )
        check(
            zp_c["zero_shift_err_backing_px"] <= 0.05
            and zp_c["max_1px_recovery_err_backing_px"] <= 0.25
            and zp_c["detected_1px_max_shift_backing_px"] >= 0.75
            and zp_c["detected_1px_oscillation_reversals"] >= 5
            and zp_c["max_multi_px_recovery_err_backing_px"] <= 0.35
            and zp_c["detected_multi_px_oscillation_reversals"] >= 3,
            f"T3 {label} known zero/1px/multi-px shift calibration failed: {zp_c}",
        )
        check(
            spr_c["frames_sampled"] >= 3
            and spr_c["oscillation_reversals"] == 0
            and spr_c["max_shift_backing_px"] <= 0.50,
            f"T3 {label} native spring pan control exceeded 0.50 backing px or oscillated: {spr_c}",
        )
        pm = sw["pan_reversal_content_motion"]
        hm = sw["zoom_handoff_content_motion"]
        clm = sw["cross_level_landmark_motion"]
        c6 = sw["cached_6reversal_seam_registration"]
        sm6 = sw["same_mode_6reversal_seam_registration"]
        aps = sw["adjacent_pyramid_seam_phase"]
        check(
            pm["frames_sampled"] >= 15
            and pm["oscillation_reversals"] == 0
            and pm["max_shift_backing_px"] <= 0.50,
            f"T3 {label} 363% pan-reversal canvas image-content motion exceeded 0.50 backing px or oscillated: {pm}",
        )
        check(
            hm["frames_sampled"] >= 5
            and hm["saw_coarse_fallback_frame"] is True
            and hm["saw_settled_l0_frame"] is True
            and hm["settled_l0_frames_sampled"] >= 3
            and hm["max_settled_l0_shift_backing_px"] <= 0.35
            and hm["settled_l0_oscillation_reversals_gt_0p5_px"] == 0
            and hm["max_fallback_shift_coarse_tile_px"] <= 0.50
            and hm["oscillation_reversals"] == 0
            and hm["pad_calibrated_oscillation_reversals_gt_0p5_px"] == 0,
            f"T3 {label} 21%->363% fallback-to-L0 zoom-handoff image-content motion drifted/oscillated or was vacuous: {hm}",
        )
        check(
            c6["frames_compared"] >= 46
            and c6["same_level_frames_compared"] >= 42
            and c6["reversals_exercised"] >= 6
            and c6["reached_400pct"] is True
            and c6["level_transitions"] >= 6
            and (not has_interior_tile_seam or (c6["viewport_tile_seam_crossings"] >= 2 or c6["multi_tile_seam_frames"] >= 8))
            and c6["max_same_level_shift_backing_px"] <= 0.35
            and c6["same_level_oscillation_reversals_gt_0p5_px"] == 0
            and c6["max_pad_calibrated_shift_backing_px"] <= 0.50
            and c6["pad_calibrated_oscillation_reversals_gt_0p5_px"] == 0
            and c6["min_zncc"] >= 0.85,
            f"T3 {label} cached 48-frame 6-reversal 20%<->363%<->400% seam trajectory registration failed: {c6}",
        )
        check(
            sm6["frames_compared"] >= 44
            and sm6["same_level_frames_compared"] >= 12
            and sm6["reversals_exercised"] >= 6
            and sm6["reached_400pct"] is True
            and sm6["level_transitions"] >= 6
            and (not has_interior_tile_seam or (sm6["viewport_tile_seam_crossings"] >= 2 or sm6["multi_tile_seam_frames"] >= 8))
            and sm6["max_same_level_shift_backing_px"] <= 0.35
            and sm6["same_level_oscillation_reversals_gt_0p5_px"] == 0
            and sm6["max_fallback_shift_coarse_tile_px"] <= 0.50
            and sm6["min_zncc"] >= 0.75,
            f"T3 {label} cold-cache 48-frame 6-reversal 20%<->363%<->400% seam trajectory registration failed: {sm6}",
        )
        check(
            aps["seams_checked"] >= 1
            and aps["crossed_levels_count"] == aps["seams_checked"]
            and aps["max_seam_phase_shift_backing_px"] <= 0.50,
            f"T3 {label} adjacent pyramid-seam phase registration exceeded 0.50 backing px: {aps}",
        )
        check(
            clm["steps_sampled"] == 16
            and clm["pause_pcts_verified"] == expected_pauses
            and clm["distinct_levels_sampled"] >= min(2, len(info["levels"]))
            and clm["level_seam_crossings"] >= 6,
            f"T3 {label} 16-step pause/level coverage failed: {clm}",
        )
    matched = sweep_on["matched_on_vs_off_registration"]
    check(
        matched is not None
        and matched["steps_compared"] == 16
        and matched["pause_pcts_verified"] == expected_pauses
        and matched["level_seam_crossings"] >= 6
        and matched["on_vs_off_l0_oscillation_reversals"] == 0
        and matched["max_on_vs_off_shift_source_l0_px"] <= 0.50
        and matched["max_on_vs_off_shift_backing_px"] <= 1.65
        and matched["min_zncc"] >= 0.70
        and matched["fallback_frame0_on_vs_off_shift_source_l0_px"] is not None
        and matched["fallback_frame0_on_vs_off_shift_backing_px"] <= 0.50,
        f"T3 resampling-deconfounded 1:1 matched-scale ON vs OFF registration failed: {matched}",
    )
    dyn6 = sweep_on["dynamic_6reversal_on_vs_off"]
    check(
        dyn6 is not None
        and dyn6["frames_compared"] >= 44
        and dyn6["reversals_exercised"] >= 6
        and dyn6["reached_400pct"] is True
        and dyn6["on_vs_off_l0_oscillation_reversals"] == 0
        and dyn6["max_on_vs_off_shift_source_l0_px"] <= 0.50
        and dyn6["max_on_vs_off_shift_backing_px"] <= 1.65
        and dyn6["min_zncc"] >= 0.70,
        f"T3 6-reversal 20%<->363%<->400% trajectory ON vs OFF registration failed: {dyn6}",
    )
    centroid_delta = float(
        np.hypot(
            sweep_on["center_patch_centroid_px"][0] - sweep_off["center_patch_centroid_px"][0],
            sweep_on["center_patch_centroid_px"][1] - sweep_off["center_patch_centroid_px"][1],
        )
    )
    report["t3_temporal_stability"] = {
        "anchor_l0_px": [anchor_cx, anchor_cy],
        "anchor_trackability": anchor,
        "enhance_off": sweep_off,
        "enhance_on": sweep_on,
        "cached_6reversal_seam_off": sweep_off["cached_6reversal_seam_registration"],
        "cached_6reversal_seam_on": sweep_on["cached_6reversal_seam_registration"],
        "same_mode_6reversal_seam_off": sweep_off["same_mode_6reversal_seam_registration"],
        "same_mode_6reversal_seam_on": sweep_on["same_mode_6reversal_seam_registration"],
        "adjacent_pyramid_seam_phase_off": sweep_off["adjacent_pyramid_seam_phase"],
        "adjacent_pyramid_seam_phase_on": sweep_on["adjacent_pyramid_seam_phase"],
        "matched_on_vs_off_registration": matched,
        "dynamic_6reversal_on_vs_off": dyn6,
        "off_vs_on_centroid_delta_backing_px": round(centroid_delta, 4),
    }

    # 5. T4 — Custom Max Zoom Ceiling & Active View Clamping (600% -> 800% -> active 800%-to-400% spring clamp) in both OFF and ON
    t4_js = """(() => {
  const v = document.querySelector('#frames iframe.active').contentWindow;
  v.__qaT4Res = null;
  (async () => {
    const viewer = v.nd2ViewerState.viewer;
    const vp = viewer.viewport;
    const reachCap = (pct) => {
      v.applyMaxZoomLimit(pct, { persist: false, toast: false });
      vp.zoomTo(vp.getMaxZoom() * 1.5, null, true);
      vp.applyConstraints(true);
      v.updateReadout();
      return {
        limit: pct,
        measured_pct: Math.round(v.deviceZoom() * 100),
        label: v.document.getElementById('zoom-val')?.textContent || '',
      };
    };
    const r600 = reachCap(600);
    const r800 = reachCap(800);
    // Lower limit directly from 800% to 400% WITHOUT calling vp.zoomTo, and let OSD's active constraint spring settle
    v.applyMaxZoomLimit(400, { persist: false, toast: false });
    const t0 = v.performance.now();
    while (v.performance.now() - t0 < 3000) {
      await new Promise(r => v.requestAnimationFrame(r));
      if (!viewer.isAnimating() && Math.abs(vp.getZoom(true) - vp.getZoom(false)) < 1e-5) break;
    }
    v.updateReadout();
    const r400 = {
      limit: 400,
      measured_pct: Math.round(v.deviceZoom() * 100),
      label: v.document.getElementById('zoom-val')?.textContent || '',
      clamped_from_800_without_zoomTo: true,
    };
    const bad900 = v.applyMaxZoomLimit(900, { persist: false, toast: false });
    v.__qaT4Res = { r600, r800, r400, rejected_900: bad900 === false };
  })().catch(err => { v.__qaT4Res = { error: String(err?.stack || err) }; });
  return true;
})()"""
    set_enhance_mode(False)
    window.evaluate_js(t4_js)
    t4_off = wait_js("document.querySelector('#frames iframe.active').contentWindow.__qaT4Res", timeout=15.0)
    set_enhance_mode(True)
    window.evaluate_js(t4_js)
    t4_on = wait_js("document.querySelector('#frames iframe.active').contentWindow.__qaT4Res", timeout=15.0)
    for t4_label, t4_cur in (("OFF", t4_off), ("ON", t4_on)):
        check(
            "error" not in t4_cur
            and abs(t4_cur["r600"]["measured_pct"] - 600) <= 2
            and abs(t4_cur["r800"]["measured_pct"] - 800) <= 2
            and abs(t4_cur["r400"]["measured_pct"] - 400) <= 2
            and t4_cur["rejected_900"] is True,
            f"T4 {t4_label} max zoom ceiling / active view clamp failed: {t4_cur}",
        )
    report["t4_max_zoom_ceiling"] = {
        **t4_on,
        "enhance_off": t4_off,
        "enhance_on": t4_on,
    }

    # 6. T5 — At exact 363% zoom: /api/pixel invariance, scalebar invariance, annotation/ROI + Flip/Rotate invariance, LUT latency, Bookmark HTTP export/restore
    w0, h0 = info["width"], info["height"]
    window.evaluate_js(
        """(() => {
  const v = document.querySelector('#frames iframe.active').contentWindow;
  const vp = v.nd2ViewerState.viewer.viewport;
  const dpr = v.devicePixelRatio || 1;
  const W0 = v.nd2ViewerState.info.width, H0 = v.nd2ViewerState.info.height;
  vp.setRotation(0, true);
  vp.setFlip(false);
  vp.panTo(vp.imageToViewportCoordinates(new v.OpenSeadragon.Point(W0 * 0.5, H0 * 0.5)), true);
  vp.zoomTo(vp.imageToViewportZoom(3.63 / dpr), null, true);
  v.nd2ViewerState.annotations = [];
  v.addAnnotation({ type: 'box', x: Math.round(W0 * 0.5 - 40), y: Math.round(H0 * 0.5 - 30), w: 80, h: 60, text: 'QA Box' });
  v.addAnnotation({ type: 'pin', x: Math.round(W0 * 0.5 + 15), y: Math.round(H0 * 0.5 - 10), text: 'QA Pin' });
  v.renderAnnotations();
  v.updateReadout();
  return true;
  })()
"""
    )
    probe_coords = [
        (w0 // 2, h0 // 2),
        (w0 // 4, h0 // 3),
        ((w0 * 3) // 4, (h0 * 2) // 3),
        (max(0, w0 - 3), max(0, h0 - 3)),
        (min(w0 - 1, 513), min(h0 - 1, 1025)),
    ]
    probe_t5_js = """(() => {
  const v = document.querySelector('#frames iframe.active').contentWindow;
  v.updateReadout();
  v.renderAnnotations();
  const p = v.nd2ViewerState.viewer.viewport.viewerElementToImageCoordinates(new v.OpenSeadragon.Point(320, 240));
  const sb = v.document.getElementById('scalebar');
  const sbl = v.document.getElementById('scalebar-label');
  const layer = v.document.getElementById('ann-layer');
  const toLayer = layer.getScreenCTM().inverse();
  const pts = [];
  for (const poly of layer.querySelectorAll('g.hit > polygon')) {
  for (const xy of poly.getAttribute('points').trim().split(/\\s+/)) {
  const [x, y] = xy.split(',').map(Number);
  const q = new v.DOMPoint(x, y).matrixTransform(toLayer.multiply(poly.getScreenCTM()));
  pts.push([q.x, q.y]);
  }
  }
  return {
  zoom_label: v.document.getElementById('zoom-val')?.textContent || '',
  vp_img_coord: [p.x, p.y],
  scalebar_width: sb?.style.width || '',
  scalebar_label: sbl?.textContent || '',
  ann_points: pts,
  };
  })()
"""

    set_enhance_mode(False)
    pixels_off = [
        json.load(opener.open(f"{slide_base}api/pixel?x={px}&y={py}", timeout=5))
        for px, py in probe_coords
    ]
    t5_off = window.evaluate_js(probe_t5_js)

    set_enhance_mode(True)
    pixels_on = [
        json.load(opener.open(f"{slide_base}api/pixel?x={px}&y={py}", timeout=5))
        for px, py in probe_coords
    ]
    t5_on = window.evaluate_js(probe_t5_js)

    check(pixels_off == pixels_on, f"/api/pixel values differed between OFF and ON: {pixels_off} != {pixels_on}")
    vp_coord_delta = float(np.hypot(t5_on["vp_img_coord"][0] - t5_off["vp_img_coord"][0], t5_on["vp_img_coord"][1] - t5_off["vp_img_coord"][1]))
    check(vp_coord_delta < 1e-4, f"Viewport-to-image coordinate mapping drifted: {vp_coord_delta}")
    check(
        t5_off["scalebar_label"] == t5_on["scalebar_label"] and t5_off["scalebar_width"] == t5_on["scalebar_width"],
        f"Scalebar differed between OFF and ON: {t5_off} vs {t5_on}",
    )
    ann_overlay_delta = max(
        float(np.hypot(a[0] - b[0], a[1] - b[1]))
        for a, b in zip(t5_off["ann_points"], t5_on["ann_points"])
    )
    check(ann_overlay_delta < 0.5, f"Annotation SVG points shifted across Enhance 2x toggle: {ann_overlay_delta}")

    # Verify Flip (Cmd+F) and Rotate (Cmd+T) while Enhance 2x is ON preserve source L0 annotation coordinates
    orient_res = window.evaluate_js(
        """(() => {
  const v = document.querySelector('#frames iframe.active').contentWindow;
  const beforeJson = JSON.stringify(v.nd2ViewerState.annotations);
  const isMac = /Mac|iPhone|iPad/i.test(v.navigator.platform || '');
  const sendKey = (letter) => v.document.dispatchEvent(new v.KeyboardEvent('keydown', {
  key: letter, code: 'Key' + letter.toUpperCase(), metaKey: isMac, ctrlKey: !isMac,
  bubbles: true, cancelable: true,
  }));
  sendKey('f');
  const flipped = v.nd2ViewerState.viewer.viewport.getFlip();
  sendKey('t');
  const rot = v.nd2ViewerState.viewer.viewport.getRotation();
  const afterJson = JSON.stringify(v.nd2ViewerState.annotations);
  v.nd2ViewerState.viewportRelay.displayRotation = 0;
  v.nd2ViewerState.viewportRelay.displayFlipped = false;
  v.applyDesiredDisplayTransform();
  return { flipped, rot, coords_unchanged: beforeJson === afterJson };
  })()
"""
    )
    check(
        orient_res["flipped"] is True and orient_res["coords_unchanged"] is True,
        f"Flip/Rotate under Enhance 2x failed: {orient_res}",
    )

    anchor_px = json.load(
        opener.open(f"{slide_base}api/pixel?x={min(w0 - 1, max(0, int(round(anchor_cx))))}&y={min(h0 - 1, max(0, int(round(anchor_cy))))}", timeout=5)
    )
    lut_ch_idx = max(range(len(anchor_px["values"])), key=lambda idx: float(anchor_px["values"][idx]["value"]))

    def measure_lut_update() -> dict:
        window.evaluate_js(
            f"""(() => {{
              const v = document.querySelector('#frames iframe.active').contentWindow;
              v.__qaLutRes = null;
              (async () => {{
                const state = v.nd2ViewerState;
                const viewer = state.viewer;
                const vp = viewer.viewport;
                const dpr = v.devicePixelRatio || 1;
                const raf = () => new Promise(r => v.requestAnimationFrame(r));
                const waitLoaded = async (minMs = 0, limitMs = 10000) => {{
                  const tStart = v.performance.now();
                  let sawLoading = false, stable = 0;
                  while (v.performance.now() - tStart < limitMs) {{
                    await raf();
                    const it = viewer.world.getItemAt(0);
                    const loaded = !!(it && it.getFullyLoaded() && !viewer.isAnimating());
                    if (!loaded) sawLoading = true;
                    if (loaded) stable++; else stable = 0;
                    if (v.performance.now() - tStart >= minMs && ((sawLoading && stable >= 2) || stable >= 5)) break;
                  }}
                  return Number((v.performance.now() - tStart).toFixed(1));
                }};
                vp.panTo(vp.imageToViewportCoordinates(new v.OpenSeadragon.Point({anchor_cx}, {anchor_cy})), true);
                vp.zoomTo(vp.imageToViewportZoom(3.63 / dpr), null, true);
                await waitLoaded(0, 8000);

                const chIdx = {lut_ch_idx};
                const chMeta = state.info.channels[chIdx];
                const widget = state.lutWidgets?.[chIdx];
                if (!widget || typeof widget.setLut !== 'function') {{
                  throw new Error('Missing LUT widget setLut interface at channel ' + chIdx);
                }}
                const origLut = v.Nd2LutTransfer?.currentLut
                  ? {{ ...v.Nd2LutTransfer.currentLut(chMeta, state.luts[chIdx]) }}
                  : {{ lo: chMeta.window.start, hi: chMeta.window.end, gamma: 1 }};
                const origCol = state.channels[chIdx].color;
                const origVisible = state.channels[chIdx].visible;
                state.channels[chIdx].visible = true;

                const samplePatchRgb = () => {{
                  const c = viewer.drawer?.canvas || v.document.querySelector('.openseadragon-canvas canvas');
                  const ctx = c.getContext('2d');
                  const h = 32;
                  const d = ctx.getImageData(Math.max(0, Math.floor(c.width / 2) - h), Math.max(0, Math.floor(c.height / 2) - h), h * 2, h * 2).data;
                  let r = 0, g = 0, b = 0;
                  for (let i = 0; i < d.length; i += 4) {{ r += d[i]; g += d[i + 1]; b += d[i + 2]; }}
                  const n = (h * 2) * (h * 2);
                  return [r / n, g / n, b / n];
                }};

                const beforeQuery = v.tileQuery();
                const beforeRgb = samplePatchRgb();
                const nextCol = String(origCol || '').toUpperCase() === '#00FFFF' ? '#FF00FF' : '#00FFFF';
                const span = Math.max(2, origLut.hi - origLut.lo);
                const nextHi = Math.max(origLut.lo + 1, Math.round(origLut.lo + span * 0.55));
                state.channels[chIdx].color = nextCol;
                const setOk = widget.setLut({{ lo: origLut.lo, hi: nextHi, gamma: 0.75 }});
                v.refreshTiles({{ force: true }});
                const elapsed = await waitLoaded(0, 10000);
                const afterQuery = v.tileQuery();
                const afterRgb = samplePatchRgb();
                const rgbDelta = Math.hypot(afterRgb[0] - beforeRgb[0], afterRgb[1] - beforeRgb[1], afterRgb[2] - beforeRgb[2]);

                state.channels[chIdx].color = origCol;
                state.channels[chIdx].visible = origVisible;
                const restoreOk = widget.setLut(origLut);
                v.refreshTiles({{ force: true }});
                await waitLoaded(130, 10000);
                const restoredQuery = v.tileQuery();

                v.__qaLutRes = {{
                  elapsed_ms: elapsed,
                  channel_tested: chIdx,
                  set_ok: setOk === true,
                  restore_ok: restoreOk === true,
                  query_changed: afterQuery !== beforeQuery,
                  restored_query_matches: restoredQuery === beforeQuery,
                  canvas_rgb_delta: Number(rgbDelta.toFixed(3)),
                }};
              }})().catch(err => {{
                v.__qaLutRes = {{ error: String(err?.stack || err) }};
              }});
              return true;
            }})()"""
        )
        res = wait_js("document.querySelector('#frames iframe.active').contentWindow.__qaLutRes", timeout=25.0)
        check("error" not in res, f"LUT update check threw error: {res}")
        check(
            res["set_ok"] and res["restore_ok"] and res["query_changed"] and res["restored_query_matches"] and res["canvas_rgb_delta"] > 0.25,
            f"LUT interface did not mutate/restore rendered tiles cleanly: {res}",
        )
        return res

    lut_res_on = measure_lut_update()
    lut_ms_on = float(lut_res_on["elapsed_ms"])
    set_enhance_mode(False)
    lut_res_off = measure_lut_update()
    lut_ms_off = float(lut_res_off["elapsed_ms"])
    set_enhance_mode(True)

    # Exercise Save View -> HTTP api/json-export/download attachment -> Restore View round-trip
    window.evaluate_js(
        """(() => {
          const v = document.querySelector('#frames iframe.active').contentWindow;
          const doc = v.document;
          v.__qaBookmarkDownload = null;
          const origClick = v.HTMLAnchorElement.prototype.click;
          v.HTMLAnchorElement.prototype.click = function () {
            if (String(this.href).includes('api/json-export/download') || String(this.download).endsWith('.view.json')) {
              v.HTMLAnchorElement.prototype.click = origClick;
              v.__qaBookmarkDownload = { href: this.href, download: this.download };
              return;
            }
            return origClick.call(this);
          };
          doc.getElementById('bookmark-name').value = 'QA view';
          doc.getElementById('bookmark-include-luts').checked = true;
          doc.getElementById('bookmark-save').click();
          return true;
        })()"""
    )
    bm_dl = wait_js("document.querySelector('#frames iframe.active').contentWindow.__qaBookmarkDownload", timeout=10.0)
    check(
        "api/json-export/download?token=" in bm_dl["href"]
        and bm_dl["download"].startswith(f"agent-{session.id[:12]}_"),
        f"Bookmark export did not stage an Agent-prefixed HTTP attachment: {bm_dl}",
    )
    with opener.open(bm_dl["href"], timeout=10) as bm_resp:
        disp = bm_resp.headers.get("Content-Disposition", "")
        bm_bytes = bm_resp.read()
    check("attachment" in disp and f"agent-{session.id[:12]}_" in disp, f"Unexpected Content-Disposition: {disp}")
    bm_path = session.exports_root / bm_dl["download"]
    bm_path.write_bytes(bm_bytes)
    bm_doc = json.loads(bm_bytes.decode("utf-8"))

    window.evaluate_js(
        f"""(() => {{
  const v = document.querySelector('#frames iframe.active').contentWindow;
  v.__qaRestoreDone = null;
  (async () => {{
  const vp = v.nd2ViewerState.viewer.viewport;
  vp.zoomTo(vp.imageToViewportZoom(0.45), null, true);
  vp.panTo(new v.OpenSeadragon.Point(0.2, 0.2), true);
  const dt = new v.DataTransfer();
  dt.items.add(new v.File([{json.dumps(bm_bytes.decode('utf-8'))}], {json.dumps(bm_dl['download'])}, {{ type: 'application/json' }}));
  const fileInput = v.document.getElementById('bookmark-file');
  fileInput.files = dt.files;
  await fileInput.onchange();
  const cAfter = vp.viewportToImageCoordinates(vp.getCenter(true));
  const zAfter = vp.viewportToImageZoom(vp.getZoom(true));
  v.__qaRestoreDone = {{
  status: v.document.getElementById('bookmark-status').textContent,
  center_err_l0_px: Math.hypot(cAfter.x - {bm_doc['center'][0]}, cAfter.y - {bm_doc['center'][1]}),
  zoom_err: Math.abs(zAfter - {bm_doc['zoom']}),
  }};
  }})().catch(err => {{
  v.__qaRestoreDone = {{ error: err?.message || String(err), center_err_l0_px: 999, zoom_err: 999 }};
  }});
  return true;
  }})()
"""
    )
    bm_restored = wait_js("document.querySelector('#frames iframe.active').contentWindow.__qaRestoreDone", timeout=15.0)
    check(
        bm_restored["center_err_l0_px"] < 0.5 and bm_restored["zoom_err"] < 1e-3,
        f"Restored bookmark deviated from saved view: {bm_restored}",
    )
    report["t5_invariance_lut_bookmark"] = {
        "zoom_tested": t5_on["zoom_label"],
        "pixel_probes_count": len(probe_coords),
        "api_pixel_exact_match_off_vs_on": True,
        "viewport_to_image_coord_delta_l0_px": round(vp_coord_delta, 8),
        "scalebar_off_vs_on_identical": True,
        "scalebar_label": t5_on["scalebar_label"],
        "annotation_svg_delta_css_px": round(ann_overlay_delta, 5),
        "flip_rotate_invariance": orient_res,
        "lut_drag_update_ms_on": lut_ms_on,
        "lut_drag_update_ms_off": lut_ms_off,
        "lut_verification_on": lut_res_on,
        "lut_verification_off": lut_res_off,
        "bookmark_export_file": str(bm_path),
        "bookmark_content_disposition": disp,
        "bookmark_restore_mode": "dom_datatransfer_js_pipeline",
        "native_picker_verified_by_harness": False,
        "bookmark_restore": bm_restored,
    }

    # 7. T6 — ROI Native uint16 OME-TIFF Bit-Exact Fidelity + Isolated Multi-Plane (Z=3) Verification
    rx = max(0, min(w0 - 64, w0 // 2 - 32))
    ry = max(0, min(h0 - 48, h0 // 2 - 24))
    rw, rh = min(64, w0 - rx), min(48, h0 - ry)
    roi_url = f"{slide_base}api/roi?level=0&x={rx}&y={ry}&w={rw}&h={rh}&format=tiff"
    roi_tiff_path = session.exports_root / f"agent-{session.id[:12]}_roi_fidelity.ome.tif"
    with opener.open(roi_url, timeout=30) as roi_resp:
        roi_tiff_path.write_bytes(roi_resp.read())
    tiff_arr = tifffile.imread(roi_tiff_path)
    if tiff_arr.ndim == 2:
        tiff_arr = tiff_arr[np.newaxis, :, :]
    for dx, dy in ((0, 0), (rw // 2, rh // 2), (rw - 1, rh - 1)):
        px_api = json.load(opener.open(f"{slide_base}api/pixel?x={rx + dx}&y={ry + dy}", timeout=5))
        api_vals = [int(ch["value"]) for ch in px_api["values"]]
        tiff_vals = [int(tiff_arr[c, dy, dx]) for c in range(tiff_arr.shape[0])]
        check(
            api_vals == tiff_vals,
            f"OME-TIFF native pixel mismatch at ({rx + dx}, {ry + dy}): tiff={tiff_vals} != api={api_vals}",
        )

    # Also export 8-bit PNG ROI into exports_root
    roi_png_path = session.exports_root / f"agent-{session.id[:12]}_roi_render.png"
    with opener.open(f"{slide_base}api/roi?level=0&x={rx}&y={ry}&w={rw}&h={rh}&format=png", timeout=30) as png_resp:
        roi_png_path.write_bytes(png_resp.read())
    check(roi_png_path.stat().st_size > 64, "Exported ROI PNG was empty")

    # Multi-plane (Z=3) OME-TIFF stack check in second tab while Tab 1 keeps Enhance 2x ON
    zstack_path = session.exports_root / "slides" / "synthetic_zstack.ome.tif"
    z_arr = np.zeros((3, 2, 128, 128), dtype=np.uint16)
    for zi in range(3):
        z_arr[zi, 0] = (zi + 1) * 1500
        z_arr[zi, 1] = (zi + 1) * 2500
    tifffile.imwrite(
        zstack_path,
        z_arr,
        ome=True,
        photometric="minisblack",
        metadata={
            "axes": "ZCYX",
            "PhysicalSizeX": 0.325,
            "PhysicalSizeXUnit": "µm",
            "PhysicalSizeY": 0.325,
            "PhysicalSizeYUnit": "µm",
            "PhysicalSizeZ": 1.5,
            "PhysicalSizeZUnit": "µm",
            "Channel": {"Name": ["DAPI", "GFP"]},
        },
    )
    open_z_req = urllib.request.Request(
        url + "api/open",
        data=json.dumps({"path": str(zstack_path)}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    opened_z = json.load(opener.open(open_z_req, timeout=15))
    z_sid = opened_z["sid"]
    z_base = f"{url}s/{urllib.parse.quote(z_sid, safe='')}/"
    z_info = json.load(opener.open(z_base + "api/info", timeout=5))
    check(z_info.get("kind") == "plate" and z_info.get("plate", {}).get("Z") == 3, f"Unexpected Z-stack info: {z_info}")
    px_z0 = json.load(opener.open(z_base + "api/pixel?x=16&y=16&t=0&p=0&z=0", timeout=5))
    px_z2 = json.load(opener.open(z_base + "api/pixel?x=16&y=16&t=0&p=0&z=2", timeout=5))
    check(
        px_z0["values"][0]["value"] == 1500 and px_z2["values"][0]["value"] == 4500,
        f"Z-stack plane pixels did not step cleanly: z0={px_z0}, z2={px_z2}",
    )
    with opener.open(z_base + "api/tile/0/0/0.jpg?t=0&p=0&z=2", timeout=10) as z_tile_resp:
        check(z_tile_resp.status == 200 and len(z_tile_resp.read()) > 50, "Z=2 tile render failed")
    enh_tab1_after = json.load(opener.open(slide_base + "api/enhance2x/status", timeout=5))
    check(
        enh_tab1_after.get("baked") is True and enh_tab1_after.get("enabled") is True,
        f"Tab 1 Enhance 2x state changed after Z-stack tab open: {enh_tab1_after}",
    )

    report["t6_exports_and_multiplane"] = {
        "roi_ometiff": {
            "path": str(roi_tiff_path),
            "shape": list(tiff_arr.shape),
            "dtype": str(tiff_arr.dtype),
            "bit_exact_vs_api_pixel": True,
        },
        "roi_png_bytes": roi_png_path.stat().st_size,
        "zstack_multiplane": {
            "sid": z_sid,
            "Z": 3,
            "z0_ch0": px_z0["values"][0]["value"],
            "z2_ch0": px_z2["values"][0]["value"],
            "tab1_enhance2x_preserved": True,
        },
    }
    report["manifest_metrics"] = {
        "reported_version": nd2wsi.__version__,
        "enhance2x_schema": meta_rows.get("schema"),
        "displays_tested_dpr": boot_gate["dpr"],
        "primary_slide": {
            "name": info["name"],
            "dimensions": [info["width"], info["height"]],
            "channels": len(info["channels"]),
            "dtype": info["dtype"],
            "open_ms": open_ms,
            "enhance2x_bake_sec": bake_sec,
            "enhance2x_cache_mb": cache_mb,
            "zoom_20_to_363_settle_ms_on": sweep_on["zoom_20_to_363_settle_ms"],
            "zoom_20_to_363_settle_ms_off": sweep_off["zoom_20_to_363_settle_ms"],
            "lut_drag_update_ms_on": lut_ms_on,
            "lut_drag_update_ms_off": lut_ms_off,
        },
    }
    js_errors = window.evaluate_js(
        """(() => ({
          shell: window.__qaShellErrors || [],
          pane: document.querySelector('#frames iframe.active')?.contentWindow?.__qaPaneErrors || [],
        }))()"""
    )
    report["js_errors"] = js_errors
    check(not js_errors["shell"] and not js_errors["pane"], f"Captured uncaught JS errors/rejections: {js_errors}")
    report["ok"] = True


def run() -> None:
    try:
        run_checks_on_window()
    except Exception:
        report["error"] = traceback.format_exc()
        if "js_errors" not in report:
            try:
                report["js_errors"] = window.evaluate_js(
                    """(() => ({
                      shell: window.__qaShellErrors || [],
                      pane: document.querySelector('#frames iframe.active')?.contentWindow?.__qaPaneErrors || [],
                    }))()"""
                )
            except Exception:
                pass
    finally:
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(report, ensure_ascii=False), flush=True)
        if getattr(api, "_close_coordinator", None) is not None:
            api._close_coordinator.approve_close("enhance2x native QA complete")
        window.destroy()


if __name__ == "__main__":
    try:
        webview.start(run, private_mode=True)
    finally:
        if api._httpd is not None:
            api._stop_server_for_update()
        session.mark_closed()
