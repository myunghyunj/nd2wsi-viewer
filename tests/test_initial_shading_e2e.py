"""End-to-end acceptance tests for initial pyramidal Shading Correction and real IS_3.nd2."""
from __future__ import annotations

import json
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path

import numpy as np
import pytest
from http_fixture import serving
from nd2_fixture import write_synthetic_nd2

from nd2wsi import app
from nd2wsi.cache import (
    CORRECTED_SINGLE_FILE_FORMAT,
    SINGLE_FILE_FORMAT,
    cache_container,
    read_manifest,
)
from nd2wsi.convert import ensure_cache
from nd2wsi.reader import PlaneSelection
from nd2wsi.server import create_server
from nd2wsi.window_sessions import create_window_session

pytest.importorskip("limnd2")
nd2 = pytest.importorskip("nd2")

REAL_IS3_PATH = Path("/Users/myunghyunjeong/Desktop/IS_3.nd2")
DESKTOP_SHARED_CACHE = Path("/Users/myunghyunjeong/Desktop/nd2wsi")


_LOOPBACK_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _post_json(url: str, payload: object, *, timeout: float = 110.0) -> tuple[int, dict]:
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with _LOOPBACK_OPENER.open(req, timeout=timeout) as resp:
            return resp.status, json.load(resp)
    except urllib.error.HTTPError as exc:
        return exc.code, json.load(exc)


def _periodic_slide(path: Path, *, height: int = 256, width: int = 6144) -> Path:
    rng = np.random.default_rng(19)
    y = np.arange(height, dtype=np.float64)[:, None]
    x = np.arange(width, dtype=np.float64)[None, :]
    fitc = 1400.0 * (1.0 + 0.16 * np.cos(2 * np.pi * x / 512.0 + 0.3)) + rng.normal(0.0, 4.0, (height, width)) + 0.0 * y
    cy3 = 1100.0 * (1.0 + 0.14 * np.cos(2 * np.pi * x / 640.0 + 0.7)) + rng.normal(0.0, 4.0, (height, width))
    dapi = 900.0 * (1.0 + 0.10 * np.cos(2 * np.pi * x / 576.0 + 0.2)) + rng.normal(0.0, 4.0, (height, width))
    bf = np.full((height, width), 600.0, dtype=np.float64) + rng.normal(0.0, 2.0, (height, width))
    img = np.clip(np.rint(np.stack([fitc, cy3, dapi, bf], axis=-1)), 0, 65535).astype(np.uint16)
    write_synthetic_nd2(
        path,
        img,
        [("FITC", "#00FF00"), ("CY3", "#FF0000"), ("DAPI", "#0000FF"), ("BF", "#FFFFFF")],
        pixel_um=0.5,
    )
    return path


def _flat_slide(path: Path, *, height: int = 600, width: int = 600, channels=None) -> Path:
    if channels is None:
        channels = [("FITC", "#00FF00"), ("DAPI", "#0000FF")]
    rng = np.random.default_rng(7)
    img = rng.integers(300, 320, size=(height, width, len(channels)), dtype=np.uint16)
    write_synthetic_nd2(path, img, channels, pixel_um=0.5)
    return path


def _desktop_cache_snapshot() -> tuple[bool, int | None]:
    if not DESKTOP_SHARED_CACHE.exists():
        return False, None
    return True, DESKTOP_SHARED_CACHE.stat().st_mtime_ns


def _clone_real_is3(tmp_path: Path) -> Path:
    if not REAL_IS3_PATH.exists():
        pytest.skip(f"Real sample {REAL_IS3_PATH} is not present")
    st1 = REAL_IS3_PATH.stat()
    time.sleep(0.2)
    st2 = REAL_IS3_PATH.stat()
    assert st1.st_size == st2.st_size and st1.st_mtime_ns == st2.st_mtime_ns, (
        f"{REAL_IS3_PATH} is still changing on disk"
    )
    with nd2.ND2File(str(REAL_IS3_PATH)) as reader:
        assert reader.sizes.get("Y", 0) > 0 and reader.sizes.get("X", 0) > 0
    clone = tmp_path / "IS_3.nd2"
    subprocess.run(["cp", "-c", str(REAL_IS3_PATH), str(clone)], check=True)
    return clone


