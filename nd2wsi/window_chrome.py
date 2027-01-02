"""Native window presentation and shell event adapters.

Window ownership, launch policy, and server state remain in the app bridge.
These adapters receive the target window explicitly and keep optional Cocoa
imports inside macOS operations so importing the shell stays safe on Windows.
"""

from __future__ import annotations

import os
import sys
import time
import uuid
from collections.abc import Callable
from pathlib import Path


def _redact_url_for_log(url: object) -> str:
    """Redact the capability token path segment before writing a URL to app logs."""
    import urllib.parse

    if not url:
        return ""
    text = str(url)
    try:
        parsed = urllib.parse.urlparse(text)
    except ValueError:
        return "<invalid-url>"
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return text
    parts = parsed.path.split("/")
    if len(parts) >= 2 and parts[1]:
        parts[1] = "<redacted>"
    return urllib.parse.urlunparse(
        (parsed.scheme, parsed.netloc, "/".join(parts), "", "", "")
    )


def native_window(window):
    """The NSWindow behind a pywebview window, or None (main thread only)."""
    import AppKit

    native = getattr(window, "native", None)
    candidate = getattr(native, "window", None) or native
    if isinstance(candidate, AppKit.NSWindow):
        return candidate
    try:
        from webview.platforms.cocoa import BrowserView

        uid = getattr(window, "uid", None)
        browser = BrowserView.instances.get(uid) if uid is not None else None
        if browser is not None and isinstance(getattr(browser, "window", None), AppKit.NSWindow):
            return browser.window
    except Exception:
        pass
    return None


def title_bar_double_click_action() -> str:
    """What macOS does when a title bar is double-clicked: zoom, minimize, or nothing.

    Mirrors the Desktop & Dock setting. Its stored values are Maximize,
    Fill, Minimize, and None; unset means the default, which zooms.
    """
    try:
        from Foundation import NSUserDefaults

        value = NSUserDefaults.standardUserDefaults().stringForKey_(
            "AppleActionOnDoubleClick"
        )
    except Exception:
        value = None
    if value == "Minimize":
        return "minimize"
    if value == "None":
        return "none"
    return "zoom"


class NativeTitlebarDrag:
    """Hand a shell title-bar press to AppKit, without screen-coordinate moves.

    pywebview's DOM drag handler sends global WebKit screen coordinates to a
    Cocoa move method which offsets them by the *initial* display's frame.
    That mixes coordinate spaces on secondary/disconnected displays. Retain
    the original, window-owned mouse-down instead and let Window Server track
    the drag, including display boundaries and a release outside WebKit.
    """

    def __init__(self, window, *, logger: Callable[[str], None]):
        self.window = window
        self.logger = logger
        self.native = None
        self._token = None
        self._monitor = None
        self._press = None
        self._pressed_at = 0.0
        self._closed = False
        window.events.shown += lambda: self._schedule(self._install)
        window.events.closed += lambda: self._schedule(self._remove)
        window.events.before_load += lambda: self._schedule(self._clear)

    def _schedule(self, operation):
        def guarded():
            try:
                operation()
            except Exception as exc:
                self.logger(f"native title-bar drag callback failed: {exc!r}")

        try:
            from Foundation import NSOperationQueue

            NSOperationQueue.mainQueue().addOperationWithBlock_(guarded)
        except Exception as exc:
            self.logger(f"native title-bar drag unavailable: {exc!r}")

    def _clear(self):
        self._press = None

    def _install(self):
        if self._closed or self._token is not None:
            return
        try:
            import AppKit
            from webview.platforms.cocoa import BrowserView

            # Never fall back to the first visible window: it may be a User
            # window while this adapter belongs to a separate Agent window.
            browser = BrowserView.instances.get(self.window.uid)
            if browser is None:
                return
            self.native = browser.window

            def monitor(event):
                self._clear()
                if (event.type() == AppKit.NSEventTypeLeftMouseDown
                        and event.window() == self.native):
                    self._press = event
                    self._pressed_at = time.monotonic()
                return event

            self._monitor = monitor
            self._token = AppKit.NSEvent.addLocalMonitorForEventsMatchingMask_handler_(
                AppKit.NSEventMaskLeftMouseDown | AppKit.NSEventMaskLeftMouseUp,
                monitor,
            )
        except Exception as exc:
            self.logger(f"native title-bar drag install failed: {exc!r}")

    def _remove(self):
        self._closed = True
        self._clear()
        if self._token is not None:
            import AppKit

            AppKit.NSEvent.removeMonitor_(self._token)
        self._token = self._monitor = self.native = None

    def request(self) -> bool:
        """Called only for a real left press on the shell's empty drag region."""
        self._schedule(self._begin)
        return True

    def _begin(self):
        try:
            import AppKit

            event, ns = self._press, self.native
            self._clear()  # At most one handoff for the original mouse-down.
            if (event is None or ns is None or event.window() != ns
                    or time.monotonic() - self._pressed_at > 1.0
                    or not (AppKit.NSEvent.pressedMouseButtons() & 1)
                    or not ns.isVisible() or ns.attachedSheet() is not None
                    or ns.styleMask() & AppKit.NSWindowStyleMaskFullScreen):
                return
            if event.clickCount() == 2:
                # A native drag may consume mouse-up, so DOM dblclick is not
                # reliable. Preserve the system title-bar double-click setting.
                action = title_bar_double_click_action()
                if action == "minimize":
                    ns.miniaturize_(None)
                elif action == "zoom":
                    ns.zoom_(None)
            elif event.clickCount() == 1:
                ns.performWindowDragWithEvent_(event)
        except Exception as exc:
            self.logger(f"native title-bar drag failed: {exc!r}")


