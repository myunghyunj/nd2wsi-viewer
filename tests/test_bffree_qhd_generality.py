"""Pure-array generality regression tests for 2D QHD shading correction.

Covers real-world stitched WSI failure modes without requiring ``limnd2``:
1. Localized dark corner fiducial marks (~10% of hydrogel baseline) must not
   corrupt Welch discovery, Huber R^2 gating, or 2D phase unwrapping.
2. Sub-harmonic periods (2x true tile pitch) must be rejected in favor of the
   true fundamental tile period.
3. Clamped complete-period high-pass filtering must preserve shading amplitude
   all the way to the slide edges without half-period boundary attenuation.
4. High uniform background autofluorescence compressing raw log-space modulation
   to ~0.003 must still be detected when coherent and high-SNR, while an
   unshaded negative-control channel abstains completely.
5. Strong non-separable 2D tile-corner / diagonal shading must activate 2D
   cross-modes and suppress the 2D periodic grid power by >85%.
"""
from __future__ import annotations

import math
from pathlib import Path

import numpy as np

from nd2wsi import bffree_model as bm
from nd2wsi import bffree_qhd as bq


def _eval_model_bin32(model: bm.Model, slot: int, h: int, w: int) -> np.ndarray:
    comp = model._compiled[slot]
    assert comp is not None
    ys = bq.bin32_centers(h)[: h // 32]
    xs = bq.bin32_centers(w)[: w // 32]
    lg = bq._eval_compiled_channel_log_gain(comp, ys, xs)
    return bq.fast_exp_gain(comp["scale"], lg)


def _axis_harm_power(img32: np.ndarray, period_bins: float, axis: str) -> float:
    arr = img32 if axis == "x" else img32.T
    pos = np.isfinite(arr) & (arr > 0)
    med = float(np.median(arr[pos]))
    log_a = np.log(np.maximum(arr, 0.01 * med))
    h_o, w_p = log_a.shape
    edges = np.linspace(0, h_o, 9, dtype=int)
    f0 = 1.0 / period_bins
    nfft = max(1024, 1 << int(math.ceil(math.log2(4 * w_p))))
    freqs = np.fft.rfftfreq(nfft, d=1.0)
    df = float(freqs[1] - freqs[0])
    win = np.hanning(w_p)
    specs = []
    for i in range(8):
        r0, r1 = int(edges[i]), int(edges[i + 1])
        prof = np.median(log_a[r0:r1, :], axis=0)
        hp = prof - np.median(prof)
        specs.append(np.abs(np.fft.rfft(hp * win, n=nfft)) ** 2)
    med_spec = np.median(specs, axis=0)
    mask = np.zeros_like(freqs, dtype=bool)
    for k in range(1, 5):
        if k * f0 <= 0.30:
            mask |= np.abs(freqs - k * f0) <= max(2.0 * df, 0.02 * f0)
    return float(np.sum(med_spec[mask]))


def test_corner_dark_fiducials_do_not_break_discovery_or_phase_unwrap(tmp_path: Path):
    rng = np.random.default_rng(101)
    h32, w32 = 384, 512
    h, w = h32 * 32, w32 * 32
    yy = bq.bin32_centers(h)[:, None]
    xx = bq.bin32_centers(w)[None, :]
    px, py = 1792.0, 1792.0

    bio = 3200.0 + 350.0 * np.sin(2.0 * np.pi * xx / (1.4 * w)) + rng.normal(0.0, 28.0, (h32, w32))
    # Inject deep non-zero L-shaped dark fiducial marks at top-left and bottom-right corners
    fid = np.zeros((h32, w32), dtype=bool)
    fid[:90, :36] = True
    fid[:36, :95] = True
    fid[-90:, -36:] = True
    fid[-36:, -95:] = True
    bio = np.where(fid, 260.0 + rng.normal(0.0, 8.0, (h32, w32)), bio)

    tilt = 0.14 * (yy - 0.5 * h) / h
    gx = 0.09 * np.cos(2.0 * np.pi * (xx / px + tilt)) + 0.03 * np.sin(4.0 * np.pi * (xx / px + tilt))
    gy = 0.06 * np.cos(2.0 * np.pi * (yy / py) + 0.5)
    raw_fitc = np.maximum(bio * np.exp(gx + gy), 1.0).astype(np.float32)
    raw_dapi = np.maximum(800.0 + rng.normal(0.0, 20.0, (h32, w32)), 1.0).astype(np.float32)

    raw32 = np.stack([raw_fitc, raw_dapi], axis=0)
    meta = {"sizes": {"Y": h, "X": w}, "channel_names": ["FITC", "DAPI"], "channel_mapping": {"FITC": 0, "DAPI": 1}}
    model, _ = bm.fit(raw32, meta, tmp_path / "fiducials.npz")
    try:
        assert model.enabled == [True, False]
        axes = {a["axis"]: a["period_native_pixels"] for a in model.prediction["channel_models"][0]["axes_summary"]}
        assert set(axes.keys()) == {"x", "y"}
        assert abs(axes["x"] - px) / px < 0.02
        assert abs(axes["y"] - py) / py < 0.02

        g32 = _eval_model_bin32(model, 0, h, w)
        corr = bq.apply_affine_shading_correction(raw_fitc, g32, model.dark_offset(0))
        # Verify >10 dB harmonic suppression on both axes in the interior
        for ax, p_px in (("x", px), ("y", py)):
            pb = _axis_harm_power(raw_fitc[95:-95, 95:-95], p_px / 32.0, ax)
            pa = _axis_harm_power(corr[95:-95, 95:-95], p_px / 32.0, ax)
            supp_db = 10.0 * math.log10(pb / max(pa, 1e-24))
            assert supp_db > 10.0
    finally:
        model.data.close()


def test_subharmonic_rejection_locks_to_true_fundamental(tmp_path: Path):
    rng = np.random.default_rng(202)
    h32, w32 = 320, 512
    h, w = h32 * 32, w32 * 32
    xx = bq.bin32_centers(w)[None, :]
    yy = bq.bin32_centers(h)[:, None]
    px = 1792.0  # 56 bins; 2*px = 3584px (112 bins) also lies inside period_max_bins=128

    # Sawtooth-like tile shading + mild every-other-tile modulation that used to trick 2x subharmonic
    phase = (xx / px) % 1.0
    tile_wave = 0.055 * (2.0 * phase - 1.0) + 0.020 * np.cos(2.0 * np.pi * xx / px)
    mild_sub = 0.008 * np.cos(2.0 * np.pi * xx / (2.0 * px))
    bio = 5000.0 + 400.0 * np.exp(-(((yy - 0.5 * h) / (0.3 * h)) ** 2)) + rng.normal(0.0, 25.0, (h32, w32))
    raw_fitc = np.maximum(bio * np.exp(tile_wave + mild_sub), 1.0).astype(np.float32)

    raw32 = raw_fitc[None, :, :]
    meta = {"sizes": {"Y": h, "X": w}, "channel_names": ["FITC"], "channel_mapping": {"FITC": 0}}
    model, _ = bm.fit(raw32, meta, tmp_path / "subharm.npz")
    try:
        assert model.enabled == [True]
        axes = {a["axis"]: a["period_native_pixels"] for a in model.prediction["channel_models"][0]["axes_summary"]}
        assert "x" in axes
        # Must lock onto true fundamental ~1792px, NOT 2x subharmonic ~3584px
        assert abs(axes["x"] - px) / px < 0.025
    finally:
        model.data.close()


def test_clamped_period_highpass_preserves_border_shading_amplitude(tmp_path: Path):
    rng = np.random.default_rng(303)
    h32, w32 = 384, 448
    h, w = h32 * 32, w32 * 32
    xx = bq.bin32_centers(w)[None, :]
    px = 1792.0

    # Linearly ramping shading amplitude peaking at the right slide edge (0.04 left -> 0.14 right)
    ramp = 0.04 + 0.10 * (xx / float(w))
    raw_fitc = (4000.0 + rng.normal(0.0, 20.0, (h32, w32))) * np.exp(ramp * np.cos(2.0 * np.pi * xx / px))
    raw32 = np.maximum(raw_fitc, 1.0).astype(np.float32)[None, :, :]
    meta = {"sizes": {"Y": h, "X": w}, "channel_names": ["FITC"], "channel_mapping": {"FITC": 0}}
    model, _ = bm.fit(raw32, meta, tmp_path / "edge_ramp.npz")
    try:
        assert model.enabled == [True]
        ax_m = model.prediction["channel_models"][0]["model"]["axis_models"][0]
        amp_k = np.asarray(ax_m["amp_knots"], dtype=np.float64)
        # Right border knot amplitude must exceed interior mean (no nearest-neighbor edge collapse)
        assert float(amp_k[:, -1].mean()) > float(amp_k[:, 1:-1].mean()) * 1.15
    finally:
        model.data.close()


def test_high_baseline_weak_axis_detected_while_unshaded_channel_abstains(tmp_path: Path):
    rng = np.random.default_rng(404)
    h32, w32 = 448, 448
    h, w = h32 * 32, w32 * 32
    xx = bq.bin32_centers(w)[None, :]
    yy = bq.bin32_centers(h)[:, None]
    px, py = 1792.0, 1792.0

    # High uniform hydrogel autofluorescence (~13,000 ADU) compresses weak Y log-amplitude to ~0.0032
    hydrogel = 13000.0 + 300.0 * np.sin(2.0 * np.pi * xx / (1.5 * w)) * np.cos(2.0 * np.pi * yy / (1.5 * h))
    fitc = hydrogel * np.exp(0.015 * np.cos(2.0 * np.pi * xx / px) + 0.0046 * np.cos(2.0 * np.pi * yy / py))
    fitc += rng.normal(0.0, 8.0, (h32, w32))
    # Purely unshaded noisy second channel must still abstain 100%
    cy3 = 2000.0 + 350.0 * np.exp(-(((yy - 0.5 * h) / (0.3 * h)) ** 2 + ((xx - 0.5 * w) / (0.3 * w)) ** 2))
    cy3 += rng.normal(0.0, 35.0, (h32, w32))

    raw32 = np.stack([np.maximum(fitc, 1.0), np.maximum(cy3, 1.0)], axis=0).astype(np.float32)
    meta = {"sizes": {"Y": h, "X": w}, "channel_names": ["FITC", "CY3"], "channel_mapping": {"FITC": 0, "CY3": 1}}
    model, _ = bm.fit(raw32, meta, tmp_path / "weak_axis.npz")
    try:
        assert model.enabled == [True, False]
        axes = {a["axis"] for a in model.prediction["channel_models"][0]["axes_summary"]}
        assert axes == {"x", "y"}
    finally:
        model.data.close()


def test_nonseparable_2d_diagonal_corner_vignetting_suppressed(tmp_path: Path):
    rng = np.random.default_rng(505)
    h32, w32 = 384, 512
    h, w = h32 * 32, w32 * 32
    yy = bq.bin32_centers(h)[:, None]
    xx = bq.bin32_centers(w)[None, :]
    px, py = 1792.0, 1792.0

    # Non-separable 2D tile-corner vignetting with strong (+/-1, 1) and (+/-1, 2) diagonal cross modes
    ux = 2.0 * np.pi * xx / px
    uy = 2.0 * np.pi * yy / py
    g_log = (
        0.10 * np.cos(ux)
        + 0.10 * np.cos(uy)
        + 0.11 * np.cos(ux - uy)
        + 0.04 * np.cos(ux + uy)
        + 0.03 * np.sin(2.0 * ux - uy)
    )
    raw_fitc = (6000.0 + rng.normal(0.0, 30.0, (h32, w32))) * np.exp(g_log)
    raw32 = np.maximum(raw_fitc, 1.0).astype(np.float32)[None, :, :]
    meta = {"sizes": {"Y": h, "X": w}, "channel_names": ["FITC"], "channel_mapping": {"FITC": 0}}
    model, _ = bm.fit(raw32, meta, tmp_path / "diagonal_2d.npz")
    try:
        assert model.enabled == [True]
        rec = model.prediction["channel_models"][0]["model"]
        assert len(rec["cross_modes"]) >= 2

        g32 = _eval_model_bin32(model, 0, h, w)
        corr = bq.apply_affine_shading_correction(raw_fitc, g32, model.dark_offset(0))
        log_before = np.log(np.maximum(raw_fitc[32:-32, 32:-32], 1.0))
        log_after = np.log(np.maximum(corr[32:-32, 32:-32], 1.0))
        var_before = float(np.var(log_before))
        var_after = float(np.var(log_after))
        assert var_after < 0.15 * var_before
    finally:
        model.data.close()