def test_e2e_server_preflight_and_open_mixed_batch(tmp_path, monkeypatch):
    monkeypatch.setenv("ND2WSI_APP_SUPPORT_DIR", str(tmp_path / "app-support"))
    eligible_yes = _periodic_slide(tmp_path / "eligible_yes.nd2")
    eligible_unchanged = _flat_slide(tmp_path / "eligible_unchanged.nd2")
    eligible_no = _periodic_slide(tmp_path / "eligible_no.nd2")
    cached = _periodic_slide(tmp_path / "already_cached.nd2")
    ensure_cache(cached)
    dapi_only = _flat_slide(tmp_path / "dapi_only.nd2", channels=[("DAPI", "#0000FF")])
    other_svs = tmp_path / "other.svs"
    other_svs.write_bytes(b"placeholder")

    user_session = create_window_session("user", tmp_path / "user-sessions")
    httpd = create_server([], port=0, window_session=user_session)
    base = f"http://127.0.0.1:{httpd.server_address[1]}/{httpd.token}"
    try:
        with serving(httpd):
            dotted_yes = str(eligible_yes.parent / "." / eligible_yes.name)
            st, pre = _post_json(
                f"{base}/api/open/preflight",
                {
                    "paths": [
                        dotted_yes,
                        str(eligible_unchanged),
                        str(eligible_no),
                        str(cached),
                        str(dapi_only),
                        str(other_svs),
                    ]
                },
            )
            assert st == 200
            items = pre["items"]
            assert [it["eligible"] for it in items] == [True, True, True, False, False, False]
            assert items[0]["resolved_path"] == str(eligible_yes.resolve())
            assert all(isinstance(it["estimated_seconds"], int) and it["estimated_seconds"] >= 30 for it in items[:3])
            assert all(it["estimated_seconds"] is None for it in items[3:])

            # 1. Yes -> builds nd2wsi-cache/5 directly via POST /api/open
            st_yes, body_yes = _post_json(
                f"{base}/api/open",
                {"path": str(eligible_yes), "shadow_correction": True},
            )
            assert st_yes == 200 and body_yes.get("sid")
            yes_store = cache_container(eligible_yes.resolve(), PlaneSelection())
            yes_manifest = read_manifest(yes_store)
            assert yes_manifest is not None
            assert yes_manifest["format"] == CORRECTED_SINGLE_FILE_FORMAT
            assert yes_manifest["h_correction"]["applied"] is True

            # 2. Yes with flat/undetected pattern -> automatic unchanged fallback to nd2wsi-cache/4
            st_unchanged, body_unchanged = _post_json(
                f"{base}/api/open",
                {"path": str(eligible_unchanged), "shadow_correction": True},
            )
            assert st_unchanged == 200 and body_unchanged.get("sid")
            unchanged_store = cache_container(eligible_unchanged.resolve(), PlaneSelection())
            unchanged_manifest = read_manifest(unchanged_store)
            assert unchanged_manifest is not None
            assert unchanged_manifest["format"] == SINGLE_FILE_FORMAT
            assert "h_correction" not in unchanged_manifest

            # 3. No -> builds regular nd2wsi-cache/4
            st_no, body_no = _post_json(
                f"{base}/api/open",
                {"path": str(eligible_no), "shadow_correction": False},
            )
            assert st_no == 200 and body_no.get("sid")
            no_store = cache_container(eligible_no.resolve(), PlaneSelection())
            no_manifest = read_manifest(no_store)
            assert no_manifest is not None
            assert no_manifest["format"] == SINGLE_FILE_FORMAT
            assert "h_correction" not in no_manifest

            # Subsequent preflight marks all three now-cached slides ineligible
            st_after, pre_after = _post_json(
                f"{base}/api/open/preflight",
                {"paths": [str(eligible_yes), str(eligible_unchanged), str(eligible_no)]},
            )
            assert st_after == 200
            assert [it["eligible"] for it in pre_after["items"]] == [False, False, False]
    finally:
        user_session.mark_closed()


