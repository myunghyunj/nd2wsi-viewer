import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor

import pytest

from nd2wsi.window_sessions import AGENT_DIRECTIVE, create_window_session


def test_new_windows_never_share_identity_or_storage(tmp_path):
    with ThreadPoolExecutor(max_workers=4) as pool:
        sessions = list(pool.map(lambda role: create_window_session(role, tmp_path), ["user", "agent"] * 6))
    assert len({s.id for s in sessions}) == 12
    assert len({s.root for s in sessions}) == 12
    for session in sessions:
        assert session.annotation_root.is_dir()
        assert session.exports_root.is_dir()
        assert session.drafts_root.is_dir()
        record = json.loads((session.root / "session.json").read_text())
        assert record["pid"] == os.getpid()
        assert record["role"] == session.role
        assert record["agent_directive"] == AGENT_DIRECTIVE
        assert list(session.annotation_root.iterdir()) == []


def test_context_makes_agent_boundary_explicit(tmp_path):
    session = create_window_session("agent", tmp_path)
    context = session.as_dict()
    assert context["annotation_mode"] == "isolated-snapshot"
    assert "NEW Agent window" in context["agent_directive"]
    assert "Never reuse" in context["agent_directive"]
    assert "OS mouse and keyboard focus is shared" in context["agent_directive"]
    assert context["new_window_supported"] is True


def test_close_preserves_results_and_drafts(tmp_path):
    session = create_window_session("agent", tmp_path)
    draft = session.drafts_root / "conflict.json"
    draft.write_text('{"items": []}')
    snapshot = session.annotation_root / "slide.json"
    snapshot.write_text('{"items": [{"id": "manual-original"}]}')
    session.record_endpoint("http://127.0.0.1:43123/")
    session.mark_closed()
    assert draft.read_text() == '{"items": []}'
    assert "manual-original" in snapshot.read_text()
    record = json.loads((session.root / "session.json").read_text())
    assert record["state"] == "closed"
    assert record["endpoint"] == "http://127.0.0.1:43123/"
    assert "closed_at" in record
    assert not list(session.root.glob("*.tmp"))


@pytest.mark.parametrize("role", ["Agent", "", "../../", None])
def test_invalid_role_writes_nothing(tmp_path, role):
    with pytest.raises(ValueError):
        create_window_session(role, tmp_path / "new")
    assert not (tmp_path / "new").exists()


def test_explicit_session_root_for_isolated_validation(tmp_path, monkeypatch):
    monkeypatch.setenv("ND2WSI_WINDOW_SESSION_ROOT", str(tmp_path))
    session = create_window_session("user")
    assert session.root.parent == tmp_path
    assert session.as_dict()["annotation_mode"] == "shared-with-conflict-check"
    if os.name != "nt":
        assert session.root.stat().st_mode & 0o777 == 0o700
        assert (session.root / "session.json").stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("with_local_app_data", [False, True])
def test_windows_default_session_root_uses_local_app_data(tmp_path, monkeypatch, with_local_app_data):
    from pathlib import Path

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.delenv("ND2WSI_WINDOW_SESSION_ROOT", raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    if with_local_app_data:
        local_data = tmp_path / "한글 Local Data"
        monkeypatch.setenv("LOCALAPPDATA", str(local_data))
    else:
        monkeypatch.delenv("LOCALAPPDATA", raising=False)
        local_data = tmp_path / "AppData" / "Local"
    session = create_window_session("agent")
    try:
        assert session.root.parent == local_data / "nd2wsi-viewer" / "window-sessions"
        assert session.as_dict()["new_window_supported"] is True
    finally:
        session.mark_closed()


def test_empty_boot_agent_window_records_ready_loopback_endpoint_and_reuses_server_on_open(tmp_path):
    from urllib.parse import urlsplit
    from urllib.request import ProxyHandler, build_opener

    from PIL import Image

    from nd2wsi import app

    session = create_window_session("agent", tmp_path / "sessions")
    api = app.Api(None, window_session=session)
    # Attach a stub window handle matching create_app_window(None, window_session=session)
    api._window = object()
    opener = build_opener(ProxyHandler({}))
    try:
        initial = api.take_initial_paths()
        assert initial == {"paths": [], "prompt": False}

        record = json.loads((session.root / "session.json").read_text(encoding="utf-8"))
        assert record["role"] == "agent"
        assert record["state"] == "ready"
        endpoint = record["endpoint"]
        assert isinstance(endpoint, str) and endpoint.endswith("/")
        parsed = urlsplit(endpoint)
        assert parsed.scheme == "http" and parsed.hostname == "127.0.0.1"

        with opener.open(endpoint + "api/slides", timeout=5) as resp:
            assert json.load(resp) == {"slides": []}

        # Opening a slide later from boot.html must reuse the exact same loopback server/endpoint
        sample_png = session.exports_root / "sample.png"
        Image.new("RGB", (32, 24), color=(40, 120, 200)).save(sample_png)
        opened_url = api.open_paths([str(sample_png)])
        assert opened_url == endpoint

        with opener.open(endpoint + "api/slides", timeout=5) as resp:
            slides = json.load(resp)["slides"]
        assert len(slides) == 1
        sid = slides[0]["sid"]
        with opener.open(f"{endpoint}s/{sid}/api/info", timeout=5) as resp:
            info = json.load(resp)
        assert info["window"]["role"] == "agent"
        assert info["window"]["id"] == session.id
    finally:
        api._stop_server_for_update()
        session.mark_closed()

    closed = json.loads((session.root / "session.json").read_text(encoding="utf-8"))
    assert closed["state"] == "closed"
    assert closed["endpoint"] == endpoint


def test_agent_direct_slide_enhance2x_write_allowed_only_inside_exports_root(tmp_path):
    import numpy as np
    import tifffile

    from nd2wsi.server_registry import SlideRegistry

    session = create_window_session("agent", tmp_path / "sessions")
    outside_ome = tmp_path / "user_folder" / "outside.ome.tif"
    outside_ome.parent.mkdir(parents=True, exist_ok=True)
    inside_ome = session.exports_root / "slides" / "inside.ome.tif"
    inside_ome.parent.mkdir(parents=True, exist_ok=True)
    arr = np.full((2, 64, 64), 1200, dtype=np.uint16)
    for dst in (outside_ome, inside_ome):
        tifffile.imwrite(dst, arr, ome=True, photometric="minisblack", metadata={"axes": "CYX"})

    reg = SlideRegistry(window_session=session)
    try:
        sid_out = reg.open_path(outside_ome)
        sid_in = reg.open_path(inside_ome)
        assert reg.get(sid_out).correction_write_allowed is False
        assert reg.get(sid_in).correction_write_allowed is True
    finally:
        reg.close_all(immediate=True)
        session.mark_closed()
