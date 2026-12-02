"""Per-window annotation snapshots and compare-and-swap sidecar writes.

Browser and native saves share a revision and lock protocol. Agent snapshots
preserve the original JSON byte-for-byte in the window’s private directory.
"""
from __future__ import annotations

import errno
import hashlib
import json
import os
import re
import stat
import sys
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from .cache import fingerprints_match, names_match, normalize_name, resolve_existing_path
from .platform_io import filesystem_path
from .session_lock import SessionFileLock
from .windows_fs import is_windows_name_surrogate_reparse

_LOCK_TIMEOUT = 10.0
_MAX_ANNOTATION_BYTES = 64 * 1024 * 1024
_WINDOWS_REPLACE_ATTEMPTS = 10
_WINDOWS_REPLACE_DELAY_S = 0.05


def _normalize_path_part(part: str) -> str:
    """Normalize valid UTF-8 path components to NFC; keep surrogate-escaped bytes intact."""
    try:
        part.encode("utf-8")
    except UnicodeEncodeError:
        return part
    return normalize_name(part)


def _path_exists(path: Path) -> bool:
    return Path(filesystem_path(path)).exists()


def annotation_lock_path(path: Path) -> Path:
    """Reuse an existing NFC/NFD sibling lockfile before defaulting to canonical NFC."""
    path = Path(path)
    canonical = path.with_name("." + _normalize_path_part(path.name) + ".window-lock")
    return resolve_existing_path(canonical, kind="file")


def _read(path: Path) -> bytes | None:
    fs_path = filesystem_path(path)
    try:
        lstat = os.lstat(fs_path)
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(lstat.st_mode) or is_windows_name_surrogate_reparse(lstat):
        raise OSError(errno.ELOOP, "Refusing to read symlinked annotation sidecar")
    if not stat.S_ISREG(lstat.st_mode):
        raise OSError(errno.EINVAL, "Annotation sidecar is not a regular file")
    flags = (
        os.O_RDONLY
        | getattr(os, "O_BINARY", 0)
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )
    try:
        fd = os.open(fs_path, flags)
    except FileNotFoundError:
        return None
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise OSError(errno.ELOOP, "Refusing to read symlinked annotation sidecar") from exc
        raise
    try:
        st = os.fstat(fd)
        if (
            not stat.S_ISREG(st.st_mode)
            or is_windows_name_surrogate_reparse(st, fd=fd)
            or (st.st_ino != 0 and lstat.st_ino != 0 and (st.st_dev, st.st_ino) != (lstat.st_dev, lstat.st_ino))
        ):
            raise OSError(errno.EINVAL, "Annotation sidecar is not a regular file")
        if st.st_size > _MAX_ANNOTATION_BYTES:
            raise OSError(errno.EFBIG, "Annotation sidecar exceeds size limit")
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            total += len(chunk)
            if total > _MAX_ANNOTATION_BYTES:
                raise OSError(errno.EFBIG, "Annotation sidecar exceeds size limit")
            chunks.append(chunk)
        return b"".join(chunks)
    finally:
        os.close(fd)


def revision(raw: bytes | None) -> str:
    return "missing" if raw is None else "sha256:" + hashlib.sha256(raw).hexdigest()


@contextmanager
def annotation_lock(path: Path):
    """Lock a persistent inode, not the sidecar replaced by atomic saves."""
    lock = SessionFileLock(annotation_lock_path(path))
    lock.acquire(timeout=_LOCK_TIMEOUT)
    try:
        yield
    finally:
        lock.release()


