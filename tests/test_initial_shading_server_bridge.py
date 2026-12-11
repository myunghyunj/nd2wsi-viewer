"""Tests for Milestone 2: preflight/open server endpoints, native bridge wiring, and boot HTML assembly."""
from __future__ import annotations

import http.client
import json
import re
import sys
import urllib.error
import urllib.request
from html.parser import HTMLParser
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest
from http_fixture import serving
from nd2_fixture import write_synthetic_nd2

from nd2wsi import app, convert
from nd2wsi.convert import ensure_cache
from nd2wsi.server import create_server, make_handler
from nd2wsi.server_registry import SlideRegistry
from nd2wsi.window_sessions import create_window_session

nd2 = pytest.importorskip("nd2")
pytest.importorskip("limnd2")


def _make_eligible_nd2(path: Path) -> Path:
    rng = np.random.default_rng(11)
    img = rng.integers(200, 400, size=(256, 2560, 2), dtype=np.uint16)
    write_synthetic_nd2(
        path,
        img,
        [("FITC", "#00FF00"), ("CY3", "#FF0000")],
        pixel_um=0.5,
    )
    return path


_LOOPBACK_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _post_json(url: str, payload: object, *, raw_body: bytes | None = None) -> tuple[int, dict]:
    body = raw_body if raw_body is not None else json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with _LOOPBACK_OPENER.open(req, timeout=10) as resp:
            return resp.status, json.load(resp)
    except urllib.error.HTTPError as exc:
        return exc.code, json.load(exc)


class _BootDomParser(HTMLParser):
    def __init__(self, html: str) -> None:
        super().__init__()
        self.dialog_ancestors: list[list[str | None]] = []
        self.scripts: list[tuple[str | None, str]] = []
        self._stack: list[tuple[str, str | None]] = []
        self._in_script = False
        self._script_src: str | None = None
        self._script_chunks: list[str] = []
        self.feed(html)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = dict(attrs)
        el_id = attr_map.get("id")
        if tag == "dialog" and el_id == "initial-shading-prompt":
            self.dialog_ancestors.append([item[1] for item in self._stack if item[1]])
        if tag == "script":
            self._in_script = True
            self._script_src = attr_map.get("src")
            self._script_chunks = []
        if tag not in {"meta", "link", "input", "br", "img", "hr"}:
            self._stack.append((tag, el_id))

    def handle_data(self, data: str) -> None:
        if self._in_script:
            self._script_chunks.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "script" and self._in_script:
            self.scripts.append((self._script_src, "".join(self._script_chunks)))
            self._in_script = False
            self._script_src = None
            self._script_chunks = []
        for idx in range(len(self._stack) - 1, -1, -1):
            if self._stack[idx][0] == tag:
                self._stack = self._stack[:idx]
                break


def test_http_open_preflight_returns_canonical_eligibility_and_gates_agent(tmp_path):
    uncached = _make_eligible_nd2(tmp_path / "uncached.nd2")
    cached = _make_eligible_nd2(tmp_path / "cached.nd2")
    ensure_cache(cached)
    missing = tmp_path / "missing.nd2"
    not_nd2 = tmp_path / "slide.svs"
    not_nd2.write_bytes(b"placeholder")

    dotted_uncached = str(uncached.parent / "." / uncached.name)
    user_session = create_window_session("user", tmp_path / "user-sessions")
    httpd = create_server([], port=0, window_session=user_session)
    base = f"http://127.0.0.1:{httpd.server_address[1]}/{httpd.token}"
    with serving(httpd):
        status, body = _post_json(
            f"{base}/api/open/preflight",
            {"paths": [dotted_uncached, str(cached), str(not_nd2), str(missing)]},
        )
        assert status == 200
        items = body["items"]
        assert len(items) == 4

        assert items[0]["path"] == dotted_uncached
        assert items[0]["resolved_path"] == str(uncached.resolve())
        assert items[0]["name"] == "uncached.nd2"
        assert items[0]["eligible"] is True
        assert isinstance(items[0]["estimated_seconds"], int) and items[0]["estimated_seconds"] >= 30
        assert items[0]["reason"] == ""

        assert items[1]["eligible"] is False
        assert items[1]["estimated_seconds"] is None
        assert items[2]["eligible"] is False
        assert items[3]["eligible"] is False

        st_empty, body_empty = _post_json(f"{base}/api/open/preflight", {"paths": []})
        assert st_empty == 200 and body_empty == {"items": []}

    agent_session = create_window_session("agent", tmp_path / "agent-sessions")
    agent_httpd = create_server([], port=0, window_session=agent_session)
    agent_base = f"http://127.0.0.1:{agent_httpd.server_address[1]}/{agent_httpd.token}"
    with serving(agent_httpd):
        st_agent, body_agent = _post_json(
            f"{agent_base}/api/open/preflight",
            {"paths": [str(uncached)]},
        )
        assert st_agent == 200
        assert body_agent["items"][0]["eligible"] is False
        assert body_agent["items"][0]["estimated_seconds"] is None


