"""End-to-end tests for v2.8.1 coordinate-invariant pre-baked Enhance 2x slide caches."""

from __future__ import annotations

import contextlib
import io
import json
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import numpy as np
import pytest
import zarr
from PIL import Image

from nd2wsi.enhance_cache import enhance_cache_path, remove_enhance2x_caches_for_anchor
from nd2wsi.server import create_server, server_url


def _write_multilevel_fluor_store(path: Path, tile: int = 64) -> None:
    """Create a 2-level (140x132 -> 70x66) 2-channel uint16 fluorescence store."""
    root = zarr.open_group(str(path), mode="w", zarr_format=2)
    h, w = 132, 140
    yy, xx = np.mgrid[0:h, 0:w]
    dapi = np.full((h, w), 140.0, dtype=np.float32)
    gfp = np.full((h, w), 90.0, dtype=np.float32)
    # Add diffuse out-of-focus background haze + crisp sub-resolution puncta across tile seams
    dapi += 900.0 * np.exp(-((xx - 64.0) ** 2 + (yy - 64.0) ** 2) / (2.0 * 14.0**2))
    for cx, cy in ((62.2, 63.8), (66.1, 64.2), (105.0, 95.0)):
        dapi += 16000.0 * np.exp(-((xx - cx) ** 2 + (yy - cy) ** 2) / (2.0 * 1.15**2))
        gfp += 12000.0 * np.exp(-((xx - (cx + 1.5)) ** 2 + (yy - cy) ** 2) / (2.0 * 1.15**2))

    l0 = np.stack([np.clip(dapi, 0, 65535), np.clip(gfp, 0, 65535)], axis=0).astype(np.uint16)
    l1 = l0[:, ::2, ::2].copy()

    a0 = root.create_array("0", shape=l0.shape, chunks=(1, tile, tile), dtype=np.uint16)
    a0[:] = l0
    a1 = root.create_array("1", shape=l1.shape, chunks=(1, tile, tile), dtype=np.uint16)
    a1[:] = l1
    root.attrs["multiscales"] = [{"datasets": [{"path": "0"}, {"path": "1"}]}]
    root.attrs.update(
        {
            "nd2wsi": {
                "version": 2,
                "source": "exm_puncta.nd2",
                "tile": tile,
                "dtype": "uint16",
                "rgb": False,
                "pixel_size_um": [0.1625, 0.1625],
                "levels": [
                    {"path": "0", "width": w, "height": h, "downsample": 1},
                    {"path": "1", "width": l1.shape[2], "height": l1.shape[1], "downsample": 2},
                ],
                "selection": {"z": 0, "t": 0, "p": 0},
                "notes": [],
            },
            "omero": {
                "channels": [
                    {
                        "label": "DAPI",
                        "color": "4488FF",
                        "active": True,
                        "window": {"min": 0.0, "max": 65535.0, "start": 120.0, "end": 18000.0},
                    },
                    {
                        "label": "GFP",
                        "color": "00FF66",
                        "active": True,
                        "window": {"min": 0.0, "max": 65535.0, "start": 80.0, "end": 14000.0},
                    },
                ]
            },
        }
    )


def _http_json(url: str, payload: dict | None = None) -> dict:
    if payload is None:
        with urllib.request.urlopen(url, timeout=10) as resp:
            return json.loads(resp.read())
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read())


