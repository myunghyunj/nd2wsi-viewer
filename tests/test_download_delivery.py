"""Regression tests for download socket timeout isolation and atomic macOS saving."""

from __future__ import annotations

import base64
import io
import socket
import sys
import threading
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import zarr
from http_fixture import running_server
from PIL import Image

from nd2wsi import window_chrome
from nd2wsi.convert import build_group_attrs
from nd2wsi.reader import ChannelInfo, PlaneSource
from nd2wsi.server import create_server

SVG_NS = {"s": "http://www.w3.org/2000/svg"}
XLINK_HREF = "{http://www.w3.org/1999/xlink}href"


def _make_large_svg_store(tmp_path: Path, side: int = 1024) -> Path:
    """Create a noisy 3-channel uint16 store whose L0 SVG exceeds loopback TCP buffers (>2 MiB)."""
    store = tmp_path / "noisy.ome.zarr"
    rng = np.random.default_rng(12345)
    # Random high-entropy pixels compress poorly in PNG (~3 MiB PNG -> ~4 MiB base64 SVG).
    level0 = rng.integers(0, 65535, (3, side, side), dtype=np.uint16)
    src = PlaneSource(
        data=None,
        dtype=level0.dtype,
        shape=level0.shape,
        rgb=False,
        channels=[
            ChannelInfo("Red", (255, 0, 0)),
            ChannelInfo("Green", (0, 255, 0)),
            ChannelInfo("Blue", (0, 0, 255)),
        ],
        pixel_size_um=(0.324, 0.324),
        source_name="noisy.nd2",
        selection={"t": 0, "p": 0, "z": 0},
    )
    attrs = build_group_attrs(
        src,
        [(side, side)],
        256,
        [{"start": 0, "end": 65535, "min": 0, "max": 65535}] * 3,
    )
    root = zarr.open_group(str(store), mode="w")
    root.create_array("0", data=level0, chunks=(1, 256, 256))
    root.attrs.update(attrs)
    return store


def _read_headers_and_pause(
    host: str, port: int, path: str, *, pause_s: float
) -> tuple[dict[str, str], bytes, socket.socket]:
    sock = socket.create_connection((host, port), timeout=10.0)
    req = f"GET {path} HTTP/1.1\r\nHost: {host}:{port}\r\nConnection: keep-alive\r\n\r\n"
    sock.sendall(req.encode("ascii"))
    buf = b""
    while b"\r\n\r\n" not in buf:
        chunk = sock.recv(4096)
        assert chunk, "connection closed before headers finished"
        buf += chunk
    raw_head, remainder = buf.split(b"\r\n\r\n", 1)
    lines = raw_head.decode("iso-8859-1").split("\r\n")
    assert lines[0].startswith("HTTP/1.1 200"), lines[0]
    headers = {}
    for line in lines[1:]:
        k, _, v = line.partition(":")
        headers[k.strip().lower()] = v.strip()
    time.sleep(pause_s)
    return headers, remainder, sock


def _read_exact(sock: socket.socket, initial: bytes, expected: int) -> bytes:
    chunks = [initial]
    got = len(initial)
    while got < expected:
        chunk = sock.recv(65536)
        if not chunk:
            break
        chunks.append(chunk)
        got += len(chunk)
    return b"".join(chunks)


def test_svg_download_survives_save_dialog_pause_longer_than_idle_timeout(tmp_path):
    store = _make_large_svg_store(tmp_path, side=1024)
    with running_server(store, host="127.0.0.1") as httpd:
        httpd.RequestHandlerClass.timeout = 0.5
        port = httpd.server_address[1]
        sid = next(iter(httpd.registry.slides))
        path = f"/{httpd.token}/s/{sid}/api/roi?level=0&x=0&y=0&w=1024&h=1024&format=svg&scalebar=1"

        headers, first, sock = _read_headers_and_pause("127.0.0.1", port, path, pause_s=1.1)
        try:
            expected = int(headers["content-length"])
            assert expected > 2_000_000
            body = _read_exact(sock, first, expected)
            assert len(body) == expected

            # Verify the downloaded SVG is complete, valid XML with a decodable PNG.
            xml = ET.fromstring(body)
            href = xml.find("s:image", SVG_NS).get(XLINK_HREF)
            png = base64.b64decode(href.split(",", 1)[1])
            with Image.open(io.BytesIO(png)) as img:
                assert img.size == (1024, 1024)

            # Confirm the idle keep-alive timeout was restored after the download.
            sock.settimeout(2.5)
            assert sock.recv(1) == b""
        finally:
            sock.close()