def inline_traffic_lights(window, *, logger: Callable[[str], None], resolve_native_window=native_window):
    """Hide the macOS title bar so the tab strip hosts the traffic lights.

    Safari-style chrome: the window keeps its close/minimize/zoom buttons,
    which float over the web content, and the shell pads its tab strip to
    make room (the ``native-chrome`` class). pywebview installs the
    WKWebView as the content view only after the first navigation, which
    can rebuild the frame, so the tweak re-runs on every ``loaded`` event
    as well as on ``shown``. Full-screen gets ordinary content geometry
    without the spacer toolbar: WebKit otherwise clips the top of the page
    to the windowed title-bar inset even after AppKit hides its title bar.
    Restore the inline chrome when the native transition finishes.
    """

    def apply(trigger):
        try:
            import AppKit
            from Foundation import NSOperationQueue
        except Exception:
            return

        def tweak():
            try:
                ns = resolve_native_window(window)
                if ns is None:
                    return
                mask = ns.styleMask()
                fullscreen = bool(mask & AppKit.NSWindowStyleMaskFullScreen)
                full_size = AppKit.NSWindowStyleMaskFullSizeContentView
                target_mask = mask & ~full_size if fullscreen else mask | full_size
                # A mask change rebuilds the title bar. Do it before styling,
                # and only after the native full-screen transition completes.
                if target_mask != mask:
                    frame = ns.frame()
                    ns.setStyleMask_(target_mask)
                    # AppKit may resize the outer frame when this content
                    # style changes. Do not shrink it on each enter/exit cycle.
                    ns.setFrame_display_(frame, True)
                ns.setTitlebarAppearsTransparent_(True)
                ns.setTitleVisibility_(AppKit.NSWindowTitleHidden)
                if hasattr(ns, "setTitlebarSeparatorStyle_"):
                    ns.setTitlebarSeparatorStyle_(
                        getattr(AppKit, "NSTitlebarSeparatorStyleNone", 1)
                    )

                # an empty toolbar is how Chrome and Notion get their
                # traffic lights vertically centered: it makes the title
                # bar toolbar-height and the system re-seats the buttons
                if ns.toolbar() is None:
                    bar = AppKit.NSToolbar.alloc().initWithIdentifier_(
                        "nd2wsi.titlebar.spacer"
                    )
                    bar.setShowsBaselineSeparator_(False)
                    ns.setToolbar_(bar)
                ns.toolbar().setVisible_(not fullscreen)
                if hasattr(ns, "setToolbarStyle_"):
                    ns.setToolbarStyle_(
                        getattr(AppKit, "NSWindowToolbarStyleUnifiedCompact", 4)
                    )

                # Apply geometry after the toolbar, which also changes the
                # content inset. Never carry the windowed inset into full-screen.
                content = ns.contentView()
                frame_view = content.superview()
                content.setFrame_(ns.contentLayoutRect() if fullscreen else frame_view.bounds())
                content.setAutoresizingMask_(
                    AppKit.NSViewWidthSizable | AppKit.NSViewHeightSizable
                )
                if fullscreen:
                    return

                # pywebview's frameless mode hides the standard buttons;
                # this app wants them, floating over the tab strip
                for which in (
                    AppKit.NSWindowCloseButton,
                    AppKit.NSWindowMiniaturizeButton,
                    AppKit.NSWindowZoomButton,
                ):
                    button = ns.standardWindowButton_(which)
                    if button is not None:
                        button.setHidden_(False)

                close_button = ns.standardWindowButton_(AppKit.NSWindowCloseButton)
                zoom_button = ns.standardWindowButton_(AppKit.NSWindowZoomButton)
                if close_button is not None and zoom_button is not None:
                    bar_h = close_button.superview().frame().size.height
                    cf, zf = close_button.frame(), zoom_button.frame()
                    logger(
                        f"lights: bar h={bar_h:.0f} close={cf.origin.x:.0f},"
                        f"{cf.origin.y:.0f} {cf.size.width:.0f}x{cf.size.height:.0f} "
                        f"zoom-right={zf.origin.x + zf.size.width:.0f}"
                    )

                # macOS 26+ draws a glass decoration layer over the title
                # bar that ignores titlebarAppearsTransparent; hide it (it
                # returns after frame rebuilds, hence the re-run)
                for sub in frame_view.subviews():
                    if "TitlebarContainer" not in str(sub.className()):
                        continue
                    for inner in sub.subviews():
                        name = str(inner.className())
                        if "Decoration" in name or "Background" in name:
                            inner.setHidden_(True)

            except Exception as e:
                logger(f"titlebar tweak failed ({trigger}): {e!r}")

        NSOperationQueue.mainQueue().addOperationWithBlock_(tweak)

    window.events.shown += lambda: apply("shown")
    window.events.loaded += lambda: apply("loaded")
    # Cocoa's pywebview delegate emits these after native full-screen entry
    # and exit. Read the actual mask: restored also fires after deminiaturizing.
    window.events.maximized += lambda: apply("maximized")
    window.events.restored += lambda: apply("restored")


