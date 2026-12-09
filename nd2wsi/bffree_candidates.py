"""Top-3 evaluated BF-free fluorescence shading correction candidate models.

Provides three self-contained, cancellation-aware algorithms fitted strictly on
32x32 target fluorescence block means (never reading BF pixels or camera priors,
and keeping DAPI as exact identity):
  1. ``qhd_2d_affine`` (``BF_free_qhd_2d_affine/1``):
     2D waveform-locked quadrature phase-tracking harmonic demodulation with
     conservative sCMOS dark-pedestal restoration, 32-px box sinc deconvolution,
     and C2 bicubic patch splines.
  2. ``basic_2d_modulated`` (``BF_free_basic_2d_modulated/1``):
     Phase-aligned virtual-tile 2D-DCT reweighted-L1 BaSiC flat-field/dark-field
     estimation (Peng et al., 2017) with smooth C2 2D spatial modulation.
  3. ``variational_log_gsr`` (``BF_free_variational_log_gsr/1``):
     Split-gated log-domain Chambolle-Pock primal-dual directional stripe/band
     decomposition (Escande et al., 2017; Rottmayer et al., 2025).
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
from scipy.fft import dctn, idctn
from scipy.interpolate import CubicSpline
from scipy.linalg import cho_factor, cho_solve
from scipy.ndimage import (
    distance_transform_edt,
    gaussian_filter,
    gaussian_filter1d,
    map_coordinates,
    uniform_filter1d,
)
from scipy.optimize import minimize_scalar
from scipy.signal import detrend, find_peaks

from .bffree_consensus_math import cancellation, checkpoint
from .bffree_serialization import (
    BASIC_2D_MODULATED_SCHEMA,
    CANDIDATE_ALGORITHMS,
    CANDIDATE_SCHEMAS,
    QHD_2D_AFFINE_SCHEMA,
    SCHEMA_BY_ALGORITHM,
    VARIATIONAL_LOG_GSR_SCHEMA,
    contract_for_schema,
)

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
_ROW_CHUNK = 128


def frozen_candidate_config(schema: str) -> dict[str, Any]:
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
        raise ValueError("Nonfinite or non-real candidate shading model array")
    if ndim is not None and arr.ndim != ndim:
        raise ValueError(f"Expected {ndim}-D array in candidate shading model")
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
                raise ValueError("Unsupported or oversized candidate shading model archive")
    except zipfile.BadZipFile as exc:
        raise ValueError("Invalid candidate shading model archive") from exc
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
            cy = CubicSpline(gy, val, axis=0, bc_type="natural").c  # (4, ny-1, nx)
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
        dy = (yc - self.gy[iy])[:, None, None]
        dx = (xc - self.gx[ix])[None, :]
        ix_lo = int(ix.min())
        ix_hi = int(ix.max())
        sub = self._patch[iy, ix_lo : ix_hi + 1]
        px_c = ((sub[:, :, 0, :] * dy + sub[:, :, 1, :]) * dy + sub[:, :, 2, :]) * dy + sub[:, :, 3, :]
        rel_ix = ix - ix_lo
        return (
            ((px_c[:, rel_ix, 0] * dx + px_c[:, rel_ix, 1]) * dx + px_c[:, rel_ix, 2]) * dx
            + px_c[:, rel_ix, 3]
        )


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
    """Estimate additive camera dark pedestal D_c >= 0 from 32x32 overview bins."""
    checkpoint()
    a = np.asarray(img32, dtype=np.float64)
    pos = np.isfinite(a) & (a > 0.0)
    if int(pos.sum()) < 64:
        return 0.0, pos, {"mode": "empty", "dark_offset": 0.0}

    vals = a[pos]
    q005, q50, q90 = np.percentile(vals, [0.5, 50.0, 90.0])
    dyn = q90 - q005
    min_pedestal = max(5.0, 0.05 * q90) if q90 <= 255.0 else 15.0
    if q005 <= min_pedestal or dyn <= 0.22 * q005:
        return 0.0, pos, {"mode": "no_pedestal_contrast", "dark_offset": 0.0}

    bg_cand = pos & (a <= q005 + 0.045 * dyn)
    fg_cand = pos & (a >= q50)
    bg_frac = float(bg_cand.sum()) / float(pos.sum())
    if bg_frac < 0.025 or int(bg_cand.sum()) < 24 or int(fg_cand.sum()) < 32:
        return 0.0, pos, {"mode": "no_empty_glass_cluster", "dark_offset": 0.0}

    bg_vals = a[bg_cand]
    bg_med = float(np.median(bg_vals))
    bg_mad = 1.4826 * float(np.median(np.abs(bg_vals - bg_med)))
    if bg_mad > 0.045 * bg_med + min(4.0, 0.02 * dyn):
        return 0.0, pos, {"mode": "floor_not_flat", "dark_offset": 0.0}

    smooth_bg = normalized_conv_2d(a, bg_cand.astype(np.float64), sigma_yx=5.0)
    smooth_fg = normalized_conv_2d(a, fg_cand.astype(np.float64), sigma_yx=5.0)
    osc_bg = float(np.median(np.abs(a[bg_cand] - smooth_bg[bg_cand]) / np.maximum(smooth_bg[bg_cand], 1e-3)))
    osc_fg = float(np.median(np.abs(a[fg_cand] - smooth_fg[fg_cand]) / np.maximum(smooth_fg[fg_cand], 1e-3)))
    if osc_fg <= 1e-5 or osc_bg > 0.38 * osc_fg:
        return 0.0, pos, {"mode": "floor_is_modulated_tissue", "dark_offset": 0.0}

    d_hat = max(0.0, bg_med)
    fg_thr = bg_med + max(4.5 * bg_mad, 0.025 * dyn)
    fg_mask = pos & (a > fg_thr)
    if float(fg_mask.sum()) < 0.08 * float(pos.sum()):
        fg_mask = pos & (a > bg_med + 2.0 * bg_mad)
    return d_hat, fg_mask, {"mode": "empty_glass_pedestal", "dark_offset": d_hat}


def _strip_profiles_along_axis(
    log_img: np.ndarray,
    fg_mask: np.ndarray,
    axis: str,
    n_strips: int = 8,
) -> tuple[list[np.ndarray], list[float]]:
    checkpoint()
    img = log_img if axis == "x" else log_img.T
    msk = fg_mask if axis == "x" else fg_mask.T
    h_orth, w_per = img.shape
    n_s = max(2, min(int(n_strips), max(2, h_orth // 4)))
    edges = np.linspace(0, h_orth, n_s + 1, dtype=int)
    profiles: list[np.ndarray] = []
    strip_centers: list[float] = []
    hp_win = min(max(17, (w_per // 3) | 1), 129)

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
            macro = uniform_filter1d(prof, size=hp_win, mode="nearest")
            p_hp = detrend(prof - macro, type="linear")
        else:
            p_hp = np.zeros(w_per, dtype=np.float64)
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
                    pv_q - uniform_filter1d(pv_q, size=win_loc, mode="nearest"),
                    type="linear",
                )
                used_bins += c1 - c0
            if used_bins < 20:
                continue
        profiles.append(p_hp)
        strip_centers.append(0.5 * (r0 + r1 - 1))
    return profiles, strip_centers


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
    nuis = design[:, :2] @ np.linalg.lstsq(design[:, :2], prof, rcond=None)[0]
    base_var = float(np.mean((prof - nuis) ** 2))
    res_var = float(np.mean((prof - design @ beta) ** 2))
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

    strips_cache: dict[tuple[int, str], tuple[list[np.ndarray], list[float]]] = {}
    welch_cache: dict[tuple[int, str], tuple[np.ndarray, np.ndarray]] = {}
    proposals_by_ax: dict[str, list[float]] = {"x": [], "y": []}

    for row, _name in enumerate(ordered_names):
        checkpoint()
        img = np.asarray(raw32[row, :fit_h, :fit_w], dtype=np.float64)
        d_c = float(dark_by_row[row])
        fg = fg_by_row[row][:fit_h, :fit_w]
        if float(fg.mean()) < 0.08:
            continue
        eps = max(1e-3, 0.01 * float(np.median(np.maximum(img[fg] - d_c, 1e-3))))
        log_img = np.log(np.maximum(img - d_c, eps))

        for ax in ("x", "y"):
            length = fit_w if ax == "x" else fit_h
            f_low = max(1.0 / period_max_bins, min_repeats / float(max(length, 1)))
            f_high = 1.0 / period_min_bins
            if length < 48 or f_low >= f_high:
                continue
            profs, centers_orth = _strip_profiles_along_axis(log_img, fg, ax, n_strips=8)
            if len(profs) < 2:
                continue
            strips_cache[(row, ax)] = (profs, centers_orth)

            nfft = max(1024, 1 << int(math.ceil(math.log2(4 * length))))
            win = np.hanning(length)
            freqs = np.fft.rfftfreq(nfft, d=1.0)
            specs = np.array([np.abs(np.fft.rfft(p * win, n=nfft)) ** 2 for p in profs])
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

    accepted_by_row: dict[int, dict[str, dict[str, Any]]] = {r: {} for r in range(len(ordered_names))}
    for row, name in enumerate(ordered_names):
        checkpoint()
        if name == "DAPI":
            continue
        for ax in ("x", "y"):
            if (row, ax) not in strips_cache:
                continue
            profs, centers_orth = strips_cache[(row, ax)]
            freqs_w, med_spec = welch_cache[(row, ax)]
            coords = coords_by_ax[ax]
            length = len(coords)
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
                pk_s = max(
                    float(np.max(med_spec[np.abs(freqs_w - k * s) <= max(2.0 * df_w, 0.018 * s)]))
                    if np.any(np.abs(freqs_w - k * s) <= max(2.0 * df_w, 0.018 * s))
                    else 0.0
                    for k in (1, 2, 3)
                    if k * s <= 0.32
                )
                if pk_s / fl_s >= 6.5:
                    dedup_seeds.append((s, pk_s / fl_s))
            dedup_seeds.sort(key=lambda item: item[1], reverse=True)

            p_mat = np.asarray(profs, dtype=np.float64)
            u_coord = (coords - coords.mean()) / max(float(np.ptp(coords)), 1.0)
            nuis_d = np.column_stack([np.ones(length), u_coord])
            p_base = p_mat - (nuis_d @ np.linalg.lstsq(nuis_d, p_mat.T, rcond=None)[0]).T
            base_vars = np.maximum(np.mean(p_base * p_base, axis=1), 1e-20)

            def _batch_strip_r2(
                p_sub: np.ndarray,
                c_sub: np.ndarray,
                bv_sub: np.ndarray,
                f_try: float,
                h_list: list[int],
            ) -> np.ndarray:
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

            best_rec: dict[str, Any] | None = None
            for seed, _seed_snr in dedup_seeds[:5]:
                checkpoint()
                lo_b = max(f_low, seed - 1.2 / length)
                hi_b = min(f_high, seed + 1.2 / length)
                if lo_b >= hi_b:
                    continue

                opt_res = minimize_scalar(
                    lambda f_t: -float(np.median(_batch_strip_r2(p_mat, coords, base_vars, f_t, [1, 2, 3]))),
                    bounds=(lo_b, hi_b),
                    method="bounded",
                    options={"xatol": 1e-7, "maxiter": 25},
                )
                f_ref = float(opt_res.x) if opt_res.success else seed
                if f_ref <= f_low * 1.001 or f_ref >= f_high * 0.999:
                    continue

                noise_mask = band_search.copy()
                harms_check = [k for k in (1, 2, 3) if k * f_ref <= 0.32]
                if not harms_check:
                    continue
                for k in range(1, 6):
                    noise_mask &= np.abs(freqs_w - k * f_ref) > max(2.5 * df_w, 0.03 * f_ref)
                if int(noise_mask.sum()) < 8:
                    continue
                floor_w = max(float(np.median(med_spec[noise_mask])), 1e-24)
                snr_harms = []
                for k in harms_check:
                    lobe = np.abs(freqs_w - k * f_ref) <= max(1.8 * df_w, 0.015 * f_ref)
                    pk_pow = float(np.max(med_spec[lobe])) if lobe.any() else 0.0
                    snr_harms.append(pk_pow / floor_w)
                max_welch_snr = max(snr_harms)
                if max_welch_snr < 8.0 or snr_harms[0] < 4.5:
                    continue

                strip_phasors: list[np.ndarray] = []
                kept_y_orth: list[float] = []
                kept_profs: list[np.ndarray] = []
                strip_amps: list[float] = []
                strip_r2s: list[float] = []
                lr_corrs: list[float] = []
                active_halves: list[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]] = []

                for s_idx, p in enumerate(profs):
                    nz = np.flatnonzero(np.abs(p) > 1e-12)
                    if len(nz) < 20:
                        continue
                    p_sup = p[nz]
                    c_sup = coords[nz]
                    ph_full, w_full, r2_full = _fit_harmonic_1d_huber(p_sup, c_sup, f_ref, harms_check, n_iter=2)
                    amp_rms = float(np.std(w_full))
                    strip_phasors.append(ph_full)
                    kept_y_orth.append(float(centers_orth[s_idx]))
                    kept_profs.append(p)
                    strip_amps.append(amp_rms)
                    strip_r2s.append(r2_full)

                    mid_s = len(nz) // 2
                    ph_l, _, _ = _fit_harmonic_1d_huber(p_sup[:mid_s], c_sup[:mid_s], f_ref, harms_check, n_iter=1)
                    ph_r, _, _ = _fit_harmonic_1d_huber(p_sup[mid_s:], c_sup[mid_s:], f_ref, harms_check, n_iter=1)
                    v_l = np.concatenate([ph_l.real, ph_l.imag])
                    v_r = np.concatenate([ph_r.real, ph_r.imag])
                    denom_lr = float(np.linalg.norm(v_l) * np.linalg.norm(v_r))
                    lr_agree = float(np.dot(v_l, v_r) / denom_lr) if denom_lr > 1e-18 else 0.0
                    lr_corrs.append(lr_agree)
                    if amp_rms >= 0.0045 and r2_full >= 0.06 and lr_agree >= 0.65:
                        active_halves.append((p_sup[:mid_s], c_sup[:mid_s], p_sup[mid_s:], c_sup[mid_s:]))

                min_needed_strips = max(2, int(math.ceil(0.50 * len(profs))))
                if len(active_halves) < min_needed_strips or not strip_phasors:
                    continue

                f_grid_lr = np.linspace(max(f_low, 0.94 * f_ref), min(f_high, 1.06 * f_ref), 25)
                drifts_lr: list[float] = []
                half_cycles_list: list[float] = []
                for pl_s, cl_s, pr_s, cr_s in active_halves:
                    bvl = np.array([max(float(np.var(pl_s)), 1e-20)])
                    bvr = np.array([max(float(np.var(pr_s)), 1e-20)])
                    r2l = [float(_batch_strip_r2(pl_s[None, :], cl_s, bvl, fg_t, [1, 2])[0]) for fg_t in f_grid_lr]
                    r2r = [float(_batch_strip_r2(pr_s[None, :], cr_s, bvr, fg_t, [1, 2])[0]) for fg_t in f_grid_lr]
                    drifts_lr.append(abs(float(f_grid_lr[int(np.argmax(r2l))] - f_grid_lr[int(np.argmax(r2r))])) / f_ref)
                    half_span = 0.5 * (float(np.ptp(cl_s)) + float(np.ptp(cr_s)))
                    half_cycles_list.append(max(0.5, half_span * f_ref))
                med_lr_drift = float(np.median(drifts_lr))
                med_half_cycles = float(np.median(half_cycles_list)) if half_cycles_list else 4.0
                max_allowed_drift = max(0.045, min(0.14, 0.28 / max(med_half_cycles, 1.0)))

                med_amp = float(np.median(strip_amps))
                med_r2 = float(np.median(strip_r2s))
                med_lr_corr = float(np.median(lr_corrs))
                if med_amp < 0.0045 or med_r2 < 0.055 or med_lr_corr < 0.65 or med_lr_drift > max_allowed_drift:
                    continue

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
                if coherence < 0.62:
                    continue

                k_max = min(8, int(math.floor(1.0 / (3.3 * f_ref))))
                k_all = list(range(1, max(1, k_max) + 1))
                aligned_phasors = []
                for p, yc in zip(kept_profs, y_orth):
                    nz = np.flatnonzero(np.abs(p) > 1e-12)
                    ph_k, _, _ = _fit_harmonic_1d_huber(p[nz], coords[nz], f_ref, k_all, n_iter=2)
                    rot = np.exp(-1j * 2.0 * np.pi * np.asarray(k_all) * tilt_cyc_per_bin * (yc - y_orth.mean()))
                    aligned_phasors.append(ph_k * rot)
                ph_mat = np.asarray(aligned_phasors)
                mean_ph = np.mean(ph_mat, axis=0)
                amps_k = np.abs(mean_ph)
                coh_k = np.abs(np.sum(ph_mat, axis=0)) / np.maximum(np.sum(np.abs(ph_mat), axis=0), 1e-18)

                supported_k = []
                amp_cut = max(0.0025, 0.045 * float(np.max(amps_k)))
                for idx_k, k in enumerate(k_all):
                    if k == 1 or (amps_k[idx_k] >= amp_cut and coh_k[idx_k] >= 0.55):
                        supported_k.append(int(k))

                score = float((med_amp**2) * med_r2 * coherence)
                cand_info = {
                    "axis": ax,
                    "freq_bin": f_ref,
                    "freq_native": f_ref / float(DOWNSAMPLE),
                    "period_bins": 1.0 / f_ref,
                    "period_native_px": float(DOWNSAMPLE) / f_ref,
                    "tilt_cyc_per_native_orth_px": tilt_cyc_per_bin / float(DOWNSAMPLE),
                    "supported_harmonics": supported_k,
                    "template_phasors": {int(k): complex(mean_ph[k - 1]) for k in supported_k},
                    "welch_snr": float(max_welch_snr),
                    "med_amp_log": med_amp,
                    "med_r2": med_r2,
                    "strip_coherence": coherence,
                    "score": score,
                }
                if best_rec is None or score > best_rec["score"]:
                    best_rec = cand_info

            if best_rec is not None:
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
    win = max(5, int(round(period_bins)))
    ax_idx = 1 if axis == "x" else 0
    orth_ax = 0 if axis == "x" else 1
    w = np.maximum(weights, 0.0)
    num = uniform_filter1d(log_img * w, size=win, axis=ax_idx, mode="nearest")
    den = uniform_filter1d(w, size=win, axis=ax_idx, mode="nearest")
    num = gaussian_filter1d(num, sigma=1.5, axis=orth_ax, mode="nearest")
    den = gaussian_filter1d(den, sigma=1.5, axis=orth_ax, mode="nearest")
    base = np.where(den > 1e-5, num / np.maximum(den, 1e-12), log_img)
    return log_img - base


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


def _unwrap_2d_phase_cycles(phase_cyc: np.ndarray) -> np.ndarray:
    rad = phase_cyc * (2.0 * np.pi)
    u = np.unwrap(np.unwrap(rad, axis=0), axis=1) / (2.0 * np.pi)
    return u - float(np.median(u))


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


def _build_c2_periodic_2d_lut(t2d: np.ndarray, lut_size: int = 256) -> np.ndarray:
    arr = np.asarray(t2d, dtype=np.float64)
    m = arr.shape[0]
    pad = 3
    grid_p = (np.arange(-pad, m + pad, dtype=np.float64) + 0.5) / float(m)
    sp = BicubicPatchSpline2D(grid_p, grid_p, np.pad(arr, pad, mode="wrap"))
    fine = np.linspace(0.0, 1.0, lut_size, endpoint=False, dtype=np.float64)
    return np.ascontiguousarray(sp(fine, fine), dtype=np.float64)


def _eval_periodic_2d_lut(phi_y: np.ndarray, phi_x: np.ndarray, lut2d: np.ndarray) -> np.ndarray:
    m = lut2d.shape[0]
    mf = float(m)
    uy = (phi_y - np.floor(phi_y)) * mf
    ux = (phi_x - np.floor(phi_x)) * mf
    iy0 = np.minimum(uy.astype(np.intp), m - 1)
    ix0 = np.minimum(ux.astype(np.intp), m - 1)
    fy = uy - iy0
    fx = ux - ix0
    iy1 = (iy0 + 1) % m
    ix1 = (ix0 + 1) % m
    flat = lut2d.ravel()
    r0 = iy0 * m
    r1 = iy1 * m
    return (1.0 - fy) * ((1.0 - fx) * flat[r0 + ix0] + fx * flat[r0 + ix1]) + fy * (
        (1.0 - fx) * flat[r1 + ix0] + fx * flat[r1 + ix1]
    )


def _basic_ladmap_2d_dct(
    tiles_kyx: np.ndarray,
    fg_weights_kyx: np.ndarray,
    *,
    n_reweight: int = 2,
    n_inner: int = 16,
) -> np.ndarray:
    checkpoint()
    stack = np.asarray(tiles_kyx, dtype=np.float64)
    k_tiles, mh, mw = stack.shape
    p_pix = mh * mw
    if k_tiles < 2:
        return np.ones((mh, mw), dtype=np.float64)

    global_scale = max(float(np.mean(stack)), 1e-9)
    x_mat = stack.reshape(k_tiles, p_pix).T / global_scale
    w_fg = np.clip(np.asarray(fg_weights_kyx, dtype=np.float64).reshape(k_tiles, p_pix).T, 0.05, 1.0)

    d_mean_dct = dctn(np.mean(x_mat, axis=1).reshape(mh, mw), norm="ortho")
    d_mean_dct[0, 0] = 0.0
    lam_s = max(float(np.sum(np.abs(d_mean_dct)) / 40.0), 1e-4)

    w_rw = w_fg.copy()
    s_vec = np.ones(p_pix, dtype=np.float64)
    b_vec = np.maximum(np.median(x_mat, axis=0), 1e-3)
    e_mat = np.zeros_like(x_mat)
    norm_x = max(float(np.linalg.norm(x_mat, ord=2)), 1e-6)

    for _ in range(n_reweight):
        y_dual = np.zeros_like(x_mat)
        mu = 6.0 / norm_x
        mu_max = mu * 1e6
        for _ in range(n_inner):
            checkpoint()
            low_rank = np.outer(s_vec, b_vec)
            r_e = x_mat - low_rank + y_dual / mu
            e_mat = np.sign(r_e) * np.maximum(np.abs(r_e) - w_rw / mu, 0.0)

            m_clean = x_mat - e_mat + y_dual / mu
            b_norm2 = max(float(np.dot(b_vec, b_vec)), 1e-12)
            s_ls = (m_clean @ b_vec) / b_norm2
            s_dct = dctn(s_ls.reshape(mh, mw), norm="ortho")
            dc_val = float(s_dct[0, 0])
            tau_s = lam_s / (mu * b_norm2)
            s_dct = np.sign(s_dct) * np.maximum(np.abs(s_dct) - tau_s, 0.0)
            s_dct[0, 0] = dc_val
            s_img = np.clip(idctn(s_dct, norm="ortho"), 0.35, 2.5)
            s_mean = float(s_img.mean())
            s_img = s_img / s_mean if s_mean > 1e-9 else np.ones((mh, mw), dtype=np.float64)
            s_vec = s_img.ravel()

            s_norm2 = max(float(np.dot(s_vec, s_vec)), 1e-12)
            b_vec = np.maximum((s_vec @ m_clean) / s_norm2, 1e-4)

            primal_res = x_mat - np.outer(s_vec, b_vec) - e_mat
            y_dual += mu * primal_res
            mu = min(mu * 1.28, mu_max)
            if float(np.linalg.norm(primal_res)) / max(float(np.linalg.norm(x_mat)), 1e-9) < 1e-5:
                break

        rel_res = np.abs(e_mat) / np.maximum(b_vec[None, :], 1e-3)
        w_rw = w_fg / (rel_res + 0.08)
        w_rw /= max(float(np.mean(w_rw)), 1e-12)

    flatfield = np.clip(s_vec.reshape(mh, mw), GAIN_MIN, GAIN_MAX)
    return flatfield / max(float(flatfield.mean()), 1e-12)


def _resample_virtual_tiles(
    img32: np.ndarray,
    fg_mask: np.ndarray,
    period_y_bins: float,
    period_x_bins: float,
    phase_bins: int = 40,
    max_tiles: int = 24,
) -> tuple[np.ndarray, np.ndarray]:
    checkpoint()
    h32, w32 = img32.shape
    ny_cyc = max(1, int(math.floor(h32 / max(period_y_bins, 2.0))))
    nx_cyc = max(1, int(math.floor(w32 / max(period_x_bins, 2.0))))
    theta = (np.arange(phase_bins, dtype=np.float64) + 0.5) / float(phase_bins)
    ty_grid, tx_grid = np.meshgrid(theta, theta, indexing="ij")

    cand_coords = [(jy, jx) for jy in range(ny_cyc) for jx in range(nx_cyc)]
    if len(cand_coords) > max_tiles * 2:
        step_c = max(1, len(cand_coords) // (max_tiles * 2))
        cand_coords = cand_coords[::step_c]

    tiles: list[np.ndarray] = []
    weights: list[np.ndarray] = []
    meta_recs: list[tuple[int, int]] = []
    fg_f = fg_mask.astype(np.float64)

    for jy, jx in cand_coords:
        yb = np.clip((jy + ty_grid) * period_y_bins - 0.5, 0.0, max(h32 - 1.0, 0.0))
        xb = np.clip((jx + tx_grid) * period_x_bins - 0.5, 0.0, max(w32 - 1.0, 0.0))
        w_tile = map_coordinates(fg_f, [yb, xb], order=1, mode="nearest")
        if float(w_tile.mean()) < 0.50:
            continue
        val_tile = map_coordinates(img32, [yb, xb], order=1, mode="nearest")
        med_t = float(np.median(val_tile))
        mad_t = max(1.4826 * float(np.median(np.abs(val_tile - med_t))), 0.05 * max(med_t, 1e-3))
        w_rob = w_tile / (1.0 + np.maximum(0.0, (val_tile - med_t) / (3.0 * mad_t)) ** 2)
        tiles.append(val_tile)
        weights.append(w_rob)
        meta_recs.append((jy, jx))
        if len(tiles) >= max_tiles:
            break

    if not tiles:
        return np.empty((0, phase_bins, phase_bins)), np.empty((0, phase_bins, phase_bins))

    tile_arr = np.asarray(tiles, dtype=np.float64)
    weight_arr = np.asarray(weights, dtype=np.float64)

    if len(tile_arr) >= 4:
        norm_tiles = tile_arr / np.maximum(np.median(tile_arr, axis=(1, 2), keepdims=True), 1e-6) - 1.0
        ref = np.median(norm_tiles, axis=0)
        ref_fft = np.conj(np.fft.fft2(ref - ref.mean()))
        max_shift = max(1, int(round(0.12 * phase_bins)))
        aligned_t, aligned_w = [], []
        for idx, (jy, jx) in enumerate(meta_recs):
            cur = norm_tiles[idx] - norm_tiles[idx].mean()
            shifted = np.fft.fftshift(np.fft.ifft2(np.fft.fft2(cur) * ref_fft).real)
            c0 = phase_bins // 2
            sub = shifted[c0 - max_shift : c0 + max_shift + 1, c0 - max_shift : c0 + max_shift + 1]
            by, bx = np.unravel_index(int(np.argmax(sub)), sub.shape)
            dphi_y = -float(by - max_shift) / float(phase_bins)
            dphi_x = -float(bx - max_shift) / float(phase_bins)
            yb_u = np.clip((jy + ty_grid + dphi_y) * period_y_bins - 0.5, 0.0, max(h32 - 1.0, 0.0))
            xb_u = np.clip((jx + tx_grid + dphi_x) * period_x_bins - 0.5, 0.0, max(w32 - 1.0, 0.0))
            aligned_t.append(map_coordinates(img32, [yb_u, xb_u], order=1, mode="nearest"))
            aligned_w.append(map_coordinates(fg_f, [yb_u, xb_u], order=1, mode="nearest"))
        tile_arr = np.asarray(aligned_t, dtype=np.float64)
        weight_arr = np.asarray(aligned_w, dtype=np.float64)

    return tile_arr, weight_arr


def _deconvolve_2d_template_sinc32(
    template_2d: np.ndarray,
    freq_y_native: float,
    freq_x_native: float,
    active_y: bool,
    active_x: bool,
) -> np.ndarray:
    m = template_2d.shape[0]
    ft = np.fft.fft2(template_2d)
    ky = np.fft.fftfreq(m) * float(m)
    kx = np.fft.fftfreq(m) * float(m)
    ky_g, kx_g = np.meshgrid(ky, kx, indexing="ij")
    keep = np.zeros((m, m), dtype=bool)
    inv_sinc = np.ones((m, m), dtype=np.float64)
    for iy in range(m):
        for ix in range(m):
            hy = int(round(ky_g[iy, ix]))
            hx = int(round(kx_g[iy, ix]))
            if hy == 0 and hx == 0:
                continue
            if not active_y and hy != 0:
                continue
            if not active_x and hx != 0:
                continue
            if abs(hy) > 8 or abs(hx) > 8:
                continue
            if abs(hy) > 0 and abs(hx) > 0 and (abs(hy) > 2 or abs(hx) > 2):
                continue
            fy = abs(hy) * freq_y_native if active_y else 0.0
            fx = abs(hx) * freq_x_native if active_x else 0.0
            if fy * DOWNSAMPLE > 0.32 or fx * DOWNSAMPLE > 0.32:
                continue
            keep[iy, ix] = True
            inv_sinc[iy, ix] = 1.0 / (discrete_sinc_32(fy) * discrete_sinc_32(fx))
    out = np.fft.ifft2(np.where(keep, ft * inv_sinc, 0.0)).real
    return out - float(out.mean())


def _chambolle_pock_directional_stripe(
    log_hp: np.ndarray,
    axis: str,
    period_bins: float,
    *,
    mu_parallel: float = 2.4,
    mu_sparse: float = 0.05,
    mu_periodic: float = 0.45,
    n_iters: int = 80,
) -> np.ndarray:
    checkpoint()
    work = np.asarray(log_hp if axis == "x" else log_hp.T, dtype=np.float64)
    _h, w = work.shape
    p_shift = max(4, min(max(w // 2, 1), int(round(period_bins))))

    dx_l0 = np.zeros_like(work)
    dx_l0[:, :-1] = work[:, 1:] - work[:, :-1]

    sigma = 1.0 / math.sqrt(8.0)
    tau = 1.0 / (math.sqrt(8.0) + 4.0 * mu_periodic)

    s = np.zeros_like(work)
    s_bar = np.zeros_like(work)
    px = np.zeros_like(work)
    py = np.zeros_like(work)
    dx_s = np.zeros_like(work)
    dy_s = np.zeros_like(work)
    div = np.zeros_like(work)
    per_grad = np.zeros_like(work)

    for it in range(n_iters):
        if it % 8 == 0:
            checkpoint()
        dx_s[:, :-1] = s_bar[:, 1:] - s_bar[:, :-1]
        dx_s[:, -1] = 0.0
        px = np.clip(px + sigma * (dx_s - dx_l0), -1.0, 1.0)

        dy_s[:-1, :] = s_bar[1:, :] - s_bar[:-1, :]
        dy_s[-1, :] = 0.0
        py = np.clip(py + sigma * dy_s, -mu_parallel, mu_parallel)

        div.fill(0.0)
        if work.shape[1] >= 2:
            div[:, 0] -= px[:, 0]
            if work.shape[1] > 2:
                div[:, 1:-1] += px[:, :-2] - px[:, 1:-1]
            div[:, -1] += px[:, -2]
        if work.shape[0] >= 2:
            div[0, :] -= py[0, :]
            if work.shape[0] > 2:
                div[1:-1, :] += py[:-2, :] - py[1:-1, :]
            div[-1, :] += py[-2, :]

        per_grad.fill(0.0)
        if w > p_shift:
            diff_p = s[:, p_shift:] - s[:, :-p_shift]
            per_grad[:, :-p_shift] -= diff_p
            per_grad[:, p_shift:] += diff_p

        s_tmp = s - tau * (div + mu_periodic * per_grad)
        s_next = np.sign(s_tmp) * np.maximum(np.abs(s_tmp) - tau * mu_sparse, 0.0)
        s_bar = 2.0 * s_next - s
        s = s_next

    s -= uniform_filter1d(s, size=max(5, int(round(period_bins)) | 1), axis=1, mode="nearest")
    s = gaussian_filter1d(s, sigma=max(1.5, 0.35 * period_bins), axis=0, mode="nearest")
    return s if axis == "x" else s.T


def _round_floats(arr: np.ndarray, decimals: int = 6) -> list[Any]:
    return np.round(np.asarray(arr, dtype=np.float64), decimals=decimals).tolist()


def _eval_compiled_channel_log_gain(compiled: dict[str, Any], ys: np.ndarray, xs: np.ndarray) -> np.ndarray:
    kind = compiled["kind"]
    if kind == "qhd_2d_affine":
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
    if kind == "basic_2d_modulated":
        amp = np.maximum(compiled["sp_a"](ys, xs), 0.0)
        dy = compiled["sp_dy"](ys, xs)
        dx = compiled["sp_dx"](ys, xs)
        py = (ys[:, None] + 0.5) * compiled["fy_native"] + compiled["tilt_y"] * xs[None, :] + dy
        px = (xs[None, :] + 0.5) * compiled["fx_native"] + compiled["tilt_x"] * ys[:, None] + dx
        t_val = _eval_periodic_2d_lut(py, px, compiled["lut256"])
        return amp * t_val + 0.5 * (amp * amp) * compiled["t_var"]
    if kind == "variational_log_gsr":
        g_log = np.zeros((len(ys), len(xs)), dtype=np.float64)
        for sp_comp in compiled["components"]:
            g_log += sp_comp(ys, xs)
        return g_log
    raise ValueError(f"Unsupported compiled candidate model kind: {kind}")


def _compile_channel_record(schema: str, model_dict: dict[str, Any]) -> dict[str, Any]:
    dark_offset = float(_finite_array(model_dict["dark_offset"], ndim=0))
    scale = float(_finite_array(model_dict["scale"], ndim=0))
    if dark_offset < 0.0 or not 0.5 <= scale <= 2.0:
        raise ValueError("Invalid candidate dark_offset or scale")

    if schema == QHD_2D_AFFINE_SCHEMA:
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
            "kind": "qhd_2d_affine",
            "dark_offset": dark_offset,
            "scale": scale,
            "axes": compiled_axes,
            "cross": compiled_cross,
        }

    if schema == BASIC_2D_MODULATED_SCHEMA:
        t2d = _finite_array(model_dict["template_2d"], ndim=2)
        if t2d.shape[0] != t2d.shape[1] or not 16 <= t2d.shape[0] <= 128:
            raise ValueError("Invalid Virtual-Tile BaSiC 2D template shape")
        kys = _finite_array(model_dict["knot_ys"], ndim=1)
        kxs = _finite_array(model_dict["knot_xs"], ndim=1)
        amp = _finite_array(model_dict["amp_knots"], ndim=2)
        dy = _finite_array(model_dict["dphi_y_knots"], ndim=2)
        dx = _finite_array(model_dict["dphi_x_knots"], ndim=2)
        if (
            amp.shape != (len(kys), len(kxs))
            or dy.shape != amp.shape
            or dx.shape != amp.shape
            or np.any(amp < -1e-9)
            or np.any(amp > 1.0)
        ):
            raise ValueError("Invalid Virtual-Tile BaSiC modulation knot geometry")
        return {
            "kind": "basic_2d_modulated",
            "dark_offset": dark_offset,
            "scale": scale,
            "lut256": _build_c2_periodic_2d_lut(t2d, lut_size=256),
            "t_var": float(_finite_array(model_dict["t_var"], ndim=0)),
            "fy_native": float(_finite_array(model_dict["fy_native"], ndim=0)),
            "fx_native": float(_finite_array(model_dict["fx_native"], ndim=0)),
            "tilt_y": float(_finite_array(model_dict["tilt_y"], ndim=0)),
            "tilt_x": float(_finite_array(model_dict["tilt_x"], ndim=0)),
            "sp_a": BicubicPatchSpline2D(kys, kxs, np.maximum(amp, 0.0)),
            "sp_dy": BicubicPatchSpline2D(kys, kxs, dy),
            "sp_dx": BicubicPatchSpline2D(kys, kxs, dx),
        }

    if schema == VARIATIONAL_LOG_GSR_SCHEMA:
        comps = model_dict.get("components")
        if not isinstance(comps, list) or not 1 <= len(comps) <= 2:
            raise ValueError("Invalid Variational Log-GSR components")
        splines = []
        for comp in comps:
            kys = _finite_array(comp["grid_ys"], ndim=1)
            kxs = _finite_array(comp["grid_xs"], ndim=1)
            lg = _finite_array(comp["log_gain"], ndim=2)
            if lg.shape != (len(kys), len(kxs)):
                raise ValueError("Invalid Variational Log-GSR component grid shape")
            splines.append(BicubicPatchSpline2D(kys, kxs, lg))
        return {
            "kind": "variational_log_gsr",
            "dark_offset": dark_offset,
            "scale": scale,
            "components": splines,
        }

    raise ValueError(f"Unsupported candidate schema: {schema}")


def _fit_qhd_channel(
    img: np.ndarray,
    d_c: float,
    fg: np.ndarray,
    axes_info: dict[str, dict[str, Any]],
    ys32: np.ndarray,
    xs32: np.ndarray,
    native_shape_yx: tuple[int, int],
) -> tuple[dict[str, Any], list[dict[str, Any]], tuple[float, float]]:
    h, w = native_shape_yx
    med_fg = float(np.median(np.maximum(img[fg] - d_c, 1e-3))) if fg.any() else 100.0
    log_img = np.log(np.maximum(img - d_c, max(1e-3, 0.01 * med_fg)))
    w_obs = _compute_fg_and_edge_weights(img, log_img, d_c, fg, axes_info, ys32, xs32)

    p_bins_min = min(float(v["period_bins"]) for v in axes_info.values())
    taper32 = compute_support_taper_2d(fg, period_bins=p_bins_min)
    sp_taper = BicubicPatchSpline2D(ys32, xs32, taper32)

    lut_grid = np.linspace(0.0, 1.0, 256, endpoint=False, dtype=np.float64)
    active_axes = sorted(axes_info.keys())
    n_passes = 2 if len(active_axes) > 1 else 1
    axis_models_by_ax: dict[str, dict[str, Any]] = {}
    pred_by_axis: dict[str, np.ndarray] = {ax: np.zeros_like(log_img) for ax in active_axes}

    for _ in range(n_passes):
        for ax in active_axes:
            checkpoint()
            other_pred = sum((pred_by_axis[o] for o in active_axes if o != ax), np.zeros_like(log_img))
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
            dphi_unwrapped = _unwrap_2d_phase_cycles(rel_phase_knots)
            dphi_knots = np.clip(normalized_conv_2d(dphi_unwrapped, conf_k + 1e-3, sigma_yx=0.85), -0.25, 0.25)
            phi_warped32 = phi_base + (by_mat @ dphi_knots @ bx_mat.T)

            k_max = min(8, int(math.floor(1.0 / (3.0 * (fn * DOWNSAMPLE)))))
            k_list = list(range(1, max(1, k_max) + 1))
            cols = [np.cos(2.0 * np.pi * k * phi_warped32).ravel() for k in k_list] + [
                np.sin(2.0 * np.pi * k * phi_warped32).ravel() for k in k_list
            ]
            design_w = np.column_stack(cols)
            amp1_32 = np.maximum(by_mat @ amp1_k @ bx_mat.T, 0.2 * med_a1)
            sqrt_w = np.sqrt(w_obs.ravel() * (amp1_32.ravel() / max(med_a1, 1e-6)))
            beta_w = np.linalg.lstsq(design_w * sqrt_w[:, None], hp_res.ravel() * sqrt_w, rcond=None)[0]
            nk = len(k_list)
            ak_raw, bk_raw = beta_w[:nk], beta_w[nk:]
            harm_amps = np.hypot(ak_raw, bk_raw)
            cut_h = 0.035 * float(np.max(harm_amps))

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
            reg_amp = _biharmonic_penalty_2d(len(knot_ys), len(knot_xs), lam_grad=0.05, lam_biharm=0.30)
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

    cross_modes = []
    if "x" in axes_info and "y" in axes_info:
        fx0 = float(axes_info["x"]["freq_native"])
        fy0 = float(axes_info["y"]["freq_native"])
        rem = log_img - pred_by_axis["x"] - pred_by_axis["y"]
        rem -= gaussian_filter(rem, sigma=0.9 * p_bins_min, mode="nearest")
        k_ys, k_xs = _build_bandlimited_knot_grid(
            (h, w), "2d", max(axes_info["x"]["period_native_px"], axes_info["y"]["period_native_px"])
        )
        by_c = _linear_bspline_hat_matrix(ys32, k_ys)
        bx_c = _linear_bspline_hat_matrix(xs32, k_xs)
        reg_c = _biharmonic_penalty_2d(len(k_ys), len(k_xs), lam_grad=0.25, lam_biharm=1.20)
        tk_c = np.clip(sp_taper(k_ys, k_xs), 0.0, 1.0)
        inv_s2d = 1.0 / (discrete_sinc_32(fy0) * discrete_sinc_32(fx0))
        for sgn in (1.0, -1.0):
            fy_c, fx_c = sgn * fy0, fx0
            phi_c = 2.0 * np.pi * (fy_c * ys32[:, None] + fx_c * xs32[None, :])
            cc_c, ss_c = np.cos(phi_c), np.sin(phi_c)
            ck_c, sk_c = _solve_quadrature_mode_knots_irls(rem, w_obs, cc_c, ss_c, by_c, bx_c, reg_c, n_irls=2)
            if float(np.max(np.hypot(ck_c, sk_c))) >= 0.002:
                rem -= (by_c @ ck_c @ bx_c.T) * cc_c + (by_c @ sk_c @ bx_c.T) * ss_c
                cross_modes.append(
                    {
                        "fy": fy_c,
                        "fx": fx_c,
                        "knot_ys": _round_floats(k_ys, 3),
                        "knot_xs": _round_floats(k_xs, 3),
                        "c_knots": _round_floats(ck_c * inv_s2d * tk_c, 6),
                        "s_knots": _round_floats(sk_c * inv_s2d * tk_c, 6),
                    }
                )

    ax_list = [axis_models_by_ax[ax] for ax in active_axes]
    provisional = {"axis_models": ax_list, "cross_modes": cross_modes, "dark_offset": round(d_c, 4), "scale": 1.0}
    comp_tmp = _compile_channel_record(QHD_2D_AFFINE_SCHEMA, provisional)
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


def _fit_basic_channel(
    img: np.ndarray,
    d_c: float,
    fg: np.ndarray,
    axes_info: dict[str, dict[str, Any]],
    ys32: np.ndarray,
    xs32: np.ndarray,
    native_shape_yx: tuple[int, int],
) -> tuple[dict[str, Any] | None, list[dict[str, Any]], tuple[float, float]]:
    h, w = native_shape_yx
    fit_h, fit_w = img.shape
    has_x = "x" in axes_info
    has_y = "y" in axes_info
    px_bins = float(axes_info["x"]["period_bins"]) if has_x else min(max(float(fit_w) / 3.0, 2.5), 32.0)
    py_bins = float(axes_info["y"]["period_bins"]) if has_y else min(max(float(fit_h) / 3.0, 2.5), 32.0)

    tiles, w_tiles = _resample_virtual_tiles(
        np.maximum(img - d_c, 0.0), fg, period_y_bins=py_bins, period_x_bins=px_bins, phase_bins=40
    )
    if len(tiles) < 4:
        return None, [], (1.0, 1.0)

    flat_s = _basic_ladmap_2d_dct(tiles, w_tiles, n_reweight=2, n_inner=16)
    log_s = np.log(np.clip(flat_s, GAIN_MIN, GAIN_MAX))
    log_s -= float(log_s.mean())
    fx_nat = float(axes_info["x"]["freq_native"]) if has_x else 1.0 / (px_bins * DOWNSAMPLE)
    fy_nat = float(axes_info["y"]["freq_native"]) if has_y else 1.0 / (py_bins * DOWNSAMPLE)
    tilt_x = float(axes_info["x"]["tilt_cyc_per_native_orth_px"]) if has_x else 0.0
    tilt_y = float(axes_info["y"]["tilt_cyc_per_native_orth_px"]) if has_y else 0.0

    t2d_raw = _deconvolve_2d_template_sinc32(log_s, 0.0, 0.0, active_y=has_y, active_x=has_x)
    t2d_deconv = _deconvolve_2d_template_sinc32(log_s, fy_nat, fx_nat, active_y=has_y, active_x=has_x)
    rms_t = max(float(np.sqrt(np.mean(t2d_raw**2))), 1e-6)
    t2d_raw_unit = t2d_raw / rms_t
    t2d_deconv_unit = t2d_deconv / rms_t

    p_max_nat = max(px_bins, py_bins) * DOWNSAMPLE
    knot_ys, knot_xs = _build_bandlimited_knot_grid((h, w), "2d", p_max_nat * 0.75)
    by_mat = _linear_bspline_hat_matrix(ys32, knot_ys)
    bx_mat = _linear_bspline_hat_matrix(xs32, knot_xs)
    reg_p = _biharmonic_penalty_2d(len(knot_ys), len(knot_xs), lam_grad=0.12, lam_biharm=0.55)
    reg_a = _biharmonic_penalty_2d(len(knot_ys), len(knot_xs), lam_grad=0.06, lam_biharm=0.35)

    med_fg = float(np.median(np.maximum(img[fg] - d_c, 1e-3))) if fg.any() else 100.0
    log_img = np.log(np.maximum(img - d_c, max(1e-3, 0.01 * med_fg)))
    w_obs = _compute_fg_and_edge_weights(img, log_img, d_c, fg, axes_info, ys32, xs32)
    hp = log_img - normalized_conv_2d(log_img, w_obs + 1e-4, sigma_yx=0.8 * min(px_bins, py_bins))

    dphi_x_knots = np.zeros((len(knot_ys), len(knot_xs)), dtype=np.float64)
    dphi_y_knots = np.zeros((len(knot_ys), len(knot_xs)), dtype=np.float64)
    knot_w = by_mat.T @ w_obs @ bx_mat

    if has_x:
        phi_x0 = (xs32[None, :] + 0.5) * fx_nat + tilt_x * ys32[:, None]
        cx1, sx1 = _solve_quadrature_mode_knots_irls(
            hp, w_obs, np.cos(2.0 * np.pi * phi_x0), np.sin(2.0 * np.pi * phi_x0), by_mat, bx_mat, reg_p, n_irls=2
        )
        zx = cx1 - 1j * sx1
        zx_ref = complex(np.sum(zx * knot_w) / max(float(np.sum(knot_w)), 1e-12))
        if abs(zx_ref) < 1e-12:
            zx_ref = 1.0 + 0.0j
        dphi_x_knots = np.clip(_unwrap_2d_phase_cycles(np.angle(zx * np.conj(zx_ref)) / (2.0 * np.pi)), -0.22, 0.22)
    if has_y:
        phi_y0 = (ys32[:, None] + 0.5) * fy_nat + tilt_y * xs32[None, :]
        cy1, sy1 = _solve_quadrature_mode_knots_irls(
            hp, w_obs, np.cos(2.0 * np.pi * phi_y0), np.sin(2.0 * np.pi * phi_y0), by_mat, bx_mat, reg_p, n_irls=2
        )
        zy = cy1 - 1j * sy1
        zy_ref = complex(np.sum(zy * knot_w) / max(float(np.sum(knot_w)), 1e-12))
        if abs(zy_ref) < 1e-12:
            zy_ref = 1.0 + 0.0j
        dphi_y_knots = np.clip(_unwrap_2d_phase_cycles(np.angle(zy * np.conj(zy_ref)) / (2.0 * np.pi)), -0.22, 0.22)

    lut_traw = _build_c2_periodic_2d_lut(t2d_raw_unit, lut_size=256)
    py32 = (ys32[:, None] + 0.5) * (fy_nat if has_y else 0.0) + tilt_y * xs32[None, :] + (by_mat @ dphi_y_knots @ bx_mat.T)
    px32 = (xs32[None, :] + 0.5) * (fx_nat if has_x else 0.0) + tilt_x * ys32[:, None] + (by_mat @ dphi_x_knots @ bx_mat.T)
    carrier32 = _eval_periodic_2d_lut(py32, px32, lut_traw)

    amp_knots = _solve_scalar_envelope_knots_irls(
        hp, w_obs, carrier32, by_mat, bx_mat, reg_a, lower_bound=0.0, upper_bound=0.60, n_irls=3
    )
    taper32 = compute_support_taper_2d(fg, period_bins=min(px_bins, py_bins))
    sp_taper = BicubicPatchSpline2D(ys32, xs32, taper32)
    amp_knots = np.clip(amp_knots * np.clip(sp_taper(knot_ys, knot_xs), 0.0, 1.0), 0.0, 0.60)

    provisional = {
        "template_2d": _round_floats(t2d_deconv_unit, 6),
        "t_var": round(float(np.mean(t2d_deconv_unit**2)), 6),
        "fy_native": fy_nat if has_y else 0.0,
        "fx_native": fx_nat if has_x else 0.0,
        "tilt_y": tilt_y,
        "tilt_x": tilt_x,
        "knot_ys": _round_floats(knot_ys, 3),
        "knot_xs": _round_floats(knot_xs, 3),
        "amp_knots": _round_floats(amp_knots, 6),
        "dphi_y_knots": _round_floats(dphi_y_knots, 6),
        "dphi_x_knots": _round_floats(dphi_x_knots, 6),
        "dark_offset": round(d_c, 4),
        "scale": 1.0,
    }
    comp_tmp = _compile_channel_record(BASIC_2D_MODULATED_SCHEMA, provisional)
    lg32 = _eval_compiled_channel_log_gain(comp_tmp, ys32, xs32)
    gamma = round(calibrate_mean_preserving_scale(img, lg32, d_c), 6)
    provisional["scale"] = gamma
    g32 = fast_exp_gain(gamma, lg32)
    axes_summary = [
        {
            "axis": ax,
            "status": "accepted",
            "period_native_pixels": float(axes_info[ax]["period_native_px"]),
            "frequency_cycles_per_native_pixel": float(axes_info[ax]["freq_native"]),
            "supported_harmonics": list(axes_info[ax]["supported_harmonics"]),
        }
        for ax in sorted(axes_info.keys())
    ]
    return provisional, axes_summary, (float(g32.min()), float(g32.max()))


def _decimate_orthogonal_grid(
    ys32: np.ndarray,
    xs32: np.ndarray,
    field: np.ndarray,
    axis: str,
    period_bins: float,
) -> dict[str, Any]:
    """Keep full 32-px Nyquist resolution along the stripe axis while decimating the smooth orthogonal axis."""
    step_orth = max(1, int(math.floor(0.25 * period_bins)))
    if axis == "x":
        idx_y = np.unique(np.append(np.arange(0, len(ys32), step_orth), len(ys32) - 1))
        if len(idx_y) > 180:
            idx_y = np.unique(np.round(np.linspace(0, len(ys32) - 1, 180)).astype(int))
        idx_x = np.arange(len(xs32))
        if len(idx_x) > 1400:
            idx_x = np.unique(np.round(np.linspace(0, len(xs32) - 1, 1400)).astype(int))
        sub = field[np.ix_(idx_y, idx_x)]
        return {
            "axis": "x",
            "grid_ys": _round_floats(ys32[idx_y], 3),
            "grid_xs": _round_floats(xs32[idx_x], 3),
            "log_gain": _round_floats(sub, 5),
        }
    idx_x = np.unique(np.append(np.arange(0, len(xs32), step_orth), len(xs32) - 1))
    if len(idx_x) > 180:
        idx_x = np.unique(np.round(np.linspace(0, len(xs32) - 1, 180)).astype(int))
    idx_y = np.arange(len(ys32))
    if len(idx_y) > 1400:
        idx_y = np.unique(np.round(np.linspace(0, len(ys32) - 1, 1400)).astype(int))
    sub = field[np.ix_(idx_y, idx_x)]
    return {
        "axis": "y",
        "grid_ys": _round_floats(ys32[idx_y], 3),
        "grid_xs": _round_floats(xs32[idx_x], 3),
        "log_gain": _round_floats(sub, 5),
    }


def _fit_variational_gsr_channel(
    img: np.ndarray,
    d_c: float,
    fg: np.ndarray,
    axes_info: dict[str, dict[str, Any]],
    ys32: np.ndarray,
    xs32: np.ndarray,
) -> tuple[dict[str, Any], list[dict[str, Any]], tuple[float, float]]:
    med_fg = float(np.median(np.maximum(img[fg] - d_c, 1e-3))) if fg.any() else 100.0
    log_raw = np.log(np.maximum(img - d_c, max(1e-3, 0.01 * med_fg)))
    p_bins = float(np.mean([v["period_bins"] for v in axes_info.values()]))
    log_inp = np.where(fg, log_raw, normalized_conv_2d(log_raw, fg.astype(np.float64), sigma_yx=0.6 * p_bins))
    taper = compute_support_taper_2d(fg, period_bins=p_bins)

    g_running = np.zeros_like(log_inp)
    components = []
    for ax in sorted(axes_info.keys()):
        pb = float(axes_info[ax]["period_bins"])
        res_in = log_inp - g_running
        macro = uniform_filter1d(
            res_in,
            size=max(5, int(round(pb)) | 1),
            axis=1 if ax == "x" else 0,
            mode="nearest",
        )
        s_ax = _chambolle_pock_directional_stripe(res_in - macro, axis=ax, period_bins=pb, n_iters=80)
        s_tapered = np.clip(s_ax * taper, math.log(GAIN_MIN), math.log(GAIN_MAX))
        g_running += s_tapered
        components.append(_decimate_orthogonal_grid(ys32, xs32, s_tapered, ax, pb))

    provisional = {"components": components, "dark_offset": round(d_c, 4), "scale": 1.0}
    comp_tmp = _compile_channel_record(VARIATIONAL_LOG_GSR_SCHEMA, provisional)
    lg32 = _eval_compiled_channel_log_gain(comp_tmp, ys32, xs32)
    gamma = round(calibrate_mean_preserving_scale(img, lg32, d_c), 6)
    provisional["scale"] = gamma
    g32 = fast_exp_gain(gamma, lg32)
    axes_summary = [
        {
            "axis": ax,
            "status": "accepted",
            "period_native_pixels": float(axes_info[ax]["period_native_px"]),
            "frequency_cycles_per_native_pixel": float(axes_info[ax]["freq_native"]),
            "supported_harmonics": list(axes_info[ax]["supported_harmonics"]),
        }
        for ax in sorted(axes_info.keys())
    ]
    return provisional, axes_summary, (float(g32.min()), float(g32.max()))


def fit_candidate_prediction(
    raw32: np.ndarray,
    names: list[str],
    native_shape_yx: tuple[int, int],
    algorithm: str,
    *,
    check=lambda: None,
    progress=lambda _fraction: None,
) -> dict[str, Any]:
    """Fit one of the top-3 BF-free candidate shading models on 32x32 mean bins."""
    if algorithm not in CANDIDATE_ALGORITHMS:
        raise ValueError(f"Unsupported candidate shading algorithm: {algorithm}")
    schema = SCHEMA_BY_ALGORITHM[algorithm]
    contract = contract_for_schema(schema)
    h, w = int(native_shape_yx[0]), int(native_shape_yx[1])
    fit_h, fit_w = h // DOWNSAMPLE, w // DOWNSAMPLE
    if min(fit_h, fit_w) < 8:
        raise ValueError("Candidate shading correction requires at least 8 complete 32-pixel bins per axis")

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
                if algorithm == "qhd_2d_affine":
                    ch_model, axes_sum, bounds = _fit_qhd_channel(img, d_c, fg, axes_info, ys32, xs32, (h, w))
                elif algorithm == "basic_2d_modulated":
                    ch_model, axes_sum, bounds = _fit_basic_channel(img, d_c, fg, axes_info, ys32, xs32, (h, w))
                else:
                    ch_model, axes_sum, bounds = _fit_variational_gsr_channel(img, d_c, fg, axes_info, ys32, xs32)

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
            "algorithm": algorithm,
            "config": frozen_candidate_config(schema),
            "DAPI_application": "exact_identity",
            "status": "accepted" if any(r["applied"] for r in records) else "abstained",
        },
    }


class CandidateModel:
    """Hash-verifiable, thread-safe native-pixel evaluator for top-3 candidate schemas."""

    FIELD_NAMES = FIELD_NAMES

    def __init__(self, path: Any, *, max_model_bytes: int = MAX_MODEL_BYTES) -> None:
        self.path = None if hasattr(path, "read") else Path(path)
        _archive_budget(path, max_model_bytes)
        self.data = np.load(path, allow_pickle=False)
        self._shared_gains: tuple[Any, str, int] | None = None
        try:
            schema = self.data["model_schema"]
            if schema.shape != () or schema.dtype.kind != "U" or schema.item() not in CANDIDATE_SCHEMAS:
                raise ValueError("Unsupported candidate shading model schema")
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
                raise ValueError("Invalid candidate shading channel mapping")
            self.indices = list(map(int, indices))
            self.enabled = list(map(bool, enabled))
            self.channel_names = names.tolist()
            self.native_shape_yx = self.data["native_shape_yx"]
            factor = self.data["downsample"]
            if factor.shape != () or factor.dtype.kind not in "iu" or factor.item() != DOWNSAMPLE:
                raise ValueError("Invalid candidate mean-bin factor")
            self.downsample = int(factor.item())
            payload = self.data["prediction_json"]
            if payload.shape != () or payload.dtype.kind != "U":
                raise ValueError("Invalid candidate prediction record")
            self.prediction = json.loads(
                payload.item(),
                parse_constant=lambda _val: (_ for _ in ()).throw(ValueError("Nonfinite candidate JSON value")),
            )
            self.validate()
        except BaseException:
            self.data.close()
            raise

    def validate(self) -> None:
        native = self.native_shape_yx
        if native.shape != (2,) or native.dtype.kind not in "iu" or np.any(native < 1):
            raise ValueError("Invalid candidate native geometry")
        ny, nx = int(native[0]), int(native[1])
        if min(ny // DOWNSAMPLE, nx // DOWNSAMPLE) < 8:
            raise ValueError("Invalid candidate complete-bin geometry")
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
            raise ValueError("Invalid candidate channel mapping")
        prediction = self.prediction
        if not isinstance(prediction, dict) or set(prediction) != {"channel_models", "diagnostics"}:
            raise ValueError("Invalid candidate prediction payload")
        diag = prediction["diagnostics"]
        contract = contract_for_schema(self.model_schema)
        if (
            not isinstance(diag, dict)
            or diag.get("schema") != self.model_schema
            or diag.get("uses_bf") is not False
            or diag.get("method") != contract["method"]
            or diag.get("algorithm") != contract["algorithm"]
            or diag.get("config") != frozen_candidate_config(self.model_schema)
            or diag.get("DAPI_application") != "exact_identity"
            or diag.get("channel_names") != self.channel_names
            or diag.get("native_shape_yx") != native.tolist()
            or diag.get("downsample") != DOWNSAMPLE
            or diag.get("input_shape_ncyx") != [1, len(self.indices), (ny + 31) // 32, (nx + 31) // 32]
        ):
            raise ValueError("Candidate geometry, method, or provenance differs")

        records = prediction["channel_models"]
        if not isinstance(records, list) or len(records) != len(self.indices):
            raise ValueError("Invalid candidate channel records")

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
                raise ValueError("Invalid candidate application policy")
            model_dict = rec.get("model")
            if model_dict is None:
                if rec["applied"] or is_enabled or rec["status"] != "abstained":
                    raise ValueError("Candidate enabled channel lacks a model")
                compiled_list.append(None)
                bounds.append((1.0, 1.0))
                continue
            if rec["status"] != "accepted" or not isinstance(model_dict, dict):
                raise ValueError("Invalid candidate accepted model")
            comp = _compile_channel_record(self.model_schema, copy.deepcopy(model_dict))
            g_probe = fast_exp_gain(comp["scale"], _eval_compiled_channel_log_gain(comp, probe_y, probe_x))
            if not np.isfinite(g_probe).all() or float(g_probe.min()) < GAIN_MIN - 1e-12 or float(g_probe.max()) > GAIN_MAX + 1e-12:
                raise ValueError("Candidate gain lies outside physical bounds")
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
