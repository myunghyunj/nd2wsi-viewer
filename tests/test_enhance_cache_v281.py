"""End-to-end tests for v2.8.1 coordinate-invariant pre-baked Enhance 2x slide caches."""

from __future__ import annotations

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