def wire_file_drop(window, *, logger: Callable[[str], None]):
    """Deliver Finder drops to the page.

    pywebview 6 exposes a dropped file's real path only inside Python-side
    DOM drop handlers (the native layer records paths only while such a
    handler is registered). Page JS never sees pywebviewFullPath, so we
    register here on every page load and hand the path to the page's
    __pydrop function.
    """
    import json as _json

    from webview.dom import DOMEventHandler

    def on_drop(e):
        files = (e.get("dataTransfer") or {}).get("files") or []
        paths = [f["pywebviewFullPath"] for f in files if f.get("pywebviewFullPath")]
        logger(f"drop received {len(files)} file(s), {len(paths)} with paths")
        if paths:
            window.evaluate_js(
                f"window.__pydrop_multi ? window.__pydrop_multi({_json.dumps(paths)})"
                f" : (window.__pydrop && window.__pydrop({_json.dumps(paths[0])}))"
            )

    def attach(*_args):
        try:
            logger(f"loaded {_redact_url_for_log(window.get_current_url())}")
        except Exception:
            pass
        try:
            window.dom.document.events.drop += DOMEventHandler(
                on_drop, prevent_default=True
            )
        except Exception:
            pass  # not a document we control; the next load re-attaches

    window.events.loaded += attach