def test_e2e_api_welcome_startup_and_multi_file_shadow_choices(tmp_path, monkeypatch):
    monkeypatch.setenv("ND2WSI_APP_SUPPORT_DIR", str(tmp_path / "app-support"))
    first = _periodic_slide(tmp_path / "first.nd2")
    second = _periodic_slide(tmp_path / "second.nd2")
    cached = _periodic_slide(tmp_path / "cached.nd2")
    ensure_cache(cached)
    dapi_only = _flat_slide(tmp_path / "dapi_only.nd2", channels=[("DAPI", "#0000FF")])

    user_session = create_window_session("user", tmp_path / "user-sessions")
    api = app.Api(first, window_session=user_session)
    try:
        assert api.take_initial_paths() == {"paths": [str(first)], "prompt": True}
        assert api.take_initial_paths() == {"paths": [], "prompt": True}

        inspected = api.inspect_open_paths([str(first), str(second), str(cached), str(dapi_only)])
        assert [it["eligible"] for it in inspected] == [True, True, False, False]

        url = api.open_paths(
            [str(first), str(second), str(cached), str(dapi_only)],
            shadow_choices={
                str(first.resolve()): True,
                str(second.resolve()): False,
            },
        )
        assert isinstance(url, str) and url.startswith("http://127.0.0.1:")
        assert api._httpd is not None
        assert len(api._httpd.registry.listing()) == 4

        first_manifest = read_manifest(cache_container(first.resolve(), PlaneSelection()))
        second_manifest = read_manifest(cache_container(second.resolve(), PlaneSelection()))
        cached_manifest = read_manifest(cache_container(cached.resolve(), PlaneSelection()))
        assert first_manifest["format"] == CORRECTED_SINGLE_FILE_FORMAT
        assert first_manifest["h_correction"]["applied"] is True
        assert second_manifest["format"] == SINGLE_FILE_FORMAT
        assert "h_correction" not in second_manifest
        assert cached_manifest["format"] == SINGLE_FILE_FORMAT
    finally:
        api._stop_server_for_update()
        user_session.mark_closed()


def test_e2e_real_is3_preflight_and_shadow_correction_true_clone(tmp_path, monkeypatch):
    monkeypatch.setenv("ND2WSI_APP_SUPPORT_DIR", str(tmp_path / "app-support"))
    desktop_before = _desktop_cache_snapshot()
    clone = _clone_real_is3(tmp_path)

    user_session = create_window_session("user", tmp_path / "user-sessions")
    httpd = create_server([], port=0, window_session=user_session)
    base = f"http://127.0.0.1:{httpd.server_address[1]}/{httpd.token}"
    try:
        with serving(httpd):
            st_pre, pre = _post_json(f"{base}/api/open/preflight", {"paths": [str(clone)]})
            assert st_pre == 200
            item = pre["items"][0]
            assert item["eligible"] is True
            assert isinstance(item["estimated_seconds"], int) and item["estimated_seconds"] >= 30

            st_open, opened = _post_json(
                f"{base}/api/open",
                {"path": str(clone), "shadow_correction": True},
                timeout=115.0,
            )
            assert st_open == 200 and opened.get("sid")
            store = cache_container(clone.resolve(), PlaneSelection())
            manifest = read_manifest(store)
            assert manifest is not None
            assert manifest["format"] in (CORRECTED_SINGLE_FILE_FORMAT, SINGLE_FILE_FORMAT)
            if manifest["format"] == CORRECTED_SINGLE_FILE_FORMAT:
                assert manifest["h_correction"]["applied"] is True

            st_after, pre_after = _post_json(f"{base}/api/open/preflight", {"paths": [str(clone)]})
            assert st_after == 200
            assert pre_after["items"][0]["eligible"] is False
    finally:
        user_session.mark_closed()

    assert _desktop_cache_snapshot() == desktop_before


def test_e2e_real_is3_shadow_correction_false_clone(tmp_path, monkeypatch):
    monkeypatch.setenv("ND2WSI_APP_SUPPORT_DIR", str(tmp_path / "app-support"))
    desktop_before = _desktop_cache_snapshot()
    clone = _clone_real_is3(tmp_path)

    user_session = create_window_session("user", tmp_path / "user-sessions")
    httpd = create_server([], port=0, window_session=user_session)
    base = f"http://127.0.0.1:{httpd.server_address[1]}/{httpd.token}"
    try:
        with serving(httpd):
            st_open, opened = _post_json(
                f"{base}/api/open",
                {"path": str(clone), "shadow_correction": False},
                timeout=115.0,
            )
            assert st_open == 200 and opened.get("sid")
            store = cache_container(clone.resolve(), PlaneSelection())
            manifest = read_manifest(store)
            assert manifest is not None
            assert manifest["format"] == SINGLE_FILE_FORMAT
            assert "h_correction" not in manifest

            st_after, pre_after = _post_json(f"{base}/api/open/preflight", {"paths": [str(clone)]})
            assert st_after == 200
            assert pre_after["items"][0]["eligible"] is False
    finally:
        user_session.mark_closed()

    assert _desktop_cache_snapshot() == desktop_before