def _atomic_write(path: Path, raw: bytes) -> None:
    os.makedirs(filesystem_path(path.parent), exist_ok=True)
    tmp = path.with_name("." + path.name + "." + uuid.uuid4().hex + ".tmp")
    fs_tmp = filesystem_path(tmp)
    fs_path = filesystem_path(path)
    try:
        with open(fs_tmp, "xb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        for attempt in range(_WINDOWS_REPLACE_ATTEMPTS):
            try:
                os.replace(fs_tmp, fs_path)
                break
            except PermissionError:
                if sys.platform != "win32" or attempt == _WINDOWS_REPLACE_ATTEMPTS - 1:
                    raise
                time.sleep(_WINDOWS_REPLACE_DELAY_S)
    finally:
        try:
            os.unlink(fs_tmp)
        except FileNotFoundError:
            pass


class AnnotationConflict(Exception):
    def __init__(self, current_revision: str, draft_path: Path | None, draft_error: str | None = None):
        super().__init__("Another window changed these annotations. Your edits were not applied; no merge was performed.")
        self.current_revision = current_revision
        self.draft_path = draft_path
        self.draft_error = draft_error


def annotation_source(st) -> dict:
    """The identity of the pixels registered at open, including offline stores."""
    meta = st.attrs["nd2wsi"]
    level = meta["levels"][0]
    source = {"name": meta["source"], "width": level["width"], "height": level["height"]}
    for fp in (st.manifest.get("source"), meta.get("source_fingerprint")):
        if isinstance(fp, dict) and all(fp.get(key) is not None for key in ("size", "mtime_ns", "quick_sha256")):
            source["fingerprint"] = {key: fp[key] for key in ("size", "mtime_ns", "quick_sha256")}
            source["identity"] = source_identity(source)
            break
    return source


def _same_source(document: dict, source: dict) -> bool:
    recorded = document.get("source")
    if isinstance(recorded, str):
        recorded = {"name": recorded}
    if not isinstance(recorded, dict):
        return True  # legacy sidecar
    if recorded.get("name") and not names_match(recorded["name"], source["name"]):
        return False
    if source.get("fingerprint") and all(type(recorded.get(key)) is int for key in ("width", "height")):
        if (recorded["width"], recorded["height"]) != (source["width"], source["height"]):
            return False
    if "fingerprint" in recorded:
        return fingerprints_match(recorded["fingerprint"], source.get("fingerprint"))
    return True


def source_identity(source: dict) -> str | None:
    fingerprint = source.get("fingerprint")
    if not fingerprint:
        return None
    # The same acquisition can have a different on-disk timestamp after
    # transport between macOS, Windows and exFAT.
    content = (fingerprint["size"], fingerprint["quick_sha256"])
    return hashlib.sha256(json.dumps(content).encode()).hexdigest()


def _source_revision(version: str, source: dict) -> str:
    # A pending edit on a missing sidecar must not follow a replaced slide at
    # the same URL, even when its new sidecar is also missing.
    identity = source_identity(source)
    if identity is None:
        return version
    return f"{version}@{identity}:{source['fingerprint']['mtime_ns']}:{source['width']}x{source['height']}"


class AnnotationWorkspace:
    def __init__(self, session):
        self.session = session
        self.agent = session is not None and session.role == "agent"
        self._canonical: dict[Path, Path] = {}

    def snapshot(self, canonical: Path, *, source: Path | None = None) -> Path:
        """Snapshot once by canonical identity, including a missing sidecar.

        Source reads do not create a canonical lock/directory or migrate a
        legacy sidecar. An atomic canonical replacement yields one full version.
        """
        canonical = canonical.resolve()
        parts = canonical.parts
        normalized = Path(*(_normalize_path_part(part) for part in parts)) if parts else canonical
        key = hashlib.sha256(os.fsencode(str(normalized))).hexdigest()
        target = Path(self.session.annotation_root) / (key + ".json")
        with annotation_lock(target):
            if not _path_exists(target):
                raw = _read(source or canonical)
                _atomic_write(target, raw if raw is not None else b'{"items": []}\n')
        self._canonical[target] = canonical
        return target

    def read(self, path: Path) -> tuple[dict, str]:
        # All writers publish by atomic replacement. A reader can pin the
        # old or new file even on a volume where no write lock is available.
        raw = _read(path)
        document = json.loads(raw) if raw is not None else {}
        if not isinstance(document, dict):
            raise ValueError("annotation document must be a JSON object")
        return document, revision(raw)

    def read_for_source(self, path: Path, source: dict) -> tuple[Path, dict, str, Path | None]:
        """A reused filename keeps its former sidecar; each replacement gets its own."""
        document, rev = self.read(path)
        matches = _same_source(document, source)
        canonical = self._canonical.get(path, path)
        if "fingerprint" not in source:
            if not matches:
                raise ValueError("the saved annotations belong to a different source")
            return path, document, rev, None
        # Keep the filename short on all filesystems. Include the sidecar's
        # own name so different sites and planes never share an alternate.
        fp = source["fingerprint"]
        key = (normalize_name(canonical.name), normalize_name(source["name"]),
               source["width"], source["height"], fp["size"], fp["quick_sha256"])
        tag = hashlib.sha256(json.dumps(key).encode()).hexdigest()
        alternate = canonical.with_name(f"annotations_acquisition_{tag}.json")
        if matches and (rev != "missing" or not _path_exists(alternate)):
            return path, document, _source_revision(rev, source), None
        if self.agent:
            alternate = self.snapshot(alternate)
        other, version = self.read(alternate)
        if not _same_source(other, source):
            raise ValueError(f"the acquisition-specific annotations at {alternate} belong to another source")
        return alternate, other, _source_revision(version, source), canonical if not matches else None

    def write(
        self, path: Path, payload: dict, expected: object, *,
        source_path: Path | None = None, create_only: bool = False,
    ) -> str:
        with annotation_lock(path):
            previous = _read(path)
            current = _source_revision(revision(previous), payload.get("source", {}))
            document = json.loads(previous) if previous is not None else {}
            if not isinstance(document, dict):
                raise ValueError("annotation document must be a JSON object")
            # Legacy browser clients can create a sidecar once. A blind retry
            # or update to an existing file always takes the conflict path.
            matches_revision = (create_only and previous is None) or expected == current
            if not matches_revision or ("source" in payload and not _same_source(document, payload["source"])):
                draft = None
                draft_error = None
                try:
                    from .ui_settings import ui_settings_root

                    drafts = self.session.drafts_root if self.session is not None else ui_settings_root() / "annotation-drafts"
                    drafts.mkdir(parents=True, exist_ok=True, mode=0o700)
                    draft = drafts / ("annotation-conflict-" + uuid.uuid4().hex + ".json")
                    attempted = payload
                    if isinstance(expected, str) and "@" in expected and "source" in payload:
                        # The server fills source metadata from the open image. If
                        # that image changed after GET, label the attempt with
                        # its original identity instead of the replacement's.
                        owner = expected.rsplit("@", 1)[1].split(":", 2)
                        if owner[0] != source_identity(payload["source"]):
                            original = {"name": payload["source"]["name"], "identity": owner[0]}
                            if len(owner) == 3 and (shape := re.fullmatch(r"([0-9]{1,18})x([0-9]{1,18})", owner[2])):
                                original["width"], original["height"] = map(int, shape.groups())
                            attempted = {**payload, "source": original, "calibration": {"status": "unknown"}}
                    _atomic_write(draft, json.dumps({
                        "format": "nd2wsi-annotation-conflict/1",
                        "window": self.session.as_dict() if self.session is not None else {"role": "browser"},
                        "sidecar_path": str(path),
                        "canonical_path": str(self._canonical.get(path, path)),
                        "source_path": str(source_path) if source_path is not None else None,
                        "expected_revision": expected,
                        "current_revision": current,
                        "payload": attempted,
                        "auto_merge": False,
                    }, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8", "backslashreplace"))
                except (OSError, TypeError, ValueError) as exc:
                    draft = None
                    draft_error = str(exc)
                raise AnnotationConflict(current, draft, draft_error)
            # Keep imported metadata/extensions as well as exact item IDs and
            # geometries. Only the fields supplied by the server are refreshed.
            # What this server writes must be finite; another tool's preserved
            # values are written back exactly as that tool stored them.
            json.dumps(payload, allow_nan=False)
            document.update(payload)
            raw = json.dumps(document, indent=1).encode("utf-8")
            _atomic_write(path, raw)
            return _source_revision(revision(raw), payload.get("source", {}))