_WINDOW_MENU_TARGET_CLASSES: dict[type, type] = {}
_DOWNLOAD_DELEGATE_CLASSES: dict[type, type] = {}
_ACTIVE_DOWNLOAD_DELEGATES: set[object] = set()
_LAST_DOWNLOAD_DIR: Path | None = None


def _download_stage_path(final_path: Path) -> Path:
    """Unique hidden sibling path so WKDownload never writes directly to target.

    Using a fixed-length ASCII name avoids macOS 255-byte filename limits on
    long UTF-8 slide names and keeps staging on the same mount for atomic
    ``os.replace``.
    """
    return final_path.parent / f".nd2wsi-download-{uuid.uuid4().hex}"


def _commit_download_stage(
    part_path: Path | None,
    final_path: Path | None,
    *,
    expected_bytes: int | None = None,
) -> tuple[bool, str]:
    """Verify a staged download and atomically move it into place."""
    if part_path is None or final_path is None:
        return False, "Export destination was not selected."
    try:
        if not part_path.is_file():
            return False, f"Exported file {final_path.name} was not written."
        actual = part_path.stat().st_size
        if expected_bytes is not None and expected_bytes >= 0 and actual != expected_bytes:
            part_path.unlink(missing_ok=True)
            return (
                False,
                f"Export of {final_path.name} was incomplete "
                f"({actual:,} of {expected_bytes:,} bytes received). Please try again.",
            )
        os.replace(part_path, final_path)
        return True, ""
    except OSError as exc:
        try:
            part_path.unlink(missing_ok=True)
        except OSError:
            pass
        return False, f"Could not save {final_path.name}: {exc}"


def _abort_download_stage(part_path: Path | None) -> None:
    """Remove any incomplete staged download file (best effort)."""
    if part_path is None:
        return
    try:
        part_path.unlink(missing_ok=True)
    except OSError:
        pass


def _show_download_alert(appkit, title: str, message: str, *, logger: Callable[[str], None]) -> None:
    try:
        alert = appkit.NSAlert.new()
        alert.setMessageText_(title)
        alert.setInformativeText_(message)
        alert.runModal()
    except Exception as exc:
        logger(f"download alert failed: {exc!r}")