def test_streamed_tiff_download_survives_save_dialog_pause_longer_than_idle_timeout(tmp_path):
    store = _make_large_svg_store(tmp_path, side=1024)
    with running_server(store, host="127.0.0.1") as httpd:
        httpd.RequestHandlerClass.timeout = 0.5
        port = httpd.server_address[1]
        sid = next(iter(httpd.registry.slides))
        path = f"/{httpd.token}/s/{sid}/api/roi?level=0&x=0&y=0&w=1024&h=1024&format=tiff"

        headers, first, sock = _read_headers_and_pause("127.0.0.1", port, path, pause_s=1.1)
        try:
            expected = int(headers["content-length"])
            assert expected > 2_000_000
            body = _read_exact(sock, first, expected)
            assert len(body) == expected
            assert body[:2] in (b"II", b"MM")
        finally:
            sock.close()


def test_download_aborts_promptly_when_client_disconnects_and_on_shutdown(tmp_path):
    store = _make_large_svg_store(tmp_path, side=1024)
    httpd = create_server(store, host="127.0.0.1", port=0)
    httpd.RequestHandlerClass.timeout = 0.5
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        port = httpd.server_address[1]
        sid = next(iter(httpd.registry.slides))
        st = httpd.registry.get(sid)
        path = f"/{httpd.token}/s/{sid}/api/roi?level=0&x=0&y=0&w=1024&h=1024&format=svg&scalebar=1"

        # 1. Client disconnects while paused -> server drops export lease promptly.
        _, _, sock = _read_headers_and_pause("127.0.0.1", port, path, pause_s=0.3)
        sock.close()
        deadline = time.monotonic() + 3.0
        while st.exports.active > 0 and time.monotonic() < deadline:
            time.sleep(0.05)
        assert st.exports.active == 0

        # 2. Server shuts down while a download is paused -> shutdown finishes promptly.
        _, _, sock2 = _read_headers_and_pause("127.0.0.1", port, path, pause_s=0.3)
        t0 = time.monotonic()
        httpd.shutdown()
        httpd.server_close()
        sock2.close()
        assert time.monotonic() - t0 < 3.0
    finally:
        if not getattr(httpd, "_pool_closed", False):
            httpd.shutdown()
            httpd.server_close()
        thread.join(timeout=3.0)


def test_download_stage_commit_replaces_existing_and_rejects_truncation(tmp_path):
    final = tmp_path / "figure_scalebar.svg"
    final.write_bytes(b"OLD_VALID_CONTENT")

    # Truncated stage must be discarded and leave the existing target untouched.
    bad_part = window_chrome._download_stage_path(final)
    assert bad_part.parent == final.parent
    assert bad_part.name.startswith(".nd2wsi-download-")
    assert len(bad_part.name) < 64
    bad_part.write_bytes(b"<svg>truncated")
    ok, msg = window_chrome._commit_download_stage(bad_part, final, expected_bytes=1024)
    assert not ok
    assert "incomplete" in msg.lower()
    assert not bad_part.exists()
    assert final.read_bytes() == b"OLD_VALID_CONTENT"

    # Complete stage atomically replaces the existing target.
    good_part = window_chrome._download_stage_path(final)
    payload = b"<svg>complete</svg>"
    good_part.write_bytes(payload)
    ok, msg = window_chrome._commit_download_stage(good_part, final, expected_bytes=len(payload))
    assert ok and msg == ""
    assert not good_part.exists()
    assert final.read_bytes() == payload

    # Abort removes partial file and tolerates None / already-missing paths.
    part3 = window_chrome._download_stage_path(final)
    part3.write_bytes(b"partial")
    window_chrome._abort_download_stage(part3)
    assert not part3.exists()
    window_chrome._abort_download_stage(part3)
    window_chrome._abort_download_stage(None)


