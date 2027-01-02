"""nd2wsi-viewer: the native macOS and Windows shell.

A WKWebView or Edge WebView2 window around the same local server the CLI
uses.  Opening a slide converts it once (pyramid + sidecar live next to the
ND2), then the viewer loads from an ephemeral localhost port.

    nd2wsi-viewer [slide.nd2|.svs|.sdpc]  # window; drag-drop / dialog if no file
    nd2wsi-viewer --smoke slide.nd2  # headless self-test (used by packaging)
"""

from __future__ import annotations

import argparse
import collections
import json
import os
import re
import sys
import threading
import time
import uuid
from pathlib import Path

from . import app_slacs as _app_slacs
from . import edition, session_log
from . import gui_smoke as _gui_smoke_mod
from . import window_chrome as _window_chrome
from . import window_lifecycle as _window_lifecycle

APP_NAME = os.environ.get("ND2WSI_APP_NAME", "nd2wsi-viewer") if sys.platform == "darwin" else "nd2wsi-viewer"
OPEN_SUFFIXES = (
    ".nd2",
    ".czi",
    ".lif",
    ".tif",
    ".tiff",
    ".qptiff",
    ".svs",
    ".sdpc",
    ".nd2svs",
    ".jpg",
    ".jpeg",
    ".png",
)
OPEN_FILE_TYPES = (
    "Slides and images (*.nd2;*.czi;*.lif;*.tif;*.tiff;*.qptiff;*.svs;*.sdpc;*.nd2svs;*.jpg;*.jpeg;*.png)",
)
_UPDATER_HANDLE = None
_UPDATER_COORDINATOR = None


def log_path() -> Path:
    """A user-writable log location, including a portable Windows launch."""
    override = os.environ.get("ND2WSI_LOG_FILE")
    if override:
        return Path(override).expanduser()
    if sys.platform == "win32":
        root = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
        return root / APP_NAME / "Logs" / f"{APP_NAME}.log"
    return Path.home() / "Library" / "Logs" / f"{APP_NAME}.log"


def _write_app_log(msg: str) -> None:
    """Append one diagnostic line to the per-user app log (best effort)."""
    import datetime

    try:
        log = log_path()
        log.parent.mkdir(parents=True, exist_ok=True)
        stamp = datetime.datetime.now().strftime("%H:%M:%S")
        line = f"{stamp} {msg}\n"
        if os.name == "nt":
            with open(log, "a", encoding="utf-8") as fh:
                fh.write(line)
        else:
            fd = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            try:
                os.fchmod(fd, 0o600)
            except OSError:
                pass
            with os.fdopen(fd, "a", encoding="utf-8") as fh:
                fh.write(line)
    except OSError:
        pass


# Diagnostic lines that report a caught failure; the session log keeps these
# even after it reaches its size cap.
_FAILURE_LINE = re.compile(r"fail|could not|cannot|unavailable|aborted|timed out", re.IGNORECASE)


def _dlog(msg: str) -> None:
    """One diagnostic line, in the app log and in this process's session log."""
    _write_app_log(msg)
    if _FAILURE_LINE.search(msg):
        session_log.event("app_log", message=msg, level="error")
    else:
        session_log.event("app_log", message=msg)


def _record_window_shown(*_args) -> None:
    session_log.event("window_shown")


def _record_window_closed(*_args) -> None:
    session_log.event("window_closed")


def _record_open(path, began: float | None = None, **fields) -> None:
    """A file_open record for a slide opened from the entry page."""
    if began is not None:
        fields["seconds"] = round(time.monotonic() - began, 2)
    session_log.event("file_open", via="entry", path=str(path), format=Path(path).suffix.lower().lstrip("."),
                      **fields)


def _run_mode(args) -> str:
    if args.smoke:
        return "smoke"
    if args.handoff_check_report:
        return "handoff-check"
    if args.browser_replay_report:
        return "browser-replay"
    return "gui-smoke" if args.gui_smoke else "normal"