def _download_delegate_class(appkit, foundation):
    base = appkit.NSObject
    cached = _DOWNLOAD_DELEGATE_CLASSES.get(base)
    if cached is not None:
        return cached

    class ND2WSIDownloadDelegate(base):
        _logger: Callable[[str], None] = staticmethod(lambda _msg: None)
        _show_alerts: bool = True
        _default_dir: Path | None = None

        def download_decideDestinationUsingResponse_suggestedFilename_completionHandler_(
            self, _download, response, suggestedFilename, completionHandler
        ):
            global _LAST_DOWNLOAD_DIR
            logger = type(self)._logger
            self._final_path = None
            self._part_path = None
            self._expected_len = None
            self._user_cancelled = False
            try:
                expected = (
                    response.expectedContentLength()
                    if response is not None and hasattr(response, "expectedContentLength")
                    else -1
                )
                if expected is not None and int(expected) >= 0:
                    self._expected_len = int(expected)

                save_dlg = appkit.NSSavePanel.savePanel()
                initial_dir = _LAST_DOWNLOAD_DIR
                if initial_dir is None or not initial_dir.is_dir():
                    configured = type(self)._default_dir
                    if configured is not None and configured.is_dir():
                        initial_dir = configured
                    else:
                        dirs = foundation.NSSearchPathForDirectoriesInDomains(
                            foundation.NSDownloadsDirectory,
                            foundation.NSUserDomainMask,
                            True,
                        )
                        initial_dir = Path(str(dirs[0])) if dirs else Path.home() / "Downloads"
                save_dlg.setDirectoryURL_(foundation.NSURL.fileURLWithPath_(str(initial_dir)))
                save_dlg.setNameFieldStringValue_(str(suggestedFilename or "export"))
                ok_code = getattr(
                    appkit,
                    "NSModalResponseOK",
                    getattr(appkit, "NSFileHandlingPanelOKButton", 1),
                )
                if save_dlg.runModal() == ok_code:
                    dest_url = save_dlg.URL()
                    raw = str(dest_url.path()) if dest_url is not None else str(save_dlg.filename())
                    final_path = Path(raw)
                    _LAST_DOWNLOAD_DIR = final_path.parent
                    part_path = _download_stage_path(final_path)
                    self._final_path = final_path
                    self._part_path = part_path
                    completionHandler(foundation.NSURL.fileURLWithPath_(str(part_path)))
                else:
                    self._user_cancelled = True
                    completionHandler(None)
            except Exception as exc:
                logger(f"download save panel failed: {exc!r}")
                self._user_cancelled = False
                completionHandler(None)

        def downloadDidFinish_(self, _download):
            cls = type(self)
            part = getattr(self, "_part_path", None)
            final = getattr(self, "_final_path", None)
            expected = getattr(self, "_expected_len", None)
            try:
                ok, error_msg = _commit_download_stage(
                    part, final, expected_bytes=expected
                )
                if ok and final is not None:
                    try:
                        size = final.stat().st_size
                    except OSError:
                        size = -1
                    cls._logger(f"download saved: {final.name} ({size} bytes)")
                else:
                    cls._logger(f"download commit failed: {error_msg}")
                    if cls._show_alerts:
                        _show_download_alert(
                            appkit, "Export incomplete", error_msg, logger=cls._logger
                        )
            finally:
                _ACTIVE_DOWNLOAD_DELEGATES.discard(self)

        def download_didFailWithError_resumeData_(self, _download, error, _resumeData):
            cls = type(self)
            part = getattr(self, "_part_path", None)
            final = getattr(self, "_final_path", None)
            cancelled = bool(getattr(self, "_user_cancelled", False))
            try:
                _abort_download_stage(part)
                if not cancelled:
                    desc = (
                        str(error.localizedDescription())
                        if error is not None and hasattr(error, "localizedDescription")
                        else str(error or "Unknown download error")
                    )
                    target_name = final.name if final is not None else "file"
                    cls._logger(f"download failed ({target_name}): {desc}")
                    if cls._show_alerts:
                        _show_download_alert(
                            appkit,
                            "Export failed",
                            f"Could not finish saving {target_name} ({desc}). "
                            "No partial file was kept; please try exporting again.",
                            logger=cls._logger,
                        )
            finally:
                _ACTIVE_DOWNLOAD_DELEGATES.discard(self)

    _DOWNLOAD_DELEGATE_CLASSES[base] = ND2WSIDownloadDelegate
    return ND2WSIDownloadDelegate