@pytest.mark.parametrize(
    "payload",
    [
        None,
        [],
        {},
        {"paths": "/tmp/a.nd2"},
        {"paths": [123]},
        {"paths": ["/tmp/a.nd2", None]},
    ],
)
def test_http_open_preflight_rejects_invalid_payloads(tmp_path, payload):
    httpd = create_server([], port=0)
    base = f"http://127.0.0.1:{httpd.server_address[1]}/{httpd.token}"
    with serving(httpd):
        status, body = _post_json(f"{base}/api/open/preflight", payload)
        assert status == 400
        assert "error" in body


def test_http_open_preflight_rejects_oversized_and_malformed_json():
    httpd = create_server([], port=0)
    base = f"http://127.0.0.1:{httpd.server_address[1]}/{httpd.token}"
    with serving(httpd):
        conn = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=10)
        try:
            conn.putrequest("POST", f"/{httpd.token}/api/open/preflight")
            conn.putheader("Content-Type", "application/json")
            conn.putheader("Content-Length", "1000001")
            conn.endheaders()
            resp = conn.getresponse()
            assert resp.status == 400
            err_body = json.loads(resp.read().decode("utf-8"))
            assert "large" in err_body["error"]
        finally:
            conn.close()

        status_bad, _ = _post_json(f"{base}/api/open/preflight", None, raw_body=b"{not-json")
        assert status_bad == 400


@pytest.mark.parametrize("bad_flag", ["true", "false", 1, 0, None, [], {}])
def test_http_open_rejects_non_boolean_shadow_correction(bad_flag):
    registry = SlideRegistry()
    registry.open_path = Mock(side_effect=AssertionError("must not call open_path"))
    cls = make_handler(registry)
    handler = cls.__new__(cls)
    response: dict = {}
    handler.headers = {"Content-Type": "application/json"}
    handler._gate = lambda: "/api/open"
    handler._json = lambda body, code=200: response.update(status=code, json=body)
    handler._error = lambda code, msg: response.update(status=code, error=msg)
    handler._body_json = lambda **kw: {"path": "/tmp/slide.nd2", "shadow_correction": bad_flag}
    handler.path = "/api/open"
    handler.do_POST()
    assert response["status"] == 400
    assert "shadow_correction" in response["error"]
    registry.open_path.assert_not_called()


def test_http_open_forwards_shadow_correction_only_when_true():
    calls: list[tuple[str, dict]] = []

    class StubRegistry:
        window_session = None

        def open_path(self, path, on_progress=None, **kwargs):
            calls.append((path, dict(kwargs)))
            return "abcd1234"

        def listing(self):
            return []

    cls = make_handler(StubRegistry())
    for payload, expected_kwargs in (
        ({"path": "/tmp/plain.nd2"}, {}),
        ({"path": "/tmp/explicit_false.nd2", "shadow_correction": False}, {}),
        ({"path": "/tmp/corrected.nd2", "shadow_correction": True}, {"shadow_correction": True}),
        ({"path": "/tmp/series.nd2", "series": 2, "shadow_correction": True}, {"series": 2, "shadow_correction": True}),
    ):
        handler = cls.__new__(cls)
        response: dict = {}
        handler.headers = {"Content-Type": "application/json"}
        handler._gate = lambda: "/api/open"
        handler._json = lambda body, code=200: response.update(status=code, json=body)
        handler._error = lambda code, msg: response.update(status=code, error=msg)
        handler._body_json = lambda _p=payload, **kw: _p
        handler.path = "/api/open"
        handler.do_POST()
        assert response["status"] == 200
        assert calls[-1] == (payload["path"], expected_kwargs)


