"""Adopted BF-free 2D quadrature harmonic + dark-pedestal shading correction.

Implements ``qhd_2d_affine`` (``BF_free_qhd_2d_affine/1``), fitted strictly on
32x32 target fluorescence block means without reading BF pixels or external
camera priors, and keeping DAPI as exact identity:
  - Conservative empty-glass sCMOS dark-pedestal estimation (requiring 2D
    contiguous locally-flat background clusters and physical pedestal bounds).
  - Independent X/Y patch-Welch harmonic period discovery with stage-tilt
    coherence and left/right frequency-drift rejection gates.
  - 2D waveform-locked quadrature (cos/sin) phase-tracking harmonic
    demodulation with 32-px box sinc deconvolution, 2D tile-corner cross modes,
    and GIL-releasing, bit-exact subcrop-invariant C2 bicubic patch splines.
"""
from __future__ import annotations

import copy
import json
import math
import operator
import warnings
import zipfile
from pathlib import Path
from typing import Any

import numpy as np
from scipy.interpolate import CubicSpline
from scipy.linalg import cho_factor, cho_solve
from scipy.ndimage import (
    distance_transform_edt,
    gaussian_filter,
    gaussian_filter1d,
    maximum_filter,
    median_filter,
    minimum_filter,
)
from scipy.optimize import minimize_scalar
from scipy.signal import detrend, find_peaks

from .bffree_consensus_math import cancellation, checkpoint
from .bffree_serialization import QHD_2D_AFFINE_SCHEMA, contract_for_schema

SCHEMA = QHD_2D_AFFINE_SCHEMA
FIELD_NAMES = frozenset(
    (
        "model_schema",
        "channel_indices",
        "channel_names",
        "enabled",
        "native_shape_yx",
        "downsample",
        "prediction_json",
    )
)
DOWNSAMPLE = 32
MAX_MODEL_BYTES = 32 * 1024**2
GAIN_MIN = 0.5
GAIN_MAX = 2.0
_ROW_CHUNK = 256


def frozen_qhd_config(schema: str = QHD_2D_AFFINE_SCHEMA) -> dict[str, Any]:
    contract = contract_for_schema(schema)
    return {
        "family": contract["method"],
        "candidate_id": contract["algorithm"],
        "display_name": contract["display_name"],
        "port_version": 1,
        "downsample": DOWNSAMPLE,
        "gain_bounds": [GAIN_MIN, GAIN_MAX],
        "dapi_policy": "exact_identity",
        "bf_policy": "never_read",
        "restoration_formula": (
            "raw / G when dark_offset == 0 else max(dark_offset + (raw - dark_offset) / G, 0) on raw > 0"
        ),
    }


def _integer(value: Any, label: str) -> int:
    if isinstance(value, (bool, np.bool_)):
        raise ValueError(f"{label} must be an integer")
    try:
        return operator.index(value)
    except TypeError as exc:
        raise ValueError(f"{label} must be an integer") from exc


def _finite_array(value: Any, *, ndim: int | None = None) -> np.ndarray:
    arr = np.asarray(value, dtype=np.float64)
    if arr.dtype.kind not in "iuf" or not np.isfinite(arr).all():
        raise ValueError("Nonfinite or non-real QHD shading model array")
    if ndim is not None and arr.ndim != ndim:
        raise ValueError(f"Expected {ndim}-D array in QHD shading model")
    return arr


def _archive_budget(path: Any, limit: int) -> None:
    position = path.tell() if hasattr(path, "read") else None
    try:
        with zipfile.ZipFile(path) as archive:
            entries = archive.infolist()
            if (
                len(entries) != len(FIELD_NAMES)
                or {entry.filename for entry in entries} != {name + ".npy" for name in FIELD_NAMES}
                or sum(entry.file_size for entry in entries) > limit
            ):
                raise ValueError("Unsupported or oversized QHD shading model archive")
    except zipfile.BadZipFile as exc:
        raise ValueError("Invalid QHD shading model archive") from exc
    finally:
        if position is not None:
            path.seek(position)


class BicubicPatchSpline2D:
    """Immutable, lock-free, bit-exact subcrop-invariant C2 natural bicubic tensor spline."""

    def __init__(self, grid_ys: np.ndarray, grid_xs: np.ndarray, values: np.ndarray) -> None:
        gy = np.asarray(grid_ys, dtype=np.float64)
        gx = np.asarray(grid_xs, dtype=np.float64)
        val = np.asarray(values, dtype=np.float64)
        if gy.ndim != 1 or gx.ndim != 1 or val.shape != (len(gy), len(gx)) or min(val.shape) < 1:
            raise ValueError("Invalid 2D spline knot grid geometry")
        if len(gy) > 1 and np.any(np.diff(gy) <= 0):
            raise ValueError("Spline y-knots must be strictly increasing")
        if len(gx) > 1 and np.any(np.diff(gx) <= 0):
            raise ValueError("Spline x-knots must be strictly increasing")

        if len(gy) == 1:
            gy = np.array([gy[0], gy[0] + 1.0], dtype=np.float64)
            val = np.vstack([val, val])
        if len(gx) == 1:
            gx = np.array([gx[0], gx[0] + 1.0], dtype=np.float64)
            val = np.hstack([val, val])

        ny, nx = val.shape
        if ny >= 3:
            cy = CubicSpline(gy, val, axis=0, bc_type="natural").c  # (4_y, ny-1, nx)
        else:
            cy = np.zeros((4, 1, nx), dtype=np.float64)
            cy[2, 0, :] = (val[1, :] - val[0, :]) / max(float(gy[1] - gy[0]), 1e-12)
            cy[3, 0, :] = val[0, :]

        if nx >= 3:
            cxy = CubicSpline(gx, cy, axis=-1, bc_type="natural").c  # (4_x, nx-1, 4_y, ny-1)
        else:
            cxy = np.zeros((4, 1, 4, ny - 1), dtype=np.float64)
            cxy[2, 0, :, :] = (cy[:, :, 1] - cy[:, :, 0]) / max(float(gx[1] - gx[0]), 1e-12)
            cxy[3, 0, :, :] = cy[:, :, 0]

        self.gy = np.ascontiguousarray(gy)
        self.gx = np.ascontiguousarray(gx)
        # Shape: (ny - 1, nx - 1, 4_y, 4_x)
        self._patch = np.ascontiguousarray(cxy.transpose(3, 1, 2, 0), dtype=np.float64)

    def __call__(self, ys: np.ndarray, xs: np.ndarray) -> np.ndarray:
        ys_f = np.asarray(ys, dtype=np.float64)
        xs_f = np.asarray(xs, dtype=np.float64)
        h, w = len(ys_f), len(xs_f)
        if h == 0 or w == 0:
            return np.empty((h, w), dtype=np.float64)
        ny1, nx1 = self._patch.shape[:2]
        yc = np.clip(ys_f, self.gy[0], self.gy[-1])
        xc = np.clip(xs_f, self.gx[0], self.gx[-1])
        iy = np.clip(np.searchsorted(self.gy, yc, side="right") - 1, 0, ny1 - 1)
        ix = np.clip(np.searchsorted(self.gx, xc, side="right") - 1, 0, nx1 - 1)
        dy = yc - self.gy[iy]
        dx = xc - self.gx[ix]
        y_cuts = np.concatenate(([0], np.flatnonzero(np.diff(iy)) + 1, [h]))
        x_cuts = np.concatenate(([0], np.flatnonzero(np.diff(ix)) + 1, [w]))
        out = np.empty((h, w), dtype=np.float64)
        for r in range(len(y_cuts) - 1):
            ya, yb_i = int(y_cuts[r]), int(y_cuts[r + 1])
            py = int(iy[ya])
            dy_s = dy[ya:yb_i, None]
            for c in range(len(x_cuts) - 1):
                xa, xb_i = int(x_cuts[c]), int(x_cuts[c + 1])
                p44 = self._patch[py, int(ix[xa])]
                yc4 = ((p44[0] * dy_s + p44[1]) * dy_s + p44[2]) * dy_s + p44[3]
                dx_s = dx[None, xa:xb_i]
                dest = out[ya:yb_i, xa:xb_i]
                np.multiply(yc4[:, 0:1], dx_s, out=dest)
                np.add(dest, yc4[:, 1:2], out=dest)
                np.multiply(dest, dx_s, out=dest)
                np.add(dest, yc4[:, 2:3], out=dest)
                np.multiply(dest, dx_s, out=dest)
                np.add(dest, yc4[:, 3:4], out=dest)
        return out


def bin32_centers(native_length: int, factor: int = DOWNSAMPLE) -> np.ndarray:
    starts = np.arange(0, int(native_length), int(factor), dtype=np.float64)
    ends = np.minimum(starts + float(factor), float(native_length))
    return 0.5 * (starts + ends - 1.0)


def discrete_sinc_32(freq_cyc_per_native_px: float, factor: int = DOWNSAMPLE) -> float:
    f = abs(float(freq_cyc_per_native_px))
    if f < 1e-12:
        return 1.0
    f = min(f, 0.34 / float(factor))
    denom = float(factor) * math.sin(math.pi * f)
    if abs(denom) < 1e-15:
        return 1.0
    return float(math.sin(math.pi * float(factor) * f) / denom)


def smootherstep_c2(t: np.ndarray) -> np.ndarray:
    u = np.clip(np.asarray(t, dtype=np.float64), 0.0, 1.0)
    return u * u * u * (10.0 + u * (-15.0 + 6.0 * u))


def fast_exp_gain(scale: float, g_log: np.ndarray) -> np.ndarray:
    x = np.clip(g_log, -0.76, 0.76)
    e = 1.0 + x * (
        1.0
        + x
        * (
            0.5
            + x
            * (
                (1.0 / 6.0)
                + x * ((1.0 / 24.0) + x * ((1.0 / 120.0) + x * ((1.0 / 720.0) + x * (1.0 / 5040.0))))
            )
        )
    )
    return np.clip(float(scale) * e, GAIN_MIN, GAIN_MAX)


def apply_affine_shading_correction(
    raw_tile: np.ndarray,
    gain_tile: np.ndarray,
    dark_offset: float = 0.0,
) -> np.ndarray:
    d = float(dark_offset)
    if d <= 0.0:
        return np.asarray(np.asarray(raw_tile, dtype=np.float64) / np.asarray(gain_tile, dtype=np.float64), dtype=np.float32)
    r64 = np.asarray(raw_tile, dtype=np.float64)
    g64 = np.asarray(gain_tile, dtype=np.float64)
    out = np.maximum(d + (r64 - d) / g64, 0.0)
    return np.where(r64 > 0.0, out, 0.0).astype(np.float32)


def normalized_conv_2d(
    values: np.ndarray,
    weights: np.ndarray,
    sigma_yx: tuple[float, float] | float,
) -> np.ndarray:
    checkpoint()
    v = np.asarray(values, dtype=np.float64)
    w = np.maximum(np.asarray(weights, dtype=np.float64), 0.0)
    num = gaussian_filter(v * w, sigma=sigma_yx, mode="nearest")
    den = gaussian_filter(w, sigma=sigma_yx, mode="nearest")
    fallback = float(np.sum(v * w) / max(float(np.sum(w)), 1e-12))
    return np.where(den > 1e-6, num / np.maximum(den, 1e-12), fallback)


def compute_support_taper_2d(
    fg_mask: np.ndarray,
    period_bins: float,
    inner_periods: float = 0.60,
    outer_periods: float = 1.60,
) -> np.ndarray:
    checkpoint()
    fg = np.asarray(fg_mask, dtype=bool)
    if fg.all() or not fg.any():
        return np.ones(fg.shape, dtype=np.float64)
    dist_bins = distance_transform_edt(~fg)
    dist_periods = dist_bins / max(float(period_bins), 4.0)
    t = (outer_periods - dist_periods) / max(outer_periods - inner_periods, 1e-6)
    return smootherstep_c2(t)