def install_macos_download_delegate(
    *,
    logger: Callable[[str], None],
    show_alerts: bool = True,
    default_dir: Path | None = None,
) -> bool:
    """Replace pywebview's Cocoa DownloadDelegate with atomic, error-safe saving.

    pywebview 6's default DownloadDelegate passes the chosen destination URL
    straight to WKDownload and implements no failure callback:
      1. Choosing "Replace" on an existing file fails silently (-999 cancelled)
         because WKDownload refuses destinations that already exist.
      2. Any mid-transfer disconnect leaves a partial/truncated file on disk
         with no error alert.
      3. Each download leaks a retained delegate object.

    Staging to a hidden sibling file and atomically replacing on completion
    fixes all three without changing the native Save dialog UX.
    """
    if sys.platform != "darwin":
        return False
    try:
        import AppKit
        import Foundation
        import objc
        from webview.platforms.cocoa import BrowserView

        delegate_cls = _download_delegate_class(AppKit, Foundation)
        delegate_cls._logger = staticmethod(logger)
        delegate_cls._show_alerts = bool(show_alerts)
        delegate_cls._default_dir = Path(default_dir) if default_dir is not None else None
        BrowserView.DownloadDelegate = delegate_cls

        def webView_navigationAction_didBecomeDownload_(self, _webview, _action, download):
            delegate = BrowserView.DownloadDelegate.alloc().init()
            _ACTIVE_DOWNLOAD_DELEGATES.add(delegate)
            download.setDelegate_(delegate)

        def webView_navigationResponse_didBecomeDownload_(self, _webview, _response, download):
            delegate = BrowserView.DownloadDelegate.alloc().init()
            _ACTIVE_DOWNLOAD_DELEGATES.add(delegate)
            download.setDelegate_(delegate)

        def webView_runOpenPanelWithParameters_initiatedByFrame_completionHandler_(
            self, webview_host, param, _frame, handler
        ):
            try:
                inst = BrowserView.get_instance("webview", webview_host)
                if inst is None:
                    logger("open panel aborted: owning BrowserView instance not found")
                    handler(None)
                    return
                open_dlg = AppKit.NSOpenPanel.openPanel()
                allows_dirs = (
                    bool(param.allowsDirectories())
                    if param is not None and hasattr(param, "allowsDirectories")
                    else False
                )
                allows_multi = (
                    bool(param.allowsMultipleSelection())
                    if param is not None and hasattr(param, "allowsMultipleSelection")
                    else False
                )
                open_dlg.setCanChooseFiles_(True)
                open_dlg.setCanChooseDirectories_(allows_dirs)
                open_dlg.setAllowsMultipleSelection_(allows_multi)
                initial_dir = _LAST_DOWNLOAD_DIR
                if initial_dir is None or not initial_dir.is_dir():
                    cfg = BrowserView.DownloadDelegate._default_dir
                    if cfg is not None and cfg.is_dir():
                        initial_dir = cfg
                if initial_dir is not None:
                    open_dlg.setDirectoryURL_(
                        Foundation.NSURL.fileURLWithPath_(str(initial_dir))
                    )
                ok_code = getattr(
                    AppKit,
                    "NSModalResponseOK",
                    getattr(AppKit, "NSFileHandlingPanelOKButton", 1),
                )
                if open_dlg.runModal() == ok_code:
                    urls = list(open_dlg.URLs() or [])
                    handler(urls if urls else None)
                else:
                    handler(None)
            except Exception as exc:
                logger(f"open panel failed: {exc!r}")
                handler(None)

        objc.classAddMethods(
            BrowserView.BrowserDelegate,
            [
                objc.selector(
                    webView_navigationAction_didBecomeDownload_,
                    selector=b"webView:navigationAction:didBecomeDownload:",
                    signature=b"v@:@@@",
                ),
                objc.selector(
                    webView_navigationResponse_didBecomeDownload_,
                    selector=b"webView:navigationResponse:didBecomeDownload:",
                    signature=b"v@:@@@",
                ),
                objc.selector(
                    webView_runOpenPanelWithParameters_initiatedByFrame_completionHandler_,
                    selector=b"webView:runOpenPanelWithParameters:initiatedByFrame:completionHandler:",
                    signature=b"v@:@@@@",
                ),
            ],
        )
        logger("macOS atomic download delegate installed")
        return True
    except Exception as exc:
        logger(f"macOS download delegate install failed: {exc!r}")
        return False


def _window_menu_target_class(appkit):
    base = appkit.NSObject
    cached = _WINDOW_MENU_TARGET_CLASSES.get(base)
    if cached is not None:
        return cached

    class ND2WSIWindowMenuTarget(base):
        def newUserWindow_(self, _sender):
            result = self._api.new_window("user")
            if not result.get("ok"):
                self._api._status = result.get("message", "Could not open a window.")

        def newAgentWindow_(self, _sender):
            result = self._api.new_window("agent")
            if not result.get("ok"):
                self._api._status = result.get("message", "Could not open an Agent window.")

    _WINDOW_MENU_TARGET_CLASSES[base] = ND2WSIWindowMenuTarget
    return ND2WSIWindowMenuTarget


