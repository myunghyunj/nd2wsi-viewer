"""Source-bound display preferences, separate from pixels and annotations.

User windows share last-successful-write settings. Agent windows take a private
snapshot on first access and can never save into the user's settings directory.
"""

from __future__ import annotations

import errno
import hashlib
import json
import math
import os
import re
import stat
import sys
import threading
from pathlib import Path

from .cache import quick_fingerprint
from .platform_io import BINARY
from .session_lock import SessionFileLock
from .window_sessions import _atomic_json
from .windows_fs import is_windows_name_surrogate_reparse

FORMAT = "nd2wsi-lut-settings/1"
RECORD_FORMAT = "nd2wsi-lut-settings-record/1"
MAX_BYTES = 128 * 1024
MAX_CHANNELS = 512
# A pane must report contention before the shell's 8-second close deadline.
LOCK_TIMEOUT = 1.5
_INTEGER = re.compile(r"^(?:u?int\d+|bool|[<>=|]?[iu]\d+)$")
_HEX_COLOR = re.compile(r"^[0-9A-Fa-f]{6}$")
_REQUIRED_LUT_KEYS = frozenset({"lo", "hi", "gamma"})
_ALLOWED_LUT_KEYS = frozenset({"lo", "hi", "gamma", "color"})


class LutSettingsUnavailable(ValueError):
    """The registered source is missing, changed, or cannot be identified."""


class LutMetadataUnverified(LutSettingsUnavailable):
    """Only the change time moved, but the volume cannot attest to the data."""


def failure_details(exc: Exception) -> tuple[int, str, str]:
    """Return only stable codes and safe text. Filesystem exceptions can include full paths."""
    if isinstance(exc, LutMetadataUnverified):
        return (409, "source_metadata_changed",
                "File metadata changed and the image contents could not be verified. Export the LUTs before reopening.")
    if isinstance(exc, LutSettingsUnavailable):
        return (409, "source_changed",
                "The original image changed or is unavailable. Export the LUTs and check the image before reopening.")
    if isinstance(exc, TimeoutError):
        return 503, "lock_timeout", "LUT settings are busy. Wait a moment and retry."
    if isinstance(exc, OSError):
        if exc.errno in (errno.ENOSPC, getattr(errno, "EDQUOT", errno.ENOSPC)):
            return 507, "disk_full", "The settings volume is full. Free space and retry."
        if isinstance(exc, PermissionError) or exc.errno in (errno.EACCES, errno.EPERM, errno.EROFS):
            return 403, "permission_denied", "Check access to the LUT settings folder, then retry."
        return 500, "io_error", "The LUT settings folder could not be accessed. Check the volume and retry."
    if isinstance(exc, (ValueError, TypeError, RecursionError)):
        return 400, "invalid_lut", "Invalid LUT data. Check each channel's limits, gamma and colour."
    return 500, "internal_error", "Unexpected LUT settings error. Export the LUTs before reopening."


def _mac_data_generation(path: Path):
    """Read the opaque data-fork generation, independent of metadata-only changes."""
    if sys.platform != "darwin":
        return None
    try:
        import objc
        from Foundation import NSNull, NSURL, NSURLGenerationIdentifierKey

        # NSURL caches resource values. Use a new URL for each observation.
        with objc.autorelease_pool():
            url = NSURL.fileURLWithPath_(str(path))
            ok, value, _ = url.getResourceValue_forKey_error_(None, NSURLGenerationIdentifierKey, None)
            if ok and value is not None and not isinstance(value, NSNull):
                return value
    except Exception:
        # Headless Python may lack PyObjC. Unsupported volumes cannot safely
        # relax ctime: the sampled fingerprint can miss an interior rewrite.
        pass
    return None


def settings_root() -> Path:
    override = os.environ.get("ND2WSI_LUT_SETTINGS_ROOT")
    if override:
        return Path(override).expanduser().resolve()
    if sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    elif sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    else:
        base = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")
    return base / "nd2wsi-viewer" / "lut-settings"


def _json_bytes(value) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False).encode("utf-8")


