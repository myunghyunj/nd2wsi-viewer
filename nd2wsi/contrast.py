"""Robust display-only contrast; never modifies acquisition pixels."""
from __future__ import annotations

import math

import numpy as np

_FAST_BINCOUNT_DTYPES = (np.dtype(np.uint8), np.dtype(np.uint16))


def _percentile_from_cumsum(cum: np.ndarray, total: int, q_pct: float) -> float:
    """Exact NumPy linear-interpolation percentile from a nonnegative integer CDF."""
    v = (q_pct / 100.0) * (total - 1)
    i = int(math.floor(v))
    j = int(math.ceil(v))
    si = float(int(np.searchsorted(cum, i, side="right")))
    if i == j:
        return si
    sj = float(int(np.searchsorted(cum, j, side="right")))
    return si + (v - i) * (sj - si)


def auto_window_from_bincount(
    counts: np.ndarray,
    *,
    dtype,
    background_mode: bool = True,
    rgb: bool = False,
) -> tuple[float, float]:
    """Exact ``auto_window`` over precomputed ``0..max`` integer counts."""
    dtype = np.dtype(dtype)
    limits = np.iinfo(dtype)
    total = int(counts.sum())
    if total <= 0:
        return 0.0, 1.0
    nz = np.flatnonzero(counts)
    minimum = float(int(nz[0]))
    if counts[0] > 0 and total > int(counts[0]):
        sample_counts = counts.copy()
        sample_counts[0] = 0
        nz_sample = nz[1:]
        n_sample = total - int(counts[0])
    else:
        sample_counts = counts
        nz_sample = nz
        n_sample = total
    cum = np.cumsum(sample_counts, dtype=np.int64)
    low = _percentile_from_cumsum(cum, n_sample, 0.1)
    high = _percentile_from_cumsum(cum, n_sample, 99.5)
    origin = float(int(nz_sample[0]))
    sample_max = float(int(nz_sample[-1]))
    if rgb and minimum >= 0:
        low = 0.0
    elif minimum == 0 and origin == sample_max:
        low = 0.0
    elif background_mode and high > origin:
        mask = (nz_sample >= origin) & (nz_sample <= high)
        inside_codes = nz_sample[mask].astype(np.float64)
        inside_weights = sample_counts[nz_sample[mask]]
        hist_counts, edges = np.histogram(
            (inside_codes - origin) / (high - origin),
            bins=256,
            range=(0.0, 1.0),
            weights=inside_weights,
        )
        mode = origin + float(edges[int(np.argmax(hist_counts))]) * (high - origin)
        if mode < low + 0.70 * (high - low):
            low = max(low, mode)
    if high <= low:
        high = low + 1.0
    high = min(float(limits.max), high)
    low = max(float(limits.min), min(low, high - 1.0))
    return low, high


def auto_window(
    channel: np.ndarray, *, dtype=None, background_mode: bool = True, rgb: bool = False,
) -> tuple[float, float]:
    """A sampled background-to-99.5% display window.

    For nonnegative images, zero padding does not determine the percentiles.
    Saturated values remain in the estimate: a bright-field background can
    legitimately occupy the sensor ceiling. A percentile limits the influence
    of rare bright pixels without claiming to identify biological artifacts.
    RGB callers pool the components and use zero as black to share one gain.
    """
    arr = np.asarray(channel)
    target_dtype = np.dtype(dtype if dtype is not None else arr.dtype)
    if arr.dtype in _FAST_BINCOUNT_DTYPES and target_dtype in _FAST_BINCOUNT_DTYPES:
        flat = arr.ravel()
        if not flat.size:
            return 0.0, 1.0
        max_code = int(np.iinfo(arr.dtype).max)
        counts = np.bincount(flat, minlength=max_code + 1)
        return auto_window_from_bincount(
            counts, dtype=target_dtype, background_mode=background_mode, rgb=rgb
        )
    values = arr.ravel()
    dtype = target_dtype
    values = values[np.isfinite(values)].astype(np.float64, copy=False)
    discrete = np.issubdtype(dtype, np.integer) or np.issubdtype(dtype, np.bool_)
    limits = np.iinfo(dtype) if np.issubdtype(dtype, np.integer) else None
    if not values.size:
        return 0.0, 1.0
    minimum = float(values.min())
    sample = values[values > 0] if minimum == 0 and np.any(values > 0) else values
    low, high = (float(v) for v in np.percentile(sample, [0.1, 99.5]))
    origin = float(sample.min())
    if rgb and minimum >= 0:
        low = 0.0
    elif minimum == 0 and origin == float(sample.max()):
        # Sparse, constant-valued foreground must not become the black point.
        low = 0.0
    elif background_mode and high > origin:
        # Exclude tails rather than piling clipped pixels into the edge bin.
        inside = sample[(sample >= origin) & (sample <= high)]
        counts, edges = np.histogram((inside - origin) / (high - origin), bins=256,
                                    range=(0.0, 1.0))
        mode = origin + float(edges[int(np.argmax(counts))]) * (high - origin)
        if mode < low + 0.70 * (high - low):
            low = max(low, mode)
    width = 1.0 if discrete else max(1.0, abs(low), abs(high)) * np.finfo(float).eps * 256
    if high <= low:
        high = low + width
    if limits is not None:
        high = min(float(limits.max), high)
        low = max(float(limits.min), min(low, high - 1.0))
    elif np.issubdtype(dtype, np.bool_):
        low, high = 0.0, 1.0
    return low, high
