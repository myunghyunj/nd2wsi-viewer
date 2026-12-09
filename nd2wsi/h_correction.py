"""Fit from original ND2 pixels, then persistently replace its display pyramid.

Fit inputs are unrounded native 8x/32x means. Applying and revoking prepare a
complete replacement before publication; cancellation preserves committed pixels.
"""

from __future__ import annotations

import json
import math
import shutil
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np

from .bffree_serialization import (
    DEFAULT_CANDIDATE_ALGORITHM,
    VALID_BFFREE_ALGORITHMS,
    algorithm_for_schema,
    catalog_for_ui,
    contract_for_schema,
)

_ALIASES = {
    "FITC": "FITC",
    "CY3": "CY3",
    "DAPI": "DAPI",
    "BF": "BF",
    "BRIGHTFIELD": "BF",
    "BRIGHT FIELD": "BF",
}
_TARGET_CHANNELS = ("FITC", "CY3", "BF")
_BFFREE_CHANNELS = ("FITC", "CY3", "DAPI")
_ACTIVE = {"preparing", "fitting", "preparing_display", "rebuilding", "publishing"}
_WORKSPACE_LIMIT = 4 * 1024**3
_FIT_MEMORY_LIMIT = 1024**3
_BLOCK_ROWS = 512
_BLOCK_COLS = 2048


class UnsupportedCorrection(ValueError):
    """An acquisition or operational limit requires leaving RAW unchanged."""

    def __init__(self, message, *, reason_code=None):
        super().__init__(message)
        self.reason_code = reason_code


def _model_limit_message(code: str) -> str:
    """Explain a model abstention without changing any acceptance criterion."""
    groups = {
        "train": "fitting region",
        "heldout_columns": "independent validation columns",
        "heldout_rows": "independent validation rows",
        "heldout_both": "additional spatial validation regions",
    }
    prefix = "insufficient_repeat_cells_"
    if code.startswith(prefix) and code[len(prefix):] in groups:
        group = groups[code[len(prefix):]]
        return f"Too few usable repeated fields in the {group} to verify a correction for this scan."
    if code.startswith("no_reproducible_BF_periodicity:"):
        return "The repeating BF illumination pattern could not be verified in independent regions."
    messages = {
        "insufficient_BF_support": "Too little usable BF background is available to estimate illumination.",
        "no_complete_supported_repeat_cells": "No complete, usable repeated fields were found in this scan.",
        "fit_working_memory_limit": "This scan needs more fitting memory than the current correction limit allows.",
        "sensor_geometry_unknown": "The camera dimensions needed to estimate the repeating pattern are unavailable.",
        "BF_absent_no_frozen_fallback": "A BF channel is required to estimate the repeating illumination pattern.",
        "geometry_at_search_boundary": "The repeating pattern could not be reliably located within the supported camera geometry.",
        "geometry_optimizer_failure": "The repeating illumination pattern could not be estimated reliably.",
        "insufficient_frequency_resolution": "This scan contains too little information to resolve the repeating illumination pattern.",
        "invalid_phase_basis": "A reliable repeating illumination geometry could not be found.",
        "no_BF_local_phase_cells": "No usable BF fields were found to align the local illumination pattern.",
        "nonfinite_refined_BF_cells": "The BF reference fields could not be normalized reliably.",
        "nonpositive_cell_median": "The reference fields contain too little positive signal to estimate illumination.",
        "insufficient_finite_phase_template": "Too little usable reference signal is available to estimate illumination.",
        "invalid_fitted_gain": "The estimated correction contains invalid intensity factors.",
    }
    return messages.get(code, "A reliable illumination correction could not be verified for this scan.")


class _Cancelled(Exception):
    pass


def _mapping(names: list[str], method="h", *, require_correctable=True) -> dict[str, int]:
    result = {}
    for index, name in enumerate(names):
        canonical = _ALIASES.get(name.strip().upper())
        if method == "bffree" and canonical not in _BFFREE_CHANNELS:
            continue
        if canonical:
            if canonical in result:
                raise UnsupportedCorrection(f"Ambiguous duplicate {canonical} channels")
            result[canonical] = index
    if method == "bffree" and require_correctable and not {"FITC", "CY3"}.intersection(result):
        raise UnsupportedCorrection("Shading Correction needs FITC or CY3; DAPI may help estimate the pattern")
    if method == "h" and "BF" not in result:
        raise UnsupportedCorrection("Shading Correction requires a BF channel")
    return result