def _finite_number(value) -> bool:
    if type(value) not in (int, float):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def validate_settings(payload, channels, dtype) -> dict:
    if (not isinstance(payload, dict) or set(payload) != {"format", "luts"}
            or payload.get("format") != FORMAT):
        raise ValueError("Unsupported LUT settings format")
    luts = payload.get("luts")
    if (not isinstance(luts, list) or not 1 <= len(luts) <= MAX_CHANNELS
            or len(luts) != len(channels)):
        raise ValueError("LUT settings must match every channel (maximum 512)")
    clean = []
    discrete = bool(_INTEGER.fullmatch(str(dtype).strip()))
    for lut, channel in zip(luts, channels):
        if (not isinstance(lut, dict)
                or not _REQUIRED_LUT_KEYS <= set(lut)
                or not set(lut) <= _ALLOWED_LUT_KEYS):
            raise ValueError("Each LUT must contain minimum, maximum and gamma")
        lo, hi, gamma = (lut[key] for key in ("lo", "hi", "gamma"))
        if (not all(_finite_number(value) for value in (lo, hi, gamma))
                or not hi > lo or not _finite_number(hi - lo) or not 0.25 <= gamma <= 4):
            raise ValueError("LUT values must be finite, minimum below maximum, and gamma 0.25–4")
        default = channel["window"]
        if discrete and hi - lo < 1 and not (
                lo == default.get("start") and hi == default.get("end") and gamma == 1):
            raise ValueError("Integer LUT ranges must span at least one intensity unit")
        raw_color = lut.get("color")
        clean_color: str | None = None
        if raw_color is not None and raw_color != "":
            if not isinstance(raw_color, str) or not _HEX_COLOR.fullmatch(raw_color):
                raise ValueError("LUT channel color must be a 6-digit hex string without '#'")
            clean_color = raw_color.upper()
        entry = {"lo": lo, "hi": hi, "gamma": gamma}
        if clean_color is not None:
            entry["color"] = clean_color
        clean.append(entry)
    result = {"format": FORMAT, "luts": clean}
    if len(_json_bytes(result)) > MAX_BYTES:
        raise ValueError("LUT settings are too large")
    return result


def _stat_signature(path: Path) -> tuple:
    info = path.stat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("LUT settings require an original source file")
    signature = info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns
    if sys.platform == "win32":
        from .windows_fs import file_change_time, open_guard, source_stat_identity

        # Windows path ctime is creation time. Keep the cheap native change stamp
        # instead of rehashing the source on every contrast adjustment.
        signature = source_stat_identity(info)
        stamp = file_change_time(path, info)
        if stamp is not None:
            signature += ("change-time", stamp)
        else:
            # FAT/exFAT/unknown filesystems may alias ChangeTime to mtime.
            # Keep their LUT persistence using the existing bounded (three
            # sampled MiB, not whole-image) fingerprint under a no-rename guard.
            fd = open_guard(path)
            try:
                def matches(opened):
                    return (stat.S_ISREG(opened.st_mode)
                            and not is_windows_name_surrogate_reparse(opened, fd=fd)
                            and source_stat_identity(opened) == signature)

                opened = os.fstat(fd)
                if not matches(opened):
                    raise OSError("source identity changed before sampled fingerprint")
                fingerprint = quick_fingerprint(path)
                after = os.fstat(fd)
                if not matches(after) or after.st_ctime_ns != opened.st_ctime_ns:
                    raise OSError("source identity changed during sampled fingerprint")
                signature += ("sampled-content", fingerprint["quick_sha256"])
            finally:
                os.close(fd)
    return signature


def _context(attrs: dict) -> dict:
    meta = attrs["nd2wsi"]
    level = meta["levels"][0]
    channels = attrs["omero"]["channels"]
    if not 1 <= len(channels) <= MAX_CHANNELS:
        raise ValueError("Unsupported channel count")
    value = {
        "selection": meta.get("selection", {}), "dtype": meta["dtype"],
        "dimensions": [level["width"], level["height"]],
        "rgb": bool(meta.get("rgb")), "kind": "plate" if meta.get("plate") else "slide",
        "channels": [{"label": channel["label"], "window": channel["window"]} for channel in channels],
    }
    # Detach nested metadata: later renderer mutations must not change identity.
    encoded = _json_bytes(value)
    if len(encoded) > MAX_BYTES // 2:
        raise ValueError("LUT channel metadata is too large")
    return json.loads(encoded)