def test_registry_open_path_preserves_agent_policy_and_forwards_shadow_correction(tmp_path, monkeypatch):
    slide = _make_eligible_nd2(tmp_path / "sample.nd2")

    agent_session = create_window_session("agent", tmp_path / "agent")
    agent_registry = SlideRegistry(window_session=agent_session)
    with pytest.raises(PermissionError, match="Agent"):
        agent_registry.open_path(slide, shadow_correction=True)

    user_registry = SlideRegistry()
    ensure_calls: list[dict] = []

    def stub_ensure(path, on_progress=None, **kwargs):
        ensure_calls.append({"path": path, "kwargs": dict(kwargs)})
        return tmp_path / "fake.nd2svs"

    monkeypatch.setattr(convert, "ensure_cache", stub_ensure)
    monkeypatch.setattr(user_registry, "add_store", lambda store, source_path=None: "11223344")

    assert user_registry.open_path(slide) == "11223344"
    assert ensure_calls[-1]["kwargs"] == {}

    assert user_registry.open_path(slide, shadow_correction=False) == "11223344"
    assert ensure_calls[-1]["kwargs"] == {}

    assert user_registry.open_path(slide, shadow_correction=True) == "11223344"
    assert ensure_calls[-1]["kwargs"] == {"shadow_correction": True}

    with pytest.raises(ValueError, match="shadow_correction"):
        user_registry.open_path(slide, shadow_correction="yes")  # type: ignore[arg-type]


def test_open_or_convert_forwards_shadow_correction_only_when_true(tmp_path, monkeypatch):
    slide = _make_eligible_nd2(tmp_path / "slide.nd2")
    calls: list[dict] = []

    def legacy_ensure(nd2_path, on_progress=None):
        calls.append({"path": nd2_path, "on_progress": on_progress, "shadow": False})
        return tmp_path / "regular.nd2svs"

    monkeypatch.setattr(convert, "ensure_cache", legacy_ensure)
    assert app.open_or_convert(slide) == tmp_path / "regular.nd2svs"
    assert len(calls) == 1 and calls[0]["shadow"] is False

    extended_calls: list[dict] = []

    def extended_ensure(nd2_path, on_progress=None, *, on_status=None, shadow_correction=False):
        extended_calls.append(
            {
                "path": nd2_path,
                "on_progress": on_progress,
                "on_status": on_status,
                "shadow_correction": shadow_correction,
            }
        )
        return tmp_path / "corrected.nd2svs"

    monkeypatch.setattr(convert, "ensure_cache", extended_ensure)
    note = Mock()
    assert app.open_or_convert(slide, on_status=note, shadow_correction=True) == tmp_path / "corrected.nd2svs"
    assert extended_calls == [
        {
            "path": slide,
            "on_progress": None,
            "on_status": note,
            "shadow_correction": True,
        }
    ]

    with pytest.raises(ValueError, match="shadow_correction"):
        app.open_or_convert(slide, shadow_correction="true")  # type: ignore[arg-type]


def test_api_inspect_take_initial_paths_and_gui_smoke_context(tmp_path, monkeypatch):
    slide = _make_eligible_nd2(tmp_path / "slide.nd2")
    user_session = create_window_session("user", tmp_path / "user-sessions")
    agent_session = create_window_session("agent", tmp_path / "agent-sessions")

    user_api = app.Api(slide, window_session=user_session)
    assert user_api.window_context()["gui_smoke"] is False
    inspected = user_api.inspect_open_paths([str(slide), str(tmp_path / "missing.nd2")])
    assert len(inspected) == 2
    assert inspected[0]["eligible"] is True
    assert inspected[0]["resolved_path"] == str(slide.resolve())
    assert inspected[1]["eligible"] is False

    first_take = user_api.take_initial_paths()
    assert first_take == {"paths": [str(slide)], "prompt": True}
    assert user_api.take_initial_paths() == {"paths": [], "prompt": True}
    assert user_api.pending() is False

    smoke_api = app.Api(slide, window_session=user_session)
    smoke_api._gui_smoke = True
    assert smoke_api.window_context()["gui_smoke"] is True
    assert smoke_api.inspect_open_paths([str(slide)])[0]["eligible"] is False
    assert smoke_api.take_initial_paths() == {"paths": [str(slide)], "prompt": False}

    agent_api = app.Api(slide, window_session=agent_session)
    assert agent_api.inspect_open_paths([str(slide)])[0]["eligible"] is False
    assert agent_api.take_initial_paths() == {"paths": [str(slide)], "prompt": False}

    # Verify app.main sets _gui_smoke on Api for --gui-smoke launches
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setenv("ND2WSI_WINDOW_SESSION_ROOT", str(tmp_path / "main-sessions"))
    created_api = app.Api(slide, window_session=user_session)
    created_api._gui_smoke_report = {"ok": True}
    monkeypatch.setattr(app, "create_app_window", lambda initial, window_session=None: (created_api, object()))
    monkeypatch.setattr(app, "_stop_server_at_exit", lambda api, diagnostic=False: None)
    monkeypatch.setitem(sys.modules, "webview", SimpleNamespace(start=lambda fn, **kw: None))
    assert app.main(["--gui-smoke", str(slide)]) == 0
    assert created_api._gui_smoke is True
    assert created_api.window_context()["gui_smoke"] is True


