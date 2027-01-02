"""Coordinate-invariant pre-baked Enhance 2x pyramid cache for whole slides.

Pre-computes per-channel optical-clearing + Airy PSF deconvolved 2x super-sampled
Level-0 chunks (1024x1024 per 512x512 native tile) and matching haze-cleared 1x
overview levels (L1..Lk) into an atomic SQLite container under
``<slide_dir>/nd2wsi/enhance2x/``.

Because the pre-baked chunks store physical dynamic-range intensities per channel
and map 1-to-1 onto the slide's native (level, tx, ty) tile grid:
  1. Native image dimensions, pixel_size_um, annotations, Astromap coordinates,
     Pixel Inspector readouts, and ND2/OME-TIFF/PNG/JPEG exports never change
     by even a fraction of a pixel (zero coordinate transformation issues).
  2. Live histogram LUT sliders, gamma, channel visibility toggles, and custom
     channel colours work instantaneously (~6-9 ms/tile) without re-baking.
  3. Reopening the slide or restarting the app automatically reuses the verified
     pre-baked cache, with instant 0 ms On/Off toggling and one-click Revoke.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import sqlite3
import threading
import time
import uuid
import weakref
from collections import OrderedDict
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path
from typing import Any

import numpy as np
from numcodecs import Blosc
from PIL import Image, ImageFilter

from . import render

ENHANCE2X_DIR = "enhance2x"
ENHANCE2X_SUFFIX = ".enhance2x"
ENHANCE2X_SCHEMA = "nd2wsi-enhance2x/2"

_BLOSC_LZ4 = Blosc(cname="lz4", clevel=3, shuffle=Blosc.BITSHUFFLE)
_SAFE_STEM_RE = re.compile(r"[^A-Za-z0-9._-]+")
_BUILD_MAX_WORKERS = max(1, min(6, (os.cpu_count() or 2) - 1))
_MAX_POOLED_SQLITE_CONNS = 8


class _EnhanceChunkLRU:
    """Thread-safe byte-bounded LRU cache for decompressed pre-baked channel planes."""

    def __init__(self, max_bytes: int = 384 * 1024 * 1024) -> None:
        self._max_bytes = max_bytes
        self._used_bytes = 0
        self._lock = threading.Lock()
        self._items: OrderedDict[tuple[Any, ...], np.ndarray] = OrderedDict()

    def get(self, key: tuple[Any, ...]) -> np.ndarray | None:
        with self._lock:
            arr = self._items.get(key)
            if arr is not None:
                self._items.move_to_end(key)
            return arr

    def put(self, key: tuple[Any, ...], arr: np.ndarray) -> None:
        nbytes = int(arr.nbytes)
        if nbytes <= 0 or nbytes > self._max_bytes // 2:
            return
        with self._lock:
            old = self._items.pop(key, None)
            if old is not None:
                self._used_bytes -= int(old.nbytes)
            while self._items and self._used_bytes + nbytes > self._max_bytes:
                _, evicted = self._items.popitem(last=False)
                self._used_bytes -= int(evicted.nbytes)
            self._items[key] = arr
            self._used_bytes += nbytes

    def purge_path(self, path: Path) -> None:
        target = str(path)
        with self._lock:
            drop = [k for k in self._items if k[0] == target]
            for k in drop:
                arr = self._items.pop(k)
                self._used_bytes -= int(arr.nbytes)


_ENHANCE_CHUNK_CACHE = _EnhanceChunkLRU()
_OPEN_STORES_LOCK = threading.Lock()
_OPEN_ENHANCE_STORES: weakref.WeakSet[Enhance2xStore] = weakref.WeakSet()


def _close_open_stores_for_path(path: Path) -> None:
    target = Path(path)
    with _OPEN_STORES_LOCK:
        stores = [s for s in _OPEN_ENHANCE_STORES if s.path == target]
    for s in stores:
        s.close()


def _frame_tag(frame: tuple[int, int, int] | None) -> str:
    if frame is None:
        return "2d"
    t, p, z = int(frame[0]), int(frame[1]), int(frame[2])
    return f"t{t}-p{p}-z{z}"


def _anchor_path_for_state(st: Any) -> Path | None:
    for attr in ("_source_path", "_container_path", "_store_path"):
        val = getattr(st, attr, None)
        if val is not None:
            return Path(val)
    return None


def managed_enhance2x_dir(anchor: Path) -> Path:
    parent = anchor.parent
    if parent.name == "caches" and parent.parent.name == "nd2wsi":
        managed_root = parent.parent
    elif parent.name == "nd2wsi":
        managed_root = parent
    else:
        managed_root = parent / "nd2wsi"
    return managed_root / ENHANCE2X_DIR


def enhance_cache_path(st: Any, frame: tuple[int, int, int] | None = None) -> Path | None:
    anchor = _anchor_path_for_state(st)
    if anchor is None:
        return None
    enh_dir = managed_enhance2x_dir(anchor)
    stem = _SAFE_STEM_RE.sub("_", anchor.name).strip("._") or "slide"
    if len(stem) > 72:
        stem = stem[:72]
    ftag = _frame_tag(frame)
    digest = hashlib.sha256(
        f"{anchor}|{getattr(st, 'generation', '')}|{ftag}".encode("utf-8", errors="replace")
    ).hexdigest()[:12]
    return enh_dir / f"{stem}--{ftag}--{digest}{ENHANCE2X_SUFFIX}"


def remove_enhance2x_caches_for_anchor(anchor: Path | None) -> int:
    """Remove all pre-baked .enhance2x caches associated with ``anchor``. Returns freed bytes."""
    if anchor is None:
        return 0
    enh_dir = managed_enhance2x_dir(Path(anchor))
    if not enh_dir.is_dir():
        return 0
    stem = _SAFE_STEM_RE.sub("_", Path(anchor).name).strip("._") or "slide"
    if len(stem) > 72:
        stem = stem[:72]
    prefix = f"{stem}--"
    freed = 0
    for entry in list(enh_dir.iterdir()):
        if not entry.name.startswith(prefix):
            continue
        if not (entry.name.endswith(ENHANCE2X_SUFFIX) or ".tmp-" in entry.name):
            continue
        try:
            if entry.is_file() and not entry.is_symlink():
                size = entry.stat().st_size
                _close_open_stores_for_path(entry)
                _ENHANCE_CHUNK_CACHE.purge_path(entry)
                entry.unlink(missing_ok=True)
                freed += size
        except OSError:
            pass
    try:
        if not any(enh_dir.iterdir()):
            enh_dir.rmdir()
    except OSError:
        pass
    return freed


def _build_fingerprint(st: Any, attrs: dict[str, Any], frame: tuple[int, int, int] | None) -> dict[str, Any]:
    anchor = _anchor_path_for_state(st)
    stat_sig: list[int] | None = None
    if anchor is not None:
        try:
            s = anchor.stat()
            stat_sig = [int(s.st_size), int(s.st_mtime_ns)]
        except OSError:
            stat_sig = None
    meta = attrs["nd2wsi"]
    omero_chs = (attrs.get("omero") or {}).get("channels") or []
    return {
        "schema": ENHANCE2X_SCHEMA,
        "anchor_stat": stat_sig,
        "generation": str(getattr(st, "generation", "") or meta.get("generation", "")),
        "frame": _frame_tag(frame),
        "tile": int(meta["tile"]),
        "dtype": str(meta.get("dtype", "uint16")),
        "rgb": bool(meta.get("rgb")),
        "white_is_zero": bool(meta.get("white_is_zero", False)),
        "num_channels": len(omero_chs),
        "levels": [
            {"path": str(lv["path"]), "width": int(lv["width"]), "height": int(lv["height"])}
            for lv in meta["levels"]
        ],
    }


def _estimate_physical_windows(root: Any, attrs: dict[str, Any]) -> list[tuple[float, float]]:
    """Estimate LUT-independent physical (pedestal, peak) per channel from the coarsest level."""
    meta = attrs["nd2wsi"]
    levels = meta["levels"]
    omero_chs = (attrs.get("omero") or {}).get("channels") or []
    n_ch = len(omero_chs)
    if bool(meta.get("rgb")) or n_ch == 0:
        return [(0.0, 255.0)] * max(1, n_ch)

    coarse = levels[-1]
    cw, ch = int(coarse["width"]), int(coarse["height"])
    tile = int(meta["tile"])
    # Sample uniformly across the entire coarsest overview level (all tiles when <= 4x4)
    sample_planes: list[list[np.ndarray]] = [[] for _ in range(n_ch)]
    all_ch = list(range(n_ch))
    total_nx = max(1, (cw + tile - 1) // tile)
    total_ny = max(1, (ch + tile - 1) // tile)
    step_x = max(1, (total_nx + 3) // 4)
    step_y = max(1, (total_ny + 3) // 4)
    for ty in range(0, total_ny, step_y):
        y = ty * tile
        h = min(tile, ch - y)
        if h <= 0:
            continue
        for tx in range(0, total_nx, step_x):
            x = tx * tile
            w = min(tile, cw - x)
            if w <= 0:
                continue
            try:
                reg = render._read_cached_tile_region(
                    root, attrs, coarse["path"], tx, ty, x, y, w, h, channels=all_ch
                )
                for ci in range(min(n_ch, reg.shape[0])):
                    sample_planes[ci].append(reg[ci].ravel())
            except Exception:
                pass

    windows: list[tuple[float, float]] = []
    for ci in range(n_ch):
        w_meta = (omero_chs[ci].get("window") or {}) if ci < len(omero_chs) else {}
        fallback_lo = float(w_meta.get("start", 0.0))
        fallback_hi = float(w_meta.get("end", 65535.0 if meta.get("dtype") == "uint16" else 255.0))
        if sample_planes[ci]:
            merged = np.concatenate(sample_planes[ci]).astype(np.float32, copy=False)
            finite = merged[np.isfinite(merged)]
            if finite.size >= 16:
                lo = float(np.percentile(finite, 6.0))
                hi = float(np.percentile(finite, 99.85))
                if hi <= lo + 4.0:
                    hi = max(float(finite.max()), lo + max(fallback_hi - fallback_lo, 16.0))
                windows.append((lo, hi))
                continue
        windows.append((fallback_lo, max(fallback_hi, fallback_lo + 1.0)))
    return windows


def _cast_like(plane_f32: np.ndarray, target_dtype: np.dtype) -> np.ndarray:
    if np.issubdtype(target_dtype, np.unsignedinteger):
        info = np.iinfo(target_dtype)
        return np.clip(np.rint(plane_f32), info.min, info.max).astype(target_dtype)
    if np.issubdtype(target_dtype, np.signedinteger):
        info = np.iinfo(target_dtype)
        return np.clip(np.rint(plane_f32), info.min, info.max).astype(target_dtype)
    return plane_f32.astype(target_dtype, copy=False)


def _bake_single_tile(
    root: Any,
    attrs: dict[str, Any],
    lv: dict[str, Any],
    is_finest: bool,
    tx: int,
    ty: int,
    phys_windows: list[tuple[float, float]],
) -> list[tuple[str, int, int, int, int, int, str, str, bytes]]:
    """Compute and Blosc-compress all channels for one (level, tx, ty) tile."""
    meta = attrs["nd2wsi"]
    tile = int(meta["tile"])
    lw, lh = int(lv["width"]), int(lv["height"])
    lv_path = str(lv["path"])
    x, y = tx * tile, ty * tile
    w, h = min(tile, lw - x), min(tile, lh - y)
    is_rgb = bool(meta.get("rgb"))
    white_is_zero = bool(meta.get("white_is_zero", False))
    omero_chs = (attrs.get("omero") or {}).get("channels") or []
    n_ch = len(omero_chs)
    all_channels = list(range(n_ch))

    halo = 18 if is_finest else 10
    raw_pad, pad_left, pad_top = render._read_cached_tile_with_halo(
        root, attrs, lv_path, tile, lw, lh, tx, ty, x, y, w, h, halo, all_channels
    )

    rows: list[tuple[str, int, int, int, int, int, str, str, bytes]] = []

    # RGB pathology / raster slides (stored as c = -1 with shape (out_h, out_w, 3) uint8)
    if is_rgb:
        if raw_pad.ndim == 3 and raw_pad.shape[0] in (3, 4) and raw_pad.shape[-1] not in (3, 4):
            rgb_pad = np.moveaxis(raw_pad[:3], 0, -1)
        else:
            rgb_pad = raw_pad[..., :3]
        rgb_u8 = np.ascontiguousarray(rgb_pad, dtype=np.uint8)
        ph, pw = rgb_u8.shape[:2]
        if is_finest:
            im_up = (
                Image.fromarray(rgb_u8, mode="RGB")
                .resize((pw * 2, ph * 2), Image.Resampling.BICUBIC)
                .filter(ImageFilter.UnsharpMask(radius=0.95, percent=50, threshold=4))
            )
            cx0, cy0 = pad_left * 2, pad_top * 2
            cropped = np.ascontiguousarray(
                np.asarray(im_up.crop((cx0, cy0, cx0 + w * 2, cy0 + h * 2)), dtype=np.uint8)
            )
        else:
            im_1x = Image.fromarray(rgb_u8, mode="RGB").filter(
                ImageFilter.UnsharpMask(radius=0.7, percent=30, threshold=4)
            )
            cropped = np.ascontiguousarray(
                np.asarray(im_1x.crop((pad_left, pad_top, pad_left + w, pad_top + h)), dtype=np.uint8)
            )
        comp_bytes = bytes(_BLOSC_LZ4.encode(cropped))
        rows.append(
            (lv_path, tx, ty, -1, int(cropped.shape[0]), int(cropped.shape[1]), "uint8", "blosc-lz4", comp_bytes)
        )
        return rows

    orig_dtype = raw_pad.dtype
    if not white_is_zero:
        if is_finest:
            proc_pad = render._deconvolve_fluorescence_channels(
                raw_pad, attrs, all_channels, phys_windows
            )
        else:
            # Coarser overview levels: apply matching widefield defocus-haze clearing at 1x
            # so background and contrast stay continuous across L0..Lk zoom transitions!
            proc_pad = raw_pad.astype(np.float32, copy=True)
            for ci in all_channels:
                label = str(omero_chs[ci].get("label") or "").strip().upper() if ci < len(omero_chs) else ""
                if label in render._BRIGHTFIELD_LABELS:
                    continue
                lo, hi = phys_windows[ci]
                span = np.float32(max(float(hi - lo), 1.0))
                lo_f = np.float32(lo)
                lin = np.maximum(proc_pad[ci] - lo_f, np.float32(0.0)) / span
                clean = render._blur_049(lin)
                haze = render._haze_defocus_53(clean)
                cleared = np.maximum(clean - np.float32(0.24) * haze, np.float32(0.0)) * np.float32(1.13)
                env = render._blur_airy_120(cleared)
                snr = np.clip((env - np.float32(0.024)) * np.float32(1.0 / 0.068), np.float32(0.0), np.float32(1.0))
                rest = clean + snr * (cleared - clean)
                proc_pad[ci] = np.maximum(rest, np.float32(0.0)) * span + lo_f
    else:
        proc_pad = raw_pad.astype(np.float32, copy=True)

    ph, pw = proc_pad.shape[1], proc_pad.shape[2]
    for ci in all_channels:
        plane = np.ascontiguousarray(proc_pad[ci], dtype=np.float32)
        if is_finest:
            up = np.asarray(
                Image.fromarray(plane, mode="F").resize((pw * 2, ph * 2), Image.Resampling.BICUBIC),
                dtype=np.float32,
            )
            lo, hi = phys_windows[ci]
            span = np.float32(max(float(hi - lo), 1.0))
            lo_f = np.float32(lo)
            label = str(omero_chs[ci].get("label") or "").strip().upper() if ci < len(omero_chs) else ""
            if not white_is_zero and label not in render._BRIGHTFIELD_LABELS:
                # Subtle SNR-gated high-frequency crispness on the 2x grid (zero background noise boost)
                lin_up = np.maximum(up - lo_f, np.float32(0.0)) / span
                smooth_up = render._blur_049(lin_up)
                snr_up = np.clip(
                    (smooth_up - np.float32(0.03)) * np.float32(1.0 / 0.08),
                    np.float32(0.0),
                    np.float32(1.0),
                )
                boosted = np.maximum(lin_up + np.float32(0.42) * snr_up * (lin_up - smooth_up), np.float32(0.0))
                up = boosted * span + lo_f
            cx0, cy0 = pad_left * 2, pad_top * 2
            sub_f32 = up[cy0 : cy0 + h * 2, cx0 : cx0 + w * 2]
        else:
            sub_f32 = plane[pad_top : pad_top + h, pad_left : pad_left + w]

        arr_out = np.ascontiguousarray(_cast_like(sub_f32, orig_dtype))
        comp_bytes = bytes(_BLOSC_LZ4.encode(arr_out))
        rows.append(
            (
                lv_path,
                tx,
                ty,
                ci,
                int(arr_out.shape[0]),
                int(arr_out.shape[1]),
                str(arr_out.dtype),
                "blosc-lz4",
                comp_bytes,
            )
        )
    return rows


def _block_mean_downsample(canvas: np.ndarray, h: int, w: int, bf: int, *, is_rgb: bool = False) -> np.ndarray:
    """Exact bf x bf box-mean reduction matching floor-pyramid downsampling."""
    orig_dtype = canvas.dtype
    cropped = canvas[: h * bf, : w * bf]
    area = bf * bf
    blocks = cropped.reshape((h, bf, w, bf, 3)) if is_rgb else cropped.reshape((h, bf, w, bf))
    if np.issubdtype(orig_dtype, np.unsignedinteger):
        acc = blocks.sum(axis=(1, 3), dtype=np.uint64 if orig_dtype.itemsize >= 4 else np.uint32)
        return np.ascontiguousarray(((acc + (area // 2)) // area).astype(orig_dtype))
    mean_f32 = blocks.astype(np.float32).mean(axis=(1, 3))
    return np.ascontiguousarray(_cast_like(mean_f32, orig_dtype))


def fetch_parent_tile_blobs(
    conn: sqlite3.Connection,
    prev_lv_path: str,
    ptx_start: int,
    ptx_end: int,
    pty_start: int,
    pty_end: int,
) -> dict[tuple[int, int, int], tuple[int, int, str, bytes]] | None:
    """Read compressed parent tile blobs for [ptx_start..ptx_end) x [pty_start..pty_end) from staging SQLite."""
    rows = conn.execute(
        "SELECT tx, ty, c, h, w, dtype, data FROM tiles "
        "WHERE level = ? AND tx >= ? AND tx < ? AND ty >= ? AND ty < ?",
        (str(prev_lv_path), int(ptx_start), int(ptx_end), int(pty_start), int(pty_end)),
    ).fetchall()
    if not rows:
        return None
    out: dict[tuple[int, int, int], tuple[int, int, str, bytes]] = {}
    for ptx, pty, c_val, h_val, w_val, dt_str, blob in rows:
        out[(int(ptx), int(pty), int(c_val))] = (int(h_val), int(w_val), str(dt_str), blob)
    present_coords = {(k[0], k[1]) for k in out}
    for pty in range(pty_start, pty_end):
        for ptx in range(ptx_start, ptx_end):
            if (ptx, pty) not in present_coords:
                return None
    return out


def downsample_baked_tile_from_blobs(
    lv_path: str,
    tx: int,
    ty: int,
    w: int,
    h: int,
    bf: int,
    p_tile: int,
    ptx_start: int,
    ptx_end: int,
    pty_start: int,
    pty_end: int,
    parent_blobs: dict[tuple[int, int, int], tuple[int, int, str, bytes]],
    *,
    is_rgb: bool,
    all_channels: list[int],
) -> list[tuple[str, int, int, int, int, int, str, str, bytes]]:
    """Decompress parent baked tiles, perform exact bf x bf box-mean reduction, and Blosc-compress."""
    rows: list[tuple[str, int, int, int, int, int, str, str, bytes]] = []
    c_indices = [-1] if is_rgb else all_channels
    need_h, need_w = h * bf, w * bf

    for ci in c_indices:
        first_meta = parent_blobs[(ptx_start, pty_start, ci)]
        dt = np.dtype(first_meta[2])
        canvas_h = (pty_end - pty_start) * p_tile
        canvas_w = (ptx_end - ptx_start) * p_tile
        shape = (canvas_h, canvas_w, 3) if is_rgb else (canvas_h, canvas_w)
        canvas = np.zeros(shape, dtype=dt)
        max_y, max_x = 0, 0
        for pty in range(pty_start, pty_end):
            y0 = (pty - pty_start) * p_tile
            for ptx in range(ptx_start, ptx_end):
                x0 = (ptx - ptx_start) * p_tile
                ph, pw, _, blob = parent_blobs[(ptx, pty, ci)]
                raw = _BLOSC_LZ4.decode(blob)
                sub_shape = (ph, pw, 3) if is_rgb else (ph, pw)
                sub = np.frombuffer(raw, dtype=dt).reshape(sub_shape)
                canvas[y0 : y0 + ph, x0 : x0 + pw] = sub
                max_y = max(max_y, y0 + ph)
                max_x = max(max_x, x0 + pw)

        if max_y < need_h or max_x < need_w:
            raise RuntimeError(
                f"Parent baked coverage ({max_y}x{max_x}) smaller than required ({need_h}x{need_w})"
            )
        arr_out = _block_mean_downsample(canvas, h, w, bf, is_rgb=is_rgb)
        comp_bytes = bytes(_BLOSC_LZ4.encode(arr_out))
        rows.append(
            (
                str(lv_path),
                int(tx),
                int(ty),
                int(ci),
                int(arr_out.shape[0]),
                int(arr_out.shape[1]),
                str(arr_out.dtype),
                "blosc-lz4",
                comp_bytes,
            )
        )
    return rows


class Enhance2xStore:
    """Verified, Windows-safe read accessor for a pre-baked ``.enhance2x`` SQLite container."""

    def __init__(self, path: Path, mtime_ns: int, fingerprint: dict[str, Any]) -> None:
        self.path = Path(path)
        self.mtime_ns = int(mtime_ns)
        self.fingerprint = fingerprint
        self._pool_lock = threading.Lock()
        self._pool_cond = threading.Condition(self._pool_lock)
        self._closed = False
        self._active_readers = 0
        self._idle_conns: list[sqlite3.Connection] = []
        with _OPEN_STORES_LOCK:
            _OPEN_ENHANCE_STORES.add(self)

    def _open_ro_conn(self) -> sqlite3.Connection:
        try:
            uri = self.path.resolve().as_uri() + "?mode=ro"
            return sqlite3.connect(uri, uri=True, timeout=8.0, check_same_thread=False)
        except Exception:
            return sqlite3.connect(str(self.path), timeout=8.0, check_same_thread=False)

    def _checkout_conn(self) -> sqlite3.Connection | None:
        with self._pool_lock:
            if self._closed:
                return None
            self._active_readers += 1
            if self._idle_conns:
                return self._idle_conns.pop()
        try:
            return self._open_ro_conn()
        except Exception:
            with self._pool_cond:
                self._active_readers -= 1
                if self._active_readers == 0:
                    self._pool_cond.notify_all()
            return None

    def _checkin_conn(self, conn: sqlite3.Connection, *, discard: bool = False) -> None:
        to_close: sqlite3.Connection | None = None
        with self._pool_cond:
            self._active_readers -= 1
            if discard or self._closed or len(self._idle_conns) >= _MAX_POOLED_SQLITE_CONNS:
                to_close = conn
            else:
                self._idle_conns.append(conn)
            if self._active_readers == 0:
                self._pool_cond.notify_all()
        if to_close is not None:
            with contextlib.suppress(Exception):
                to_close.close()

    def close(self) -> None:
        conns: list[sqlite3.Connection] = []
        with self._pool_cond:
            self._closed = True
            deadline = time.monotonic() + 2.0
            while self._active_readers > 0:
                rem = deadline - time.monotonic()
                if rem <= 0:
                    break
                self._pool_cond.wait(timeout=rem)
            conns = list(self._idle_conns)
            self._idle_conns.clear()
        for c in conns:
            with contextlib.suppress(Exception):
                c.close()

    def __del__(self) -> None:
        conns = getattr(self, "_idle_conns", None)
        if conns:
            for c in list(conns):
                with contextlib.suppress(Exception):
                    c.close()
            conns.clear()

    @classmethod
    def open_if_valid(cls, path: Path | None, expected_fp: dict[str, Any]) -> Enhance2xStore | None:
        if path is None or not path.is_file() or path.is_symlink():
            return None
        try:
            st = path.stat()
            with contextlib.closing(sqlite3.connect(str(path), timeout=5.0)) as conn:
                rows = dict(conn.execute("SELECT key, value FROM meta").fetchall())
            if rows.get("schema") != ENHANCE2X_SCHEMA or rows.get("complete") != "true":
                return None
            saved_fp = json.loads(rows.get("fingerprint", "{}"))
            if saved_fp != expected_fp:
                return None
            return cls(path, int(st.st_mtime_ns), saved_fp)
        except Exception:
            return None

    def read_tile(
        self,
        level_path: str,
        tx: int,
        ty: int,
        channels: list[int],
        *,
        is_rgb: bool = False,
        n_total_channels: int = 1,
    ) -> np.ndarray | None:
        """Read decompressed pre-baked tile ready for ``render.composite(...)``."""
        path_key = str(self.path)
        lv_str = str(level_path)

        if is_rgb:
            ckey = (path_key, self.mtime_ns, lv_str, tx, ty, -1)
            cached = _ENHANCE_CHUNK_CACHE.get(ckey)
            if cached is not None:
                return cached
            conn = self._checkout_conn()
            if conn is None:
                return None
            broken = False
            try:
                row = conn.execute(
                    "SELECT h, w, dtype, data FROM tiles WHERE level = ? AND tx = ? AND ty = ? AND c = -1",
                    (lv_str, int(tx), int(ty)),
                ).fetchone()
                if row is None:
                    return None
                h, w, dt_str, blob = int(row[0]), int(row[1]), str(row[2]), row[3]
                raw = _BLOSC_LZ4.decode(blob)
                arr = np.frombuffer(raw, dtype=np.dtype(dt_str)).reshape((h, w, 3)).copy()
                _ENHANCE_CHUNK_CACHE.put(ckey, arr)
                return arr
            except Exception:
                broken = True
                return None
            finally:
                self._checkin_conn(conn, discard=broken)

        needed = sorted({int(c) for c in channels if 0 <= int(c) < n_total_channels})
        if not needed:
            # All channels toggled off: still need tile output dimensions from channel 0
            needed = [0]

        found: dict[int, np.ndarray] = {}
        missing: list[int] = []
        for ci in needed:
            ckey = (path_key, self.mtime_ns, lv_str, tx, ty, ci)
            arr = _ENHANCE_CHUNK_CACHE.get(ckey)
            if arr is not None:
                found[ci] = arr
            else:
                missing.append(ci)

        if missing:
            placeholders = ",".join("?" for _ in missing)
            conn = self._checkout_conn()
            if conn is None:
                return None
            broken = False
            try:
                q_rows = conn.execute(
                    f"SELECT c, h, w, dtype, data FROM tiles "
                    f"WHERE level = ? AND tx = ? AND ty = ? AND c IN ({placeholders})",
                    (lv_str, int(tx), int(ty), *missing),
                ).fetchall()
                for c_val, h_val, w_val, dt_str, blob in q_rows:
                    ci = int(c_val)
                    raw = _BLOSC_LZ4.decode(blob)
                    arr = np.frombuffer(raw, dtype=np.dtype(str(dt_str))).reshape((int(h_val), int(w_val))).copy()
                    _ENHANCE_CHUNK_CACHE.put((path_key, self.mtime_ns, lv_str, tx, ty, ci), arr)
                    found[ci] = arr
            except Exception:
                broken = True
                return None
            finally:
                self._checkin_conn(conn, discard=broken)

        if any(ci not in found for ci in needed):
            return None

        sample_arr = next(iter(found.values()))
        out_h, out_w = sample_arr.shape
        # Allocate (n_total_channels, out_h, out_w) so composite(..., channels, ...) indexes by channel index
        out = np.zeros((max(n_total_channels, max(needed) + 1), out_h, out_w), dtype=sample_arr.dtype)
        for ci, arr in found.items():
            out[ci] = arr
        return out


class Enhance2xController:
    """Per-slide background builder, status reporter, toggle, and revoker for pre-baked Enhance 2x."""

    def __init__(self, st: Any) -> None:
        self._st = st
        self._lock = threading.Lock()
        self._closed = False
        self._state = "idle"  # idle | building | ready | cancelled | failed
        self._error = ""
        self._done_tiles = 0
        self._total_tiles = 0
        self._eta_seconds: float | None = None
        self._active_frame: tuple[int, int, int] | None = None
        self._cancel_event: threading.Event | None = None
        self._worker_thread: threading.Thread | None = None
        # Per-frame enabled toggle overrides (default True whenever a baked cache exists on disk)
        self._enabled_by_frame: dict[str, bool] = {}
        self._stores_by_frame: dict[str, Enhance2xStore] = {}
        self._revision = 1

    def _root_for_frame(self, frame: tuple[int, int, int] | None) -> Any:
        plate = getattr(self._st, "plate", None)
        if frame is not None and plate is not None:
            return plate.root_for(*frame)
        return self._st.root

    def _total_pyramid_tiles(self, attrs: dict[str, Any]) -> tuple[int, int]:
        meta = attrs["nd2wsi"]
        tile = int(meta["tile"])
        l0_tiles = 0
        all_tiles = 0
        for idx, lv in enumerate(meta["levels"]):
            nx = (int(lv["width"]) + tile - 1) // tile
            ny = (int(lv["height"]) + tile - 1) // tile
            cnt = max(1, nx * ny)
            all_tiles += cnt
            if idx == 0:
                l0_tiles = cnt
        return l0_tiles, all_tiles

    def _estimates(self, attrs: dict[str, Any]) -> tuple[int, int]:
        l0_tiles, all_tiles = self._total_pyramid_tiles(attrs)
        meta = attrs["nd2wsi"]
        n_ch = 1 if bool(meta.get("rgb")) else max(1, len((attrs.get("omero") or {}).get("channels") or []))
        # With multi-threaded workers (~45 ms wall-clock per L0 tile + fast box-mean pyramid)
        est_sec = max(2, int(round((l0_tiles * 0.045 + (all_tiles - l0_tiles) * 0.008) * max(1.0, n_ch / 3.0))))
        # Blosc-LZ4 compressed 1024x1024 uint16 plane averages ~0.65-0.9 MB per channel per L0 tile
        bytes_per_l0_tile = (1.1 if bool(meta.get("rgb")) else 0.75 * n_ch) * 1024 * 1024
        est_mb = max(1, int(round((l0_tiles * bytes_per_l0_tile * 1.08) / (1024 * 1024))))
        return est_sec, est_mb

    def _resolve_baked_store(self, frame: tuple[int, int, int] | None) -> Enhance2xStore | None:
        path = enhance_cache_path(self._st, frame)
        if path is None:
            return None
        fp = _build_fingerprint(self._st, self._st.attrs, frame)
        ftag = _frame_tag(frame)
        with self._lock:
            cached_store = self._stores_by_frame.get(ftag)
        if cached_store is not None and cached_store.path == path and cached_store.fingerprint == fp:
            try:
                if path.is_file() and int(path.stat().st_mtime_ns) == cached_store.mtime_ns:
                    return cached_store
            except OSError:
                pass
        verified = Enhance2xStore.open_if_valid(path, fp)
        stale_store: Enhance2xStore | None = None
        with self._lock:
            prev = self._stores_by_frame.get(ftag)
            if verified is not None:
                self._stores_by_frame[ftag] = verified
            else:
                self._stores_by_frame.pop(ftag, None)
            if prev is not None and prev is not verified:
                stale_store = prev
        if stale_store is not None:
            stale_store.close()
        return verified

    def store_for(self, frame: tuple[int, int, int] | None = None) -> Enhance2xStore | None:
        """Return verified pre-baked store for ``frame`` if present on disk, else ``None``."""
        return self._resolve_baked_store(frame)

    def status(self, frame: tuple[int, int, int] | None = None) -> dict[str, Any]:
        attrs = self._st.attrs
        generation = str(getattr(self._st, "generation", "") or attrs["nd2wsi"].get("generation", ""))
        path = enhance_cache_path(self._st, frame)
        est_sec, est_mb = self._estimates(attrs)
        _, total_default = self._total_pyramid_tiles(attrs)

        write_allowed = bool(getattr(self._st, "correction_write_allowed", True))

        if self._closed:
            return {
                "supported": False,
                "write_allowed": write_allowed,
                "reason": "Slide is closed",
                "state": "idle",
                "baked": False,
                "enabled": False,
                "pct": 0,
                "done_tiles": 0,
                "total_tiles": total_default,
                "eta_seconds": None,
                "est_seconds": est_sec,
                "est_megabytes": est_mb,
                "cache_bytes": 0,
                "can_cancel": False,
                "generation": generation,
                "enhance_revision": self._revision,
            }

        if path is None:
            return {
                "supported": False,
                "write_allowed": write_allowed,
                "reason": "Slide has no writable local folder for Enhance 2× cache",
                "state": "unsupported",
                "baked": False,
                "enabled": False,
                "pct": 0,
                "done_tiles": 0,
                "total_tiles": total_default,
                "eta_seconds": None,
                "est_seconds": est_sec,
                "est_megabytes": est_mb,
                "cache_bytes": 0,
                "can_cancel": False,
                "generation": generation,
                "enhance_revision": self._revision,
            }

        if getattr(self._st, "plate", None) is not None and frame is None:
            return {
                "supported": False,
                "write_allowed": write_allowed,
                "reason": "Open a single site from the plate grid first to build Enhance 2×",
                "state": "unsupported",
                "baked": False,
                "enabled": False,
                "pct": 0,
                "done_tiles": 0,
                "total_tiles": total_default,
                "eta_seconds": None,
                "est_seconds": est_sec,
                "est_megabytes": est_mb,
                "cache_bytes": 0,
                "can_cancel": False,
                "generation": generation,
                "enhance_revision": self._revision,
            }

        store = self._resolve_baked_store(frame)
        ftag = _frame_tag(frame)

        with self._lock:
            is_building_this = self._state == "building" and self._active_frame == frame
            is_building_other = self._state == "building" and self._active_frame != frame
            if is_building_this:
                pct = int(min(99, round(100.0 * self._done_tiles / max(1, self._total_tiles))))
                return {
                    "supported": True,
                    "write_allowed": write_allowed,
                    "reason": "",
                    "state": "building",
                    "baked": False,
                    "enabled": False,
                    "pct": pct,
                    "done_tiles": self._done_tiles,
                    "total_tiles": self._total_tiles,
                    "eta_seconds": self._eta_seconds,
                    "est_seconds": est_sec,
                    "est_megabytes": est_mb,
                    "cache_bytes": 0,
                    "can_cancel": self._cancel_event is not None and not self._cancel_event.is_set(),
                    "generation": generation,
                    "enhance_revision": self._revision,
                }

            if store is not None:
                enabled = self._enabled_by_frame.get(ftag, True)
                try:
                    cbytes = int(store.path.stat().st_size)
                except OSError:
                    cbytes = 0
                return {
                    "supported": True,
                    "write_allowed": write_allowed,
                    "reason": "",
                    "state": "ready",
                    "baked": True,
                    "enabled": bool(enabled),
                    "pct": 100,
                    "done_tiles": total_default,
                    "total_tiles": total_default,
                    "eta_seconds": 0.0,
                    "est_seconds": est_sec,
                    "est_megabytes": est_mb,
                    "cache_bytes": cbytes,
                    "can_cancel": False,
                    "generation": generation,
                    "enhance_revision": self._revision,
                }

            if not write_allowed:
                return {
                    "supported": False,
                    "write_allowed": False,
                    "reason": "Agent windows can build Enhance 2× caches only in their private exports folder",
                    "state": "unsupported",
                    "baked": False,
                    "enabled": False,
                    "pct": 0,
                    "done_tiles": 0,
                    "total_tiles": total_default,
                    "eta_seconds": None,
                    "est_seconds": est_sec,
                    "est_megabytes": est_mb,
                    "cache_bytes": 0,
                    "can_cancel": False,
                    "generation": generation,
                    "enhance_revision": self._revision,
                }

            st_name = "idle" if is_building_other or self._state == "ready" else self._state
            reason = self._error if st_name == "failed" else ""
            return {
                "supported": True,
                "write_allowed": write_allowed,
                "reason": reason,
                "state": st_name,
                "baked": False,
                "enabled": False,
                "pct": 0,
                "done_tiles": 0,
                "total_tiles": total_default,
                "eta_seconds": None,
                "est_seconds": est_sec,
                "est_megabytes": est_mb,
                "cache_bytes": 0,
                "can_cancel": False,
                "generation": generation,
                "enhance_revision": self._revision,
            }

    def start(self, frame: tuple[int, int, int] | None = None) -> dict[str, Any]:
        path = enhance_cache_path(self._st, frame)
        if self._closed or path is None:
            raise ValueError("Enhance 2× cache cannot be built for this slide")
        if getattr(self._st, "plate", None) is not None and frame is None:
            raise ValueError("Open a single site from the plate grid before building Enhance 2×")

        existing = self._resolve_baked_store(frame)
        ftag = _frame_tag(frame)
        if existing is not None:
            with self._lock:
                self._enabled_by_frame[ftag] = True
                self._state = "ready"
            return self.status(frame)

        with self._lock:
            if self._state == "building":
                if self._active_frame == frame:
                    return self.status(frame)
                raise ValueError("Enhance 2× is already building another plane on this slide")

            _, total_tiles = self._total_pyramid_tiles(self._st.attrs)
            cancel_ev = threading.Event()
            self._state = "building"
            self._error = ""
            self._done_tiles = 0
            self._total_tiles = total_tiles
            self._eta_seconds = None
            self._active_frame = frame
            self._cancel_event = cancel_ev
            t = threading.Thread(
                target=self._run_build,
                args=(path, frame, cancel_ev),
                name="nd2wsi-enhance2x-bake",
                daemon=True,
            )
            self._worker_thread = t
            t.start()
        return self.status(frame)

    def toggle(self, enabled: bool, frame: tuple[int, int, int] | None = None) -> dict[str, Any]:
        store = self._resolve_baked_store(frame)
        if store is None:
            raise ValueError("Enhance 2× cache is not built yet for this plane")
        ftag = _frame_tag(frame)
        with self._lock:
            self._enabled_by_frame[ftag] = bool(enabled)
        return self.status(frame)

    def cancel(self, frame: tuple[int, int, int] | None = None) -> dict[str, Any]:
        with self._lock:
            ev = self._cancel_event
            if ev is not None:
                ev.set()
        return self.status(frame)

    def revoke(self, frame: tuple[int, int, int] | None = None) -> dict[str, Any]:
        with self._lock:
            ev = self._cancel_event
            worker = self._worker_thread
            if ev is not None and self._active_frame == frame:
                ev.set()
        if worker is not None and worker.is_alive():
            worker.join(timeout=5.0)

        path = enhance_cache_path(self._st, frame)
        ftag = _frame_tag(frame)
        with self._lock:
            old_store = self._stores_by_frame.pop(ftag, None)
        if old_store is not None:
            old_store.close()
        if path is not None:
            _close_open_stores_for_path(path)
            _ENHANCE_CHUNK_CACHE.purge_path(path)
            for attempt in range(8):
                try:
                    path.unlink(missing_ok=True)
                    break
                except PermissionError as exc:
                    if attempt == 7:
                        raise ValueError(f"Could not remove Enhance 2× cache: {exc}") from exc
                    time.sleep(0.05 * (attempt + 1))
                except OSError as exc:
                    raise ValueError(f"Could not remove Enhance 2× cache: {exc}") from exc
            try:
                if path.parent.is_dir() and not any(path.parent.iterdir()):
                    path.parent.rmdir()
            except OSError:
                pass

        with self._lock:
            self._stores_by_frame.pop(ftag, None)
            self._enabled_by_frame[ftag] = False
            if self._state != "building":
                self._state = "idle"
                self._error = ""
            self._revision += 1
        return self.status(frame)

    def close(self) -> None:
        with self._lock:
            self._closed = True
            ev = self._cancel_event
            worker = self._worker_thread
            if ev is not None:
                ev.set()
            stores = list(self._stores_by_frame.values())
            self._stores_by_frame.clear()
        if worker is not None and worker.is_alive():
            worker.join(timeout=2.0)
        for s in stores:
            s.close()
            _ENHANCE_CHUNK_CACHE.purge_path(s.path)

    def _run_build(
        self,
        target_path: Path,
        frame: tuple[int, int, int] | None,
        cancel_ev: threading.Event,
    ) -> None:
        staging_path = target_path.with_name(f"{target_path.name}.tmp-{uuid.uuid4().hex[:10]}.part")
        ftag = _frame_tag(frame)
        try:
            target_path.parent.mkdir(parents=True, exist_ok=True)
            attrs = dict(self._st.attrs)
            fp = _build_fingerprint(self._st, attrs, frame)
            root = self._root_for_frame(frame)
            phys_windows = _estimate_physical_windows(root, attrs)

            meta = attrs["nd2wsi"]
            tile = int(meta["tile"])
            levels = list(meta["levels"])
            is_rgb = bool(meta.get("rgb"))
            omero_chs = (attrs.get("omero") or {}).get("channels") or []
            all_channels = list(range(len(omero_chs)))

            level_grids: list[tuple[int, dict[str, Any], list[tuple[int, int]]]] = []
            total_count = 0
            for idx, lv in enumerate(levels):
                nx = (int(lv["width"]) + tile - 1) // tile
                ny = (int(lv["height"]) + tile - 1) // tile
                coords = [(tx, ty) for ty in range(ny) for tx in range(nx)]
                level_grids.append((idx, lv, coords))
                total_count += len(coords)

            total = max(1, total_count)
            with self._lock:
                self._total_tiles = total

            t_start = time.monotonic()
            with contextlib.closing(sqlite3.connect(str(staging_path), timeout=30.0)) as conn:
                conn.execute("PRAGMA journal_mode=OFF")
                conn.execute("PRAGMA synchronous=OFF")
                conn.execute("PRAGMA page_size=16384")
                conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
                conn.execute(
                    "CREATE TABLE tiles ("
                    "level TEXT NOT NULL, tx INTEGER NOT NULL, ty INTEGER NOT NULL, c INTEGER NOT NULL, "
                    "h INTEGER NOT NULL, w INTEGER NOT NULL, dtype TEXT NOT NULL, codec TEXT NOT NULL, "
                    "data BLOB NOT NULL, PRIMARY KEY (level, tx, ty, c)) WITHOUT ROWID"
                )
                conn.executemany(
                    "INSERT INTO meta (key, value) VALUES (?, ?)",
                    [
                        ("schema", ENHANCE2X_SCHEMA),
                        ("complete", "false"),
                        ("fingerprint", json.dumps(fp, sort_keys=True, separators=(",", ":"))),
                        ("physical_windows", json.dumps(phys_windows)),
                    ],
                )
                conn.commit()

                max_inflight = _BUILD_MAX_WORKERS * 3
                pending_rows: list[tuple[Any, ...]] = []
                done_count = 0

                with ThreadPoolExecutor(max_workers=_BUILD_MAX_WORKERS) as pool:
                    for idx, lv, coords in level_grids:
                        if not coords:
                            continue
                        lw, lh = int(lv["width"]), int(lv["height"])
                        lv_path = str(lv["path"])
                        use_parent_box_mean = False
                        ratio_k = 2
                        parent_mult = 2 if idx == 1 else 1
                        prev_lv_path = ""
                        if idx >= 1:
                            prev_lv = levels[idx - 1]
                            prev_w, prev_h = int(prev_lv["width"]), int(prev_lv["height"])
                            ratio_k = max(2, int(round(prev_w / max(1, lw))))
                            if prev_w // ratio_k == lw and prev_h // ratio_k == lh:
                                use_parent_box_mean = True
                                prev_lv_path = str(prev_lv["path"])

                        def submit_coord(
                            tx: int,
                            ty: int,
                            *,
                            _idx: int = idx,
                            _lv: dict[str, Any] = lv,
                            _lw: int = lw,
                            _lh: int = lh,
                            _lv_path: str = lv_path,
                            _use_box: bool = use_parent_box_mean,
                            _rk: int = ratio_k,
                            _pm: int = parent_mult,
                            _prev_path: str = prev_lv_path,
                        ):
                            if _use_box:
                                x, y = tx * tile, ty * tile
                                w, h = min(tile, _lw - x), min(tile, _lh - y)
                                ptx0 = (_rk * x) // tile
                                ptx1 = (_rk * (x + w) + tile - 1) // tile
                                pty0 = (_rk * y) // tile
                                pty1 = (_rk * (y + h) + tile - 1) // tile
                                p_blobs = fetch_parent_tile_blobs(conn, _prev_path, ptx0, ptx1, pty0, pty1)
                                if p_blobs is not None:
                                    return pool.submit(
                                        downsample_baked_tile_from_blobs,
                                        _lv_path,
                                        tx,
                                        ty,
                                        w,
                                        h,
                                        _rk * _pm,
                                        tile * _pm,
                                        ptx0,
                                        ptx1,
                                        pty0,
                                        pty1,
                                        p_blobs,
                                        is_rgb=is_rgb,
                                        all_channels=all_channels,
                                    )
                            return pool.submit(_bake_single_tile, root, attrs, _lv, _idx == 0, tx, ty, phys_windows)

                        coord_iter = iter(coords)
                        futures = set()
                        for _ in range(min(max_inflight, len(coords))):
                            tx, ty = next(coord_iter)
                            futures.add(submit_coord(tx, ty))

                        while futures:
                            if cancel_ev.is_set() or self._closed or not self._st.is_admitted():
                                for f in futures:
                                    f.cancel()
                                raise InterruptedError("Enhance 2× build cancelled")

                            done_set, futures = wait(futures, timeout=0.25, return_when=FIRST_COMPLETED)
                            if not done_set:
                                continue

                            for fut in done_set:
                                tile_rows = fut.result()
                                pending_rows.extend(tile_rows)
                                done_count += 1

                                if not cancel_ev.is_set() and not self._closed:
                                    try:
                                        tx, ty = next(coord_iter)
                                        futures.add(submit_coord(tx, ty))
                                    except StopIteration:
                                        pass

                            if len(pending_rows) >= 48 or not futures:
                                conn.executemany(
                                    "INSERT OR REPLACE INTO tiles (level, tx, ty, c, h, w, dtype, codec, data) "
                                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                                    pending_rows,
                                )
                                conn.commit()
                                pending_rows.clear()

                            elapsed = max(0.05, time.monotonic() - t_start)
                            rate = done_count / elapsed
                            rem = max(0.0, (total - done_count) / rate) if rate > 0 else None
                            with self._lock:
                                self._done_tiles = done_count
                                self._eta_seconds = rem

                if cancel_ev.is_set() or self._closed or not self._st.is_admitted():
                    raise InterruptedError("Enhance 2× build cancelled")

                # Verify generation did not change mid-build (e.g. concurrent Shading Correction)
                if _build_fingerprint(self._st, self._st.attrs, frame) != fp:
                    raise InterruptedError("Slide pyramid changed during Enhance 2× build")

                conn.execute("UPDATE meta SET value = 'true' WHERE key = 'complete'")
                conn.commit()

            with self._lock:
                prev_store = self._stores_by_frame.pop(ftag, None)
            if prev_store is not None:
                prev_store.close()
            _close_open_stores_for_path(target_path)
            _ENHANCE_CHUNK_CACHE.purge_path(target_path)
            for attempt in range(8):
                try:
                    os.replace(staging_path, target_path)
                    break
                except PermissionError:
                    if attempt == 7:
                        raise
                    time.sleep(0.05 * (attempt + 1))
            verified = Enhance2xStore.open_if_valid(target_path, fp)
            if verified is None:
                raise RuntimeError("Saved Enhance 2× cache failed post-commit verification")

            with self._lock:
                self._stores_by_frame[ftag] = verified
                self._enabled_by_frame[ftag] = True
                self._done_tiles = total
                self._eta_seconds = 0.0
                self._state = "ready"
                self._revision += 1
        except InterruptedError:
            with contextlib.suppress(OSError):
                staging_path.unlink(missing_ok=True)
            with self._lock:
                self._state = "cancelled"
                self._eta_seconds = None
        except Exception as exc:
            with contextlib.suppress(OSError):
                staging_path.unlink(missing_ok=True)
            with self._lock:
                self._state = "failed"
                self._error = str(exc)
                self._eta_seconds = None
        finally:
            with self._lock:
                if self._cancel_event is cancel_ev:
                    self._cancel_event = None
                    self._active_frame = None