class LutSettingsStore:
    def __init__(self, source_path, attrs, window_session=None):
        self._lock = threading.RLock()
        self._snapshot_ready = False
        self._warning = None
        self.identity = None
        self.path = None
        self.shared_path = None
        self._session = window_session
        self.agent = window_session is not None and window_session.role == "agent"
        try:
            context = _context(attrs)
            if source_path is None:
                raise ValueError("Original source is unavailable")
            self.source = Path(source_path).expanduser().resolve(strict=True)
            before = _stat_signature(self.source)
            self._data_generation = _mac_data_generation(self.source)
            fingerprint = quick_fingerprint(self.source)
            self._source_stat = _stat_signature(self.source)
            if self._source_stat != before:
                raise ValueError("Original source changed while reading its identity")
            self.identity = {"path": str(self.source), "source": fingerprint, "context": context}
            key = hashlib.sha256(_json_bytes({"path": str(self.source),
                                             "selection": context["selection"]})).hexdigest()
            self.shared_path = settings_root() / (key + ".json")
            self.path = (Path(window_session.root) / "lut-settings" / (key + ".json")
                         if self.agent else self.shared_path)
        except (OSError, ValueError, TypeError, KeyError, IndexError):
            self.identity = None
            self._warning = "LUT settings unavailable. Check the original image and its channel metadata."

    def refresh_attrs(self, attrs: dict) -> None:
        with self._lock:
            if self.identity is None:
                return
            try:
                self.identity["context"] = _context(attrs)
            except (OSError, ValueError, TypeError, KeyError, IndexError):
                self.identity = None
                self._warning = "LUT settings unavailable. Check the updated channel metadata."

    def _require_current(self) -> None:
        if self.identity is not None:
            try:
                current = _stat_signature(self.source)
                if current == self._source_stat:
                    return
                # Finder and macOS can change extended attributes after open.
                # Never rebind to a different inode, size or mtime. Compare
                # generations only for this inode, then close the stat race.
                if sys.platform == "darwin" and current[:4] == self._source_stat[:4]:
                    generation = _mac_data_generation(self.source)
                    if generation is None or self._data_generation is None:
                        raise LutMetadataUnverified("Cannot verify source data after a metadata change")
                    if generation == self._data_generation and _stat_signature(self.source) == current:
                        self._source_stat = current
                        return
            except LutMetadataUnverified:
                raise
            except (OSError, ValueError):
                pass
        raise LutSettingsUnavailable("Original source is missing or changed; LUT settings were not saved")

    def _validate(self, payload) -> dict:
        context = self.identity["context"]
        return validate_settings(payload, context["channels"], context["dtype"])

    def _read(self, path: Path):
        try:
            flags = os.O_RDONLY | BINARY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
            with os.fdopen(os.open(path, flags), "rb") as handle:
                info = os.fstat(handle.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_BYTES:
                    raise ValueError("Saved LUT settings are not a bounded regular file")
                raw = handle.read(MAX_BYTES + 1)
            if len(raw) > MAX_BYTES:
                raise ValueError("Saved LUT settings are too large")
            record = json.loads(raw)
            if (not isinstance(record, dict) or record.get("format") != RECORD_FORMAT
                    or record.get("identity") != self.identity):
                raise ValueError("Saved LUT settings do not match this source and channel metadata")
            return self._validate(record.get("settings")), None
        except FileNotFoundError:
            return None, None
        except (ValueError, TypeError, KeyError, UnicodeError, RecursionError):
            # Never delete, rewrite or migrate an unreadable/mismatched record.
            return None, "Saved LUT settings were not restored. The record is invalid or does not match this image."

    def _write(self, settings, *, only_if_missing=False) -> None:
        record = {"format": RECORD_FORMAT, "identity": self.identity, "settings": settings}
        if len((json.dumps(record, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")) > MAX_BYTES:
            raise ValueError("LUT settings record is too large")
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        lock = SessionFileLock(self.path.with_suffix(".lock"))
        lock.acquire(timeout=LOCK_TIMEOUT)
        try:
            self._require_current()
            if only_if_missing and self.path.exists():
                return
            _atomic_json(self.path, record)
        finally:
            lock.release()

    def _snapshot(self) -> None:
        if not self.agent or self._snapshot_ready:
            return
        with self._session._lock:
            seen = getattr(self._session, "_lut_settings_snapshots", None)
            if seen is None:
                seen = self._session._lut_settings_snapshots = set()
            if self.path not in seen and not self.path.exists():
                settings, warning = self._read(self.shared_path)
                if settings is not None:
                    self._write(settings, only_if_missing=True)
                self._warning = warning
            # Also remember an absent/invalid snapshot without copying it. A
            # later reopen in this Agent session cannot adopt new user edits.
            seen.add(self.path)
            self._snapshot_ready = True

    def read(self) -> dict:
        with self._lock:
            try:
                self._require_current()
                self._snapshot()
                settings, warning = self._read(self.path)
                result = {"ok": True, "available": True, "settings": settings}
                if warning or self._warning:
                    result["warning"] = warning or self._warning
                return result
            except (OSError, ValueError) as exc:
                _, code, message = failure_details(exc)
                return {"ok": True, "available": False, "settings": None,
                        "code": code, "warning": self._warning or message}

    def write(self, payload) -> dict:
        if not self._lock.acquire(timeout=LOCK_TIMEOUT):
            raise TimeoutError("LUT store is busy")
        try:
            self._require_current()
            settings = self._validate(payload)
            self._snapshot()
            self._write(settings)
            self._warning = None
            return {"ok": True}
        finally:
            self._lock.release()