def test_install_macos_download_delegate_stages_replaces_and_cleans_up_on_error(
    monkeypatch, tmp_path
):
    logs: list[str] = []
    alerts: list[tuple[str, str]] = []
    panel_outcome = {"ok": True, "dest": tmp_path / "exported.svg"}

    class FakeNSObject:
        @classmethod
        def alloc(cls):
            return cls()

        def init(self):
            return self

    class FakeAlert:
        def __init__(self):
            self._title = ""
            self._info = ""

        @classmethod
        def new(cls):
            return cls()

        def setMessageText_(self, text):
            self._title = text

        def setInformativeText_(self, text):
            self._info = text

        def runModal(self):
            alerts.append((self._title, self._info))

    class FakeURL:
        def __init__(self, path: str):
            self._path = path

        @classmethod
        def fileURLWithPath_(cls, path: str):
            return cls(path)

        def path(self):
            return self._path

    class FakeSavePanel:
        @classmethod
        def savePanel(cls):
            return cls()

        def setDirectoryURL_(self, _url):
            pass

        def setNameFieldStringValue_(self, _name):
            pass

        def runModal(self):
            return 1 if panel_outcome["ok"] else 0

        def URL(self):
            return FakeURL(str(panel_outcome["dest"]))

    open_panel_records: list[dict] = []

    class FakeOpenPanel:
        @classmethod
        def openPanel(cls):
            inst = cls()
            inst.record = {"dir": None, "files": None, "dirs": None, "multi": None}
            open_panel_records.append(inst.record)
            return inst

        def setCanChooseFiles_(self, val):
            self.record["files"] = bool(val)

        def setCanChooseDirectories_(self, val):
            self.record["dirs"] = bool(val)

        def setAllowsMultipleSelection_(self, val):
            self.record["multi"] = bool(val)

        def setDirectoryURL_(self, url):
            self.record["dir"] = url.path()

        def runModal(self):
            return 1 if panel_outcome["ok"] else 0

        def URLs(self):
            return [FakeURL(str(panel_outcome["dest"]))]

    class FakeBrowserDelegate:
        pass

    owned_webviews: dict = {}

    class FakeBrowserView:
        DownloadDelegate = None
        BrowserDelegate = FakeBrowserDelegate

        @staticmethod
        def get_instance(attr, value):
            if attr == "webview":
                return owned_webviews.get(value)
            return None

    added_methods: list = []

    def fake_class_add_methods(cls, methods):
        for fn in methods:
            setattr(cls, fn.__name__, fn)
            added_methods.append((cls, fn.__name__))

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(window_chrome, "_LAST_DOWNLOAD_DIR", None)
    monkeypatch.setattr(window_chrome, "_ACTIVE_DOWNLOAD_DELEGATES", set())
    monkeypatch.setitem(
        sys.modules,
        "AppKit",
        SimpleNamespace(
            NSObject=FakeNSObject,
            NSSavePanel=FakeSavePanel,
            NSOpenPanel=FakeOpenPanel,
            NSAlert=FakeAlert,
            NSModalResponseOK=1,
        ),
    )
    monkeypatch.setitem(
        sys.modules,
        "Foundation",
        SimpleNamespace(
            NSURL=FakeURL,
            NSDownloadsDirectory=15,
            NSUserDomainMask=1,
            NSSearchPathForDirectoriesInDomains=lambda *_args: [str(tmp_path)],
        ),
    )
    monkeypatch.setitem(
        sys.modules,
        "objc",
        SimpleNamespace(
            selector=lambda fn, **_kw: fn,
            classAddMethods=fake_class_add_methods,
        ),
    )
    monkeypatch.setitem(
        sys.modules,
        "webview.platforms.cocoa",
        SimpleNamespace(BrowserView=FakeBrowserView),
    )

    assert window_chrome.install_macos_download_delegate(logger=logs.append, show_alerts=True)
    assert (FakeBrowserDelegate, "webView_navigationAction_didBecomeDownload_") in added_methods

    # 1. Replace an existing file atomically through didBecomeDownload -> finish.
    target = tmp_path / "exported.svg"
    target.write_bytes(b"OLD")
    panel_outcome.update(ok=True, dest=target)
    download = Mock()
    FakeBrowserDelegate().webView_navigationAction_didBecomeDownload_(None, None, download)
    delegate = download.setDelegate_.call_args.args[0]
    assert delegate in window_chrome._ACTIVE_DOWNLOAD_DELEGATES

    staged_urls: list[FakeURL | None] = []
    resp = SimpleNamespace(expectedContentLength=lambda: 11)
    delegate.download_decideDestinationUsingResponse_suggestedFilename_completionHandler_(
        download, resp, "exported.svg", staged_urls.append
    )
    stage_path = Path(staged_urls[0].path())
    assert stage_path != target and stage_path.parent == target.parent
    stage_path.write_bytes(b"<svg>1</svg>")
    # Wrong length (12 != 11) triggers alert and preserves existing file!
    delegate.downloadDidFinish_(download)
    assert not stage_path.exists()
    assert target.read_bytes() == b"OLD"
    assert len(alerts) == 1 and alerts[0][0] == "Export incomplete"
    assert delegate not in window_chrome._ACTIVE_DOWNLOAD_DELEGATES

    # Retry with exact expected length -> atomically replaces target with no alert!
    alerts.clear()
    FakeBrowserDelegate().webView_navigationAction_didBecomeDownload_(None, None, download)
    delegate2 = download.setDelegate_.call_args.args[0]
    staged_urls.clear()
    resp2 = SimpleNamespace(expectedContentLength=lambda: 12)
    delegate2.download_decideDestinationUsingResponse_suggestedFilename_completionHandler_(
        download, resp2, "exported.svg", staged_urls.append
    )
    stage_path2 = Path(staged_urls[0].path())
    stage_path2.write_bytes(b"<svg>2</svg>")
    delegate2.downloadDidFinish_(download)
    assert not stage_path2.exists()
    assert target.read_bytes() == b"<svg>2</svg>"
    assert alerts == []
    assert not window_chrome._ACTIVE_DOWNLOAD_DELEGATES

    # 2. Mid-transfer failure removes partial stage and alerts the user.
    FakeBrowserDelegate().webView_navigationAction_didBecomeDownload_(None, None, download)
    delegate3 = download.setDelegate_.call_args.args[0]
    staged_urls.clear()
    delegate3.download_decideDestinationUsingResponse_suggestedFilename_completionHandler_(
        download, resp2, "exported.svg", staged_urls.append
    )
    stage_path3 = Path(staged_urls[0].path())
    stage_path3.write_bytes(b"partial 1 MiB")
    err = SimpleNamespace(localizedDescription=lambda: "The network connection was lost.")
    delegate3.download_didFailWithError_resumeData_(download, err, None)
    assert not stage_path3.exists()
    assert target.read_bytes() == b"<svg>2</svg>"
    assert len(alerts) == 1 and alerts[0][0] == "Export failed"
    assert not window_chrome._ACTIVE_DOWNLOAD_DELEGATES

    # 3. User clicking Cancel in NSSavePanel does NOT show an error alert.
    alerts.clear()
    panel_outcome["ok"] = False
    FakeBrowserDelegate().webView_navigationAction_didBecomeDownload_(None, None, download)
    delegate4 = download.setDelegate_.call_args.args[0]
    staged_urls.clear()
    delegate4.download_decideDestinationUsingResponse_suggestedFilename_completionHandler_(
        download, resp2, "exported.svg", staged_urls.append
    )
    assert staged_urls == [None]
    delegate4.download_didFailWithError_resumeData_(download, err, None)
    assert alerts == []
    assert not window_chrome._ACTIVE_DOWNLOAD_DELEGATES

    # 4. Agent default_dir configures NSSavePanel initial directory and response download selector is wired.
    assert (FakeBrowserDelegate, "webView_navigationResponse_didBecomeDownload_") in added_methods
    agent_exports = tmp_path / "agent-exports"
    agent_exports.mkdir()
    monkeypatch.setattr(window_chrome, "_LAST_DOWNLOAD_DIR", None)
    assert window_chrome.install_macos_download_delegate(
        logger=logs.append, show_alerts=False, default_dir=agent_exports
    )
    assert window_chrome.ND2WSIDownloadDelegate._default_dir if hasattr(window_chrome, "ND2WSIDownloadDelegate") else True
    FakeBrowserDelegate().webView_navigationResponse_didBecomeDownload_(None, None, download)
    delegate5 = download.setDelegate_.call_args.args[0]
    assert type(delegate5)._default_dir == agent_exports
    assert type(delegate5)._show_alerts is False

    # 5. WKUIDelegate NSOpenPanel enforces owning-webview lookup and defaults directoryURL to Agent exports_root.
    assert (
        FakeBrowserDelegate,
        "webView_runOpenPanelWithParameters_initiatedByFrame_completionHandler_",
    ) in added_methods
    unowned_out: list = []
    FakeBrowserDelegate().webView_runOpenPanelWithParameters_initiatedByFrame_completionHandler_(
        "unknown-webview", None, None, unowned_out.append
    )
    assert unowned_out == [None]
    assert open_panel_records == []

    owned_webviews["agent-webview"] = SimpleNamespace(uid="agent-1")
    bookmark_file = agent_exports / "agent-1234567890ab_QA view.view.json"
    bookmark_file.write_text('{"name":"QA view"}', encoding="utf-8")
    panel_outcome.update(ok=True, dest=bookmark_file)
    owned_out: list = []
    params = SimpleNamespace(allowsDirectories=lambda: False, allowsMultipleSelection=lambda: False)
    FakeBrowserDelegate().webView_runOpenPanelWithParameters_initiatedByFrame_completionHandler_(
        "agent-webview", params, None, owned_out.append
    )
    assert len(open_panel_records) == 1
    assert open_panel_records[0]["dir"] == str(agent_exports)
    assert open_panel_records[0]["files"] is True and open_panel_records[0]["dirs"] is False
    assert len(owned_out) == 1 and [u.path() for u in owned_out[0]] == [str(bookmark_file)]
    window_chrome._ACTIVE_DOWNLOAD_DELEGATES.clear()