def install_window_menu(api, window, *, logger: Callable[[str], None]) -> None:
    """Add native shortcuts after pywebview creates the application's menu."""
    if sys.platform != "darwin" or getattr(api, "_window_menu_target", None) is not None:
        return
    try:
        import AppKit
        from Foundation import NSOperationQueue

        def install():
            try:
                if getattr(api, "_window_menu_target", None) is not None:
                    return
                # NSMenuItem does not retain its target; keep it on this Api.
                target_cls = _window_menu_target_class(AppKit)
                target = target_cls.alloc().init()
                target._api = api
                target._window = window
                main_menu = AppKit.NSApplication.sharedApplication().mainMenu()
                if main_menu is None:
                    raise RuntimeError("native menu is not ready")
                file_item = main_menu.itemWithTitle_("File")
                if file_item is None:
                    file_item = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_("File", None, "")
                    file_item.setSubmenu_(AppKit.NSMenu.alloc().initWithTitle_("File"))
                    main_menu.insertItem_atIndex_(file_item, min(1, main_menu.numberOfItems()))
                file_menu = file_item.submenu()
                command = AppKit.NSEventModifierFlagCommand
                shift = AppKit.NSEventModifierFlagShift
                for title, action, modifiers in (
                    ("New Window", "newUserWindow:", command),
                    ("New Agent Window", "newAgentWindow:", command | shift),
                ):
                    item = file_menu.addItemWithTitle_action_keyEquivalent_(title, action, "n")
                    item.setKeyEquivalentModifierMask_(modifiers)
                    item.setTarget_(target)
                api._window_menu_target = target
            except Exception as exc:
                logger(f"window menu install failed: {exc!r}")

        NSOperationQueue.mainQueue().addOperationWithBlock_(install)
    except Exception as exc:
        logger(f"window menu setup failed: {exc!r}")


def _close_winforms_native(native) -> bool:
    """Close a WinForms native window on its UI thread, guarding disposed/uncreated handles."""
    if getattr(native, "IsDisposed", False):
        return True
    if hasattr(native, "IsHandleCreated") and not native.IsHandleCreated:
        return False

    def _close_winforms() -> None:
        if not getattr(native, "IsDisposed", False):
            native.Close()

    if getattr(native, "InvokeRequired", False):
        def _close_winforms_guarded() -> None:
            try:
                _close_winforms()
            except Exception:
                pass

        try:
            from System import Action

            delegate = Action(_close_winforms_guarded)
        except Exception:
            delegate = _close_winforms_guarded
        begin_invoke = getattr(native, "BeginInvoke", None)
        if callable(begin_invoke):
            try:
                begin_invoke(delegate)
            except Exception:
                pass
            return True
        invoke = getattr(native, "Invoke", None)
        if callable(invoke):
            try:
                invoke(delegate)
            except Exception:
                pass
            return True
        return False
    try:
        _close_winforms()
    except Exception:
        pass
    return True


def _direct_destroy_window(window) -> bool:
    """Destroy a pywebview window without waiting for its ``shown`` event.

    pywebview's ``Window.destroy()`` is decorated with ``@_shown_call``, which
    blocks for 20 seconds and raises if a window created with ``hidden=True``
    is closed before its native ``shown`` event fires.
    """
    native = getattr(window, "native", None)
    if sys.platform == "win32" and native is not None and callable(getattr(native, "Close", None)):
        if _close_winforms_native(native):
            return True
    elif sys.platform == "darwin":
        target = native if callable(getattr(native, "close", None)) else getattr(native, "window", None)
        if target is not None and callable(getattr(target, "close", None)):
            try:
                from Foundation import NSOperationQueue
            except Exception:
                NSOperationQueue = None
            if NSOperationQueue is not None:
                def _close_cocoa() -> None:
                    try:
                        target.close()
                    except Exception:
                        pass

                NSOperationQueue.mainQueue().addOperationWithBlock_(_close_cocoa)
                return True
    gui = getattr(window, "gui", None)
    uid = getattr(window, "uid", None)
    destroy_window = getattr(gui, "destroy_window", None)
    if callable(destroy_window) and uid is not None:
        destroy_window(uid)
        return True
    if sys.platform != "win32" and native is not None and callable(getattr(native, "Close", None)):
        return _close_winforms_native(native)
    return False