def _build_info() -> dict | None:
    """Version and commit from build-info.json in a frozen Windows bundle."""
    if not getattr(sys, "frozen", False):
        return None
    exe_dir = Path(sys.executable).resolve().parent
    info_path = exe_dir / "_internal" / "nd2wsi-viewer-about" / "build-info.json"
    if not info_path.is_file():
        info_path = exe_dir / "build-info.json"
    try:
        data = json.loads(info_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    runtime = data.get("webview2_runtime")
    if isinstance(runtime, dict):
        runtime = runtime.get("distribution") or runtime.get("version")
    return {"version": data.get("version"), "edition": data.get("edition"),
            "release_version": data.get("release_version"), "commit": data.get("commit"),
            "binary_architecture": data.get("binary_architecture"), "webview2_runtime": runtime}


def _runtime_facts() -> dict:
    """OS, CPU, Python and build facts for the session log (never raises)."""
    import platform

    facts = {"frozen": bool(getattr(sys, "frozen", False)), "executable": sys.executable}
    try:
        facts.update(os=platform.platform(), os_release=platform.release(), os_version=platform.version(),
                     machine=platform.machine(), python=platform.python_version(),
                     python_bits=64 if sys.maxsize > 2**32 else 32)
        if sys.platform == "win32":
            version = sys.getwindowsversion()
            facts["windows"] = {
                "build": version.build, "edition": platform.win32_edition(),
                # x64 emulation on ARM64 reports AMD64 here; the identifier names the real CPU.
                "processor_architecture": os.environ.get("PROCESSOR_ARCHITECTURE"),
                "processor_architew6432": os.environ.get("PROCESSOR_ARCHITEW6432"),
                "processor_identifier": os.environ.get("PROCESSOR_IDENTIFIER"),
            }
        elif sys.platform == "darwin":
            facts["macos"] = platform.mac_ver()[0]
    except Exception as exc:
        facts["facts_error"] = repr(exc)
    build = _build_info()
    if build is not None:
        facts["build_info"] = build
    return facts


def _start_session_log(mode: str) -> Path | None:
    """Open this process's session log and record what is running."""
    from . import __version__

    started = session_log.start(app_name=APP_NAME, version=__version__)
    if started is None:
        _write_app_log("session log could not start")
        return None
    session_log.event("app_start", mode=mode, edition=edition.NAME, updates_off=edition.UPDATES_OFF,
                      **_runtime_facts())
    _dlog(f"session log: {started}")
    return started


_UPDATE_STATIC = Path(__file__).parent / "static"


def _build_boot_html() -> str:
    """Assemble the standalone entry page with shared window, update-card, and prompt assets."""
    html = (_UPDATE_STATIC / "boot.html").read_text(encoding="utf-8").rstrip()
    html = html.replace(
        "</body></html>",
        "<script>" + "\n".join(
            (_UPDATE_STATIC / name).read_text(encoding="utf-8")
            for name in ("shortcut-router-v1.js", "window-controls-v1.js")
        ) + "</script></body></html>",
    )
    css_names = ["materials-v1.css", "update-card-v1.css"]
    if (_UPDATE_STATIC / "initial-shading-prompt-v1.css").is_file():
        css_names.append("initial-shading-prompt-v1.css")
    html = html.replace(
        "</head>",
        "<style>" + "\n".join(
            (_UPDATE_STATIC / name).read_text(encoding="utf-8")
            for name in css_names
        ) + "</style></head>",
    )
    injected_body = (
        (_UPDATE_STATIC / "update-card.html").read_text(encoding="utf-8")
        + "<script>"
        + (_UPDATE_STATIC / "update-card-v1.js").read_text(encoding="utf-8")
        + "</script>"
    )
    prompt_html = _UPDATE_STATIC / "initial-shading-prompt.html"
    prompt_js = _UPDATE_STATIC / "initial-shading-prompt-v1.js"
    if prompt_html.is_file():
        injected_body += prompt_html.read_text(encoding="utf-8")
    if prompt_js.is_file():
        injected_body += "<script>\n" + prompt_js.read_text(encoding="utf-8") + "\n</script>"
    return html.replace("</body>", injected_body + "</body>")


BOOT_HTML = _build_boot_html()


def open_or_convert(
    nd2_path: Path,
    on_status=None,
    on_progress=None,
    *,
    shadow_correction: bool = False,
) -> Path:
    """The path the server should open for this slide.

    SVS and SDPC already hold pyramids, so they can be served from the file
    without building a viewing cache. An ND2 has no pyramid inside, so its
    store is built on first open, next to the slide.
    """
    from .cache import SINGLE_FILE_SUFFIX
    from .convert import ensure_cache, existing_cache_store
    from .ometiff import is_ometiff
    from .plate import is_plate_file
    from .raster import is_raster
    from .sdpc import is_sdpc
    from .svs import is_svs

    if type(shadow_correction) is not bool:
        raise ValueError("shadow_correction must be a boolean")
    if nd2_path.suffix.lower() == SINGLE_FILE_SUFFIX:
        if on_status:
            on_status(f"opening {nd2_path.name} …")
        return nd2_path
    if is_sdpc(nd2_path) or is_raster(nd2_path):
        return nd2_path  # Direct sources need no cache creation or migration.
    if is_svs(nd2_path) and existing_cache_store(nd2_path) is None:
        return nd2_path  # the registry serves it straight from the file
    if is_ometiff(nd2_path):
        if on_status:
            on_status(f"opening {nd2_path.name} …")
        return nd2_path  # direct 2D pyramid or interactive Z/T stack
    if is_plate_file(nd2_path):
        if on_status:
            on_status(f"opening {nd2_path.name} … (plate)")
        return nd2_path  # camera fields over time are served from the file
    if on_status:
        on_status(f"opening {nd2_path.name} …")
    if shadow_correction:
        return ensure_cache(
            nd2_path,
            on_progress=on_progress,
            on_status=on_status,
            shadow_correction=True,
        )
    return ensure_cache(nd2_path, on_progress=on_progress)


def _path_lookup_keys(raw: str | Path) -> tuple[str, ...]:
    raw_str = str(raw)
    keys = [raw_str]
    try:
        expanded = Path(raw).expanduser()
        exp_str = str(expanded)
        if exp_str not in keys:
            keys.append(exp_str)
        try:
            res_str = str(expanded.resolve())
            if res_str not in keys:
                keys.append(res_str)
        except (OSError, RuntimeError, ValueError):
            pass
    except (TypeError, ValueError):
        pass
    return tuple(keys)


def _normalize_shadow_choices(shadow_choices) -> dict[str, bool]:
    if not isinstance(shadow_choices, dict):
        return {}
    normalized: dict[str, bool] = {}
    for key, val in shadow_choices.items():
        if not isinstance(key, (str, Path)):
            continue
        enabled = type(val) is bool and val is True
        for candidate in _path_lookup_keys(key):
            normalized[candidate] = enabled
    return normalized


def _resolve_shadow_choice(path: Path, shadow_choices: dict[str, bool] | None) -> bool:
    if not isinstance(shadow_choices, dict) or not shadow_choices:
        return False
    # Check resolved canonical path first, then expanded/raw forms.
    for key in reversed(_path_lookup_keys(path)):
        if key in shadow_choices:
            val = shadow_choices[key]
            return type(val) is bool and val is True
    return False


_PENDING_OPENS: list = []
_OPENS_LOCK = threading.Lock()
_FLUSHER_ALIVE = False
_LAUNCH_PATH: str | None = None  # the file given at launch, resolved
_LAUNCH_AT = 0.0
_OPEN_READY_TIMEOUT = 60.0  # how long queued opens wait for the page to take them
_OPEN_CALL_TIMEOUT = 5.0  # one delivery call; the budget window_lifecycle gives a browser call


def _dispatch_open(paths):
    """Queue Finder-opened files and deliver once the page can take them.

    The open event can arrive on the AppKit main thread before the window
    or its page exists. A synchronous evaluate_js there deadlocks startup,
    so the event only queues the paths and a background thread hands them
    to the page when __pydrop_multi is ready.
    """
    global _FLUSHER_ALIVE

    # a launch from a terminal hands the process its own arguments as open
    # events too, so the file opening right now would open twice at once;
    # the launch file is dropped while the app is still starting up
    if _LAUNCH_PATH and time.time() - _LAUNCH_AT < 15:
        def _same(raw):
            try:
                return str(Path(raw).expanduser().resolve()) == _LAUNCH_PATH
            except OSError:
                return False
        paths = [p for p in paths if not _same(p)]
    if not paths:
        return
    with _OPENS_LOCK:
        _PENDING_OPENS.extend(paths)
        if _FLUSHER_ALIVE:
            return
        _FLUSHER_ALIVE = True
    threading.Thread(target=_flush_opens, daemon=True).start()


def _start_page_call(window, script):
    """Run ``window.evaluate_js(script)`` on its own daemon thread.

    pywebview's evaluate_js has no deadline (it first waits up to 20 s for
    the page bridge, then for the script's answer), so the caller waits on
    the returned ``done`` event with its own budget. A page that never
    answers strands this helper thread, never the flusher. ``outcome`` holds
    "value" or "error" once ``done`` is set.
    """
    done = threading.Event()
    outcome: dict = {}

    def call():
        try:
            outcome["value"] = window.evaluate_js(script)
        except Exception as exc:
            outcome["error"] = exc
        finally:
            done.set()

    threading.Thread(target=call, name="finder-open-js", daemon=True).start()
    return done, outcome


def _flush_opens():
    """Hand queued opens to the page until the queue is empty.

    The flusher stops only when it sees the queue empty, and it clears
    ``_FLUSHER_ALIVE`` under the same lock, so an open queued while a batch
    is being delivered is delivered too. Every page call runs on a helper
    thread: the readiness probe may wait until the deadline (startup can
    hold pywebview's bridge for seconds), a delivery waits at most
    ``_OPEN_CALL_TIMEOUT``. The next call starts only after the previous
    one answered, so a hung page strands at most one helper thread per
    flusher, and after the deadline the flusher gives up with the paths
    still queued; the next open starts a new flusher that delivers them.
    """
    import json as _json

    import webview

    global _FLUSHER_ALIVE
    owner = True
    deadline = time.monotonic() + _OPEN_READY_TIMEOUT
    running = None  # (done, outcome) of the newest page call
    try:
        while True:
            with _OPENS_LOCK:
                left = len(_PENDING_OPENS)
                if not left or time.monotonic() >= deadline:
                    _FLUSHER_ALIVE = owner = False
            if not owner:
                if left:
                    _dlog(f"flush_opens timed out; {left} open(s) stay queued for the next open")
                return
            if not webview.windows:
                time.sleep(0.3)
                continue
            window = webview.windows[0]
            if running is not None and not running[0].wait(max(0.0, deadline - time.monotonic())):
                continue  # the page still has not answered the previous call
            running = _start_page_call(window, "typeof window.__pydrop_multi")
            if not running[0].wait(max(0.0, deadline - time.monotonic())):
                continue
            if running[1].get("value") != "function":
                time.sleep(0.3)
                continue
            with _OPENS_LOCK:
                batch, _PENDING_OPENS[:] = list(_PENDING_OPENS), []
            _dlog(f"flushing {len(batch)} queued open(s)")
            running = _start_page_call(window, f"window.__pydrop_multi({_json.dumps(batch)})")
            # A late answer still opens the batch, so it is never queued again.
            if not running[0].wait(_OPEN_CALL_TIMEOUT):
                _dlog(f"the viewer did not answer {len(batch)} open(s) within {_OPEN_CALL_TIMEOUT:g} seconds")
            elif "error" in running[1]:
                _dlog(f"flush_opens failed: {running[1]['error']}")
            deadline = time.monotonic() + _OPEN_READY_TIMEOUT
    except Exception as e:
        _dlog(f"flush_opens failed: {e}")
    finally:
        if owner:
            with _OPENS_LOCK:
                _FLUSHER_ALIVE = False


def _install_open_files_handler():
    """Accept Finder's open events before native window creation and while running.

    pywebview's cocoa delegate does not implement application:openFiles:,
    so we add the method and bind its shared delegate before the app starts.
    """
    try:
        import objc
        from webview.platforms.cocoa import BrowserView

        def application_openFiles_(self, app, filenames):
            paths = [str(f) for f in filenames]
            _dlog(f"openFiles event {paths}")
            good = [p for p in paths if p.lower().endswith(OPEN_SUFFIXES)]
            if good:
                _dispatch_open(good)
            try:
                # tell LaunchServices the open succeeded, or Finder shows a
                # "could not be opened" alert even though the slide opened
                app.replyToOpenOrPrint_(0)  # NSApplicationDelegateReplySuccess
            except Exception as e:
                _dlog(f"replyToOpenOrPrint failed: {e}")

        def application_openFile_(self, app, filename):
            _dlog(f"openFile event {filename}")
            p = str(filename)
            if p.lower().endswith(OPEN_SUFFIXES):
                _dispatch_open([p])
                return True
            return False

        objc.classAddMethods(
            BrowserView.AppDelegate,
            [
                objc.selector(
                    application_openFiles_,
                    selector=b"application:openFiles:",
                    signature=b"v@:@@",
                ),
                objc.selector(
                    application_openFile_,
                    selector=b"application:openFile:",
                    signature=b"B@:@@",
                ),
            ],
        )
        # Cocoa may deliver an opening document while the first NSWindow or
        # WKWebView is being created. pywebview normally binds its delegate
        # after those constructors; bind the same retained instance now so
        # the event reaches our queue instead of the default document handler.
        # A repeated installation must not replace an existing app delegate.
        if BrowserView.app.delegate() is None:
            if BrowserView._shared_app_delegate is None:
                BrowserView._shared_app_delegate = BrowserView.AppDelegate.alloc().init()
            BrowserView.app.setDelegate_(BrowserView._shared_app_delegate)
        _dlog("openFiles handler installed")
    except Exception as e:
        _dlog(f"openFiles handler install failed: {e}")


def _native_window(window):
    return _window_chrome.native_window(window)


def title_bar_double_click_action() -> str:
    return _window_chrome.title_bar_double_click_action()


def _inline_traffic_lights(window):
    _window_chrome.inline_traffic_lights(
        window, logger=_dlog, resolve_native_window=_native_window,
    )


def _wire_file_drop(window):
    _window_chrome.wire_file_drop(window, logger=_dlog)


def _server_url(httpd) -> str:
    from .server import server_url

    return server_url(httpd)


def start_server(store: Path | list[Path], window_session=None):
    """Serve the store on an ephemeral localhost port; returns (httpd, url)."""
    from .server import create_server, server_url

    kwargs = {"window_session": window_session} if window_session is not None else {}
    httpd = create_server(store, host="127.0.0.1", port=0, **kwargs)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    url = server_url(httpd)
    if window_session is not None:
        try:
            window_session.record_endpoint(url)
        except Exception as exc:
            _dlog(f"window endpoint record failed: {exc!r}")
    return httpd, url


class UpdateShutdownCoordinator(_window_lifecycle.UpdateShutdownCoordinator):
    """Compatibility entry point using the app's diagnostic log."""

    def __init__(self, api: Api, window):
        super().__init__(api, window, logger=lambda message: _dlog(message))


class WindowCloseCoordinator(_window_lifecycle.WindowCloseCoordinator):
    """Compatibility entry point for the window-owned close guard.

    Each close attempt and its outcome is also kept in the session log.
    """

    def __init__(self, api: Api, window):
        super().__init__(api, window, logger=lambda message: _dlog(message))

    def on_closing(self) -> bool:
        allowed = super().on_closing()
        session_log.event("window_closing", allowed=allowed)
        return allowed

    def approve_close(self, reason: str) -> None:
        super().approve_close(reason)
        session_log.event("window_close", outcome="approved without save confirmation", reason=reason)

    def _close_worker(self, request_id, cancelled, ask_to_force=False) -> None:
        try:
            super()._close_worker(request_id, cancelled, ask_to_force)
        finally:
            if self._approved:
                session_log.event("window_close", outcome="closed")
            elif self._forced:
                pass  # approve_close recorded it
            elif cancelled.is_set():
                session_log.event("window_close", outcome="cancelled")
            else:
                session_log.event("window_close", outcome="kept open", ok=False, status=self.api._status)


def _guard_native_close(api: Api, window) -> None:
    """Veto this process's main-window close until its saves are confirmed.

    Translucent overlays are display-only and close at once; every
    independent window is its own process with its own guard.
    """
    api._close_coordinator = WindowCloseCoordinator(api, window)
    window.events.closing += api._close_coordinator.on_closing
    window.events.closed += api._close_coordinator.cancel_preparation


def _install_window_menu(api: Api, window) -> None:
    _window_chrome.install_window_menu(api, window, logger=_dlog)


def _install_app_updater(api: Api, window) -> None:
    global _UPDATER_COORDINATOR, _UPDATER_HANDLE
    if sys.platform != "darwin":
        return
    if getattr(api, "_updates_disabled", False):
        return
    if _UPDATER_COORDINATOR is not None:
        return

    def install():
        global _UPDATER_COORDINATOR, _UPDATER_HANDLE
        try:
            from .updater import install_sparkle_updater

            coordinator = UpdateShutdownCoordinator(api, window)
            handle = install_sparkle_updater(
                shutdown_coordinator=coordinator,
                window=window,
                logger=_dlog,
            )
            _UPDATER_COORDINATOR = coordinator
            _UPDATER_HANDLE = handle
            api._attach_updater(handle)
        except Exception as exc:
            _dlog(f"updater setup failed: {exc!r}")

    try:
        from Foundation import NSOperationQueue

        NSOperationQueue.mainQueue().addOperationWithBlock_(install)
    except Exception:
        install()


class _RateLimit:
    """At most ``limit`` accepted calls per ``period`` seconds; the rest are counted."""

    def __init__(self, limit: int, period: float, clock=time.monotonic):
        self._limit, self._period, self._clock = limit, period, clock
        self._accepted: collections.deque = collections.deque()
        self._dropped = 0
        self._lock = threading.Lock()

    def take(self) -> int | None:
        """None when this call is dropped, else how many were dropped since the last accepted one."""
        now = self._clock()
        with self._lock:
            while self._accepted and now - self._accepted[0] >= self._period:
                self._accepted.popleft()
            if len(self._accepted) >= self._limit:
                self._dropped += 1
                return None
            self._accepted.append(now)
            dropped, self._dropped = self._dropped, 0
            return dropped


# Script errors the shell forwards to the session log: per process, not per window.
_CLIENT_EVENTS = _RateLimit(20, 60.0)
_CLIENT_EVENT_SOURCES = frozenset({"shell", "pane"})
_CLIENT_EVENT_KIND = re.compile(r"[a-z][a-z0-9_-]{0,63}")
_CLIENT_EVENT_LIMITS = {"source": 16, "kind": 64, "message": 2000, "where": 1000, "stack": 8000}


class Api:
    """Bridge exposed to the bootstrap page."""

    def __init__(self, initial: Path | None, native_gesture_scopes=None, window_session=None):
        self._initial = initial
        self._window = None
        self._launch_source = initial
        self._status = ""
        self._frac = -1.0  # conversion progress, -1 = not converting
        self._httpd = None
        self._releasing_httpd = None  # stopped for an update, its sources not yet released
        self._updater = None
        self._manual_update_offer = None
        self._manual_update_lock = threading.Lock()
        self._startup_error = None
        self._webview2_runtime = None  # RuntimeChoice.report() once main() selects one on Windows
        self._webview2_init = None  # {"ok", "error"} once the main window's WebView2 starts
        self._window_session = window_session
        self._handoff_state = None
        self._handoff_source = None
        self._handoff_states = {}
        self._browser_benchmark_enabled = False
        self._gui_smoke = False
        self._open_attempt_id = None
        self._fallback_consumed = False
        self._local_beta = os.environ.get("ND2WSI_DISABLE_UPDATES") == "1"
        self._edition_updates_off = edition.UPDATES_OFF
        self._updates_disabled = self._local_beta or self._edition_updates_off or (
            window_session is not None and window_session.role == "agent"
        )
        self._server_lock = threading.Lock()
        self._open_lock = threading.Lock()
        self._active_opens = 0
        self._translucent_lock = threading.RLock()
        self._translucent_windows = {}
        self._translucent_pending_launches: dict[str, str] = {}
        self._active_translucent_sid = None
        self._translucent_claim = None
        self._translucent_owner_closed = False
        self._follow_flips_store = None  # built on the first overlay; shared by every overlay
        self._slacs_discovery = None
        self._slacs_offer_lock = threading.Lock()
        self._slacs_offer_claims = None
        self._slacs_offers = {}  # session_id -> whether this window shows its offer
        self._slacs_logged = None  # the last detection state written to the session log
        if native_gesture_scopes is None:
            from .native_gestures import NativeGestureScopeCache

            native_gesture_scopes = NativeGestureScopeCache()
        self._native_gesture_scopes = native_gesture_scopes

    def new_window(self, role: str = "agent") -> dict:
        """Automation defaults to a separate Agent process, never the User window."""
        from .window_launch import launch_window

        result = launch_window(role, app_name=APP_NAME)
        if isinstance(result, dict):
            session_log.event("new_window", role=role, ok=result.get("ok"), message=result.get("message"))
        return result

    def log_client_event(self, payload) -> dict:
        """Keep a script error from the shell or one of its panes in the session log.

        Only the known text fields are kept, each size-capped, with this
        server's capability URL removed; at most 20 reports a minute are
        recorded per process and the rest are counted.
        """
        if not isinstance(payload, dict):
            return {"ok": False, "message": "Expected an object"}
        raw_fields = {}
        for name in _CLIENT_EVENT_LIMITS:
            value = payload.get(name)
            if value is None:
                value = ""
            if not isinstance(value, str):
                return {"ok": False, "message": f"{name} must be text"}
            raw_fields[name] = value
        source = raw_fields["source"][:_CLIENT_EVENT_LIMITS["source"]]
        kind = raw_fields["kind"][:_CLIENT_EVENT_LIMITS["kind"]]
        if source not in _CLIENT_EVENT_SOURCES or not _CLIENT_EVENT_KIND.fullmatch(kind):
            return {"ok": False, "message": "Expected a shell or pane source and an event kind"}
        dropped = _CLIENT_EVENTS.take()
        if dropped is None:
            return {"ok": False, "message": "Too many client events; this one was not recorded"}
        with self._server_lock:
            server = self._httpd or self._releasing_httpd
        base = _server_url(server) if server is not None else None
        fields = {"source": source, "kind": kind}
        for name in ("message", "where", "stack"):
            redacted = session_log.redact_capability_urls(raw_fields[name], base)
            fields[name] = redacted[:_CLIENT_EVENT_LIMITS[name]]
        extra = {"dropped": dropped} if dropped else {}
        session_log.event("client_error", source=fields["source"], client_kind=fields["kind"],
                          message=fields["message"], where=fields["where"], stack=fields["stack"], **extra)
        return {"ok": True}

    def slacs_discovery_state(self, claim_offer: bool = False) -> dict:
        """Read-only detection for the main-window connection offer."""
        return _app_slacs.slacs_discovery_state(self, claim_offer=claim_offer)

    def _log_slacs_detection(self, snapshot) -> None:
        """Record each detection change, so a failed detection can be diagnosed afterwards."""
        _app_slacs.log_slacs_detection(self, snapshot)

    def _claim_slacs_offer(self, snapshot, claim: bool) -> bool:
        return _app_slacs.claim_slacs_offer(self, snapshot, claim)

    def open_translucent_viewer(self, sid: str, payload: dict) -> dict:
        """Open a display-only tracing window for this viewer's registered slide."""
        if sys.platform not in ("darwin", "win32"):
            return {"ok": False, "message": "The translucent viewer requires the macOS or Windows app."}
        launch_token = uuid.uuid4().hex
        claim = None
        overlay_owns_claim = False
        pending_reserved = False
        try:
            (
                base_url,
                context,
                launch_generation,
                previous,
                claim,
                refusal,
            ) = _app_slacs.prepare_and_acquire_translucent_slot(
                self,
                sid,
                payload,
                launch_token=launch_token,
                server_url=_server_url,
            )
            if refusal is not None:
                return refusal
            pending_reserved = True
            if previous is not None:
                return _app_slacs.reopen_translucent_overlay(
                    self,
                    sid,
                    previous,
                    context,
                    launch_token=launch_token,
                    launch_generation=launch_generation,
                )
            overlay = _app_slacs.launch_translucent_overlay(
                self,
                sid,
                context,
                base_url=base_url,
                claim=claim,
                app_name=APP_NAME,
                logger=_dlog,
                launch_token=launch_token,
                launch_generation=launch_generation,
            )
            overlay_owns_claim = True
            return _app_slacs.register_translucent_overlay(
                self,
                sid,
                overlay,
                launch_token=launch_token,
                launch_generation=launch_generation,
            )
        except Exception as exc:
            if pending_reserved:
                _app_slacs.cancel_pending_translucent_launch(self, sid, launch_token)
            if claim is not None and not overlay_owns_claim:
                _app_slacs.release_translucent_claim(self, claim)
            return _app_slacs.handle_translucent_open_error(sid, exc, logger=_dlog)

    def report_slacs_laser_box(self, payload):
        return _app_slacs.report_slacs_laser_box(self, payload)

    def _follow_flip_store(self):
        """This window process's store of Follow flips per image format."""
        return _app_slacs.follow_flip_store(self)

    def update_translucent_display(
        self,
        sid: str,
        launch_token: str,
        revision: int,
        display_query: str,
    ) -> dict:
        """Apply validated live display overrides (c, win, col) to an active overlay."""
        if (
            not isinstance(sid, str)
            or not sid
            or not isinstance(launch_token, str)
            or not launch_token
            or type(revision) is not int
            or not 1 <= revision <= 2**53 - 1
            or not isinstance(display_query, str)
        ):
            return {"ok": False, "invalid": True, "message": "Invalid display update request"}

        from .translucent_window import merge_display_query

        expire_overlay = None
        with self._server_lock:
            with self._translucent_lock:
                server = self._httpd
                store = server.registry.get(sid) if server is not None else None
                overlay = self._translucent_windows.get(sid)
                if overlay is None or store is None:
                    return {"ok": False, "closed": True}
                cur_token, launch_gen, base_query, retired = overlay._session_snapshot()
                if retired:
                    return {"ok": False, "closed": True}
                if cur_token != launch_token:
                    return {"ok": False, "stale": True}
                if getattr(store, "generation", "") != launch_gen:
                    expire_overlay = overlay
                else:
                    try:
                        merged = merge_display_query(store, base_query, display_query)
                    except ValueError as exc:
                        return {"ok": False, "invalid": True, "message": str(exc)}
        if expire_overlay is not None:
            expire_overlay._expire_display_session(launch_token, "generation_changed")
            return {
                "ok": False,
                "stale_generation": True,
                "message": "The source image changed. Reopen the translucent viewer.",
            }
        return overlay._apply_display_query(launch_token, revision, merged)

    def close_translucent_viewer(self, sid: str) -> dict:
        """Close the translucent tracing window for one slide tab, if open."""
        return _app_slacs.close_translucent_viewer(self, sid, logger=_dlog)

    def _close_translucent_windows(self, *_args, owner_closing: bool = True):
        _app_slacs.close_translucent_windows(self, owner_closing=owner_closing, logger=_dlog)

    def open_in_metal(self, sid: str, view_state: dict, retry: bool = False) -> dict:
        """Open only a registered slide in a fresh process of this same role."""
        if sys.platform != "darwin" or self._window_session is None:
            return {"ok": False, "message": "Metal windows are available only in the macOS app."}
        try:
            from .view_state import validate_view_state, write_handoff
            from .window_launch import launch_window

            if type(retry) is not bool:
                raise ValueError("Retry must be an explicit boolean choice")

            with self._server_lock:
                server = self._httpd
            st = server.registry.get(sid) if server is not None and isinstance(sid, str) else None
            if st is None or st.source_path is None:
                raise ValueError("Open a source slide before choosing Metal")
            meta = st.attrs["nd2wsi"]
            if meta.get("plate") or meta.get("rgb"):
                raise ValueError("This slide requires the standard viewer")
            level = meta["levels"][0]
            state = validate_view_state(view_state, dimensions=[level["width"], level["height"]],
                                        channel_count=len(st.attrs["omero"]["channels"]))
            path = write_handoff(state, source=st.source_path, role=self._window_session.role,
                                 root=self._window_session.root / "handoffs")
            return launch_window(self._window_session.role, app_name=APP_NAME,
                                 source=st.source_path, prefer_metal=True, handoff_state=path, retry_metal=retry)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            return {"ok": False, "message": f"Could not open in Metal: {exc}"}

    def initial_view_state(self, sid: str) -> dict | None:
        """Only the registered destination slide receives display-only state."""
        return self._handoff_states.get(sid) if isinstance(sid, str) else None

    def benchmark_metrics(self) -> dict:
        if not self._browser_benchmark_enabled:
            return {"ok": False, "message": "Replay diagnostics were not enabled for this process"}
        from .viewport_benchmark import metrics_snapshot

        return metrics_snapshot()

    def _prepare_handoff(self) -> None:
        with self._server_lock:
            server = self._httpd
        if self._handoff_state is None or server is None:
            return
        from copy import deepcopy

        from .view_state import validate_view_state

        for item in server.registry.listing():
            st = server.registry.get(item["sid"])
            if st.source_path != self._handoff_source:
                continue
            meta = st.attrs["nd2wsi"]
            level = meta["levels"][0]
            state = validate_view_state(self._handoff_state,
                                        dimensions=[level["width"], level["height"]],
                                        channel_count=len(st.attrs["omero"]["channels"]))
            if meta.get("plate") or meta.get("rgb"):
                raise ValueError("Display handoff requires a fluorescence slide")
            # Colors are renderer defaults in the browser. Change only this
            # process's detached metadata, never zarr/manifest/source attrs.
            attrs = deepcopy(st.attrs)
            for channel, display in zip(attrs["omero"]["channels"], state["channels"]):
                channel["color"] = "".join(f"{component:02X}" for component in display["color"])
            with st.lock:
                st.attrs = attrs
            self._handoff_states[item["sid"]] = state
        self._handoff_state = None

    def window_context(self) -> dict:
        """Identify this window before automation reads or changes viewer state."""
        if self._window_session is None:
            return {"enabled": False, "role": "user", "id": None,
                    "new_window_supported": False,
                    "gui_smoke": self._gui_smoke,
                    "agent_directive": "Use an isolated native Agent window for automation."}
        return {**self._window_session.as_dict(), "enabled": True, "pid": os.getpid(),
                "new_window_default_role": "agent", "metal_opt_in_supported": False,
                "open_attempt_id": self._open_attempt_id, "fallback_consumed": self._fallback_consumed,
                "gui_smoke": self._gui_smoke}

    def pending(self) -> bool:
        return self._initial is not None

    def status(self) -> str:
        return self._status

    def progress(self) -> float:
        return self._frac

    def set_native_gesture_scopes(self, payload) -> dict:
        """Replace the plate-stage geometry used by the AppKit event monitor."""

        return self._native_gesture_scopes.replace(payload)

    def begin_native_gesture_scope_session(self) -> dict:
        """Issue a token so late calls from an older page cannot restore scopes."""

        token = uuid.uuid4().hex
        self._native_gesture_scopes.begin(token)
        return {"ok": True, "token": token}

    def clear_native_gesture_scopes(self) -> None:
        self._native_gesture_scopes.clear()

    def update_status(self) -> dict:
        """Status shown by the shell's persistent update button."""
        if self._edition_updates_off:
            from . import __version__

            return {"available": False, "version": __version__, "mode": "disabled",
                    "edition": edition.NAME, "message": edition.UPDATES_OFF_MESSAGE}
        if self._local_beta:
            from . import __version__

            return {"available": False, "version": __version__, "mode": "disabled",
                    "message": "Local beta — updates are disabled."}
        try:
            from importlib.metadata import version

            current = version("nd2wsi-viewer")
        except Exception:
            current = "development"
        manual = sys.platform == "win32"
        if self._updates_disabled:
            return {"available": True, "version": current, "mode": "manual-download",
                    "message": "Check for a compatible macOS download. Close all viewer windows before replacing the app."}
        return {
            "available": manual or self._updater is not None,
            "version": current,
            "mode": "download" if manual else "sparkle",
        }

    def check_for_updates(self, open_download=True) -> dict:
        """Open Windows release downloads or the macOS Sparkle update window."""
        try:
            result = self._check_for_updates(open_download)
        except Exception as exc:
            session_log.event("update_check", ok=False, error=repr(exc))
            raise
        if isinstance(result, dict):
            session_log.event("update_check", ok=result.get("ok"), available=result.get("available"),
                              current_version=result.get("current_version"), message=result.get("message"))
        return result

    def _check_for_updates(self, open_download=True) -> dict:
        if self._edition_updates_off:
            return {"ok": False, "message": edition.UPDATES_OFF_MESSAGE}
        if self._local_beta:
            return {"ok": False, "message": "Local beta — updates are disabled."}
        if type(open_download) is not bool:
            return {"ok": False, "message": "Invalid update check"}
        if self._updates_disabled or sys.platform == "win32":
            import uuid

            from .release_selection import check_for_updates

            with self._manual_update_lock:
                self._manual_update_offer = None
            options = {} if open_download else {"open_download": False}
            if sys.platform == "win32" and not self._updates_disabled:
                options["channel"] = "stable"
            result = check_for_updates(**options)
            if result.get("ok") and result.get("available") and not open_download:
                token = uuid.uuid4().hex
                with self._manual_update_lock:
                    self._manual_update_offer = {**result, "token": token}
                return {**result, "token": token}
            return result
        handle = self._updater
        if handle is None:
            return {
                "ok": False,
                "message": "Updates are available in the installed macOS app.",
            }
        try:
            from Foundation import NSOperationQueue

            NSOperationQueue.mainQueue().addOperationWithBlock_(
                handle.check_for_updates
            )
            return {"ok": True}
        except Exception as exc:
            _dlog(f"manual update check failed: {exc!r}")
            return {"ok": False, "message": "Could not open the update window."}

    def update_card_action(self, payload):
        card = getattr(self._updater, "card", None)
        return {"ok": card.action(payload) if card is not None else False}

    def update_card_closed(self, token):
        card = getattr(self._updater, "card", None)
        if card is None or not isinstance(token, str) or len(token) > 128:
            return {"ok": False}
        card.main(lambda: card.page_closed(token))
        return {"ok": True}

    def update_card_handoff(self, page_id=None):
        card = getattr(self._updater, "card", None)
        if card is None or (page_id is not None and (not isinstance(page_id, str) or len(page_id) > 128)):
            return {"ok": False}
        card.main(lambda: card.prepare_handoff(page_id))
        return {"ok": True}

    def update_card_ready(self, page_id):
        card = getattr(self._updater, "card", None)
        if card is None or not isinstance(page_id, str) or not (0 < len(page_id) <= 128):
            return {"ok": False}
        card.main(lambda: card.page_ready(page_id))
        return {"ok": True}

    def _open_manual_update(self, token, *, notes=False):
        import platform
        import webbrowser

        from .release_selection import normalize_machine

        with self._manual_update_lock:
            offer = self._manual_update_offer
            if (self._local_beta or not isinstance(token, str) or offer is None or token != offer["token"]
                    or offer.get("platform") != sys.platform
                    or offer.get("architecture") != normalize_machine(platform.machine())):
                return {"ok": False, "message": "Check for a compatible update again."}
            url = offer["release_url" if notes else "download_url"]
            if not notes:
                self._manual_update_offer = None  # duplicate clicks never open twice
        try:
            opened = bool(webbrowser.open(url))
        except Exception:
            opened = False
        if not opened and not notes:
            with self._manual_update_lock:
                if self._manual_update_offer is None:
                    self._manual_update_offer = offer
        return {"ok": opened, "message": "Opened the compatible download." if opened else "Could not open the browser. Try again."}

    def open_update_download(self, token):
        """Open only the exact asset selected by this process's OS/CPU guard."""
        return self._open_manual_update(token)

    def open_update_notes(self, token):
        return self._open_manual_update(token, notes=True)

    def _attach_updater(self, handle) -> None:
        self._updater = handle

    def update_block_reason(self) -> str | None:
        with self._open_lock:
            opening = self._active_opens > 0 or self._frac >= 0
        if opening:
            return "Waiting for the slide which is opening…"
        with self._server_lock:
            server = self._httpd
        if server is None:
            return None
        count = server.registry.active_export_count()
        if count:
            noun = "export" if count == 1 else "exports"
            return f"Waiting for {count} {noun} to finish…"
        return None

    def _stop_server_for_update(self, timeout: float | None = None) -> None:
        """Synchronously release sockets, ND2 handles, and plate writers.

        With ``timeout``, raise TimeoutError if slide reads still hold their
        sources after that many seconds. The server has stopped either way
        and the release goes on; a later call, such as the exit teardown,
        waits for that same release again.
        """
        with self._server_lock:
            if self._httpd is not None:
                server = self._httpd
                self._httpd = None
                self._releasing_httpd = server
            else:
                server = self._releasing_httpd
        self._close_translucent_windows(owner_closing=False)
        if server is None:
            return
        shutdown = getattr(server, "shutdown_for_relaunch", None)
        try:
            if shutdown is None:
                server.shutdown()
            elif timeout is None:
                shutdown()
            else:
                shutdown(timeout=timeout)
        except TimeoutError:
            server.server_close()
            raise
        with self._server_lock:
            if self._releasing_httpd is server:
                self._releasing_httpd = None
        server.server_close()

    def _dialog_window(self):
        import webview

        if getattr(self, "_window", None) is not None:
            return self._window
        owners = [window for window in webview.windows if getattr(window, "_js_api", None) is self]
        if len(owners) == 1:
            return owners[0]
        return webview.windows[0] if webview.windows else None

    def inspect_open_paths(self, paths) -> list[dict]:
        """Metadata-only preflight for candidate paths before initial cache generation."""
        from .h_correction import initial_shading_eligibility

        if paths is None:
            return []
        if not isinstance(paths, (list, tuple)):
            raise ValueError("paths must be a list of path strings")
        results: list[dict] = []
        for raw in paths:
            if not isinstance(raw, (str, Path)):
                raw_str = "" if raw is None else str(raw)
                results.append(
                    {
                        "path": raw_str,
                        "resolved_path": raw_str,
                        "name": "",
                        "eligible": False,
                        "estimated_seconds": None,
                        "reason": "Invalid path",
                    }
                )
                continue
            if self._gui_smoke:
                keys = _path_lookup_keys(raw)
                resolved_str = keys[-1] if keys else str(raw)
                name = Path(raw).name or Path(resolved_str).name or str(raw)
                results.append(
                    {
                        "path": str(raw),
                        "resolved_path": resolved_str,
                        "name": name,
                        "eligible": False,
                        "estimated_seconds": None,
                        "reason": "Initial Shading Correction prompt is disabled during GUI smoke",
                    }
                )
                continue
            results.append(
                initial_shading_eligibility(raw, window_session=self._window_session)
            )
        return results

    def take_initial_paths(self) -> dict:
        """Atomically consume any launch path and report whether interactive prompting applies."""
        with self._open_lock:
            path, self._initial = self._initial, None
        is_agent = self._window_session is not None and self._window_session.role == "agent"
        if is_agent and path is None and getattr(self, "_window", None) is not None:
            self._ensure_agent_server()
        return {
            "paths": [str(path)] if path is not None else [],
            "prompt": not self._gui_smoke and not is_agent,
        }

    def open_slide(self):
        with self._open_lock:
            path, self._initial = self._initial, None
        if path is None:
            import webview

            window = self._dialog_window()
            picked = (
                window.create_file_dialog(
                    webview.OPEN_DIALOG,
                    allow_multiple=True,
                    file_types=OPEN_FILE_TYPES,
                )
                if window is not None
                else None
            )
            if not picked:
                self._status = ""
                return None
            return self._launch_many([Path(p) for p in picked])
        return self._launch(path)

    def open_path(self, path: str):
        """A file dropped onto the entry page."""
        return self.open_paths([path])

    def open_paths(self, paths, shadow_choices=None):
        """Several slides at once, converted one by one."""
        self._status = ""
        good = []
        for raw in paths or []:
            p = Path(raw)
            if p.suffix.lower() not in OPEN_SUFFIXES:
                self._status = (
                    f"{p.name}: not a supported slide (.nd2, .czi, .lif, .tif/.ome.tif, .svs, .sdpc), "
                    "cache, or JPEG/PNG image"
                )
            elif not p.is_file():
                self._status = f"could not find {p.name}"
            else:
                good.append(p)
                continue
            _record_open(p, ok=False, error=self._status)
        if not good:
            return None
        normalized = _normalize_shadow_choices(shadow_choices)
        if not normalized:
            return self._launch_many(good)
        return self._launch_many(good, shadow_choices=normalized)

    def pick_paths(self):
        """Native open dialog for the tab shell's '+' button (no convert)."""
        import webview

        window = self._dialog_window()
        picked = (
            window.create_file_dialog(
                webview.OPEN_DIALOG,
                allow_multiple=True,
                file_types=OPEN_FILE_TYPES,
            )
            if window is not None
            else None
        )
        return [str(p) for p in picked] if picked else None

    def start_window_drag(self) -> bool:
        """Hand the owning shell's mouse-down to native macOS window dragging."""
        drag = getattr(self, "_titlebar_drag", None)
        return drag.request() if drag is not None else False

    def read_lut_clipboard(self) -> dict:
        """Read compatible LUT settings from the system clipboard."""
        from .lut_clipboard import read_lut_clipboard

        if sys.platform == "win32":
            try:
                return read_lut_clipboard(window=self._lut_clipboard_owner())
            except RuntimeError as exc:
                return {"ok": False, "message": str(exc)}
        return read_lut_clipboard()

    def write_lut_clipboard(self, text: str) -> dict:
        """Copy portable LUT settings for another independent viewer window."""
        from .lut_clipboard import write_lut_clipboard

        if sys.platform == "win32":
            try:
                return write_lut_clipboard(text, window=self._lut_clipboard_owner())
            except RuntimeError as exc:
                return {"ok": False, "message": str(exc)}
        return write_lut_clipboard(text)

    def _lut_clipboard_owner(self):
        """Resolve this bridge's one window, never another window's UI thread."""
        import webview

        # pywebview Window stores the constructor's js_api in _js_api.
        # A real Window-construction regression test covers this dependency.
        owners = [window for window in webview.windows if getattr(window, "_js_api", None) is self]
        if len(owners) != 1:
            raise RuntimeError("LUT clipboard requires exactly one window owned by this bridge")
        return owners[0]

    def title_bar_double_click(self) -> str:
        """The tab strip stands in for the title bar: double-clicking it zooms.

        The window is frameless, so AppKit never sees the double-click;
        the shell reports it and this does what the system setting asks.
        In native full screen nothing happens, as with a real title bar.
        Returns the action taken.
        """
        # Windows keeps its own title bar and native maximize behavior.
        if sys.platform != "darwin":
            return "none"
        import webview

        action = title_bar_double_click_action()
        if action == "none" or not webview.windows:
            return action
        try:
            from Foundation import NSOperationQueue
        except Exception:
            return "none"
        window = self._dialog_window()

        def act():
            try:
                import AppKit

                ns = _native_window(window)
                if ns is None:
                    return
                if ns.styleMask() & AppKit.NSWindowStyleMaskFullScreen:
                    return
                if action == "minimize":
                    ns.miniaturize_(None)
                else:
                    ns.zoom_(None)
            except Exception as e:
                _dlog(f"title bar double-click failed: {e!r}")

        NSOperationQueue.mainQueue().addOperationWithBlock_(act)
        return action

    def recent_files(self) -> dict:
        """Recent slide files for the entry screen."""
        if self._window_session is not None and self._window_session.role == "agent":
            return {"ok": True, "items": []}
        server_mod = sys.modules.get("nd2wsi.server")
        if server_mod is not None and hasattr(server_mod, "_list_recent_files_safe"):
            return {"ok": True, "items": server_mod._list_recent_files_safe()}
        from .ui_settings import list_recent_files

        return {"ok": True, "items": list(list_recent_files(limit=12))}

    def _ensure_agent_server(self):
        """Start the isolated loopback server for an Agent window so session.json reaches ready at boot."""
        if self._window_session is None or self._window_session.role != "agent":
            return None
        with self._server_lock:
            with self._translucent_lock:
                if self._translucent_owner_closed:
                    return None
            if self._httpd is None:
                self._httpd, _ = start_server([], window_session=self._window_session)
            server = self._httpd
            registry = getattr(server, "registry", None)
            if registry is not None:
                registry.on_remove = self.close_translucent_viewer
        return server

    def _open_registered(self, path: Path, note, frac, *, shadow_correction: bool = False) -> str:
        with self._translucent_lock:
            if self._translucent_owner_closed:
                raise RuntimeError("The viewer window is closing")
        if self._window_session is not None and self._window_session.role == "agent":
            # Do not call open_or_convert/ensure_cache before the registry can
            # apply Agent policy. Existing ND2 caches, native SVS/SDPC and plates
            # are opened read-only; missing/shared-cache repair is refused.
            note("opening in isolated Agent window")
            server = self._ensure_agent_server()
            if server is None:
                raise RuntimeError("The viewer window is closing")
            server.registry.open_path(path, on_progress=frac)
            self._prepare_handoff()
            return _server_url(server)
        if shadow_correction is True:
            store = open_or_convert(path, on_status=note, on_progress=frac, shadow_correction=True)
        else:
            store = open_or_convert(path, on_status=note, on_progress=frac)
        with self._server_lock:
            with self._translucent_lock:
                if self._translucent_owner_closed:
                    raise RuntimeError("The viewer window is closing")
            if self._httpd is None:
                kwargs = {"window_session": self._window_session} if self._window_session is not None else {}
                self._httpd, url = start_server(store, **kwargs)
            else:
                self._httpd.registry.add_store(store)
                url = _server_url(self._httpd)
            registry = getattr(self._httpd, "registry", None)
            if registry is not None:
                registry.on_remove = self.close_translucent_viewer
        try:
            from .server import _record_recent_file_safe

            _record_recent_file_safe(path, window_role="user")
        except Exception:
            pass
        self._prepare_handoff()
        return url

    def _launch_many(self, paths, shadow_choices=None):
        url = None
        n = len(paths)
        normalized_choices = _normalize_shadow_choices(shadow_choices)
        for i, p in enumerate(paths):
            tag = f" ({i + 1} of {n})" if n > 1 else ""

            def note(msg, _tag=tag):
                self._status = msg.replace(" … (first open only)", "") + _tag + " …"

            def frac(f):
                self._frac = f

            _dlog(f"open {p}")
            began = time.monotonic()
            with self._open_lock:
                self._active_opens += 1
                self._frac = 0.0  # bar up while the file opens, before ticks
            try:
                # a plate file skips conversion; the bar stays up while the
                # registry opens it, which reads a few frames for its window
                if _resolve_shadow_choice(p, normalized_choices):
                    url = self._open_registered(p, note, frac, shadow_correction=True)
                else:
                    url = self._open_registered(p, note, frac)
                _record_open(p, began, ok=True)
            except Exception as e:
                self._status = f"could not open {p.name}: {e}"
                _dlog(f"open FAILED {p.name}: {e}")
                _record_open(p, began, ok=False, error=str(e))
            finally:
                with self._open_lock:
                    self._active_opens = max(0, self._active_opens - 1)
                    if self._active_opens == 0:
                        self._frac = -1.0
        self._status = "starting viewer …" if url else self._status
        return url

    def _launch(self, path: Path):
        began = time.monotonic()
        with self._open_lock:
            self._active_opens += 1
            self._frac = 0.0  # bar up while the file opens, before ticks
        try:
            def note(msg):
                self._status = msg

            def frac(f):
                self._frac = f

            url = self._open_registered(path, note, frac)
            self._status = "starting viewer …"
            _record_open(path, began, ok=True)
            return url  # the tab shell at / lists every open slide
        except Exception as e:  # surfaced in the bootstrap page
            self._status = f"could not open {path.name}: {e}"
            _record_open(path, began, ok=False, error=str(e))
            return None
        finally:
            with self._open_lock:
                self._active_opens = max(0, self._active_opens - 1)
                if self._active_opens == 0:
                    self._frac = -1.0


def smoke(nd2_path: Path) -> int:
    """Headless release gate run inside the packaged executable."""
    from .smoke import run

    return run(nd2_path)


def _dismiss_failed_webview2_window(api, window, *, spawn=None, shown_timeout: float = 1.5) -> None:
    """Close a window whose WebView2 never started, so its error or fallback runs at once."""
    _app_slacs.dismiss_failed_webview2_window(api, window, spawn=spawn, shown_timeout=shown_timeout)


def _startup_error(message: str, *, show_dialog: bool = True) -> None:
    _app_slacs.startup_error(message, app_name=APP_NAME, show_dialog=show_dialog, logger=_dlog)


# Facade re-exports from app_slacs so callers and tests can import from nd2wsi.app.
build_relaunch_command = _app_slacs.build_relaunch_command
configure_win32_webview2 = _app_slacs.configure_win32_webview2
maybe_relaunch_webview2_fallback = _app_slacs.maybe_relaunch_webview2_fallback


_GUI_SMOKE_KEYBOARD_SETUP = _gui_smoke_mod._GUI_SMOKE_KEYBOARD_SETUP
_gui_smoke_appkit_key = _gui_smoke_mod._gui_smoke_appkit_key
_gui_smoke_close = _gui_smoke_mod._gui_smoke_close


def _gui_smoke_native_keyboard(api: Api, window, *, slide: bool) -> dict:
    """Bounded native menu/renderer check in the disposable macOS Agent only."""
    return _gui_smoke_mod._gui_smoke_native_keyboard(
        api, window, slide=slide, appkit_key=_gui_smoke_appkit_key,
    )


def gui_smoke(api: Api, window, *, expect_slide: bool = False, timeout: float = 90,
              close_timeout: float = 30) -> dict:
    """Exercise the real renderer, bridge and slide DOM, then close the app."""
    return _gui_smoke_mod.gui_smoke(
        api, window, expect_slide=expect_slide, timeout=timeout,
        close_timeout=close_timeout, native_keyboard=_gui_smoke_native_keyboard,
    )


class _PywebviewDaemonThread(threading.Thread):
    """``threading.Thread`` for pywebview's bridge, always a daemon."""

    def __init__(self, *args, **kwargs):
        kwargs["daemon"] = True
        super().__init__(*args, **kwargs)


def _daemonize_pywebview_bridge_threads(webview) -> None:
    """Run pywebview's JS-bridge threads as daemons so a closed app can exit.

    ``webview.util`` starts every JavaScript-to-Python call on a fresh
    non-daemon thread whose reply goes back through ``window.evaluate_js``,
    and that waits without a deadline: Cocoa for a main-queue block, WinForms
    for an ExecuteScriptAsync continuation lost once ``Application.Exit`` has
    run. A call racing the close (the shell's gesture-scope update scheduled
    by every save handshake, for one) then never returns, and interpreter
    shutdown joins that thread forever: the window is gone, a GUI smoke has
    written its report, and the process still holds the source memory map.
    Nothing that must outlive the window runs there: saves and exports are
    confirmed before a close is approved, and an unfinished cache build is
    staged and cleaned up like any interrupted one.
    """
    util = getattr(webview, "util", None)
    if util is not None and isinstance(getattr(util, "Thread", None), type):
        util.Thread = _PywebviewDaemonThread


_DIAGNOSTIC_RUN_FLAGS = (
    "--gui-smoke",
    "--handoff-check-report",
    "--browser-replay-report",
    "--cli-self-check",
)

# How long an interactive exit waits for slide reads, exports and plate writers
# to let go of their sources once the window has closed.
_EXIT_TEARDOWN_TIMEOUT = 10.0
_EXIT_TEARDOWN_UNFINISHED = threading.Event()
# Set by run() while main() runs: only then does a hard exit follow a
# teardown that was left running.
_HARD_EXIT_FOLLOWS = threading.Event()


def _stop_server_at_exit(api, *, diagnostic: bool) -> None:
    """Release the server after the GUI loop has returned.

    This is the strict teardown an update uses: it never closes a memory map
    or a plate writer while a reader still holds it. Sparkle's preparation has
    already run it before the app quits, and a diagnostic run waits for it
    without limit, so a teardown that hangs still fails its CI step.

    An interactive run's window is already gone, and a read from a share that
    has gone away never returns. Waiting for it would leave a process nobody
    can see, holding its window-session lock (an update in any other window
    then refuses), its plate writer lease and its memory maps. So the teardown
    gets ``_EXIT_TEARDOWN_TIMEOUT`` seconds on a daemon thread. If it is still
    waiting, it is left running, ``_EXIT_TEARDOWN_UNFINISHED`` is set, and
    ``run()`` ends the process after ``main()`` has recorded the session
    closed. The kernel releases the locks; an abandoned export leaves only its
    temporary file.

    Only ``run()`` ends the process that way, so the bound applies only while
    ``run()`` is the caller (``_HARD_EXIT_FOLLOWS``). A direct caller of
    ``main()`` (the ``nd2wsi-viewer`` console script, ``desktop.py``) keeps
    the strict wait: a session recorded closed while its process lives on
    would let an update in another window go ahead past it.
    """
    if diagnostic or not _HARD_EXIT_FOLLOWS.is_set():
        api._stop_server_for_update()
        return
    finished = threading.Event()
    failure = []

    def stop():
        try:
            api._stop_server_for_update()
        except BaseException as exc:
            failure.append(exc)
        finally:
            finished.set()

    threading.Thread(target=stop, name="exit-teardown", daemon=True).start()
    if not finished.wait(_EXIT_TEARDOWN_TIMEOUT):
        _dlog(f"exit: slide teardown still waiting after {_EXIT_TEARDOWN_TIMEOUT:g} s; ending without it")
        _EXIT_TEARDOWN_UNFINISHED.set()
    elif failure:
        raise failure[0]


def run(argv: list[str] | None = None) -> int:
    """Process entry point: ``main()``, then end a diagnostic run at once.

    When ``main()`` returns from a GUI smoke or another diagnostic run, its
    report is written and its server and window session are closed. Exiting
    with ``os._exit`` then means no thread that is still waiting (see
    ``_daemonize_pywebview_bridge_threads``) can turn a finished run into a
    CI timeout. Interactive runs return normally unless their slide teardown
    did not finish in time (``_stop_server_at_exit``): a slide read then still
    holds a source, and interpreter shutdown, which joins the executor workers
    zarr runs store reads on, could wait for it forever. Both kinds of exit
    leave through the one ``os._exit`` below. ``main()`` itself always
    returns, so callers and tests can inspect its result.
    """
    arguments = list(sys.argv[1:] if argv is None else argv)
    _HARD_EXIT_FOLLOWS.set()
    try:
        result = main(arguments)
    finally:
        _HARD_EXIT_FOLLOWS.clear()
    diagnostic = any(argument.split("=", 1)[0] in _DIAGNOSTIC_RUN_FLAGS for argument in arguments)
    if diagnostic or _EXIT_TEARDOWN_UNFINISHED.is_set():
        # os._exit skips the atexit hook that otherwise closes the session log.
        session_log.stop("diagnostic run finished" if diagnostic else "exit teardown left running")
        for stream in (sys.stdout, sys.stderr):
            try:
                stream.flush()
            except Exception:
                pass
        os._exit(result)
    return result


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog=APP_NAME, description=__doc__)
    ap.add_argument("nd2", nargs="?", help="ND2, SVS, SDPC, JPEG or PNG file to open at launch")
    ap.add_argument("--smoke", action="store_true", help="headless self-test")
    ap.add_argument("--cli-self-check", type=Path, help=argparse.SUPPRESS)
    ap.add_argument("--gui-smoke", action="store_true", help="open, verify and close the native window")
    ap.add_argument("--smoke-report", type=Path, help="write the native GUI self-test result as JSON")
    ap.add_argument("--handoff-state", type=Path, help=argparse.SUPPRESS)
    ap.add_argument("--handoff-check-report", type=Path, help=argparse.SUPPRESS)
    ap.add_argument("--open-attempt-id", help=argparse.SUPPRESS)
    ap.add_argument("--fallback-consumed", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--renderer", choices=("auto", "browser", "metal"), help=argparse.SUPPRESS)
    ap.add_argument("--prefer-metal", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--retry-metal", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--browser-replay-report", type=Path, help="write an isolated Agent browser replay diagnostic")
    ap.add_argument("--benchmark-context", type=Path, help=argparse.SUPPRESS)
    ap.add_argument("--benchmark-test-root", type=Path, help=argparse.SUPPRESS)
    role_args = ap.add_mutually_exclusive_group()
    role_args.add_argument("--new-window", action="store_true", help="open a fresh User window")
    role_args.add_argument("--agent-window", action="store_true", help="open an isolated Agent window")
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    args, _ = ap.parse_known_args(raw_argv)  # tolerate Finder's -psn_* args
    args._raw_argv = raw_argv

    # The session log covers the whole run, diagnostic runs included. It stays
    # open after main() returns so that a crash during interpreter shutdown
    # (native toolkit unload, daemon threads) is still captured: its atexit
    # hook closes it, and run() closes it before a diagnostic run's os._exit.
    mode = _run_mode(args)
    _start_session_log(mode)
    try:
        result = _main(args)
    except BaseException as exc:
        # Escaping main(), an error also reaches the session log's
        # sys.excepthook, which records its traceback as a crash.
        session_log.event("app_exit", mode=mode, ok=False, error=type(exc).__name__, message=str(exc))
        raise
    session_log.event("app_exit", mode=mode, result=result)
    return result


def _main(args) -> int:
    initial = Path(args.nd2).expanduser() if args.nd2 else None
    if args.handoff_check_report:
        if (sys.platform != "darwin" or not args.agent_window or initial is None
                or args.benchmark_test_root is None
                or not initial.resolve().is_relative_to(args.benchmark_test_root.resolve())):
            print("Window verification requires a macOS Agent and isolated test root", file=sys.stderr)
            return 2
        args.gui_smoke = True
        args.smoke_report = args.handoff_check_report
    if args.browser_replay_report:
        if (sys.platform != "darwin" or not args.agent_window or initial is None
                or args.benchmark_context is None or args.benchmark_test_root is None
                or not initial.resolve().is_relative_to(args.benchmark_test_root.resolve())):
            print("Browser replay requires a macOS Agent window and source inside an explicit test root", file=sys.stderr)
            return 2
    if args.cli_self_check:
        import contextlib
        import io

        import imagecodecs  # noqa: F401
        import tifffile  # noqa: F401

        from . import __version__ as _package_version
        from . import cli as _cli
        from . import ometiff as _ometiff  # noqa: F401
        from . import ui_settings as _ui_settings  # noqa: F401

        buf = io.StringIO()
        code = 0
        try:
            with contextlib.redirect_stdout(buf):
                _cli.main(["--help"])
        except SystemExit as exc:
            code = exc.code if isinstance(exc.code, int) else 1
        text = buf.getvalue()
        ok = code == 0 and all(
            tok in text for tok in ("Zeiss CZI", "Leica LIF", "OME-TIFF", ".nd2svs")
        )
        payload = json.dumps(
            {
                "ok": ok,
                "ometiff": True,
                "cli_help": ok,
                "package_version": _package_version,
                "updates_disabled": Api(None)._updates_disabled,
            }
        )
        if str(args.cli_self_check) == "-":
            print(payload)
        else:
            args.cli_self_check.parent.mkdir(parents=True, exist_ok=True)
            args.cli_self_check.write_text(payload, encoding="utf-8")
        return 0 if ok else 4
    if args.smoke:
        if not initial:
            print("--smoke needs an ND2 path", file=sys.stderr)
            return 2
        return smoke(initial)

    try:
        import webview
    except ImportError:
        print(
            "the app shell needs pywebview:  pip install 'nd2wsi-viewer[app]'",
            file=sys.stderr,
        )
        return 1

    api = None
    window_session = None
    teardown_error = None
    try:
        if sys.platform in ("darwin", "win32"):
            from .window_sessions import create_window_session

            window_session = create_window_session("agent" if args.agent_window else "user")
            api, window = create_app_window(initial, window_session=window_session)
            from .renderer_policy import open_attempt_id

            api._open_attempt_id = open_attempt_id(args.open_attempt_id)
            api._fallback_consumed = args.fallback_consumed
        else:
            api, window = create_app_window(initial)
        api._gui_smoke = bool(
            args.gui_smoke or args.browser_replay_report or args.handoff_check_report
        )
        if args.handoff_state:
            if sys.platform != "darwin" or initial is None:
                raise ValueError("Display handoff requires a macOS source opening")
            from .view_state import read_handoff

            api._handoff_state = read_handoff(args.handoff_state, source=initial, role=window_session.role)
            api._requested_handoff = api._handoff_state
            api._handoff_source = initial.resolve()
        kwargs = {"gui": "edgechromium"} if sys.platform == "win32" else {}
        if sys.platform == "win32":
            configure_win32_webview2(
                api,
                window,
                webview,
                diagnostic=bool(args.gui_smoke),
                logger=_dlog,
                dismiss=_dismiss_failed_webview2_window,
            )
        if window_session is not None:
            kwargs["private_mode"] = True
            if sys.platform == "win32":
                session_root = getattr(window_session, "root", None)
                if session_root is not None:
                    udf = Path(session_root) / "webview2-udf"
                    udf.mkdir(parents=True, exist_ok=True)
                    kwargs["storage_path"] = str(udf)
        _daemonize_pywebview_bridge_threads(webview)
        if args.browser_replay_report:
            from .viewport_benchmark import run_browser_replay

            api._browser_benchmark_enabled = True
            window._nd2_benchmark_input_authorized = window_session.role == "agent"
            webview.start(lambda: run_browser_replay(api, window, args.browser_replay_report,
                                                    args.benchmark_context, args.benchmark_test_root), **kwargs)
        elif args.gui_smoke:
            # A forced bundled Fixed Version starts cold (and is scanned on first
            # launch), so the readiness budget grows with the outer limits.
            from .webview2_runtime import required as webview2_required

            readiness = 180 if sys.platform == "win32" and webview2_required() else 90
            webview.start(lambda: gui_smoke(api, window, expect_slide=initial is not None,
                                            timeout=readiness), **kwargs)
        else:
            webview.start(**kwargs)
        if api._startup_error:
            if maybe_relaunch_webview2_fallback(
                api, args, raw_argv=getattr(args, "_raw_argv", None), logger=_dlog,
            ):
                return 0
            raise RuntimeError(api._startup_error)
        # Snapshot: the smoke records its close outcome before the loop returns.
        report = dict(getattr(api, "_gui_smoke_report", {"ok": False, "error": "GUI closed before verification"}))
        result = 0 if not args.gui_smoke or report["ok"] else 4
        if args.browser_replay_report:
            report = getattr(api, "_browser_replay_report", {"ok": False, "error": "Replay did not complete"})
            result = 0 if report.get("ok") else 4
    except Exception as exc:
        import traceback

        from .windows_bundle import startup_hint

        detail = traceback.format_exc().rstrip()
        _dlog(detail)
        print(detail, file=sys.stderr)
        message = f"Could not start {APP_NAME}: {exc}"
        if hint := startup_hint(message):
            message += "\n\n" + hint
        _startup_error(message, show_dialog=not (args.gui_smoke or args.browser_replay_report))
        report = {"ok": False, "error": message, "platform": sys.platform}
        result = 4
    finally:
        try:
            if api is not None:
                _stop_server_at_exit(api, diagnostic=bool(args.gui_smoke or args.browser_replay_report))
        except Exception as exc:
            # The window is gone. A failed teardown must not skip the reports
            # below or run()'s exit; a diagnostic run fails on it instead.
            teardown_error = exc
            _dlog(f"exit: server teardown failed: {exc!r}")
        finally:
            if window_session is not None:
                try:
                    window_session.mark_closed()
                except Exception as exc:
                    _dlog(f"window session close record failed: {exc!r}")
    if teardown_error is not None and (args.gui_smoke or args.browser_replay_report):
        failed = f"Server teardown failed: {type(teardown_error).__name__}: {teardown_error}"
        report = {**report, "ok": False, "teardown_error": failed}
        report.setdefault("error", failed)
        result = 4
        # A browser replay writes its own report before the window closes, so
        # that file cannot carry this; whoever captured the run sees it here.
        print(failed, file=sys.stderr)
    if args.gui_smoke:
        session_log.event("gui_smoke", ok=report.get("ok"), phase=report.get("phase"), error=report.get("error"),
                          close=report.get("close"))
        print(json.dumps(report, ensure_ascii=False))
        if args.smoke_report:
            args.smoke_report.parent.mkdir(parents=True, exist_ok=True)
            if args.handoff_check_report:
                with args.smoke_report.open("x", encoding="utf-8") as handle:
                    handle.write(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
            else:
                args.smoke_report.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    if args.browser_replay_report and not getattr(api, "_browser_replay_report", None):
        try:
            args.browser_replay_report.parent.mkdir(parents=True, exist_ok=True)
            with args.browser_replay_report.open("x", encoding="utf-8") as handle:
                json.dump(report, handle, indent=2, ensure_ascii=False)
                handle.write("\n")
        except OSError as exc:
            print(f"Could not create replay failure report: {exc}", file=sys.stderr)
    return result


def create_app_window(initial: Path | None, window_session=None):
    """The app window and its bridge, ready for ``webview.start``."""
    import webview

    global _LAUNCH_PATH, _LAUNCH_AT
    _LAUNCH_PATH = str(Path(initial).expanduser().resolve()) if initial else None
    _LAUNCH_AT = time.time()

    try:
        webview.settings["ALLOW_DOWNLOADS"] = True  # ROI exports save natively
    except (AttributeError, TypeError, KeyError):
        pass
    if sys.platform in ("darwin", "win32") and window_session is None:
        from .window_sessions import create_window_session

        window_session = create_window_session("user")
    if sys.platform == "darwin":
        # Cocoa's legacy DOM move handler mixes global mouse coordinates with
        # the startup display's origin. Only the native handoff may move a Mac
        # window; Windows keeps pywebview and its ordinary native title bar.
        webview.settings["DRAG_REGION_SELECTOR"] = ":not(*)"
    api = Api(initial, window_session=window_session)
    title = APP_NAME
    if window_session is not None:
        title += f" — {window_session.role.title()} · {window_session.id}"
    session_log.event("window_created", title=title,
                      role=window_session.role if window_session is not None else None,
                      id=window_session.id if window_session is not None else None,
                      initial=str(initial) if initial else None)
    window = webview.create_window(
        title,
        html=BOOT_HTML,
        js_api=api,
        width=1280,
        height=860,
        min_size=(760, 520),
        background_color="#191919",
        # frameless makes pywebview create the NSWindow with
        # FullSizeContentView from birth — the only point where WebKit
        # decides whether the page composites under the title bar. The
        # traffic lights it hides come back in _inline_traffic_lights.
        frameless=sys.platform == "darwin",
        easy_drag=False,
    )
    api._window = window
    # WKWebView can consume horizontal trackpad events in a private scroll
    # subview without creating DOM wheel events. A local AppKit monitor routes
    # only clearly horizontal gestures; vertical input keeps its normal path.
    from .native_gestures import wire_native_trackpad_bridge

    wire_native_trackpad_bridge(
        window,
        _dlog,
        scope_cache=api._native_gesture_scopes,
    )
    window.events.before_load += lambda *_args: api.clear_native_gesture_scopes()
    window.events.closed += lambda *_args: api.clear_native_gesture_scopes()
    window.events.closed += api._close_translucent_windows
    window.events.closed += _record_window_closed
    window.events.shown += _record_window_shown
    if window_session is not None and window_session.role == "agent":
        def _start_agent_server(*_args):
            threading.Thread(
                target=api._ensure_agent_server,
                name="agent-session-server",
                daemon=True,
            ).start()

        window.events.loaded += _start_agent_server
        window.events.shown += _start_agent_server
    _wire_file_drop(window)
    if sys.platform == "darwin":
        _inline_traffic_lights(window)
        api._titlebar_drag = _window_chrome.NativeTitlebarDrag(window, logger=_dlog)
        _install_open_files_handler()
        _window_chrome.install_macos_download_delegate(
            logger=_dlog,
            show_alerts=window_session is None or window_session.role != "agent",
            default_dir=(
                window_session.exports_root
                if window_session is not None and window_session.role == "agent"
                else None
            ),
        )
        window.events.shown += lambda: _install_window_menu(api, window)
        _guard_native_close(api, window)
        if not api._updates_disabled:
            window.events.shown += lambda: _install_app_updater(api, window)
    elif sys.platform == "win32":
        def require_webview2(renderer):
            # pywebview can silently fall back to legacy MSHTML even when
            # edgechromium was requested. Never show a broken legacy viewer.
            if renderer != "edgechromium":
                api._startup_error = (
                    "Microsoft Edge WebView2 Runtime is required. Install it from "
                    "https://developer.microsoft.com/microsoft-edge/webview2/ and reopen the app."
                )
                return False
            return True

        window.events.initialized += require_webview2
        _guard_native_close(api, window)
    return api, window


if __name__ == "__main__":
    sys.exit(run())