def test_json_export_http_attachment_stages_prefixes_agent_and_survives_save_pause(tmp_path):
    import json
    import urllib.error
    import urllib.request

    from nd2wsi.window_sessions import create_window_session

    store = _make_large_svg_store(tmp_path, side=256)
    session = create_window_session("agent", tmp_path / "sessions")
    httpd = create_server(store, host="127.0.0.1", port=0, window_session=session)
    httpd.RequestHandlerClass.timeout = 0.4
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        host, port = "127.0.0.1", httpd.server_address[1]
        sid = next(iter(httpd.registry.slides))
        base = f"http://{host}:{port}/{httpd.token}/s/{sid}/"
        bookmark_doc = {"format": "nd2wsi-view-bookmark/1", "name": "QA view", "zoom": 3.5}
        raw_content = json.dumps(bookmark_doc)

        req = urllib.request.Request(
            base + "api/json-export",
            data=json.dumps(
                {
                    "filename": "QA_view.view.json",
                    "mime": "application/json",
                    "content": raw_content,
                }
            ).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with opener.open(req, timeout=5) as resp:
            staged = json.load(resp)

        expected_name = f"agent-{session.id[:12]}_QA_view.view.json"
        assert staged["ok"] is True
        assert staged["filename"] == expected_name
        assert staged["download_url"].startswith("api/json-export/download?token=")

        # Pause longer than RequestHandlerClass.timeout (simulating NSSavePanel modal wait)
        dl_path = f"/{httpd.token}/s/{sid}/{staged['download_url']}"
        headers, first, sock = _read_headers_and_pause(host, port, dl_path, pause_s=0.9)
        try:
            expected_len = int(headers["content-length"])
            body = _read_exact(sock, first, expected_len)
            assert body.decode("utf-8") == raw_content
            assert "attachment" in headers["content-disposition"]
            assert expected_name in headers["content-disposition"]
            assert headers["content-type"].startswith("application/json")
        finally:
            sock.close()

        # Invalid JSON must be rejected with HTTP 400
        bad_req = urllib.request.Request(
            base + "api/json-export",
            data=json.dumps(
                {"filename": "broken.json", "mime": "application/json", "content": "{not-json"}
            ).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            opener.open(bad_req, timeout=5)
            raise AssertionError("Expected HTTP 400 for invalid JSON export content")
        except urllib.error.HTTPError as exc:
            assert exc.code == 400
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=3.0)
        session.mark_closed()