def _basic_reason(state: Any, method="h") -> str:
    """Cheap capability hint; the worker verifies original metadata later."""
    try:
        meta = state.attrs["nd2wsi"]
        if not getattr(state, "correction_write_allowed", True):
            return "Agent windows can replace pyramids only in their private exports folder"
        if (getattr(state, "manifest", None) or {}).get("origin") == "export" or not getattr(
            state, "managed_cache", True
        ):
            return "Shading Correction requires a managed .nd2svs cache; open the original ND2"
        if state.plate is not None or meta.get("plate"):
            return ("Plate/time-series correction is not yet supported. The current method "
                    "requires spatial repetition within a stitched single-frame ND2 slide; "
                    "native plate frames remain unchanged.")
        path = state.source_path
        if path is None or Path(path).suffix.lower() != ".nd2" or Path(path).is_symlink() or not Path(path).is_file():
            return "Shading Correction needs the original ND2 source"
        if meta.get("rgb"):
            return "Shading Correction requires scalar channels"
        if meta.get("selection", {}).get("z") == "max":
            return "Shading Correction is unavailable for Z projections"
        levels = meta["levels"]
        if not levels or str(levels[0]["path"]) != "0" or int(levels[0]["downsample"]) != 1:
            return "Shading Correction needs native level 0; an overview alone is insufficient"
        arr = getattr(state.root, "raw_level0", state.root["0"])
        if len(arr.shape) != 3 or min(arr.shape[1:]) < 32:
            return "The native raster is too small for Shading Correction"
        if np.dtype(arr.dtype) not in (np.dtype("uint8"), np.dtype("uint16")):
            return "Shading Correction requires uint8 or uint16 native ND2 values"
        c, h, w = arr.shape
        if len(state.attrs["omero"]["channels"]) != c:
            return "Native pixels and channel metadata disagree"
        for level in levels:
            k = int(level["path"])
            d = 2**k
            if (
                k < 0
                or level["downsample"] != d
                or (level["height"], level["width"]) != (max(1, h // d), max(1, w // d))
                or tuple(state.root[str(k)].shape) != (c, level["height"], level["width"])
            ):
                return "The pyramid geometry is unsupported for Shading Correction"
        _mapping([ch["label"] for ch in state.attrs["omero"]["channels"]], method)
    except (KeyError, TypeError, ValueError, OSError) as exc:
        return (
            str(exc)
            if isinstance(exc, UnsupportedCorrection)
            else "Native slide metadata is unavailable"
        )
    return ""


def _source_stamp(path: Path) -> tuple[int, int, int, int]:
    import stat as stat_mod

    st = path.stat(follow_symlinks=False)
    if stat_mod.S_ISLNK(st.st_mode):
        raise UnsupportedCorrection("Shading Correction needs the original ND2 file, not a symlink")
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns


def _estimate_duration_seconds(channels: int, height: int, width: int, targets: int) -> int:
    pixels = height * width / (36599 * 22895)
    seconds = pixels * (50.8 * channels / 4 + 9.7 + 112.8 * targets / 2)
    return max(30, math.ceil(1.25 * seconds / 15) * 15)


def _estimated_seconds(state: Any, method="h") -> int:
    """Approximate preflight duration from metadata, without reading pixels.

    A verified source-backed 36,599 x 22,895 raster with four channels and
    two corrected targets took 173.3 s on the development Mac: 50.8 s for
    native means, 9.7 s fitting, and 112.8 s corrected display preparation.
    Scale these costs by pixel/channel work and add a 25% margin. Storage,
    hardware, fitting complexity and concurrent work can change the duration;
    this is an estimate for confirmation, never an execution-time guarantee.
    Runtime ETA remains based on progress observed in the current job.
    """
    channels, height, width = state.root["0"].shape
    mapping = _mapping([ch["label"] for ch in state.attrs["omero"]["channels"]], method)
    targets = sum(name in mapping for name in (
        _BFFREE_CHANNELS if method == "bffree" else _TARGET_CHANNELS))
    return _estimate_duration_seconds(channels, height, width, targets)


def _inspect_bffree_initial_metadata(
    path: Path,
    *,
    selection: Any,
    tile: int,
) -> dict[str, Any]:
    """Inspect ND2 metadata only for initial bffree Shading Correction."""
    import nd2

    from . import bffree_model
    from .plate import is_plate_file
    from .reader import is_source_backable

    if is_plate_file(path):
        raise UnsupportedCorrection(
            "Plate/time-series files do not support initial pyramidal Shading Correction"
        )
    with nd2.ND2File(str(path)) as reader:
        if getattr(reader, "is_legacy", False):
            raise UnsupportedCorrection(
                "Shading Correction requires a modern uncompressed ND2 file (legacy ND2 is unsupported)"
            )
        comp = getattr(reader.attributes, "compressionType", None)
        if comp is not None and str(comp) != "none":
            raise UnsupportedCorrection(
                f"Shading Correction requires an uncompressed ND2 file (found {comp})"
            )
        sizes = dict(reader.sizes)
        if bool(getattr(reader, "is_rgb", False)) or int(sizes.get("S", 1)) != 1:
            raise UnsupportedCorrection("Shading Correction requires scalar channels")
        if any(value != 1 for axis, value in sizes.items() if axis not in ("C", "Y", "X", "S")):
            raise UnsupportedCorrection(
                "Shading Correction currently supports a single stitched frame"
            )
        if int(reader.attributes.sequenceCount) != 1:
            raise UnsupportedCorrection(
                "Shading Correction currently supports a single stitched frame"
            )
        backable, why = is_source_backable(reader, selection)
        if not backable:
            raise UnsupportedCorrection(why or "Shading Correction requires a source-backed ND2")
        dtype = np.dtype(reader.dtype)
        if dtype not in (np.dtype("uint8"), np.dtype("uint16")):
            raise UnsupportedCorrection(
                "Shading Correction requires uint8 or uint16 native ND2 values"
            )
        h = int(sizes.get("Y", 0))
        w = int(sizes.get("X", 0))
        c = int(sizes.get("C", 1))
        if max(h, w) <= tile:
            raise UnsupportedCorrection("Image fits within a single tile")
        h32 = -(-h // 32)
        w32 = -(-w // 32)
        if min(h, w) < 225 or h32 < 8 or w32 < 8:
            raise UnsupportedCorrection("The native raster is too small for Shading Correction")
        raw_channels = list(getattr(reader.metadata, "channels", None) or [])
        if len(raw_channels) != c:
            raise UnsupportedCorrection("Native pixels and channel metadata disagree")
        names = [str(ch.channel.name) for ch in raw_channels]
        mapping = _mapping(names, method="bffree")
        workspace_bytes = len(mapping) * h32 * w32 * 4 + 16 * 1024**2
        if workspace_bytes > _WORKSPACE_LIMIT:
            raise UnsupportedCorrection(
                "This acquisition exceeds the correction fitting workspace limit"
            )
        plan = bffree_model._workspace_plan((len(mapping), h32, w32))
        if plan["estimated_peak_bytes"] + max(h, w) * 64 + h32 * 1024 > bffree_model.MAX_WORKING_BYTES:
            raise UnsupportedCorrection(
                "This acquisition exceeds the consensus fitting memory budget"
            )
        targets = sum(name in mapping for name in _BFFREE_CHANNELS)
        estimated_seconds = _estimate_duration_seconds(c, h, w, targets)
        return {
            "sizes": sizes,
            "dtype": dtype,
            "channel_names": names,
            "channel_mapping": mapping,
            "c": c,
            "h": h,
            "w": w,
            "h32": h32,
            "w32": w32,
            "workspace_bytes": workspace_bytes,
            "estimated_seconds": estimated_seconds,
        }


def initial_shading_eligibility(
    path: Path | str,
    *,
    selection: Any = None,
    window_session: Any = None,
) -> dict[str, Any]:
    """Metadata-only preflight deciding if an uncached ND2 should offer initial Shading Correction."""
    import os
    import stat as stat_mod

    from .cache import cache_container, newer_cache_format, resolve_existing_path
    from .convert import auto_tile, existing_cache_store
    from .platform_io import filesystem_path
    from .reader import PlaneSelection
    from .windows_fs import is_windows_name_surrogate_reparse

    raw_str = "" if path is None else str(path)
    expanded = Path(raw_str).expanduser() if raw_str.strip() else Path("")
    resolved_str = raw_str
    if raw_str.strip():
        try:
            resolved_path = expanded.resolve()
            resolved_str = str(resolved_path)
        except (OSError, RuntimeError, ValueError):
            resolved_path = expanded
            resolved_str = str(expanded)
    else:
        resolved_path = expanded
    name = expanded.name or Path(resolved_str).name or raw_str

    def _deny(reason: str) -> dict[str, Any]:
        return {
            "path": raw_str,
            "resolved_path": resolved_str,
            "name": name,
            "eligible": False,
            "estimated_seconds": None,
            "reason": reason,
        }

    try:
        if window_session is not None and getattr(window_session, "role", None) == "agent":
            return _deny("Agent windows cannot create shared pyramidal caches")
        if not raw_str.strip():
            return _deny("Empty path")
        if expanded.suffix.lower() != ".nd2":
            return _deny("Initial Shading Correction is available only for .nd2 files")
        lstat = os.lstat(filesystem_path(expanded))
        if stat_mod.S_ISLNK(lstat.st_mode) or is_windows_name_surrogate_reparse(lstat):
            return _deny("Shading Correction needs the original ND2 file, not a symlink")
        if not stat_mod.S_ISREG(lstat.st_mode):
            return _deny("Shading Correction needs a regular ND2 file")
        sel = selection if selection is not None else PlaneSelection()
        container = resolve_existing_path(cache_container(resolved_path, sel))
        if newer_cache_format(container) is not None:
            return _deny("A cache from a newer version already exists")
        if existing_cache_store(resolved_path, sel, read_only=True) is not None:
            return _deny("A pyramidal cache already exists")
        tile = auto_tile(container)
        meta = _inspect_bffree_initial_metadata(resolved_path, selection=sel, tile=tile)
        return {
            "path": raw_str,
            "resolved_path": resolved_str,
            "name": name,
            "eligible": True,
            "estimated_seconds": int(meta["estimated_seconds"]),
            "reason": "",
        }
    except Exception as exc:
        return _deny(str(exc) or type(exc).__name__)


def _prepare_initial_bffree_raw32(
    slide: Path,
    selection: Any,
    meta: dict[str, Any],
    directory: Path,
    before_stamp: tuple[int, int, int, int],
    on_progress: Callable[[float], None] | None = None,
) -> np.memmap:
    """Compute bounded 32x32 native block means for bffree target channels."""
    import nd2

    from .reader import plane_view

    c, h, w = int(meta["c"]), int(meta["h"]), int(meta["w"])
    h32, w32 = int(meta["h32"]), int(meta["w32"])
    dtype = np.dtype(meta["dtype"])
    indices = sorted(meta["channel_mapping"].values())
    raw32 = _new_map(directory / "raw32.npy", (len(indices), h32, w32))
    try:
        with nd2.ND2File(str(slide)) as reader:
            view, _ = plane_view(reader, selection)
            if tuple(view.shape) != (c, h, w) or np.dtype(view.dtype) != dtype:
                raise RuntimeError(f"{slide.name} metadata changed during preparation")
            for y in range(0, h, _BLOCK_ROWS):
                if _source_stamp(slide) != before_stamp:
                    raise RuntimeError(f"{slide.name} changed while building its cache")
                y_end = min(y + _BLOCK_ROWS, h)
                for x in range(0, w, _BLOCK_COLS):
                    x_end = min(x + _BLOCK_COLS, w)
                    for target, ci in enumerate(indices):
                        if _source_stamp(slide) != before_stamp:
                            raise RuntimeError(f"{slide.name} changed while building its cache")
                        block = np.array(view[ci, y:y_end, x:x_end], copy=True)
                        mean = _mean_blocks(block, 32)
                        raw32[
                            target,
                            y // 32 : y // 32 + mean.shape[0],
                            x // 32 : x // 32 + mean.shape[1],
                        ] = mean
                if on_progress is not None:
                    on_progress(min(1.0, y_end / h))
        raw32.flush()
        return raw32
    except BaseException:
        _close_maps([raw32])
        raise


def _metadata_for_state(state: Any, method="h") -> dict:
    """Read metadata only; every pixel continues through the registered root."""
    import nd2

    from .cache import fingerprints_match, quick_fingerprint

    path = Path(state.source_path)
    before = _source_stamp(path)
    fingerprint = quick_fingerprint(path)
    registered = state.manifest.get("source", {})
    if not all(key in registered for key in ("size", "mtime_ns", "quick_sha256")):
        raise UnsupportedCorrection(
            "The registered source identity is unavailable; reopen the original ND2"
        )
    if not fingerprints_match(registered, fingerprint):
        raise UnsupportedCorrection("The ND2 source changed; reopen the slide")
    with nd2.ND2File(str(path)) as reader:
        if getattr(reader, "is_legacy", False):
            raise UnsupportedCorrection(
                "Shading Correction requires a modern uncompressed ND2 file (legacy ND2 is unsupported)"
            )
        comp = getattr(reader.attributes, "compressionType", None)
        if comp is not None and str(comp) != "none":
            raise UnsupportedCorrection(
                f"Shading Correction requires an uncompressed ND2 file (found {comp})"
            )
        sizes = dict(reader.sizes)
        if bool(reader.is_rgb) or sizes.get("S", 1) != 1:
            raise UnsupportedCorrection("Shading Correction requires scalar channels")
        if any(value != 1 for axis, value in sizes.items() if axis not in ("C", "Y", "X", "S")):
            raise UnsupportedCorrection(
                "Shading Correction currently supports a single stitched frame"
            )
        if int(reader.attributes.sequenceCount) != 1:
            raise UnsupportedCorrection(
                "Shading Correction currently supports a single stitched frame"
            )
        names = [ch.channel.name for ch in reader.metadata.channels]
        displayed = [ch["label"] for ch in state.attrs["omero"]["channels"]]
        if names != displayed:
            raise UnsupportedCorrection(
                "The original ND2 channel order differs from the open slide"
            )
        mapping = _mapping(names, method)
        native = getattr(state.root, "raw_level0", state.root["0"])
        expected = (int(sizes.get("C", 1)), int(sizes["Y"]), int(sizes["X"]))
        if tuple(native.shape) != expected or np.dtype(reader.dtype) != np.dtype(native.dtype):
            raise UnsupportedCorrection(
                "The original ND2 pixels differ from the registered native root"
            )
        if method == "bffree":
            if _source_stamp(path) != before:
                raise UnsupportedCorrection("The ND2 source changed during metadata inspection")
            # Consensus receives no BF pixels, camera geometry, masks, or BF-derived
            # initialization. Available fluorescence supplies the evidence.
            return {"sizes": sizes, "dtype": str(native.dtype), "channel_names": names,
                    "channel_mapping": mapping, "source_stamp": before}
        raw = reader.unstructured_metadata(strip_prefix=False)
        picture = raw.get("ImageMetadataSeqLV|0", {}).get("SLxPictureMetadata", {})
        samples = picture.get("sPicturePlanes", {}).get("sSampleSetting", {})
        settings = []
        for i, name in enumerate(names):
            sample = samples.get("a" + str(i), {})
            fmt = sample.get("pCameraSetting", {}).get("FormatQuality", {}).get("fmtDesc", {})
            settings.append({"channel": name, "sensor_pixels_xy": fmt.get("sizeSensorPixels")})
        sensor = settings[mapping["BF"]]["sensor_pixels_xy"]
        if not isinstance(sensor, dict) or not all(
            isinstance(sensor.get(k), (int, float)) and math.isfinite(sensor[k]) and sensor[k] > 0
            for k in ("cx", "cy")
        ):
            raise UnsupportedCorrection("BF camera sensor dimensions are unavailable")
        if sizes["Y"] <= 1.5 * sensor["cy"] or sizes["X"] <= 1.5 * sensor["cx"]:
            raise UnsupportedCorrection(
                "The source does not contain enough stitched fields for Shading Correction"
            )
    if _source_stamp(path) != before:
        raise UnsupportedCorrection("The ND2 source changed during metadata inspection")
    return {
        "sizes": sizes,
        "dtype": str(native.dtype),
        "channel_names": names,
        "channel_mapping": mapping,
        "channel_acquisition_settings": settings,
        "source_stamp": before,
    }


def _mean_blocks(values: np.ndarray, factor: int) -> np.ndarray:
    """Float64 sums / true edge counts, cast once; fit keeps partial bins."""
    h, w = values.shape
    yy, xx = np.arange(0, h, factor), np.arange(0, w, factor)
    sums = np.add.reduceat(
        np.add.reduceat(values, xx, axis=1, dtype=np.float64), yy, axis=0, dtype=np.float64
    )
    areas = np.minimum(factor, h - yy)[:, None] * np.minimum(factor, w - xx)[None, :]
    return (sums / areas).astype(np.float32)


def _close_maps(arrays) -> None:
    for array in arrays:
        mmap = getattr(array, "_mmap", None)
        if mmap is not None:
            mmap.close()


def _new_map(path: Path, shape: tuple) -> np.memmap:
    return np.lib.format.open_memmap(path, mode="w+", dtype=np.float32, shape=shape)


def _block_geometry(state):
    """Align common cached chunks without allowing unbounded strip reads."""
    rows, cols = _BLOCK_ROWS, _BLOCK_COLS
    chunks = getattr(state.root["0"], "chunks", None)
    if isinstance(chunks, tuple) and len(chunks) == 3:
        cy, cx = chunks[-2:]
        if isinstance(cy, int) and 32 <= cy <= 1024 and cy % 32 == 0:
            rows = max(rows, cy)
        if isinstance(cx, int) and 32 <= cx <= _BLOCK_COLS and cx % 32 == 0:
            cols = (_BLOCK_COLS // cx) * cx
    return rows, cols


def _fit_model(raw8, raw32, metadata, output, check, progress):
    from .h_model import Unsupported, fit

    config = json.loads(Path(__file__).with_name("h_config.json").read_text(encoding="utf-8"))
    try:
        return fit(
            raw8,
            raw32,
            metadata,
            config,
            output,
            check=check,
            max_working_bytes=_FIT_MEMORY_LIMIT,
            progress=progress,
        )
    except Unsupported as exc:
        code = str(exc)
        raise UnsupportedCorrection(_model_limit_message(code), reason_code=code) from exc


def _prepare_inputs(state, directory: Path, read_native, check, progress):
    c, h, w = state.root["0"].shape
    rows, cols = _block_geometry(state)
    arrays = []
    try:
        raw8 = _new_map(directory / "raw8.npy", (c, -(-h // 8), -(-w // 8)))
        arrays.append(raw8)
        raw32 = _new_map(directory / "raw32.npy", (c, -(-h // 32), -(-w // 32)))
        arrays.append(raw32)
        for y in range(0, h, rows):
            check()
            for x in range(0, w, cols):
                for ci in range(c):
                    check()
                    block = read_native(ci, y, min(y + rows, h), x, min(x + cols, w))
                    for factor, array in ((8, raw8), (32, raw32)):
                        mean = _mean_blocks(block, factor)
                        array[
                            ci,
                            y // factor : y // factor + mean.shape[0],
                            x // factor : x // factor + mean.shape[1],
                        ] = mean
            progress(5 + 35 * min(y + rows, h) / h)
        raw8.flush()
        raw32.flush()
        return raw8, raw32
    except BaseException:
        _close_maps(arrays)
        raise


def _prepare_bffree_inputs(state, directory, mapping, read_native, check, progress):
    """Read only explicit fluorescence targets; preserve true partial-bin means."""
    _, h, w = state.root["0"].shape
    indices = sorted(mapping.values())
    raw32 = _new_map(directory / "raw32.npy", (len(indices), -(-h // 32), -(-w // 32)))
    rows, cols = _block_geometry(state)
    try:
        for y in range(0, h, rows):
            for x in range(0, w, cols):
                for target, ci in enumerate(indices):
                    check()
                    block = read_native(ci, y, min(y + rows, h), x, min(x + cols, w))
                    mean = _mean_blocks(block, 32)
                    raw32[target, y // 32:y // 32 + mean.shape[0],
                          x // 32:x // 32 + mean.shape[1]] = mean
            progress(5 + 35 * min(y + rows, h) / h)
        raw32.flush()
        return raw32
    except BaseException:
        _close_maps([raw32])
        raise


def _committed_status(state) -> dict:
    """The committed correction and generation, from the state's metadata only."""
    correction = state.manifest.get("h_correction") or {}
    indices = correction.get("channel_indices", [])
    names = state.attrs.get("omero", {}).get("channels", [])
    applied = bool(correction.get("applied"))
    model_schema = correction.get("model_schema")
    alg = algorithm_for_schema(model_schema) if applied else None
    alg_label = None
    if applied and model_schema:
        try:
            contract = contract_for_schema(model_schema)
            alg_label = contract.get("short_label") or contract.get("display_name")
        except KeyError:
            alg_label = None
    committed = {
        "applied": applied,
        "correction_id": correction.get("correction_id"),
        "channels": [names[i]["label"] for i in indices if 0 <= i < len(names)],
        "generation": state.generation,
        "model_schema": model_schema,
        "algorithm": alg,
        "algorithm_label": alg_label,
    }
    if applied:
        committed["method"] = correction.get("method", "h")
    return committed


def closed_status(state) -> dict:
    """Status of a slide that closed before it had a controller.

    The same "Slide closed" reply a closed controller gives, so a pane
    polling status sees one answer either way. Nothing here reads pixels:
    the slide's root may already be closed.
    """
    reason = "Slide closed"
    status = {
        "state": "cancelled", "supported": False, "reason": reason, "pct": 0,
        "operation": None, "frame": None, "method": "bffree",
        "methods": {method: {"supported": False, "reason": reason} for method in ("h", "bffree")},
        "algorithms": catalog_for_ui(),
        "default_algorithm": DEFAULT_CANDIDATE_ALGORITHM,
    }
    status.update(_committed_status(state))
    status.update(estimated_seconds=None, elapsed_seconds=0, eta_seconds=None, can_cancel=False)
    return status


class ShadingCorrectionController:
    """One asynchronous, source-bound cache transaction for an open slide."""

    def __init__(self, state):
        self.state = state
        self.generation = state.generation
        self._lock = threading.RLock()
        self._cancel = threading.Event()
        self._thread = None
        self._closed = False
        self._started_at = self._finished_at = None
        self._methods = {method: {"supported": not bool(reason), "reason": reason}
                         for method in ("h", "bffree")
                         for reason in [_basic_reason(state, method)]}
        supported = any(item["supported"] for item in self._methods.values())
        reason = "" if supported else self._methods["h"]["reason"]
        estimate_method = "bffree" if self._methods["bffree"]["supported"] else "h"
        self._estimated_seconds = _estimated_seconds(state, estimate_method) if supported else None
        self._status = {
            "state": "unsupported" if reason else "idle", "supported": not bool(reason),
            "reason": reason, "pct": 0, "operation": None, "frame": None, "method": "bffree",
            "methods": self._methods,
            "algorithms": catalog_for_ui(),
            "default_algorithm": DEFAULT_CANDIDATE_ALGORITHM,
        }
        self._sync_committed()
        if self._status["applied"] and not reason:
            self._status.update(state="ready", pct=100)

    def _sync_committed(self):
        self._status.update(_committed_status(self.state))

    def status(self) -> dict:
        with self._lock:
            active = self._status["state"] in _ACTIVE
            thread_alive = bool(self._thread and self._thread.is_alive())
            can_refresh = not active and not self._closed and not thread_alive
        if can_refresh:
            refresh = getattr(self.state, "refresh_pyramid", None)
            if refresh is not None:
                try:
                    refresh()
                except Exception:
                    pass
        admitted = (
            check()
            if callable(check := getattr(self.state, "is_admitted", None))
            else not getattr(getattr(self.state, "busy", None), "closed", False)
        )
        with self._lock:
            now_active = self._status["state"] in _ACTIVE
            now_thread_alive = bool(self._thread and self._thread.is_alive())
            if not (active or now_active or thread_alive or now_thread_alive or not admitted):
                old_generation = self._status.get("generation")
                self._sync_committed()
                if old_generation != self.state.generation and not self._closed:
                    self.generation = self.state.generation
                    self._status.update(
                        state="ready" if self._status["applied"] else "idle",
                        reason="",
                        pct=100 if self._status["applied"] else 0,
                        operation=None,
                    )
            result = json.loads(json.dumps(self._status))
            estimate = self._estimated_seconds
            if result["applied"] and estimate is not None:
                # Rebuild avoids model fitting; use the same conservative I/O estimate.
                estimate = max(30, math.ceil(estimate * 0.75 / 15) * 15)
            result["estimated_seconds"] = estimate if result["supported"] else None
            elapsed = (0 if self._started_at is None else
                       max(0, (self._finished_at or time.monotonic()) - self._started_at))
            result["elapsed_seconds"] = round(elapsed, 1)
            pct = result["pct"]
            result["eta_seconds"] = (round(elapsed * (100 - pct) / pct)
                if result["state"] in _ACTIVE and pct >= 5 and elapsed >= 2 else None)
            result["can_cancel"] = result["state"] in _ACTIVE - {"publishing"}
            return result

    def _update(self, event, **values):
        with self._lock:
            if event is self._cancel and not self._closed and not event.is_set():
                self._status.update(values)
                if self._status["state"] not in _ACTIVE:
                    self._finished_at = time.monotonic()

    def start(
        self,
        method="bffree",
        experimental_confirmed=False,
        *,
        algorithm: str | None = None,
        replace_existing: bool = False,
    ):
        if method not in ("h", "bffree"):
            raise ValueError("Unknown Shading Correction method")
        # Retain the preview keyword for callers; Consensus is the adopted default.
        if not isinstance(experimental_confirmed, bool):
            raise ValueError("Experimental confirmation must be a boolean")
        if not isinstance(replace_existing, bool):
            raise ValueError("replace_existing must be a boolean")
        if algorithm is not None:
            if method != "bffree":
                raise ValueError("Algorithm selection applies only to BF-free Shading Correction")
            if not isinstance(algorithm, str) or algorithm not in VALID_BFFREE_ALGORITHMS:
                raise ValueError("Unknown BF-free Shading Correction algorithm")
        if algorithm is None and not replace_existing:
            return self._start("apply", method)
        return self._start("apply", method, algorithm=algorithm, replace_existing=replace_existing)

    def revoke(self):
        return self._start("revoke")

    def _start(
        self,
        operation,
        method="h",
        *,
        algorithm: str | None = None,
        replace_existing: bool = False,
    ):
        self.status()  # Observe another window's committed cache first.
        with self._lock:
            lingering = (
                self._thread
                if (self._status["state"] not in _ACTIVE and self._thread and self._thread.is_alive())
                else None
            )
        if lingering is not None and lingering is not threading.current_thread():
            lingering.join(timeout=5.0)
        with self._lock:
            if self._closed:
                raise ValueError("This slide's Shading Correction controller is closed")
            if self._status["state"] in _ACTIVE or (self._thread and self._thread.is_alive()):
                return self.status()
            if not self._status["supported"]:
                return self.status()
            if operation == "apply" and not self._methods[method]["supported"]:
                raise ValueError(self._methods[method]["reason"])
            if operation == "revoke" and not self._status["applied"]:
                raise ValueError("There is no applied Shading Correction to revoke")
            if operation == "apply" and self._status["applied"] and not replace_existing:
                raise ValueError("Revoke the applied correction first")
            self.generation = self.state.generation
            self._cancel = threading.Event()
            self._started_at, self._finished_at = time.monotonic(), None
            self._status.update(state="preparing" if operation == "apply" else "rebuilding",
                                operation=operation, reason="", pct=0)
            if operation == "apply":
                self._status["method"] = method
            self._status.pop("channel_results", None)
            self._status.pop("reason_code", None)
            self._thread = threading.Thread(
                target=self._run,
                args=(self._cancel, operation, method, algorithm, replace_existing),
                daemon=True,
                name="h-correction",
            )
            self._thread.start()
            return self.status()

    def cancel(self):
        with self._lock:
            if self._status["state"] in _ACTIVE - {"publishing"}:
                self._cancel.set()
                self._finished_at = time.monotonic()
                self._status.update(state="cancelled", reason="Pyramid replacement cancelled")
            return self.status()

    def close(self):
        with self._lock:
            self._closed = True
            if self._status["state"] != "publishing":
                self._cancel.set()
            self._finished_at = time.monotonic()
            self._status.update(state="cancelled", reason="Slide closed")

    def _run(
        self,
        event,
        operation,
        method="h",
        algorithm: str | None = None,
        replace_existing: bool = False,
    ):
        from .h_persistence import PreparationCancelled, prepare_apply, prepare_revoke

        temporary = model = replacement = None
        inputs = []
        stamp = None

        def check():
            if event.is_set() or self._closed:
                raise _Cancelled()

        def check_source():
            check()
            if self.state.generation != self.generation or (
                    stamp is not None and _source_stamp(Path(self.state.source_path)) != stamp):
                raise UnsupportedCorrection("The ND2 source changed; reopen the slide")

        def read_native(ci, y0, y1, x0, x1):
            check_source()
            with self.state.busy:
                check()
                native = getattr(self.state.root, "raw_level0", self.state.root["0"])
                return np.array(native[ci, y0:y1, x0:x1], copy=True)

        try:
            check()
            if operation == "revoke":
                replacement = prepare_revoke(self.state, event,
                    lambda fraction: self._update(event, pct=round(95 * fraction)))
            else:
                meta = (_metadata_for_state(self.state, "bffree") if method == "bffree"
                        else _metadata_for_state(self.state))
                stamp = tuple(meta["source_stamp"])
                check_source()
                c, h, w = self.state.root["0"].shape
                estimated = c * (-(-h // 8) * -(-w // 8) + -(-h // 32) * -(-w // 32)) * 4 + 16 * 1024**2
                if method == "bffree":
                    estimated = len(meta["channel_mapping"]) * -(-h // 32) * -(-w // 32) * 4 + 16 * 1024**2
                if estimated > _WORKSPACE_LIMIT:
                    raise UnsupportedCorrection("This acquisition exceeds the correction fitting workspace limit")
                temporary = tempfile.TemporaryDirectory(prefix="nd2wsi-h-")
                directory = Path(temporary.name)
                if shutil.disk_usage(directory).free < estimated + 256 * 1024**2:
                    raise UnsupportedCorrection("There is insufficient temporary space for Shading Correction")
                if method == "bffree":
                    raw32 = _prepare_bffree_inputs(self.state, directory, meta["channel_mapping"],
                        read_native, check_source, lambda pct: self._update(event, pct=round(pct)))
                    inputs = [raw32]
                else:
                    raw8, raw32 = _prepare_inputs(self.state, directory, read_native, check_source,
                        lambda pct: self._update(event, pct=round(pct)))
                    inputs = [raw8, raw32]
                check_source()
                self._update(event, state="fitting", pct=40)
                if method == "bffree":
                    from .bffree_model import Unsupported, fit
                    fit_meta = {key: meta[key] for key in ("sizes", "channel_names", "channel_mapping")}
                    fit_meta["sizes"] = {axis: meta["sizes"][axis] for axis in ("Y", "X")}
                    fit_kwargs: dict[str, Any] = {
                        "check": check,
                        "progress": lambda fraction: self._update(event, pct=round(40 + 15 * fraction)),
                    }
                    if algorithm is not None:
                        fit_kwargs["algorithm"] = algorithm
                    try:
                        model, result = fit(raw32, fit_meta, directory / "model.npz", **fit_kwargs)
                    except Unsupported as exc:
                        raise UnsupportedCorrection(str(exc), reason_code="bffree_working_memory_limit") from exc
                else:
                    model, result = _fit_model(raw8, raw32, meta, directory / "model.npz", check,
                        lambda fraction: self._update(event, pct=round(40 + 15 * fraction)))
                _close_maps(inputs)
                inputs = []
                for name in ("raw8.npy", "raw32.npy"):
                    (directory / name).unlink(missing_ok=True)
                check_source()
                self._update(event, channel_results=result["selected"])
                if not any(model.enabled):
                    if replace_existing and self._status.get("applied"):
                        self._sync_committed()
                        self._update(
                            event,
                            state="ready",
                            pct=100,
                            operation=None,
                            reason="Selected algorithm found no supported shading pattern; current correction kept",
                        )
                    else:
                        self._update(event, state="unchanged", pct=100,
                                     reason=("No supported shading correction was found"
                                             if method == "bffree" else
                                             "No reproducible, valid FITC/CY3/BF correction was found"))
                    return
                self._update(event, state="preparing_display", pct=55)

                def apply_progress(fraction: float) -> None:
                    self._update(event, pct=round(55 + 40 * fraction))

                if replace_existing:
                    replacement = prepare_apply(
                        self.state, model, result, event, apply_progress, allow_replace=True
                    )
                else:
                    replacement = prepare_apply(self.state, model, result, event, apply_progress)
            check_source()
            with self._lock:
                check()
                self._status.update(state="publishing", pct=98)
            self.state.replace_pyramid(replacement)
            with self._lock:
                self.generation = self.state.generation
                self._sync_committed()
                self._status.update(state="ready" if operation == "apply" else "idle", pct=100,
                                    reason="", operation=None)
                self._finished_at = time.monotonic()
        except (_Cancelled, PreparationCancelled):
            with self._lock:
                if event is self._cancel:
                    self._status.update(state="cancelled",
                        reason="Slide closed" if self._closed else "Pyramid replacement cancelled")
        except UnsupportedCorrection as exc:
            if operation == "apply":
                with self._lock:
                    self._methods[method] = {"supported": False, "reason": str(exc)}
            self._update(event, state="unsupported",
                         supported=any(item["supported"] for item in self._methods.values()), reason=str(exc),
                         reason_code=exc.reason_code)
        except Exception as exc:
            self._update(event, state="failed", reason=f"{type(exc).__name__}: {exc}")
        finally:
            _close_maps(inputs)
            if replacement is not None:
                try:
                    replacement.close()
                except OSError:
                    pass
            if model is not None and getattr(model, "data", None) is not None:
                try:
                    model.data.close()
                except OSError:
                    pass
            if temporary is not None:
                try:
                    temporary.cleanup()
                except OSError:
                    pass