def test_prebaked_enhance2x_coordinate_invariance_live_lut_reopen_and_revoke(tmp_path: Path):
    store_path = tmp_path / "exm_puncta.ome.zarr"
    _write_multilevel_fluor_store(store_path, tile=64)

    httpd = create_server([store_path], host="127.0.0.1", port=0)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    try:
        base = server_url(httpd, "127.0.0.1")
        sid = httpd.registry.listing()[0]["sid"]
        sbase = f"{base}s/{sid}/"
        st = httpd.registry.get(sid)
        assert st is not None

        info_before = _http_json(sbase + "api/info")
        px_before = _http_json(sbase + "api/pixel?x=62&y=64")
        roi_before = urllib.request.urlopen(
            sbase + "api/roi?level=0&x=10&y=12&w=48&h=40&format=png&c=0,1", timeout=10
        ).read()

        # Save an annotation before baking Enhance 2x
        ann_saved = _http_json(
            sbase + "api/annotations",
            {
                "items": [
                    {"id": "box-1", "type": "box", "x": 20.5, "y": 30.25, "w": 44.0, "h": 36.0, "text": "ROI 1"}
                ]
            },
        )
        assert ann_saved["ok"] is True

        # Initial Enhance 2x status is unbaked idle with time & MB estimates
        st0 = _http_json(sbase + "api/enhance2x/status")
        assert st0["supported"] is True
        assert st0["baked"] is False
        assert st0["enabled"] is False
        assert st0["est_seconds"] >= 1
        assert st0["est_megabytes"] >= 1
        gen = st0["generation"]

        # Start pre-baking and wait until ready
        started = _http_json(sbase + "api/enhance2x/start", {"generation": gen})
        assert started["state"] in ("building", "ready")

        deadline = time.monotonic() + 15.0
        cur = started
        while cur["state"] == "building" and time.monotonic() < deadline:
            time.sleep(0.05)
            cur = _http_json(sbase + "api/enhance2x/status")
        assert cur["state"] == "ready"
        assert cur["baked"] is True
        assert cur["enabled"] is True
        assert cur["pct"] == 100
        assert cur["cache_bytes"] > 0

        cache_file = enhance_cache_path(st)
        assert cache_file is not None and cache_file.is_file()
        assert cache_file.parent.name == "enhance2x"

        # 1. Strict Coordinate Invariance: info, pixelSizeUm, levels, raw pixel probe,
        #    annotations, and ROI export dimensions/pixels are 100% identical!
        info_after = _http_json(sbase + "api/info")
        assert info_after["width"] == info_before["width"] == 140
        assert info_after["height"] == info_before["height"] == 132
        assert info_after["tileSize"] == info_before["tileSize"] == 64
        assert info_after["pixelSizeUm"] == info_before["pixelSizeUm"] == [0.1625, 0.1625]
        assert info_after["levels"] == info_before["levels"]

        px_after = _http_json(sbase + "api/pixel?x=62&y=64")
        assert px_after["values"] == px_before["values"]

        ann_after = _http_json(sbase + "api/annotations")
        assert ann_after["items"][0]["x"] == 20.5
        assert ann_after["items"][0]["w"] == 44.0

        roi_after = urllib.request.urlopen(
            sbase + "api/roi?level=0&x=10&y=12&w=48&h=40&format=png&c=0,1", timeout=10
        ).read()
        assert roi_after == roi_before

        # 2. Pre-baked tiles serve 2x (128x128) on Level 0, edge-exact 2x (24x128) on right border,
        #    and haze-cleared 1x (64x64) on overview Level 1!
        t_l0_1x = urllib.request.urlopen(sbase + "api/tile/0/0/0.jpg?c=0,1", timeout=10).read()
        t_l0_2x = urllib.request.urlopen(sbase + "api/tile/0/0/0.jpg?c=0,1&enhance=2x", timeout=10).read()
        t_edge_2x = urllib.request.urlopen(sbase + "api/tile/0/2/0.jpg?c=0,1&enhance=2x", timeout=10).read()
        t_l1_2x = urllib.request.urlopen(sbase + "api/tile/1/0/0.jpg?c=0,1&enhance=2x", timeout=10).read()

        assert Image.open(io.BytesIO(t_l0_1x)).size == (64, 64)
        assert Image.open(io.BytesIO(t_l0_2x)).size == (128, 128)
        # Native width 140 -> tx=2 covers x=128..140 (12 px) -> 2x tile is (24, 128)
        assert Image.open(io.BytesIO(t_edge_2x)).size == (24, 128)
        assert Image.open(io.BytesIO(t_l1_2x)).size == (64, 64)

        # 3. Live LUT / visibility / custom color edits work directly on baked planes without rebaking!
        mtime_before_lut = cache_file.stat().st_mtime_ns
        t_dapi_only = urllib.request.urlopen(
            sbase + "api/tile/0/0/0.jpg?c=0&win=0:120:6000:1.2&col=0:FF00FF&enhance=2x", timeout=10
        ).read()
        arr_both = np.asarray(Image.open(io.BytesIO(t_l0_2x)))
        arr_magenta = np.asarray(Image.open(io.BytesIO(t_dapi_only)))
        assert arr_magenta.shape == (128, 128, 3)
        assert not np.array_equal(arr_both, arr_magenta)
        assert cache_file.stat().st_mtime_ns == mtime_before_lut

        # 4. Instant 0 ms toggle Off and On
        toggled_off = _http_json(sbase + "api/enhance2x/toggle", {"generation": gen, "enabled": False})
        assert toggled_off["baked"] is True and toggled_off["enabled"] is False
        toggled_on = _http_json(sbase + "api/enhance2x/toggle", {"generation": gen, "enabled": True})
        assert toggled_on["baked"] is True and toggled_on["enabled"] is True

        # 5. Revoke removes the .enhance2x file from disk and increments enhance_revision
        revoked = _http_json(sbase + "api/enhance2x/revoke", {"generation": gen})
        assert revoked["baked"] is False
        assert revoked["enabled"] is False
        assert revoked["enhance_revision"] > cur["enhance_revision"]
        assert not cache_file.exists()
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_prebaked_enhance2x_persists_across_reopen_and_respects_agent_boundary(tmp_path: Path):
    store_path = tmp_path / "persist_slide.ome.zarr"
    _write_multilevel_fluor_store(store_path, tile=64)

    # First session: bake Enhance 2x cache
    httpd1 = create_server([store_path], host="127.0.0.1", port=0)
    t1 = threading.Thread(target=httpd1.serve_forever, daemon=True)
    t1.start()
    try:
        base1 = server_url(httpd1, "127.0.0.1")
        sid1 = httpd1.registry.listing()[0]["sid"]
        sbase1 = f"{base1}s/{sid1}/"
        gen1 = _http_json(sbase1 + "api/enhance2x/status")["generation"]
        _http_json(sbase1 + "api/enhance2x/start", {"generation": gen1})
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            st_cur = _http_json(sbase1 + "api/enhance2x/status")
            if st_cur["baked"]:
                break
            time.sleep(0.05)
        assert st_cur["baked"] is True
    finally:
        httpd1.shutdown()
        httpd1.server_close()

    # Second session: reopening the slide automatically detects & enables the verified .enhance2x cache!
    httpd2 = create_server([store_path], host="127.0.0.1", port=0)
    t2 = threading.Thread(target=httpd2.serve_forever, daemon=True)
    t2.start()
    try:
        base2 = server_url(httpd2, "127.0.0.1")
        sid2 = httpd2.registry.listing()[0]["sid"]
        sbase2 = f"{base2}s/{sid2}/"
        st2 = _http_json(sbase2 + "api/enhance2x/status")
        assert st2["baked"] is True
        assert st2["enabled"] is True
        assert st2["state"] == "ready"

        # Restricted Agent window cannot revoke or overwrite user's shared Enhance 2x cache (403)
        slide_state = httpd2.registry.get(sid2)
        assert slide_state is not None
        slide_state.correction_write_allowed = False
        req = urllib.request.Request(
            sbase2 + "api/enhance2x/revoke",
            data=json.dumps({"generation": st2["generation"]}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as exc_info:
            urllib.request.urlopen(req, timeout=5)
        assert exc_info.value.code == 403
    finally:
        httpd2.shutdown()
        httpd2.server_close()

    # Anchor-based cache removal deletes all associated .enhance2x files and cleans empty directory
    freed = remove_enhance2x_caches_for_anchor(store_path)
    assert freed > 0
    assert not (tmp_path / "nd2wsi" / "enhance2x").exists()


def test_enhance2x_v2_box_mean_multiscale_continuity_v1_invalidation_and_pooled_revoke(tmp_path: Path):
    """Verify L1/L2 baked tiles equal exact box-mean reductions of 2x L0 on odd dimensions (4-ch),
    stale v1 schema caches trigger a clean rebuild, and pooled SQLite readers release handles on revoke."""
    import sqlite3
    from concurrent.futures import ThreadPoolExecutor

    from nd2wsi.enhance_cache import ENHANCE2X_SCHEMA

    assert ENHANCE2X_SCHEMA == "nd2wsi-enhance2x/2"

    store_path = tmp_path / "odd_4ch.ome.zarr"
    tile = 64
    w0, h0 = 151, 133
    w1, h1 = w0 // 2, h0 // 2  # 75 x 66
    w2, h2 = w1 // 2, h1 // 2  # 37 x 33
    root = zarr.open_group(str(store_path), mode="w", zarr_format=2)
    rng = np.random.default_rng(28102)
    yy, xx = np.mgrid[0:h0, 0:w0].astype(np.float32)
    l0 = np.zeros((4, h0, w0), dtype=np.uint16)
    for ci in range(4):
        plane = 150.0 + 1800.0 * np.exp(-((xx - 78.0) ** 2 + (yy - 66.0) ** 2) / (2.0 * 28.0**2))
        for _ in range(18):
            cx = float(rng.uniform(12, w0 - 12))
            cy = float(rng.uniform(12, h0 - 12))
            plane += float(rng.uniform(8000, 24000)) * np.exp(-((xx - cx) ** 2 + (yy - cy) ** 2) / (2.0 * 1.4**2))
        l0[ci] = np.clip(np.rint(plane), 0, 65535).astype(np.uint16)

    def floor_ds2(arr: np.ndarray) -> np.ndarray:
        hh, ww = (arr.shape[1] // 2) * 2, (arr.shape[2] // 2) * 2
        s = (
            arr[:, 0:hh:2, 0:ww:2].astype(np.uint32)
            + arr[:, 1:hh:2, 0:ww:2].astype(np.uint32)
            + arr[:, 0:hh:2, 1:ww:2].astype(np.uint32)
            + arr[:, 1:hh:2, 1:ww:2].astype(np.uint32)
        )
        return ((s + 2) // 4).astype(np.uint16)

    l1 = floor_ds2(l0)
    l2 = floor_ds2(l1)
    for path_k, arr_k in (("0", l0), ("1", l1), ("2", l2)):
        ds_arr = root.create_array(path_k, shape=arr_k.shape, chunks=(1, tile, tile), dtype=np.uint16)
        ds_arr[:] = arr_k

    root.attrs["multiscales"] = [{"datasets": [{"path": "0"}, {"path": "1"}, {"path": "2"}]}]
    root.attrs["nd2wsi"] = {
        "version": 2,
        "source": "2-2.nd2",
        "tile": tile,
        "dtype": "uint16",
        "rgb": False,
        "pixel_size_um": [0.1625, 0.1625],
        "levels": [
            {"path": "0", "width": w0, "height": h0, "downsample": 1},
            {"path": "1", "width": w1, "height": h1, "downsample": 2},
            {"path": "2", "width": w2, "height": h2, "downsample": 4},
        ],
        "selection": {"z": 0, "t": 0, "p": 0},
        "notes": [],
    }
    root.attrs["omero"] = {
        "channels": [
            {"label": lbl, "color": col, "active": True, "window": {"min": 0.0, "max": 65535.0, "start": 140.0, "end": 18000.0}}
            for lbl, col in (("DAPI", "4488FF"), ("FITC", "00FF66"), ("CY3", "FF9900"), ("CY5", "FF3366"))
        ]
    }

    httpd = create_server([store_path], host="127.0.0.1", port=0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        base = server_url(httpd, "127.0.0.1")
        sid = httpd.registry.listing()[0]["sid"]
        sbase = f"{base}s/{sid}/"
        st = httpd.registry.get(sid)
        assert st is not None

        # Write a legacy v1 .enhance2x cache file and verify it is rejected as unbaked
        cpath = enhance_cache_path(st)
        assert cpath is not None
        cpath.parent.mkdir(parents=True, exist_ok=True)
        with contextlib.closing(sqlite3.connect(str(cpath))) as legacy_conn:
            legacy_conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            legacy_conn.executemany(
                "INSERT INTO meta (key, value) VALUES (?, ?)",
                [("schema", "nd2wsi-enhance2x/1"), ("complete", "true"), ("fingerprint", "{}")],
            )
            legacy_conn.commit()

        st_v1 = _http_json(sbase + "api/enhance2x/status")
        assert st_v1["baked"] is False

        # Rebuild cleanly into v2
        _http_json(sbase + "api/enhance2x/start", {"generation": st_v1["generation"]})
        deadline = time.monotonic() + 30.0
        while time.monotonic() < deadline:
            cur = _http_json(sbase + "api/enhance2x/status")
            if cur["baked"] or cur.get("state") in ("failed", "cancelled"):
                break
            time.sleep(0.05)
        assert cur["baked"] is True, f"Enhance 2x v2 bake did not complete: {cur}"

        enh_store = st.enhance2x.store_for(None)
        assert enh_store is not None

        def stitch_baked_level(lv_path: str, lw: int, lh: int, mult: int) -> np.ndarray:
            full = np.zeros((4, lh * mult, lw * mult), dtype=np.uint16)
            nx = (lw + tile - 1) // tile
            ny = (lh + tile - 1) // tile
            for ty in range(ny):
                for tx in range(nx):
                    sub = enh_store.read_tile(lv_path, tx, ty, [0, 1, 2, 3], n_total_channels=4)
                    assert sub is not None
                    y0, x0 = ty * tile * mult, tx * tile * mult
                    full[:, y0 : y0 + sub.shape[1], x0 : x0 + sub.shape[2]] = sub
            return full

        baked_l0 = stitch_baked_level("0", w0, h0, 2)
        baked_l1 = stitch_baked_level("1", w1, h1, 1)
        baked_l2 = stitch_baked_level("2", w2, h2, 1)
        assert baked_l0.shape == (4, h0 * 2, w0 * 2)
        assert baked_l1.shape == (4, h1, w1)
        assert baked_l2.shape == (4, h2, w2)

        # L1 must equal exact 4x4 rounded box-mean of 2x L0 (zero radiometric or centroid jump!)
        expected_l1 = (
            (
                baked_l0[:, : h1 * 4, : w1 * 4]
                .reshape((4, h1, 4, w1, 4))
                .sum(axis=(2, 4), dtype=np.uint32)
                + 8
            )
            // 16
        ).astype(np.uint16)
        assert np.array_equal(baked_l1, expected_l1)

        # L2 must equal exact 2x2 rounded box-mean of L1
        expected_l2 = (
            (
                baked_l1[:, : h2 * 2, : w2 * 2]
                .reshape((4, h2, 2, w2, 2))
                .sum(axis=(2, 4), dtype=np.uint32)
                + 2
            )
            // 4
        ).astype(np.uint16)
        assert np.array_equal(baked_l2, expected_l2)

        # Concurrent multi-threaded tile reads populate the SQLite connection pool cleanly,
        # and revoke() drains/closes pooled handles and removes the file on disk.
        from nd2wsi.enhance_cache import _ENHANCE_CHUNK_CACHE

        def fetch_worker(i: int) -> tuple[int, int, int]:
            _ENHANCE_CHUNK_CACHE.purge_path(cpath)
            arr = enh_store.read_tile("0", i % 3, (i // 3) % 3, [0, 1, 2, 3], n_total_channels=4)
            assert arr is not None
            return arr.shape

        with ThreadPoolExecutor(max_workers=6) as ex:
            shapes = list(ex.map(fetch_worker, range(18)))
        assert len(shapes) == 18

        rev = _http_json(sbase + "api/enhance2x/revoke", {"generation": st_v1["generation"]})
        assert rev["baked"] is False
        assert not cpath.exists()
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_canvas_drawer_disables_sketch_canvas_edge_smoothing():
    repo_root = Path(__file__).resolve().parents[1]
    app_js = (repo_root / "nd2wsi" / "static" / "app.js").read_text(encoding="utf-8")
    assert "smoothTileEdgesMinZoom: Infinity" in app_js
    assert "refreshTiles(false" not in app_js
    assert "refreshTiles({ force: true })" in app_js