def estimate_conservative_dark_pedestal(img32: np.ndarray) -> tuple[float, np.ndarray, dict[str, float]]:
    """Estimate additive camera dark pedestal D_c >= 0 from 32x32 overview bins.

    Requires genuine 2D contiguous locally-flat empty-glass background clusters
    within physical sCMOS offset bounds and well below foreground intensity, so
    periodic wave troughs on full-FOV tissue or elevated ExM hydrogel baselines
    are never mistaken for an electronic pedestal.
    """
    checkpoint()
    a = np.asarray(img32, dtype=np.float64)
    pos = np.isfinite(a) & (a > 0.0)
    if int(pos.sum()) < 64:
        return 0.0, pos, {"mode": "empty", "dark_offset": 0.0}

    vals = a[pos]
    q005, q50, q90 = np.percentile(vals, [0.5, 50.0, 90.0])
    dyn = q90 - q005
    is_u8_scale = q90 <= 255.0
    min_pedestal = max(4.0, 0.04 * q90) if is_u8_scale else 15.0
    max_pedestal = 45.0 if is_u8_scale else 500.0
    if q005 <= min_pedestal or q005 > max_pedestal or dyn < 1.25 * q005:
        return 0.0, pos, {"mode": "no_pedestal_contrast", "dark_offset": 0.0}

    local_span = maximum_filter(a, size=3, mode="nearest") - minimum_filter(a, size=3, mode="nearest")
    bg_cand = pos & (a <= q005 + 0.045 * dyn) & (local_span <= max(3.0, 0.04 * dyn))
    fg_cand = pos & (a >= q50)
    bg_frac = float(bg_cand.sum()) / float(pos.sum())
    if bg_frac < 0.020 or int(bg_cand.sum()) < 16 or int(fg_cand.sum()) < 32:
        return 0.0, pos, {"mode": "no_empty_glass_cluster", "dark_offset": 0.0}

    bg_vals = a[bg_cand]
    bg_med = float(np.median(bg_vals))
    bg_mad = 1.4826 * float(np.median(np.abs(bg_vals - bg_med)))
    if bg_mad > 0.045 * bg_med + min(4.0, 0.02 * dyn):
        return 0.0, pos, {"mode": "floor_not_flat", "dark_offset": 0.0}

    smooth_fg = normalized_conv_2d(a, fg_cand.astype(np.float64), sigma_yx=5.0)
    osc_bg = float(np.median(local_span[bg_cand] / np.maximum(bg_med, 1e-3)))
    osc_fg = float(np.median(np.abs(a[fg_cand] - smooth_fg[fg_cand]) / np.maximum(smooth_fg[fg_cand], 1e-3)))
    if osc_fg <= 1e-5 or osc_bg > 0.45 * osc_fg:
        return 0.0, pos, {"mode": "floor_is_modulated_tissue", "dark_offset": 0.0}

    d_hat = max(0.0, bg_med)
    fg_thr = bg_med + max(4.5 * bg_mad, 0.025 * dyn)
    fg_mask = pos & (a > fg_thr)
    if float(fg_mask.sum()) < 0.08 * float(pos.sum()):
        fg_mask = pos & (a > bg_med + 2.0 * bg_mad)
    return d_hat, fg_mask, {"mode": "empty_glass_pedestal", "dark_offset": d_hat}


def _clean_inlier_mask(img: np.ndarray, d_c: float, fg: np.ndarray) -> np.ndarray:
    """Exclude localized dark fiducial marks or dead voids without dropping bimodal background."""
    fg_b = np.asarray(fg, dtype=bool)
    n_fg = int(fg_b.sum())
    if n_fg < 64:
        return fg_b
    a = np.asarray(img, dtype=np.float64)
    vals = np.maximum(a[fg_b] - float(d_c), 1e-6)
    log_v = np.log(vals)
    med_l = float(np.median(log_v))
    mad_l = 1.4826 * float(np.median(np.abs(log_v - med_l)))
    dark_thr = med_l - max(0.85, 4.5 * mad_l)
    log_all = np.log(np.maximum(a - float(d_c), 1e-6))
    clean = fg_b & (log_all >= dark_thr)
    if int(clean.sum()) >= int(0.70 * n_fg):
        return clean
    return fg_b


def _winsorize_1d(arr: np.ndarray, mask: np.ndarray | None = None, k_mad: float = 4.0) -> np.ndarray:
    a = np.asarray(arr, dtype=np.float64)
    vals = a[mask] if (mask is not None and np.any(mask)) else a
    if vals.size < 8:
        return a.copy()
    med = float(np.median(vals))
    mad = max(1.4826 * float(np.median(np.abs(vals - med))), 1e-6)
    return np.clip(a - med, -k_mad * mad, k_mad * mad)