def test_api_open_paths_shadow_choices_matching_and_no_kwarg_invariant(tmp_path, monkeypatch):
    a = _make_eligible_nd2(tmp_path / "a.nd2")
    b = _make_eligible_nd2(tmp_path / "b.nd2")

    # 1. Legacy _launch_many stub accepting 1 positional arg works when shadow_choices is None/empty/non-dict
    api_compat = app.Api(None)
    monkeypatch.setattr(api_compat, "_launch_many", lambda paths: list(paths))
    assert api_compat.open_paths([str(a)]) == [a]
    assert api_compat.open_paths([str(a)], None) == [a]
    assert api_compat.open_paths([str(a)], {}) == [a]
    assert api_compat.open_paths([str(a)], "not-a-dict") == [a]

    # 2. Canonical key matching + non-bool fail-closed in _launch_many
    recorded: list[tuple[Path, dict]] = []

    def fake_open_registered(path, note, frac, **kwargs):
        recorded.append((path, dict(kwargs)))
        return "http://127.0.0.1:9999/"

    api = app.Api(None)
    monkeypatch.setattr(api, "_open_registered", fake_open_registered)

    dotted_a = str(a.parent / "." / a.name)
    url = api.open_paths(
        [str(a), str(b)],
        shadow_choices={
            dotted_a: True,
            str(b.resolve()): "yes",  # non-bool must fail closed to False
        },
    )
    assert url == "http://127.0.0.1:9999/"
    assert recorded == [
        (a, {"shadow_correction": True}),
        (b, {}),
    ]

    # 3. Direct open_slide / open_path / pending contracts remain intact
    single_api = app.Api(a)
    assert single_api.pending() is True
    monkeypatch.setattr(single_api, "_launch", lambda path: f"opened:{path.name}")
    assert single_api.open_slide() == "opened:a.nd2"
    assert single_api.pending() is False
    monkeypatch.setattr(single_api, "_launch_many", lambda paths: f"many:{len(paths)}")
    assert single_api.open_path(str(b)) == "many:1"


def test_build_boot_html_inlines_single_prompt_assets_outside_drop():
    built = app._build_boot_html()
    parser = _BootDomParser(built)

    # Single <dialog id="initial-shading-prompt"> outside #drop
    assert len(parser.dialog_ancestors) == 1
    assert "drop" not in parser.dialog_ancestors[0]

    # boot.html's inline script remains the first <script>
    assert len(parser.scripts) >= 4
    assert parser.scripts[0][0] is None
    assert "resolveBootShadowChoices" in parser.scripts[0][1]

    # CSS and JS ordering in built BOOT_HTML
    assert ".initial-shading-prompt-actions" in built
    assert built.index("--material-popover") < built.index(".initial-shading-prompt-actions")
    assert built.index("#update-notice") < built.index(".initial-shading-prompt-actions")
    update_idx = next(
        idx for idx, (_, body) in enumerate(parser.scripts) if "update-card-v1" in body or "mount(" in body
    )
    prompt_idx = next(
        idx
        for idx, (_, body) in enumerate(parser.scripts)
        if "Shared initial pyramidal cache Shading Correction prompt" in body
    )
    assert 0 < update_idx < prompt_idx
    assert re.search(r"<script>\s*/\* Shared initial pyramidal cache Shading Correction prompt", built)