def _strip_profiles_along_axis(
    log_img: np.ndarray,
    fg_mask: np.ndarray,
    axis: str,
    n_strips: int = 8,
) -> tuple[list[np.ndarray], list[np.ndarray], list[float]]:
    checkpoint()
    img = log_img if axis == "x" else log_img.T
    msk = fg_mask if axis == "x" else fg_mask.T
    h_orth, w_per = img.shape
    n_s = max(2, min(int(n_strips), max(2, h_orth // 4)))
    edges = np.linspace(0, h_orth, n_s + 1, dtype=int)
    profiles: list[np.ndarray] = []
    valid_masks: list[np.ndarray] = []
    strip_centers: list[float] = []
    hp_win = min(max(31, (w_per // 3) | 1), 129)

    for b in range(n_s):
        r0, r1 = int(edges[b]), int(edges[b + 1])
        if r1 - r0 < 2:
            continue
        sub = img[r0:r1, :]
        m_sub = msk[r0:r1, :]
        if float(m_sub.mean()) < 0.16:
            continue
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            prof = np.nanmedian(np.where(m_sub, sub, np.nan), axis=0)
        fin = np.isfinite(prof)
        if float(fin.mean()) < 0.30 or int(fin.sum()) < 22:
            continue
        if fin.all():
            macro = median_filter(prof, size=hp_win, mode="nearest")
            p_hp = detrend(prof - macro, type="linear")
            sup = np.ones(w_per, dtype=bool)
        elif float(fin.mean()) >= 0.65:
            idx = np.arange(w_per, dtype=np.float64)
            prof_i = np.interp(idx, idx[fin], prof[fin])
            macro = median_filter(prof_i, size=hp_win, mode="nearest")
            p_hp = np.where(fin, prof_i - macro, 0.0)
            p_hp[fin] = detrend(p_hp[fin], type="linear")
            sup = fin.copy()
        else:
            p_hp = np.zeros(w_per, dtype=np.float64)
            sup = np.zeros(w_per, dtype=bool)
            padded = np.concatenate([[False], fin, [False]])
            starts = np.flatnonzero(~padded[:-1] & padded[1:])
            stops = np.flatnonzero(padded[:-1] & ~padded[1:])
            used_bins = 0
            for i0, i1 in zip(starts, stops):
                seg_len = int(i1 - i0)
                trim = 2 if seg_len >= 22 else (1 if seg_len >= 16 else 0)
                c0, c1 = int(i0 + trim), int(i1 - trim)
                if c1 - c0 < 14:
                    continue
                pv = prof[c0:c1]
                xf = np.linspace(-1.0, 1.0, len(pv), dtype=np.float64)
                poly2 = np.polyval(np.polyfit(xf, pv, deg=min(2, len(pv) - 1)), xf)
                pv_q = pv - poly2
                win_loc = min(hp_win, max(15, (len(pv) // 3) | 1))
                p_hp[c0:c1] = detrend(
                    pv_q - median_filter(pv_q, size=win_loc, mode="nearest"),
                    type="linear",
                )
                sup[c0:c1] = True
                used_bins += c1 - c0
            if used_bins < 20:
                continue
        profiles.append(p_hp)
        valid_masks.append(sup)
        strip_centers.append(0.5 * (r0 + r1 - 1))
    return profiles, valid_masks, strip_centers


def _fit_harmonic_1d_huber(
    prof: np.ndarray,
    coords: np.ndarray,
    freq: float,
    harmonics: list[int],
    n_iter: int = 3,
) -> tuple[np.ndarray, np.ndarray, float]:
    checkpoint()
    n = len(prof)
    u = (coords - coords.mean()) / max(float(np.ptp(coords)), 1.0)
    cols = [np.ones(n), u]
    for k in harmonics:
        ang = 2.0 * np.pi * float(k) * freq * coords
        cols.append(np.cos(ang))
    for k in harmonics:
        ang = 2.0 * np.pi * float(k) * freq * coords
        cols.append(np.sin(ang))
    design = np.column_stack(cols)
    beta = np.linalg.lstsq(design, prof, rcond=None)[0]
    w = np.ones(n, dtype=np.float64)
    for _ in range(n_iter):
        res = prof - design @ beta
        scale = max(1.4826 * float(np.median(np.abs(res - np.median(res)))), 1e-6)
        w = np.sqrt(np.minimum(1.0, (1.345 * scale) / np.maximum(np.abs(res), 1e-12)))
        beta = np.linalg.lstsq(design * w[:, None], prof * w, rcond=None)[0]

    m_h = len(harmonics)
    c_vec = beta[2 : 2 + m_h]
    s_vec = beta[2 + m_h : 2 + 2 * m_h]
    phasors = c_vec - 1j * s_vec
    wave = design[:, 2:] @ beta[2:]
    wave -= wave.mean()
    # Consistent Huber-weighted R^2 (nuisance design[:, :2] uses exact same IRLS weights w)
    w2 = w * w
    beta_n = np.linalg.lstsq(design[:, :2] * w[:, None], prof * w, rcond=None)[0]
    nuis = design[:, :2] @ beta_n
    w_sum = max(float(np.sum(w2)), 1e-12)
    base_var = float(np.sum(w2 * (prof - nuis) ** 2)) / w_sum
    res_var = float(np.sum(w2 * (prof - design @ beta) ** 2)) / w_sum
    r2 = float(np.clip(1.0 - res_var / max(base_var, 1e-20), 0.0, 1.0))
    return phasors, wave, r2


def discover_periodic_axes_patch_welch(
    raw32: np.ndarray,
    ordered_names: list[str],
    native_shape_yx: tuple[int, int],
    dark_by_row: list[float],
    fg_by_row: list[np.ndarray],
    *,
    period_min_bins: float = 12.0,
    period_max_bins: float = 128.0,
    min_repeats: float = 6.0,
) -> dict[int, dict[str, dict[str, Any]]]:
    """Discover supported periodic axes ('x' and/or 'y') independently per channel."""
    checkpoint()
    fit_h, fit_w = native_shape_yx[0] // DOWNSAMPLE, native_shape_yx[1] // DOWNSAMPLE
    coords_by_ax = {
        "x": bin32_centers(native_shape_yx[1])[:fit_w] / float(DOWNSAMPLE),
        "y": bin32_centers(native_shape_yx[0])[:fit_h] / float(DOWNSAMPLE),
    }

    strips_cache: dict[tuple[int, str], tuple[list[np.ndarray], list[np.ndarray], list[float]]] = {}
    welch_cache: dict[tuple[int, str], tuple[np.ndarray, np.ndarray]] = {}
    proposals_by_ax: dict[str, list[float]] = {"x": [], "y": []}

    for row, _name in enumerate(ordered_names):
        checkpoint()
        img = np.asarray(raw32[row, :fit_h, :fit_w], dtype=np.float64)
        d_c = float(dark_by_row[row])
        fg = fg_by_row[row][:fit_h, :fit_w]
        if float(fg.mean()) < 0.08:
            continue
        clean = _clean_inlier_mask(img, d_c, fg)
        eps = max(1e-3, 0.01 * float(np.median(np.maximum(img[clean] - d_c, 1e-3))))
        log_img = np.log(np.maximum(img - d_c, eps))

        for ax in ("x", "y"):
            length = fit_w if ax == "x" else fit_h
            f_low = max(1.0 / period_max_bins, min_repeats / float(max(length, 1)))
            f_high = 1.0 / period_min_bins
            if length < 48 or f_low >= f_high:
                continue
            profs, masks, centers_orth = _strip_profiles_along_axis(log_img, clean, ax, n_strips=8)
            if len(profs) < 2:
                continue
            strips_cache[(row, ax)] = (profs, masks, centers_orth)

            nfft = max(1024, 1 << int(math.ceil(math.log2(4 * length))))
            win = np.hanning(length)
            freqs = np.fft.rfftfreq(nfft, d=1.0)
            specs = np.array(
                [
                    np.abs(np.fft.rfft(np.where(m, _winsorize_1d(p, m, k_mad=4.0), 0.0) * win, n=nfft)) ** 2
                    for p, m in zip(profs, masks)
                ]
            )
            med_spec = np.median(specs, axis=0)
            welch_cache[(row, ax)] = (freqs, med_spec)

            allowed = (freqs >= f_low) & (freqs <= min(3.0 * f_high, 0.30))
            pks = find_peaks(med_spec)[0]
            pks = [int(i) for i in pks if allowed[i]]
            pks.sort(key=lambda i: float(med_spec[i]), reverse=True)
            for pk in pks[:6]:
                for h_div in (1, 2, 3):
                    cand_f = float(freqs[pk]) / float(h_div)
                    if f_low < cand_f < f_high:
                        proposals_by_ax[ax].append(round(cand_f, 10))

    def _batch_strip_r2(
        p_sub: np.ndarray,
        c_sub: np.ndarray,
        bv_sub: np.ndarray,
        f_try: float,
        h_list: list[int],
    ) -> np.ndarray:
        checkpoint()
        u_s = (c_sub - c_sub.mean()) / max(float(np.ptp(c_sub)), 1.0)
        cols = [np.ones(len(c_sub)), u_s]
        for kh in h_list:
            ang = 2.0 * np.pi * float(kh) * f_try * c_sub
            cols.append(np.cos(ang))
            cols.append(np.sin(ang))
        d_mat = np.column_stack(cols)
        gram = d_mat.T @ d_mat + 1e-9 * np.eye(d_mat.shape[1])
        beta_b = np.linalg.solve(gram, d_mat.T @ p_sub.T)
        res_b = p_sub.T - d_mat @ beta_b
        return np.clip(1.0 - np.mean(res_b * res_b, axis=0) / bv_sub, 0.0, 1.0)

    def _evaluate_candidate(
        row: int,
        ax: str,
        seed: float,
        *,
        cross_channel_verified: bool = False,
    ) -> dict[str, Any] | None:
        profs, masks, centers_orth = strips_cache[(row, ax)]
        freqs_w, med_spec = welch_cache[(row, ax)]
        coords = coords_by_ax[ax]
        length = len(coords)
        f_low = max(1.0 / period_max_bins, min_repeats / float(length))
        f_high = 1.0 / period_min_bins
        band_search = (freqs_w >= f_low) & (freqs_w <= min(3.0 * f_high, 0.30))
        df_w = float(freqs_w[1] - freqs_w[0])

        def _welch_snrs(f_c: float) -> tuple[list[int], list[float]]:
            h_c = [k for k in (1, 2, 3) if k * f_c <= 0.32]
            if not h_c:
                return [], []
            nm = band_search.copy()
            for k in range(1, 6):
                nm &= np.abs(freqs_w - k * f_c) > max(2.5 * df_w, 0.03 * f_c)
            if int(nm.sum()) < 8:
                return [], []
            fl = max(float(np.median(med_spec[nm])), 1e-24)
            snrs = []
            for k in h_c:
                lobe = np.abs(freqs_w - k * f_c) <= max(1.8 * df_w, 0.015 * f_c)
                snrs.append((float(np.max(med_spec[lobe])) / fl) if lobe.any() else 0.0)
            return h_c, snrs

        p_mat = np.asarray([np.where(m, _winsorize_1d(p, m, k_mad=3.5), 0.0) for p, m in zip(profs, masks)], dtype=np.float64)
        u_coord = (coords - coords.mean()) / max(float(np.ptp(coords)), 1.0)
        nuis_d = np.column_stack([np.ones(length), u_coord])
        p_base = p_mat - (nuis_d @ np.linalg.lstsq(nuis_d, p_mat.T, rcond=None)[0]).T
        base_vars = np.maximum(np.mean(p_base * p_base, axis=1), 1e-20)

        h_seed, snrs_seed = _welch_snrs(seed)
        if not h_seed:
            return None
        # Always include k=1 and k=2 (when below Nyquist); include k=3 only when Welch-supported
        harms_opt = [k for k, snr in zip(h_seed, snrs_seed) if k <= 2 or snr >= 5.0]
        if not harms_opt:
            return None

        bracket = (0.35 / length) if cross_channel_verified else (0.70 / length)
        lo_b = max(f_low, seed - bracket)
        hi_b = min(f_high, seed + bracket)
        if lo_b >= hi_b:
            return None

        opt_res = minimize_scalar(
            lambda f_t: -float(np.median(_batch_strip_r2(p_mat, coords, base_vars, f_t, harms_opt))),
            bounds=(lo_b, hi_b),
            method="bounded",
            options={"xatol": 1e-7, "maxiter": 25},
        )
        f_ref = float(opt_res.x) if opt_res.success else seed
        if f_ref <= f_low * 1.001 or f_ref >= f_high * 0.999:
            return None

        harms_all, snr_harms = _welch_snrs(f_ref)
        if not harms_all:
            return None
        max_welch_snr = max(snr_harms)
        min_h1_snr = 15.0 if cross_channel_verified else 4.5
        if max_welch_snr < 8.0 or snr_harms[0] < min_h1_snr:
            return None

        # Anti-subharmonic guard: reject f_ref if 2*f_ref or 3*f_ref lies in band and vastly dominates h1
        if any(k >= 2 and k * f_ref < f_high and snr > 3.5 * snr_harms[0] for k, snr in zip(harms_all, snr_harms)):
            return None

        harms_lr = [k for k, snr in zip(harms_all, snr_harms) if k <= 2 or snr >= 5.0]
        k_lr_arr = np.asarray(harms_lr, dtype=np.float64)

        strip_phasors: list[np.ndarray] = []
        kept_y_orth: list[float] = []
        kept_profs: list[tuple[np.ndarray, np.ndarray]] = []
        strip_amps: list[float] = []
        strip_r2s: list[float] = []
        lr_corrs: list[float] = []
        active_halves: list[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]] = []

        amp_floor_strip = 0.0020 if (snr_harms[0] >= 25.0 or cross_channel_verified) else 0.0045
        r2_floor_global = 0.040 if cross_channel_verified else 0.055
        r2_floor_strip = 0.040 if cross_channel_verified else (0.045 if snr_harms[0] >= 60.0 else 0.055)
        lr_floor_strip = 0.55 if (cross_channel_verified or snr_harms[0] >= 60.0) else 0.65

        for s_idx, (p, m) in enumerate(zip(profs, masks)):
            nz = np.flatnonzero(m)
            if len(nz) < 20:
                continue
            p_sup = p[nz]
            c_sup = coords[nz]
            ph_full, w_full, r2_full = _fit_harmonic_1d_huber(p_sup, c_sup, f_ref, harms_lr, n_iter=2)
            amp_rms = float(np.std(w_full))
            strip_phasors.append(ph_full)
            kept_y_orth.append(float(centers_orth[s_idx]))
            kept_profs.append((p, m))
            strip_amps.append(amp_rms)
            strip_r2s.append(r2_full)

            mid_s = len(nz) // 2
            ph_l, _, _ = _fit_harmonic_1d_huber(p_sup[:mid_s], c_sup[:mid_s], f_ref, harms_lr, n_iter=1)
            ph_r, _, _ = _fit_harmonic_1d_huber(p_sup[mid_s:], c_sup[mid_s:], f_ref, harms_lr, n_iter=1)
            dphi_1 = float(np.angle(ph_r[0] * np.conj(ph_l[0])) / (2.0 * np.pi))
            shift = float(np.clip(dphi_1, -0.16, 0.16))
            ph_r_al = ph_r * np.exp(-1j * 2.0 * np.pi * k_lr_arr * shift)
            v_l = np.concatenate([ph_l.real, ph_l.imag])
            v_r = np.concatenate([ph_r_al.real, ph_r_al.imag])
            denom_lr = float(np.linalg.norm(v_l) * np.linalg.norm(v_r))
            lr_agree = float(np.dot(v_l, v_r) / denom_lr) if denom_lr > 1e-18 else 0.0
            lr_corrs.append(lr_agree)
            if amp_rms >= amp_floor_strip and r2_full >= r2_floor_strip and lr_agree >= lr_floor_strip:
                pw_sup = _winsorize_1d(p_sup, k_mad=3.5)
                active_halves.append((pw_sup[:mid_s], c_sup[:mid_s], pw_sup[mid_s:], c_sup[mid_s:]))

        min_frac = 0.25 if cross_channel_verified else 0.50
        min_needed_strips = max(2, int(math.ceil(min_frac * len(profs))))
        if len(active_halves) < min_needed_strips or not strip_phasors:
            return None

        f_grid_lr = np.linspace(max(f_low, 0.94 * f_ref), min(f_high, 1.06 * f_ref), 25)
        harms_drift = [k for k in harms_lr if k <= 2]
        drifts_lr: list[float] = []
        half_cycles_list: list[float] = []
        for pl_s, cl_s, pr_s, cr_s in active_halves:
            bvl = np.array([max(float(np.var(pl_s)), 1e-20)])
            bvr = np.array([max(float(np.var(pr_s)), 1e-20)])
            r2l = [float(_batch_strip_r2(pl_s[None, :], cl_s, bvl, fg_t, harms_drift)[0]) for fg_t in f_grid_lr]
            r2r = [float(_batch_strip_r2(pr_s[None, :], cr_s, bvr, fg_t, harms_drift)[0]) for fg_t in f_grid_lr]
            drifts_lr.append(abs(float(f_grid_lr[int(np.argmax(r2l))] - f_grid_lr[int(np.argmax(r2r))])) / f_ref)
            half_span = 0.5 * (float(np.ptp(cl_s)) + float(np.ptp(cr_s)))
            half_cycles_list.append(max(0.5, half_span * f_ref))
        med_lr_drift = float(np.median(drifts_lr))
        med_half_cycles = float(np.median(half_cycles_list)) if half_cycles_list else 4.0
        base_drift_limit = max(0.055, min(0.14, 0.30 / max(med_half_cycles, 1.0)))

        med_amp = float(np.median(strip_amps))
        med_r2 = float(np.median(strip_r2s))
        med_lr_corr = float(np.median(lr_corrs))

        z1 = np.array([ph[0] for ph in strip_phasors], dtype=np.complex128)
        y_orth = np.asarray(kept_y_orth, dtype=np.float64)
        if len(z1) >= 3:
            dtheta = np.angle(z1[1:] * np.conj(z1[:-1])) / (2.0 * np.pi)
            dy = np.maximum(np.diff(y_orth), 1.0)
            tilt_cyc_per_bin = float(np.median(dtheta / dy))
            tilt_cyc_per_bin = float(
                np.clip(tilt_cyc_per_bin, -0.65 / max(fit_h, fit_w), 0.65 / max(fit_h, fit_w))
            )
            z1_detilt = z1 * np.exp(-1j * 2.0 * np.pi * tilt_cyc_per_bin * (y_orth - y_orth.mean()))
            coherence = float(np.abs(np.sum(z1_detilt)) / max(float(np.sum(np.abs(z1_detilt))), 1e-18))
        else:
            tilt_cyc_per_bin = 0.0
            coherence = 1.0

        if cross_channel_verified:
            max_allowed_drift = max(base_drift_limit, 0.085)
        elif snr_harms[0] >= 80.0 and coherence >= 0.85 and med_lr_corr >= 0.72:
            max_allowed_drift = max(base_drift_limit, 0.075)
        else:
            max_allowed_drift = base_drift_limit

        min_coh = 0.70 if cross_channel_verified else (0.80 if med_lr_corr < 0.65 else 0.62)
        med_lr_floor = (
            0.52
            if (not cross_channel_verified and snr_harms[0] >= 75.0 and coherence >= 0.82)
            else lr_floor_strip
        )
        if cross_channel_verified:
            amp_ok = med_amp >= 0.0025
        else:
            amp_ok = (med_amp >= 0.0045) or (
                med_amp >= 0.0020 and snr_harms[0] >= 25.0 and coherence >= 0.80
            )
        if (
            not amp_ok
            or med_r2 < r2_floor_global
            or med_lr_corr < med_lr_floor
            or med_lr_drift > max_allowed_drift
            or coherence < min_coh
        ):
            return None

        k_max = min(8, int(math.floor(1.0 / (3.3 * f_ref))))
        k_all = list(range(1, max(1, k_max) + 1))
        aligned_phasors = []
        for (p, m), yc in zip(kept_profs, y_orth):
            nz = np.flatnonzero(m)
            ph_k, _, _ = _fit_harmonic_1d_huber(p[nz], coords[nz], f_ref, k_all, n_iter=2)
            rot = np.exp(-1j * 2.0 * np.pi * np.asarray(k_all) * tilt_cyc_per_bin * (yc - y_orth.mean()))
            aligned_phasors.append(ph_k * rot)
        ph_mat = np.asarray(aligned_phasors)
        mean_ph = np.mean(ph_mat, axis=0)
        amps_k = np.abs(mean_ph)
        coh_k = np.abs(np.sum(ph_mat, axis=0)) / np.maximum(np.sum(np.abs(ph_mat), axis=0), 1e-18)

        # Second anti-subharmonic guard on coherent harmonic amplitudes
        if len(amps_k) >= 2 and 2.0 * f_ref < f_high and amps_k[1] > 1.75 * amps_k[0]:
            return None
        if len(amps_k) >= 3 and 3.0 * f_ref < f_high and amps_k[2] > 1.75 * amps_k[0]:
            return None

        supported_k = []
        amp_cut = max(0.0015, 0.045 * float(np.max(amps_k)))
        for idx_k, k in enumerate(k_all):
            if k == 1 or (amps_k[idx_k] >= amp_cut and coh_k[idx_k] >= 0.55):
                supported_k.append(int(k))

        score = float((med_amp**2) * med_r2 * coherence * math.log1p(snr_harms[0]))
        return {
            "axis": ax,
            "freq_bin": f_ref,
            "freq_native": f_ref / float(DOWNSAMPLE),
            "period_bins": 1.0 / f_ref,
            "period_native_px": float(DOWNSAMPLE) / f_ref,
            "tilt_cyc_per_native_orth_px": tilt_cyc_per_bin / float(DOWNSAMPLE),
            "supported_harmonics": supported_k,
            "template_phasors": {int(k): complex(mean_ph[k - 1]) for k in supported_k},
            "welch_snr": float(max_welch_snr),
            "h1_snr": float(snr_harms[0]),
            "med_amp_log": med_amp,
            "med_r2": med_r2,
            "strip_coherence": coherence,
            "score": score,
        }

    accepted_by_row: dict[int, dict[str, dict[str, Any]]] = {r: {} for r in range(len(ordered_names))}
    for row, name in enumerate(ordered_names):
        checkpoint()
        if name == "DAPI":
            continue
        for ax in ("x", "y"):
            if (row, ax) not in strips_cache:
                continue
            freqs_w, med_spec = welch_cache[(row, ax)]
            length = len(coords_by_ax[ax])
            f_low = max(1.0 / period_max_bins, min_repeats / float(length))
            f_high = 1.0 / period_min_bins
            seeds = sorted(set(proposals_by_ax[ax]))
            if not seeds:
                continue

            dedup_seeds: list[tuple[float, float]] = []
            band_search = (freqs_w >= f_low) & (freqs_w <= min(3.0 * f_high, 0.30))
            df_w = float(freqs_w[1] - freqs_w[0])
            for s in seeds:
                if any(abs(s - prev) / prev <= 0.008 for prev, _ in dedup_seeds):
                    continue
                noise_m = band_search.copy()
                for k in range(1, 6):
                    noise_m &= np.abs(freqs_w - k * s) > max(2.5 * df_w, 0.035 * s)
                if int(noise_m.sum()) < 8:
                    continue
                fl_s = max(float(np.median(med_spec[noise_m])), 1e-24)
                lobe1 = np.abs(freqs_w - s) <= max(2.0 * df_w, 0.018 * s)
                snr1_s = float(np.max(med_spec[lobe1])) / fl_s if lobe1.any() else 0.0
                pk_s = max(
                    float(np.max(med_spec[np.abs(freqs_w - k * s) <= max(2.0 * df_w, 0.018 * s)]))
                    if np.any(np.abs(freqs_w - k * s) <= max(2.0 * df_w, 0.018 * s))
                    else 0.0
                    for k in (1, 2, 3)
                    if k * s <= 0.32
                )
                if pk_s / fl_s >= 6.5 and snr1_s >= 3.5:
                    dedup_seeds.append((s, snr1_s))
            dedup_seeds.sort(key=lambda item: item[1], reverse=True)

            best_rec: dict[str, Any] | None = None
            for seed, _seed_snr in dedup_seeds[:6]:
                checkpoint()
                cand_info = _evaluate_candidate(row, ax, seed, cross_channel_verified=False)
                if cand_info is not None and (best_rec is None or cand_info["score"] > best_rec["score"]):
                    best_rec = cand_info
            if best_rec is not None:
                accepted_by_row[row][ax] = best_rec

    # Pass 2: cross-channel verified optical tile geometry check & scan-grid consensus
    verified_freq_by_ax: dict[str, list[tuple[float, float, float]]] = {"x": [], "y": []}
    for row, ax_map in accepted_by_row.items():
        for ax, info in ax_map.items():
            if info.get("h1_snr", 0.0) >= 25.0 and info.get("strip_coherence", 0.0) >= 0.80:
                verified_freq_by_ax[ax].append(
                    (float(info["freq_bin"]), float(info["h1_snr"]), float(info["strip_coherence"]))
                )

    for row, name in enumerate(ordered_names):
        checkpoint()
        if name == "DAPI":
            continue
        for ax in ("x", "y"):
            if (row, ax) not in strips_cache or not verified_freq_by_ax[ax]:
                continue
            cur = accepted_by_row[row].get(ax)
            if cur is None:
                best_rec = None
                for f_ver, _p_snr, _p_coh in verified_freq_by_ax[ax]:
                    cand_info = _evaluate_candidate(row, ax, f_ver, cross_channel_verified=True)
                    if cand_info is not None and (best_rec is None or cand_info["score"] > best_rec["score"]):
                        best_rec = cand_info
                if best_rec is not None:
                    accepted_by_row[row][ax] = best_rec
            else:
                # If a cell-occluded channel's noisy pitch drifted within +/-6% of a much stronger
                # peer channel's verified stage pitch on the same scan, re-check at the peer pitch.
                best_rec = cur
                for f_ver, p_snr, p_coh in verified_freq_by_ax[ax]:
                    rel_diff = abs(float(cur["freq_bin"]) - f_ver) / max(f_ver, 1e-12)
                    if (
                        0.004 < rel_diff <= 0.06
                        and p_snr >= max(100.0, 4.0 * float(cur["h1_snr"]))
                        and p_coh >= 0.85
                    ):
                        cand_info = _evaluate_candidate(row, ax, f_ver, cross_channel_verified=True)
                        if cand_info is not None and cand_info["med_r2"] >= 0.70 * float(cur["med_r2"]):
                            if (
                                cand_info["score"] > best_rec["score"]
                                or cand_info["strip_coherence"] >= float(best_rec["strip_coherence"]) + 0.05
                                or abs(float(cand_info["freq_bin"]) - f_ver) / f_ver < 0.015
                            ):
                                best_rec = cand_info
                accepted_by_row[row][ax] = best_rec

    return accepted_by_row


def calibrate_mean_preserving_scale(
    img32: np.ndarray,
    log_gain32: np.ndarray,
    dark_offset: float,
) -> float:
    checkpoint()
    r = np.asarray(img32, dtype=np.float64)
    pos = np.isfinite(r) & (r > 0.0)
    if not pos.any():
        return 1.0
    d = float(dark_offset)
    g0 = fast_exp_gain(1.0, np.asarray(log_gain32, dtype=np.float64))
    raw_sum = float(r[pos].sum())
    if d <= 0.0:
        unscaled_sum = float((r[pos] / g0[pos]).sum())
        return float(np.clip(unscaled_sum / max(raw_sum, 1e-12), 0.90, 1.10))
    num = float(((r[pos] - d) / g0[pos]).sum())
    target = raw_sum - d * float(pos.sum())
    if target <= 1e-9 or num <= 1e-9:
        return 1.0
    return float(np.clip(num / target, 0.90, 1.10))


def _spd_solve(lhs: np.ndarray, rhs: np.ndarray) -> np.ndarray:
    try:
        c_fac, low = cho_factor(lhs, lower=True, check_finite=False)
        return cho_solve((c_fac, low), rhs, check_finite=False)
    except np.linalg.LinAlgError:
        return np.linalg.lstsq(lhs, rhs, rcond=None)[0]


def _linear_bspline_hat_matrix(coords: np.ndarray, knots: np.ndarray) -> np.ndarray:
    c = np.asarray(coords, dtype=np.float64)
    k = np.asarray(knots, dtype=np.float64)
    m = len(k)
    n = len(c)
    b = np.zeros((n, m), dtype=np.float64)
    if m == 1:
        b[:, 0] = 1.0
        return b
    c_clip = np.clip(c, k[0], k[-1])
    idx1 = np.clip(np.searchsorted(k, c_clip, side="right"), 1, m - 1)
    idx0 = idx1 - 1
    span = np.maximum(k[idx1] - k[idx0], 1e-9)
    w1 = (c_clip - k[idx0]) / span
    rows = np.arange(n)
    b[rows, idx0] = 1.0 - w1
    b[rows, idx1] = w1
    return b


def _biharmonic_penalty_2d(ny: int, nx: int, lam_grad: float, lam_biharm: float) -> np.ndarray:
    ey = np.eye(ny, dtype=np.float64)
    ex = np.eye(nx, dtype=np.float64)
    d1y = np.diff(ey, n=1, axis=0) if ny >= 2 else np.zeros((0, ny))
    d1x = np.diff(ex, n=1, axis=0) if nx >= 2 else np.zeros((0, nx))
    l1y = d1y.T @ d1y
    l1x = d1x.T @ d1x
    d2y = np.diff(ey, n=2, axis=0) if ny >= 3 else np.zeros((0, ny))
    d2x = np.diff(ex, n=2, axis=0) if nx >= 3 else np.zeros((0, nx))
    l2y = d2y.T @ d2y
    l2x = d2x.T @ d2x
    reg_1 = np.kron(l1y, ex) + np.kron(ey, l1x)
    reg_2 = np.kron(l2y, ex) + 2.0 * np.kron(l1y, l1x) + np.kron(ey, l2x)
    return lam_grad * reg_1 + lam_biharm * reg_2 + 1e-8 * np.eye(ny * nx)


def _kron_gram_2d_blas(by2_t: np.ndarray, w2d: np.ndarray, bx2: np.ndarray, ny: int, nx: int) -> np.ndarray:
    m_k = ny * nx
    prod = (by2_t @ w2d) @ bx2
    return prod.reshape(ny, ny, nx, nx).transpose(0, 2, 1, 3).reshape(m_k, m_k)


def _build_bandlimited_knot_grid(
    native_shape_yx: tuple[int, int],
    axis: str,
    period_native_px: float,
    *,
    max_knots_per_axis: int = 24,
) -> tuple[np.ndarray, np.ndarray]:
    h, w = int(native_shape_yx[0]), int(native_shape_yx[1])
    p = float(period_native_px)
    if axis == "x":
        step_x = max(0.85 * p, 512.0)
        step_y = max(0.65 * p, 512.0)
    elif axis == "y":
        step_y = max(0.85 * p, 512.0)
        step_x = max(0.65 * p, 512.0)
    else:
        step_y = max(1.10 * p, 640.0)
        step_x = max(1.10 * p, 640.0)

    ny = min(max_knots_per_axis, max(3, int(math.ceil(h / step_y)) + 1))
    nx = min(max_knots_per_axis, max(3, int(math.ceil(w / step_x)) + 1))
    if h < 192:
        ny = 2
    if w < 192:
        nx = 2
    knot_ys = np.linspace(0.0, float(max(h - 1, 1)), ny, dtype=np.float64)
    knot_xs = np.linspace(0.0, float(max(w - 1, 1)), nx, dtype=np.float64)
    return knot_ys, knot_xs


def _solve_quadrature_mode_knots_irls(
    residual32: np.ndarray,
    weights32: np.ndarray,
    cos_carrier32: np.ndarray,
    sin_carrier32: np.ndarray,
    by_mat: np.ndarray,
    bx_mat: np.ndarray,
    reg_mat: np.ndarray,
    n_irls: int = 3,
) -> tuple[np.ndarray, np.ndarray]:
    checkpoint()
    h32, ny = by_mat.shape
    w32, nx = bx_mat.shape
    m_k = ny * nx
    w_base = np.asarray(weights32, dtype=np.float64)
    res = np.asarray(residual32, dtype=np.float64)
    cc = np.asarray(cos_carrier32, dtype=np.float64)
    ss = np.asarray(sin_carrier32, dtype=np.float64)

    by2_t = np.ascontiguousarray((by_mat[:, :, None] * by_mat[:, None, :]).reshape(h32, ny * ny).T)
    bx2 = np.ascontiguousarray((bx_mat[:, :, None] * bx_mat[:, None, :]).reshape(w32, nx * nx))

    c_knots = np.zeros((ny, nx), dtype=np.float64)
    s_knots = np.zeros((ny, nx), dtype=np.float64)
    w_cur = w_base.copy()
    w_mean = max(float(np.mean(w_base[w_base > 0])) if np.any(w_base > 0) else 1.0, 1e-6)
    cells_per_knot = float(residual32.size) / float(max(m_k, 1))
    reg_scaled = reg_mat * (w_mean * cells_per_knot)

    cc2 = cc * cc
    cs = cc * ss
    ss2 = ss * ss

    for it in range(n_irls):
        checkpoint()
        h_cc = _kron_gram_2d_blas(by2_t, w_cur * cc2, bx2, ny, nx)
        h_cs = _kron_gram_2d_blas(by2_t, w_cur * cs, bx2, ny, nx)
        h_ss = _kron_gram_2d_blas(by2_t, w_cur * ss2, bx2, ny, nx)
        lhs = np.block([[h_cc + reg_scaled, h_cs], [h_cs.T, h_ss + reg_scaled]])
        wr = w_cur * res
        rhs = np.concatenate([(by_mat.T @ (wr * cc) @ bx_mat).ravel(), (by_mat.T @ (wr * ss) @ bx_mat).ravel()])
        sol = _spd_solve(lhs, rhs)
        c_knots = sol[:m_k].reshape(ny, nx)
        s_knots = sol[m_k:].reshape(ny, nx)
        if it + 1 < n_irls:
            pred = (by_mat @ c_knots @ bx_mat.T) * cc + (by_mat @ s_knots @ bx_mat.T) * ss
            err = res - pred
            active = w_base > 1e-4
            if active.any():
                mad = 1.4826 * float(np.median(np.abs(err[active] - np.median(err[active]))))
                delta = max(1.345 * mad, 0.015)
                w_cur = w_base * np.minimum(1.0, delta / np.maximum(np.abs(err), 1e-12))
    return c_knots, s_knots


def _solve_scalar_envelope_knots_irls(
    residual32: np.ndarray,
    weights32: np.ndarray,
    carrier32: np.ndarray,
    by_mat: np.ndarray,
    bx_mat: np.ndarray,
    reg_mat: np.ndarray,
    *,
    lower_bound: float = 0.0,
    upper_bound: float = 0.60,
    n_irls: int = 3,
) -> np.ndarray:
    checkpoint()
    h32, ny = by_mat.shape
    w32, nx = bx_mat.shape
    m_k = ny * nx
    w_base = np.asarray(weights32, dtype=np.float64)
    res = np.asarray(residual32, dtype=np.float64)
    psi = np.asarray(carrier32, dtype=np.float64)
    psi2 = psi * psi

    by2_t = np.ascontiguousarray((by_mat[:, :, None] * by_mat[:, None, :]).reshape(h32, ny * ny).T)
    bx2 = np.ascontiguousarray((bx_mat[:, :, None] * bx_mat[:, None, :]).reshape(w32, nx * nx))
    w_mean = max(float(np.mean(w_base[w_base > 0])) if np.any(w_base > 0) else 1.0, 1e-6)
    cells_per_knot = float(residual32.size) / float(max(m_k, 1))
    reg_scaled = reg_mat * (w_mean * cells_per_knot)

    w_cur = w_base.copy()
    knots = np.zeros((ny, nx), dtype=np.float64)
    for it in range(n_irls):
        checkpoint()
        h_pp = _kron_gram_2d_blas(by2_t, w_cur * psi2, bx2, ny, nx)
        rhs = (by_mat.T @ (w_cur * res * psi) @ bx_mat).ravel()
        sol = _spd_solve(h_pp + reg_scaled, rhs).reshape(ny, nx)
        knots = np.clip(sol, lower_bound, upper_bound)
        if it + 1 < n_irls:
            pred = (by_mat @ knots @ bx_mat.T) * psi
            err = res - pred
            active = w_base > 1e-4
            if active.any():
                mad = 1.4826 * float(np.median(np.abs(err[active] - np.median(err[active]))))
                delta = max(1.345 * mad, 0.015)
                w_cur = w_base * np.minimum(1.0, delta / np.maximum(np.abs(err), 1e-12))
    return knots


def _period_exact_highpass_2d(
    log_img: np.ndarray,
    weights: np.ndarray,
    axis: str,
    period_bins: float,
) -> np.ndarray:
    """Complete-period box high-pass clamped at boundaries to avoid edge-half-period attenuation."""
    checkpoint()
    win = max(5, int(round(period_bins)))
    ax_idx = 1 if axis == "x" else 0
    a = np.asarray(log_img, dtype=np.float64)
    w = np.maximum(np.asarray(weights, dtype=np.float64), 0.0)
    if ax_idx == 0:
        a = a.T
        w = w.T
    h, n = a.shape
    if n <= win:
        num = np.sum(a * w, axis=1, keepdims=True)
        den = np.sum(w, axis=1, keepdims=True)
        base = np.broadcast_to(np.where(den > 1e-5, num / np.maximum(den, 1e-12), 0.0), (h, n))
        out = a - base
        return out.T if ax_idx == 0 else out
    cs_num = np.concatenate([np.zeros((h, 1), dtype=np.float64), np.cumsum(a * w, axis=1)], axis=1)
    cs_den = np.concatenate([np.zeros((h, 1), dtype=np.float64), np.cumsum(w, axis=1)], axis=1)
    win_num = gaussian_filter1d(cs_num[:, win:] - cs_num[:, :-win], sigma=1.5, axis=0, mode="nearest")
    win_den = gaussian_filter1d(cs_den[:, win:] - cs_den[:, :-win], sigma=1.5, axis=0, mode="nearest")
    half = (win - 1) // 2
    idx = np.clip(np.arange(n) - half, 0, win_num.shape[1] - 1)
    num_f = win_num[:, idx]
    den_f = win_den[:, idx]
    base = np.where(den_f > 1e-5, num_f / np.maximum(den_f, 1e-12), a)
    out = a - base
    return out.T if ax_idx == 0 else out


def _compute_fg_and_edge_weights(
    img32: np.ndarray,
    log_img32: np.ndarray,
    dark_offset: float,
    fg_mask: np.ndarray,
    axes_info: dict[str, dict[str, Any]],
    ys32: np.ndarray,
    xs32: np.ndarray,
) -> np.ndarray:
    sig = np.maximum(img32 - dark_offset, 0.0)
    med_sig = float(np.median(sig[fg_mask])) if fg_mask.any() else 100.0
    tau_snr = max(1e-3, 0.15 * med_sig)
    w_fg = fg_mask.astype(np.float64) * (sig / (sig + tau_snr))

    prelim = np.zeros_like(log_img32)
    for ax, info in axes_info.items():
        fn = float(info["freq_native"])
        tilt = float(info["tilt_cyc_per_native_orth_px"])
        phi_base = (
            fn * xs32[None, :] + tilt * (ys32[:, None] - ys32.mean())
            if ax == "x"
            else fn * ys32[:, None] + tilt * (xs32[None, :] - xs32.mean())
        )
        for k, z_k in info["template_phasors"].items():
            ang = 2.0 * np.pi * float(k) * phi_base
            prelim += z_k.real * np.cos(ang) - z_k.imag * np.sin(ang)

    bio_log = log_img32 - prelim
    gy = np.zeros_like(bio_log)
    gx = np.zeros_like(bio_log)
    gy[:-1, :] = bio_log[1:, :] - bio_log[:-1, :]
    gx[:, :-1] = bio_log[:, 1:] - bio_log[:, :-1]
    grad_mag = np.hypot(gy, gx)
    tau_grad = max(1.4826 * float(np.median(grad_mag[fg_mask])), 0.05) if fg_mask.any() else 0.10
    w_edge = 1.0 / (1.0 + (grad_mag / (2.2 * tau_grad)) ** 2)
    return w_fg * w_edge


def _unwrap_2d_phase_cycles(phase_cyc: np.ndarray, weights: np.ndarray | None = None) -> np.ndarray:
    """Unwrap 2D phase outward from the highest-confidence knot so noisy corner fiducials cannot seed branch cuts."""
    rad = np.asarray(phase_cyc, dtype=np.float64) * (2.0 * np.pi)
    if weights is None:
        u = np.unwrap(np.unwrap(rad, axis=0), axis=1) / (2.0 * np.pi)
        return u - float(np.median(u))
    w = np.asarray(weights, dtype=np.float64)
    ny, nx = rad.shape
    r0, c0 = np.unravel_index(int(np.argmax(w)), (ny, nx))

    out = np.empty_like(rad)
    col = rad[:, c0].copy()
    if r0 > 0:
        col[: r0 + 1] = np.unwrap(col[r0::-1])[::-1]
    if r0 + 1 < ny:
        col[r0:] = np.unwrap(col[r0:])
    out[:, c0] = col

    for r in range(ny):
        row = rad[r, :].copy()
        row[c0] = out[r, c0]
        if c0 > 0:
            row[: c0 + 1] = np.unwrap(row[c0::-1])[::-1]
        if c0 + 1 < nx:
            row[c0:] = np.unwrap(row[c0:])
        out[r, :] = row

    u = out / (2.0 * np.pi)
    ref = float(np.sum(u * w) / max(float(np.sum(w)), 1e-12)) if np.any(w > 0) else float(np.median(u))
    return u - ref


def _fit_log_inv_mean_coeffs(lut_unit_rms: np.ndarray) -> tuple[float, float]:
    a_vals = np.linspace(0.01, 0.45, 18, dtype=np.float64)
    y_vals = np.array([math.log(float(np.mean(np.exp(-a * lut_unit_rms)))) for a in a_vals])
    design = np.column_stack([a_vals**2, a_vals**3])
    coef = np.linalg.lstsq(design, y_vals, rcond=None)[0]
    return float(coef[0]), float(coef[1])


def _upsample_periodic_c2_1d(lut: np.ndarray, target_bins: int = 2048) -> tuple[np.ndarray, np.ndarray]:
    arr = np.asarray(lut, dtype=np.float64)
    m = len(arr)
    x_in = np.arange(m + 1, dtype=np.float64) / float(m)
    y_in = np.append(arr, arr[0])
    cs = CubicSpline(x_in, y_in, bc_type="periodic")
    fine = cs(np.arange(target_bins, dtype=np.float64) / float(target_bins))
    dlut = np.roll(fine, -1) - fine
    return np.ascontiguousarray(fine, dtype=np.float64), np.ascontiguousarray(dlut, dtype=np.float64)


def _eval_periodic_cubic_lut(phase: np.ndarray, lut: np.ndarray, dlut: np.ndarray | None = None) -> np.ndarray:
    m = lut.shape[0]
    u = (phase - np.floor(phase)) * float(m)
    idx = np.minimum(u.astype(np.intp), m - 1)
    frac = u - idx
    if dlut is not None:
        return lut[idx] + frac * dlut[idx]
    return (1.0 - frac) * lut[idx] + frac * lut[(idx + 1) % m]


def _round_floats(arr: np.ndarray, decimals: int = 6) -> list[Any]:
    return np.round(np.asarray(arr, dtype=np.float64), decimals=decimals).tolist()


def _eval_compiled_channel_log_gain(compiled: dict[str, Any], ys: np.ndarray, xs: np.ndarray) -> np.ndarray:
    g_log = np.zeros((len(ys), len(xs)), dtype=np.float64)
    for ax_rec in compiled["axes"]:
        amp = np.maximum(ax_rec["sp_a"](ys, xs), 0.0)
        dphi = ax_rec["sp_p"](ys, xs)
        phase = ax_rec["fy"] * ys[:, None] + ax_rec["fx"] * xs[None, :] + dphi
        wave = _eval_periodic_cubic_lut(phase, ax_rec["lut_fine"], ax_rec["dlut_fine"])
        a2 = amp * amp
        g_log += amp * wave + a2 * (ax_rec["inv_c2"] + amp * ax_rec["inv_c3"])
    for fy, fx, sp_c, sp_s in compiled["cross"]:
        ct = sp_c(ys, xs)
        st = sp_s(ys, xs)
        ay = 2.0 * np.pi * fy * ys
        ax_v = 2.0 * np.pi * fx * xs
        cy, sy = np.cos(ay)[:, None], np.sin(ay)[:, None]
        cx, sx = np.cos(ax_v)[None, :], np.sin(ax_v)[None, :]
        g_log += (ct * cy + st * sy) * cx + (st * cy - ct * sy) * sx + 0.25 * (ct * ct + st * st)
    return g_log


def _compile_channel_record(model_dict: dict[str, Any]) -> dict[str, Any]:
    dark_offset = float(_finite_array(model_dict["dark_offset"], ndim=0))
    scale = float(_finite_array(model_dict["scale"], ndim=0))
    if dark_offset < 0.0 or not 0.5 <= scale <= 2.0:
        raise ValueError("Invalid QHD dark_offset or scale")

    axes_list = model_dict.get("axis_models")
    cross_list = model_dict.get("cross_modes", [])
    if not isinstance(axes_list, list) or not 1 <= len(axes_list) <= 2 or not isinstance(cross_list, list):
        raise ValueError("Invalid QHD 2D axis_models record")
    compiled_axes = []
    for ax_rec in axes_list:
        if not isinstance(ax_rec, dict) or ax_rec.get("axis") not in ("x", "y"):
            raise ValueError("Invalid QHD axis record")
        kys = _finite_array(ax_rec["knot_ys"], ndim=1)
        kxs = _finite_array(ax_rec["knot_xs"], ndim=1)
        amp = _finite_array(ax_rec["amp_knots"], ndim=2)
        dphi = _finite_array(ax_rec["dphi_knots"], ndim=2)
        lut = _finite_array(ax_rec["lut_deconv"], ndim=1)
        if (
            amp.shape != (len(kys), len(kxs))
            or dphi.shape != amp.shape
            or len(lut) < 32
            or np.any(amp < -1e-9)
            or np.any(amp > 1.0)
        ):
            raise ValueError("Invalid QHD knot or LUT geometry")
        lut_fine, dlut_fine = _upsample_periodic_c2_1d(lut, target_bins=2048)
        compiled_axes.append(
            {
                "axis": ax_rec["axis"],
                "fy": float(_finite_array(ax_rec["fy"], ndim=0)),
                "fx": float(_finite_array(ax_rec["fx"], ndim=0)),
                "sp_a": BicubicPatchSpline2D(kys, kxs, np.maximum(amp, 0.0)),
                "sp_p": BicubicPatchSpline2D(kys, kxs, dphi),
                "lut_fine": lut_fine,
                "dlut_fine": dlut_fine,
                "inv_c2": float(_finite_array(ax_rec["inv_c2"], ndim=0)),
                "inv_c3": float(_finite_array(ax_rec["inv_c3"], ndim=0)),
            }
        )
    compiled_cross = []
    for cm in cross_list:
        kys = _finite_array(cm["knot_ys"], ndim=1)
        kxs = _finite_array(cm["knot_xs"], ndim=1)
        ck = _finite_array(cm["c_knots"], ndim=2)
        sk = _finite_array(cm["s_knots"], ndim=2)
        if ck.shape != (len(kys), len(kxs)) or sk.shape != ck.shape:
            raise ValueError("Invalid QHD cross-mode geometry")
        compiled_cross.append(
            (
                float(_finite_array(cm["fy"], ndim=0)),
                float(_finite_array(cm["fx"], ndim=0)),
                BicubicPatchSpline2D(kys, kxs, ck),
                BicubicPatchSpline2D(kys, kxs, sk),
            )
        )
    return {
        "dark_offset": dark_offset,
        "scale": scale,
        "axes": compiled_axes,
        "cross": compiled_cross,
    }


def _axis_harmonic_suppression_db(
    log_before: np.ndarray,
    log_after: np.ndarray,
    clean_mask: np.ndarray,
    axis: str,
    period_bins: float,
) -> float:
    """Measure median-strip periodic harmonic power reduction (dB) along an axis."""
    profs_b, masks_b, _ = _strip_profiles_along_axis(log_before, clean_mask, axis, n_strips=8)
    profs_a, masks_a, _ = _strip_profiles_along_axis(log_after, clean_mask, axis, n_strips=8)
    if not profs_b or len(profs_b) != len(profs_a):
        return 0.0
    length = len(profs_b[0])
    f0 = 1.0 / max(float(period_bins), 1.0)
    nfft = max(1024, 1 << int(math.ceil(math.log2(4 * length))))
    freqs = np.fft.rfftfreq(nfft, d=1.0)
    df = float(freqs[1] - freqs[0])
    win = np.hanning(length)
    harm_mask = np.zeros(len(freqs), dtype=bool)
    for k in range(1, 5):
        if k * f0 <= 0.30:
            harm_mask |= np.abs(freqs - k * f0) <= max(2.0 * df, 0.02 * f0)
    if not harm_mask.any():
        return 0.0
    spec_b = np.median(
        [np.abs(np.fft.rfft(np.where(m, _winsorize_1d(p, m, 4.0), 0.0) * win, n=nfft)) ** 2 for p, m in zip(profs_b, masks_b)],
        axis=0,
    )
    spec_a = np.median(
        [np.abs(np.fft.rfft(np.where(m, _winsorize_1d(p, m, 4.0), 0.0) * win, n=nfft)) ** 2 for p, m in zip(profs_a, masks_a)],
        axis=0,
    )
    pow_b = float(np.sum(spec_b[harm_mask]))
    pow_a = float(np.sum(spec_a[harm_mask]))
    if pow_b <= 1e-24:
        return 0.0
    return float(10.0 * math.log10(pow_b / max(pow_a, 1e-24)))


def _fit_qhd_channel(
    img: np.ndarray,
    d_c: float,
    fg: np.ndarray,
    axes_info: dict[str, dict[str, Any]],
    ys32: np.ndarray,
    xs32: np.ndarray,
    native_shape_yx: tuple[int, int],
) -> tuple[dict[str, Any] | None, list[dict[str, Any]], tuple[float, float]]:
    h, w = native_shape_yx
    clean = _clean_inlier_mask(img, d_c, fg)
    med_fg = float(np.median(np.maximum(img[clean] - d_c, 1e-3))) if clean.any() else 100.0
    log_img = np.log(np.maximum(img - d_c, max(1e-3, 0.01 * med_fg)))
    w_obs = _compute_fg_and_edge_weights(img, log_img, d_c, clean, axes_info, ys32, xs32)

    p_bins_min = min(float(v["period_bins"]) for v in axes_info.values())
    taper32 = compute_support_taper_2d(fg, period_bins=p_bins_min)
    sp_taper = BicubicPatchSpline2D(ys32, xs32, taper32)

    lut_grid = np.linspace(0.0, 1.0, 256, endpoint=False, dtype=np.float64)
    active_axes = sorted(axes_info.keys())
    n_passes = 2 if len(active_axes) > 1 else 1
    axis_models_by_ax: dict[str, dict[str, Any]] = {}
    pred_by_axis: dict[str, np.ndarray] = {ax: np.zeros_like(log_img) for ax in active_axes}
    phi_warped_by_axis: dict[str, np.ndarray] = {}

    def _fit_axes(ax_order: list[str], passes: int) -> None:
        for _ in range(passes):
            for ax in ax_order:
                checkpoint()
                other_pred = sum((pred_by_axis[o] for o in ax_order if o != ax), np.zeros_like(log_img))
                info = axes_info[ax]
                p_nat = float(info["period_native_px"])
                p_bins = float(info["period_bins"])
                fn = float(info["freq_native"])
                tilt = float(info["tilt_cyc_per_native_orth_px"])
                fy = tilt if ax == "x" else fn
                fx = fn if ax == "x" else tilt

                hp_res = _period_exact_highpass_2d(log_img - other_pred, w_obs, ax, p_bins)
                knot_ys, knot_xs = _build_bandlimited_knot_grid((h, w), ax, p_nat)
                by_mat = _linear_bspline_hat_matrix(ys32, knot_ys)
                bx_mat = _linear_bspline_hat_matrix(xs32, knot_xs)
                reg_phase = _biharmonic_penalty_2d(len(knot_ys), len(knot_xs), lam_grad=0.10, lam_biharm=0.55)

                phi_base = fy * ys32[:, None] + fx * xs32[None, :]
                c1_k, s1_k = _solve_quadrature_mode_knots_irls(
                    hp_res,
                    w_obs,
                    np.cos(2.0 * np.pi * phi_base),
                    np.sin(2.0 * np.pi * phi_base),
                    by_mat,
                    bx_mat,
                    reg_phase,
                    n_irls=3,
                )
                z1_knots = c1_k - 1j * s1_k
                knot_w = by_mat.T @ w_obs @ bx_mat
                z1_ref = complex(np.sum(z1_knots * knot_w) / max(float(np.sum(knot_w)), 1e-12))
                if abs(z1_ref) < 1e-12:
                    z1_ref = 1.0 + 0.0j
                rel_phase_knots = np.angle(z1_knots * np.conj(z1_ref)) / (2.0 * np.pi)
                amp1_k = np.abs(z1_knots)
                med_a1 = max(float(np.median(amp1_k)), 1e-6)
                conf_k = (knot_w / max(float(np.max(knot_w)), 1e-9)) * (amp1_k / (amp1_k + 0.25 * med_a1))
                dphi_unwrapped = _unwrap_2d_phase_cycles(rel_phase_knots, conf_k)
                dphi_knots = np.clip(normalized_conv_2d(dphi_unwrapped, conf_k + 1e-3, sigma_yx=0.85), -0.25, 0.25)
                phi_warped32 = phi_base + (by_mat @ dphi_knots @ bx_mat.T)

                k_max = min(12, int(math.floor(1.0 / (2.8 * (fn * DOWNSAMPLE)))))
                k_list = list(range(1, max(1, k_max) + 1))
                cols = [np.cos(2.0 * np.pi * k * phi_warped32).ravel() for k in k_list] + [
                    np.sin(2.0 * np.pi * k * phi_warped32).ravel() for k in k_list
                ]
                design_w = np.column_stack(cols)
                amp1_32 = np.maximum(by_mat @ amp1_k @ bx_mat.T, 0.2 * med_a1)
                w_harm = w_obs.ravel() * (amp1_32.ravel() / max(med_a1, 1e-6))
                dw = design_w * w_harm[:, None]
                beta_w = _spd_solve(
                    design_w.T @ dw + 1e-12 * np.eye(design_w.shape[1]),
                    dw.T @ hp_res.ravel(),
                )
                nk = len(k_list)
                ak_raw, bk_raw = beta_w[:nk], beta_w[nk:]
                harm_amps = np.hypot(ak_raw, bk_raw)
                cut_h = 0.025 * float(np.max(harm_amps))

                t_raw32_grid = np.zeros_like(lut_grid)
                t_deconv_grid = np.zeros_like(lut_grid)
                kept_harmonics = []
                for idx_k, k in enumerate(k_list):
                    if k > 1 and harm_amps[idx_k] < cut_h:
                        continue
                    kept_harmonics.append(int(k))
                    ak, bk = float(ak_raw[idx_k]), float(bk_raw[idx_k])
                    ang_g = 2.0 * np.pi * k * lut_grid
                    wave_k = ak * np.cos(ang_g) + bk * np.sin(ang_g)
                    t_raw32_grid += wave_k
                    inv_s = 1.0 / (discrete_sinc_32(k * fy) * discrete_sinc_32(k * fx))
                    t_deconv_grid += inv_s * wave_k

                rms_raw = max(float(np.sqrt(np.mean(t_raw32_grid**2))), 1e-9)
                t_raw32_unit = (t_raw32_grid - float(t_raw32_grid.mean())) / rms_raw
                t_deconv_scaled = (t_deconv_grid - float(t_deconv_grid.mean())) / rms_raw

                dt_dphi_grid = np.gradient(np.pad(t_raw32_unit, 2, mode="wrap"))[2:-2] * float(len(lut_grid))
                t_at_32 = _eval_periodic_cubic_lut(phi_warped32, t_raw32_unit)
                # Gentle first-derivative penalty preserves linearly ramping shading all the way to slide edges
                reg_amp = _biharmonic_penalty_2d(len(knot_ys), len(knot_xs), lam_grad=0.012, lam_biharm=0.30)
                amp_knots = _solve_scalar_envelope_knots_irls(
                    hp_res, w_obs, t_at_32, by_mat, bx_mat, reg_amp, lower_bound=0.0, upper_bound=0.60, n_irls=3
                )
                amp32 = np.maximum(by_mat @ amp_knots @ bx_mat.T, 1e-4)
                dt_at_32 = _eval_periodic_cubic_lut(phi_warped32, dt_dphi_grid)
                ddphi_knots = _solve_scalar_envelope_knots_irls(
                    hp_res - amp32 * t_at_32,
                    w_obs,
                    amp32 * dt_at_32,
                    by_mat,
                    bx_mat,
                    reg_phase * 1.5,
                    lower_bound=-0.06,
                    upper_bound=0.06,
                    n_irls=2,
                )
                dphi_knots = np.clip(dphi_knots + ddphi_knots, -0.28, 0.28)
                phi_warped32 = phi_base + (by_mat @ dphi_knots @ bx_mat.T)
                t_at_32 = _eval_periodic_cubic_lut(phi_warped32, t_raw32_unit)
                amp_knots = _solve_scalar_envelope_knots_irls(
                    hp_res, w_obs, t_at_32, by_mat, bx_mat, reg_amp, lower_bound=0.0, upper_bound=0.60, n_irls=3
                )

                taper_knots = np.clip(sp_taper(knot_ys, knot_xs), 0.0, 1.0)
                amp_knots_tapered = np.clip(amp_knots * taper_knots, 0.0, 0.60)
                inv_c2, inv_c3 = _fit_log_inv_mean_coeffs(t_deconv_scaled)

                phi_warped_by_axis[ax] = phi_warped32
                pred_by_axis[ax] = (by_mat @ amp_knots_tapered @ bx_mat.T) * t_at_32
                axis_models_by_ax[ax] = {
                    "axis": ax,
                    "fy": fy,
                    "fx": fx,
                    "period_native_pixels": p_nat,
                    "frequency_cycles_per_native_pixel": fn,
                    "supported_harmonics": kept_harmonics,
                    "knot_ys": _round_floats(knot_ys, 3),
                    "knot_xs": _round_floats(knot_xs, 3),
                    "amp_knots": _round_floats(amp_knots_tapered, 6),
                    "dphi_knots": _round_floats(dphi_knots, 6),
                    "lut_deconv": _round_floats(t_deconv_scaled, 6),
                    "inv_c2": round(inv_c2, 6),
                    "inv_c3": round(inv_c3, 6),
                }

    _fit_axes(active_axes, n_passes)

    # Post-fit self-verification: drop any axis that fails to genuinely suppress periodic harmonic power
    verified_axes = []
    for ax in active_axes:
        checkpoint()
        supp_db = _axis_harmonic_suppression_db(
            log_img, log_img - pred_by_axis[ax], clean, ax, float(axes_info[ax]["period_bins"])
        )
        if supp_db >= 1.85:
            verified_axes.append(ax)
    if not verified_axes:
        return None, [], (1.0, 1.0)
    if len(verified_axes) < len(active_axes):
        active_axes = verified_axes
        pred_by_axis = {ax: np.zeros_like(log_img) for ax in active_axes}
        axis_models_by_ax = {}
        phi_warped_by_axis = {}
        _fit_axes(active_axes, 1)

    cross_modes = []
    if "x" in active_axes and "y" in active_axes:
        fx0 = float(axes_info["x"]["freq_native"])
        fy0 = float(axes_info["y"]["freq_native"])
        rem = log_img - pred_by_axis["x"] - pred_by_axis["y"]
        rem = _period_exact_highpass_2d(rem, w_obs, "x", float(axes_info["x"]["period_bins"]))
        rem = _period_exact_highpass_2d(rem, w_obs, "y", float(axes_info["y"]["period_bins"]))

        # Fast warped-phase 2D inner-product screen over tile-corner harmonic pairs (|ky|<=5, 1<=kx<=5, |ky|+kx<=6)
        w_sum = max(float(np.sum(w_obs)), 1e-12)
        wr_all = w_obs * rem
        phi_y_w = phi_warped_by_axis["y"]
        phi_x_w = phi_warped_by_axis["x"]
        ey1 = np.exp(-1j * 2.0 * np.pi * phi_y_w)
        ex1 = np.exp(-1j * 2.0 * np.pi * phi_x_w)
        ey_pows: dict[int, np.ndarray] = {1: ey1}
        ex_pows: dict[int, np.ndarray] = {1: ex1}
        for k_pow in range(2, 6):
            ey_pows[k_pow] = ey_pows[k_pow - 1] * ey1
            ex_pows[k_pow] = ex_pows[k_pow - 1] * ex1

        screened: list[tuple[float, int, int]] = []
        max_primary_proj = 0.0
        for kx_i in range(1, 6):
            if kx_i * fx0 * DOWNSAMPLE > 0.34:
                continue
            ex_k = ex_pows[kx_i]
            for ky_abs in range(1, 6):
                if ky_abs + kx_i > 6 or ky_abs * fy0 * DOWNSAMPLE > 0.34:
                    continue
                ey_pos = ey_pows[ky_abs]
                is_primary = ky_abs == 1 and kx_i == 1
                thr = 0.0012 if is_primary else (0.0022 if ky_abs + kx_i <= 4 else 0.0028)
                for sgn, ey_term in ((1, ey_pos), (-1, np.conj(ey_pos))):
                    ky_i = sgn * ky_abs
                    proj_amp = 2.0 * abs(complex(np.sum(wr_all * ey_term * ex_k))) / w_sum
                    if is_primary:
                        max_primary_proj = max(max_primary_proj, proj_amp)
                    if proj_amp >= thr:
                        screened.append((proj_amp, ky_i, kx_i))

        # Prioritize primary (+/-1, 1) first, then strongest higher 2D corner modes
        screened.sort(key=lambda item: (1 if (abs(item[1]) == 1 and item[2] == 1) else 0, item[0]), reverse=True)
        max_cross = 16 if max_primary_proj >= 0.004 else 8
        selected_pairs = screened[:max_cross]

        if selected_pairs:
            p_max_nat = max(axes_info["x"]["period_native_px"], axes_info["y"]["period_native_px"])
            k_ys_p, k_xs_p = _build_bandlimited_knot_grid((h, w), "2d", p_max_nat, max_knots_per_axis=14)
            by_p = _linear_bspline_hat_matrix(ys32, k_ys_p)
            bx_p = _linear_bspline_hat_matrix(xs32, k_xs_p)
            reg_p = _biharmonic_penalty_2d(len(k_ys_p), len(k_xs_p), lam_grad=0.04, lam_biharm=0.45)
            tk_p = np.clip(sp_taper(k_ys_p, k_xs_p), 0.0, 1.0)

            k_ys_m, k_xs_m = _build_bandlimited_knot_grid((h, w), "2d", 1.25 * p_max_nat, max_knots_per_axis=12)
            by_m = _linear_bspline_hat_matrix(ys32, k_ys_m)
            bx_m = _linear_bspline_hat_matrix(xs32, k_xs_m)
            reg_m = _biharmonic_penalty_2d(len(k_ys_m), len(k_xs_m), lam_grad=0.05, lam_biharm=0.55)
            tk_m = np.clip(sp_taper(k_ys_m, k_xs_m), 0.0, 1.0)

            k_ys_h, k_xs_h = _build_bandlimited_knot_grid((h, w), "2d", 1.50 * p_max_nat, max_knots_per_axis=10)
            by_h = _linear_bspline_hat_matrix(ys32, k_ys_h)
            bx_h = _linear_bspline_hat_matrix(xs32, k_xs_h)
            reg_h = _biharmonic_penalty_2d(len(k_ys_h), len(k_xs_h), lam_grad=0.06, lam_biharm=0.65)
            tk_h = np.clip(sp_taper(k_ys_h, k_xs_h), 0.0, 1.0)

            # Robust Huber weights on rem computed once for fast single-iteration higher-order solves
            active_rem = w_obs > 1e-4
            if active_rem.any():
                rem_mad = 1.4826 * float(np.median(np.abs(rem[active_rem] - np.median(rem[active_rem]))))
                rem_delta = max(1.345 * rem_mad, 0.02)
                w_rem = w_obs * np.minimum(1.0, rem_delta / np.maximum(np.abs(rem), 1e-12))
            else:
                w_rem = w_obs

            for _proj, ky_i, kx_i in selected_pairs:
                checkpoint()
                fy_c, fx_c = ky_i * fy0, kx_i * fx0
                order_c = abs(ky_i) + kx_i
                phi_c = 2.0 * np.pi * (fy_c * ys32[:, None] + fx_c * xs32[None, :])
                cc_c, ss_c = np.cos(phi_c), np.sin(phi_c)
                if order_c <= 2:
                    ck_c, sk_c = _solve_quadrature_mode_knots_irls(rem, w_obs, cc_c, ss_c, by_p, bx_p, reg_p, n_irls=2)
                    by_u, bx_u, k_ys_u, k_xs_u, tk_u = by_p, bx_p, k_ys_p, k_xs_p, tk_p
                    min_peak, min_med = 0.0025, 0.0012
                elif order_c == 3:
                    ck_c, sk_c = _solve_quadrature_mode_knots_irls(rem, w_rem, cc_c, ss_c, by_m, bx_m, reg_m, n_irls=1)
                    by_u, bx_u, k_ys_u, k_xs_u, tk_u = by_m, bx_m, k_ys_m, k_xs_m, tk_m
                    min_peak, min_med = 0.0038, 0.0018
                else:
                    ck_c, sk_c = _solve_quadrature_mode_knots_irls(rem, w_rem, cc_c, ss_c, by_h, bx_h, reg_h, n_irls=1)
                    by_u, bx_u, k_ys_u, k_xs_u, tk_u = by_h, bx_h, k_ys_h, k_xs_h, tk_h
                    min_peak, min_med = 0.0038, 0.0018
                amp_c = np.hypot(ck_c, sk_c)
                if float(np.max(amp_c)) >= min_peak and float(np.median(amp_c)) >= min_med:
                    pred_c = (by_u @ ck_c @ bx_u.T) * cc_c + (by_u @ sk_c @ bx_u.T) * ss_c
                    inv_s2d = 1.0 / (discrete_sinc_32(fy_c) * discrete_sinc_32(fx_c))
                    rem -= pred_c
                    cross_modes.append(
                        {
                            "fy": fy_c,
                            "fx": fx_c,
                            "knot_ys": _round_floats(k_ys_u, 3),
                            "knot_xs": _round_floats(k_xs_u, 3),
                            "c_knots": _round_floats(ck_c * inv_s2d * tk_u, 6),
                            "s_knots": _round_floats(sk_c * inv_s2d * tk_u, 6),
                        }
                    )

    ax_list = [axis_models_by_ax[ax] for ax in active_axes]
    provisional = {"axis_models": ax_list, "cross_modes": cross_modes, "dark_offset": round(d_c, 4), "scale": 1.0}
    comp_tmp = _compile_channel_record(provisional)
    lg32 = _eval_compiled_channel_log_gain(comp_tmp, ys32, xs32)
    gamma = round(calibrate_mean_preserving_scale(img, lg32, d_c), 6)
    provisional["scale"] = gamma
    g32 = fast_exp_gain(gamma, lg32)
    axes_summary = [
        {
            "axis": rec["axis"],
            "status": "accepted",
            "period_native_pixels": rec["period_native_pixels"],
            "frequency_cycles_per_native_pixel": rec["frequency_cycles_per_native_pixel"],
            "supported_harmonics": rec["supported_harmonics"],
        }
        for rec in ax_list
    ]
    return provisional, axes_summary, (float(g32.min()), float(g32.max()))


def fit_qhd_prediction(
    raw32: np.ndarray,
    names: list[str],
    native_shape_yx: tuple[int, int],
    *,
    check=lambda: None,
    progress=lambda _fraction: None,
) -> dict[str, Any]:
    """Fit the adopted BF-free 2D quadrature harmonic + pedestal shading model on 32x32 mean bins."""
    schema = QHD_2D_AFFINE_SCHEMA
    contract = contract_for_schema(schema)
    h, w = int(native_shape_yx[0]), int(native_shape_yx[1])
    fit_h, fit_w = h // DOWNSAMPLE, w // DOWNSAMPLE
    if min(fit_h, fit_w) < 8:
        raise ValueError("QHD 2D shading correction requires at least 8 complete 32-pixel bins per axis")

    with cancellation(check):
        darks: list[float] = []
        fgs: list[np.ndarray] = []
        for r in range(len(names)):
            checkpoint()
            d_c, fg, _ = estimate_conservative_dark_pedestal(raw32[r, :fit_h, :fit_w])
            darks.append(d_c)
            fgs.append(fg)

        discovered = discover_periodic_axes_patch_welch(raw32, list(names), (h, w), darks, fgs)
        progress(0.35)
        ys32 = bin32_centers(h)[:fit_h]
        xs32 = bin32_centers(w)[:fit_w]

        records: list[dict[str, Any]] = []
        for row, name in enumerate(names):
            checkpoint()
            axes_info = discovered.get(row, {})
            rec: dict[str, Any] = {
                "channel_index": row,
                "channel_name": name,
                "status": "abstained",
                "applied": False,
                "reason": "DAPI_identity_policy" if name == "DAPI" else "no_supported_periodic_pattern",
                "template_status": "abstained",
                "template_reason": "DAPI_identity_policy" if name == "DAPI" else "no_supported_periodic_pattern",
                "axes_summary": [],
                "gain_bounds": [1.0, 1.0],
                "model": None,
            }
            if name != "DAPI" and axes_info:
                img = np.asarray(raw32[row, :fit_h, :fit_w], dtype=np.float64)
                d_c = float(darks[row])
                fg = fgs[row]
                ch_model, axes_sum, bounds = _fit_qhd_channel(img, d_c, fg, axes_info, ys32, xs32, (h, w))
                if ch_model is not None and (bounds[1] - bounds[0] > 1e-4 or abs(bounds[0] - 1.0) > 1e-4):
                    rec.update(
                        status="accepted",
                        applied=True,
                        reason=None,
                        template_status="accepted",
                        template_reason=None,
                        axes_summary=axes_sum,
                        gain_bounds=[float(bounds[0]), float(bounds[1])],
                        model=ch_model,
                    )
            records.append(rec)
            progress(0.35 + 0.60 * (row + 1) / max(len(names), 1))
        checkpoint()

    return {
        "channel_models": records,
        "diagnostics": {
            "schema": schema,
            "uses_bf": False,
            "channel_names": list(names),
            "native_shape_yx": [h, w],
            "downsample": DOWNSAMPLE,
            "input_shape_ncyx": [1, *raw32.shape],
            "method": contract["method"],
            "algorithm": contract["algorithm"],
            "config": frozen_qhd_config(schema),
            "DAPI_application": "exact_identity",
            "status": "accepted" if any(r["applied"] for r in records) else "abstained",
        },
    }


class QhdModel:
    """Hash-verifiable, thread-safe native-pixel evaluator for ``BF_free_qhd_2d_affine/1``."""

    SCHEMA = QHD_2D_AFFINE_SCHEMA
    FIELD_NAMES = FIELD_NAMES

    def __init__(self, path: Any, *, max_model_bytes: int = MAX_MODEL_BYTES) -> None:
        self.path = None if hasattr(path, "read") else Path(path)
        _archive_budget(path, max_model_bytes)
        self.data = np.load(path, allow_pickle=False)
        self._shared_gains: tuple[Any, str, int] | None = None
        try:
            schema = self.data["model_schema"]
            if schema.shape != () or schema.dtype.kind != "U" or schema.item() != QHD_2D_AFFINE_SCHEMA:
                raise ValueError("Unsupported QHD shading model schema")
            self.model_schema = str(schema.item())
            indices, enabled = self.data["channel_indices"], self.data["enabled"]
            names = self.data["channel_names"]
            if (
                indices.ndim != 1
                or indices.dtype.kind not in "iu"
                or not 1 <= len(indices) <= 3
                or np.any(indices < 0)
                or len(np.unique(indices)) != len(indices)
                or enabled.shape != indices.shape
                or enabled.dtype.kind != "b"
                or names.shape != indices.shape
                or names.dtype.kind != "U"
            ):
                raise ValueError("Invalid QHD shading channel mapping")
            self.indices = list(map(int, indices))
            self.enabled = list(map(bool, enabled))
            self.channel_names = names.tolist()
            self.native_shape_yx = self.data["native_shape_yx"]
            factor = self.data["downsample"]
            if factor.shape != () or factor.dtype.kind not in "iu" or factor.item() != DOWNSAMPLE:
                raise ValueError("Invalid QHD mean-bin factor")
            self.downsample = int(factor.item())
            payload = self.data["prediction_json"]
            if payload.shape != () or payload.dtype.kind != "U":
                raise ValueError("Invalid QHD prediction record")
            self.prediction = json.loads(
                payload.item(),
                parse_constant=lambda _val: (_ for _ in ()).throw(ValueError("Nonfinite QHD JSON value")),
            )
            self.validate()
        except BaseException:
            self.data.close()
            raise

    def validate(self) -> None:
        native = self.native_shape_yx
        if native.shape != (2,) or native.dtype.kind not in "iu" or np.any(native < 1):
            raise ValueError("Invalid QHD native geometry")
        ny, nx = int(native[0]), int(native[1])
        if min(ny // DOWNSAMPLE, nx // DOWNSAMPLE) < 8:
            raise ValueError("Invalid QHD complete-bin geometry")
        if (
            len(self.indices) != len(self.enabled)
            or len(self.indices) != len(self.channel_names)
            or not 1 <= len(self.indices) <= 3
            or len(set(self.indices)) != len(self.indices)
            or any(_integer(idx, "Channel index") < 0 for idx in self.indices)
            or len(set(self.channel_names)) != len(self.channel_names)
            or set(self.channel_names) - {"FITC", "CY3", "DAPI"}
            or any(not isinstance(item, (bool, np.bool_)) for item in self.enabled)
        ):
            raise ValueError("Invalid QHD channel mapping")
        prediction = self.prediction
        if not isinstance(prediction, dict) or set(prediction) != {"channel_models", "diagnostics"}:
            raise ValueError("Invalid QHD prediction payload")
        diag = prediction["diagnostics"]
        contract = contract_for_schema(self.model_schema)
        if (
            not isinstance(diag, dict)
            or diag.get("schema") != self.model_schema
            or diag.get("uses_bf") is not False
            or diag.get("method") != contract["method"]
            or diag.get("algorithm") != contract["algorithm"]
            or diag.get("config") != frozen_qhd_config(self.model_schema)
            or diag.get("DAPI_application") != "exact_identity"
            or diag.get("channel_names") != self.channel_names
            or diag.get("native_shape_yx") != native.tolist()
            or diag.get("downsample") != DOWNSAMPLE
            or diag.get("input_shape_ncyx") != [1, len(self.indices), (ny + 31) // 32, (nx + 31) // 32]
        ):
            raise ValueError("Consensus/BF-free QHD geometry, method, or provenance differs")

        records = prediction["channel_models"]
        if not isinstance(records, list) or len(records) != len(self.indices):
            raise ValueError("Invalid QHD channel records")

        compiled_list: list[dict[str, Any] | None] = []
        bounds: list[tuple[float, float]] = []
        probe_y = np.linspace(0.0, float(ny - 1), min(ny, 64), dtype=np.float64)
        probe_x = np.linspace(0.0, float(nx - 1), min(nx, 64), dtype=np.float64)

        for row, (name, is_enabled, rec) in enumerate(zip(self.channel_names, self.enabled, records)):
            if (
                not isinstance(rec, dict)
                or rec.get("channel_index") != row
                or rec.get("channel_name") != name
                or rec.get("status") not in ("accepted", "abstained")
                or type(rec.get("applied")) is not bool
                or (is_enabled and not rec["applied"])
                or (name == "DAPI" and (is_enabled or rec["applied"]))
            ):
                raise ValueError("Invalid QHD application policy")
            model_dict = rec.get("model")
            if model_dict is None:
                if rec["applied"] or is_enabled or rec["status"] != "abstained":
                    raise ValueError("QHD enabled channel lacks a model")
                compiled_list.append(None)
                bounds.append((1.0, 1.0))
                continue
            if rec["status"] != "accepted" or not isinstance(model_dict, dict):
                raise ValueError("Invalid QHD accepted model")
            comp = _compile_channel_record(copy.deepcopy(model_dict))
            g_probe = fast_exp_gain(comp["scale"], _eval_compiled_channel_log_gain(comp, probe_y, probe_x))
            if (
                not np.isfinite(g_probe).all()
                or float(g_probe.min()) < GAIN_MIN - 1e-12
                or float(g_probe.max()) > GAIN_MAX + 1e-12
            ):
                raise ValueError("QHD gain lies outside physical bounds")
            compiled_list.append(comp)
            bounds.append((float(g_probe.min()), float(g_probe.max())) if is_enabled else (1.0, 1.0))

        self.gain_bounds = bounds
        self._compiled = compiled_list

    def share_gains(self, cache: Any, tag: str, tile: int) -> None:
        self._shared_gains = None if cache is None else (cache, str(tag), int(tile))

    def _eval_gain_region(self, slot: int, h: int, w: int, y: int, x: int) -> np.ndarray:
        comp = self._compiled[slot]
        if comp is None or not self.enabled[slot]:
            return np.broadcast_to(np.ones((), dtype=np.float32), (h, w))
        if h == 0 or w == 0:
            return np.empty((h, w), dtype=np.float32)
        xs = np.arange(x, x + w, dtype=np.float64)
        scale = float(comp["scale"])
        out = np.empty((h, w), dtype=np.float32)
        for r0 in range(0, h, _ROW_CHUNK):
            r1 = min(h, r0 + _ROW_CHUNK)
            ys = np.arange(y + r0, y + r1, dtype=np.float64)
            g_log = _eval_compiled_channel_log_gain(comp, ys, xs)
            out[r0:r1, :] = fast_exp_gain(scale, g_log).astype(np.float32)
        return out

    def gain(self, c: int, shape: tuple[int, int], origin: tuple[int, int]) -> np.ndarray:
        c = _integer(c, "Channel index")
        if len(shape) != 2 or len(origin) != 2:
            raise ValueError("Gain shape and origin require two integers")
        h, w = (_integer(v, "Gain shape") for v in shape)
        y, x = (_integer(v, "Gain origin") for v in origin)
        ny, nx = map(int, self.native_shape_yx)
        if c < 0 or min(h, w, y, x) < 0 or y + h > ny or x + w > nx:
            raise ValueError("Gain region lies outside the native frame")
        if c not in self.indices:
            return np.broadcast_to(np.ones((), dtype=np.float32), (h, w))
        slot = self.indices.index(c)
        if not self.enabled[slot]:
            return np.broadcast_to(np.ones((), dtype=np.float32), (h, w))
        shared = self._shared_gains
        if shared is not None:
            cache, tag, tile = shared
            if 0 < h <= tile and 0 < w <= tile and y % tile == 0 and x % tile == 0:
                key = (tag, int(c), y, x, h, w)
                cached = cache.get(key)
                if cached is None:
                    cached = self._eval_gain_region(slot, h, w, y, x)
                    cached.setflags(write=False)
                    cache.put(key, cached)
                return cached
        return self._eval_gain_region(slot, h, w, y, x)

    def dark_offset(self, c: int) -> float:
        c = _integer(c, "Channel index")
        if c not in self.indices:
            return 0.0
        slot = self.indices.index(c)
        comp = self._compiled[slot]
        if comp is None or not self.enabled[slot]:
            return 0.0
        return float(comp["dark_offset"])

    def correct(
        self,
        c: int,
        raw: np.ndarray,
        y: int,
        x: int,
        support: np.ndarray | None = None,
    ) -> np.ndarray:
        raw_arr = np.asarray(raw)
        if raw_arr.ndim != 2 or raw_arr.dtype.kind not in "iuf":
            raise ValueError("Correction expects a real two-dimensional native tile")
        g = self.gain(c, raw_arr.shape, (y, x))
        if c not in self.indices or not self.enabled[self.indices.index(c)]:
            out = np.asarray(raw_arr, dtype=np.float32)
        else:
            out = apply_affine_shading_correction(raw_arr, g, self.dark_offset(c))
        if support is not None:
            sup = np.asarray(support)
            if sup.shape != raw_arr.shape or sup.dtype.kind != "b":
                raise ValueError("Correction support must be a same-shape boolean mask")
            out = np.where(sup, out, 0).astype(np.float32)
        return out
