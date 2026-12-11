"""Production regression suite for the adopted 2D QHD BF-free shading algorithm.

Verifies:
1. Default ``bffree_model.fit(...)`` produces ``BF_free_qhd_2d_affine/1``
   (``qhd_2d_affine``) across ``uint16`` and ``uint8`` stitched 2D tilted +
   dark-pedestal fluorescence acquisitions, suppresses 2D tile shading (>50%
   relative error reduction), obeys [0.5, 2.0] gain bounds, maintains bit-exact
   subcrop invariance, keeps DAPI and BF exact identity, supports shared
   read-only tile-gain caching, and round-trips via file paths and ``BytesIO``.
2. ``BicubicPatchSpline2D`` interpolates exact knot values across square,
   non-square, and degenerate knot grids with bit-exact subcrop invariance.
3. Conservative dark-pedestal estimation recovers true empty-glass sCMOS
   pedestals while abstaining (``dark_offset == 0.0``) on full-FOV periodic
   tissue and ~90% ExM hydrogel baselines, and ``fit(...)`` abstains cleanly on
   unshaded smooth-gradient negative controls.
4. Optimizer cancellation preserves prior model files, malformed archives and
   retired eval schemas are rejected, and ``ensure_cache(..., shadow_correction=True)``
   plus live HTTP ``/api/shading/start`` -> standard ``_shading-corrected_`` PNG
   export -> bit-exact native TIFF export -> ``/api/shading/revoke`` work
   end-to-end (using ``ProxyHandler({})`` for direct loopback ``127.0.0.1``).
"""
from __future__ import annotations

import io
import json
import time
import urllib.error
import urllib.request
from pathlib import Path

import numpy as np
import pytest
from http_fixture import serving
from nd2_fixture import write_synthetic_nd2

from nd2wsi import bffree_model as bm
from nd2wsi import bffree_qhd as bq
from nd2wsi.bffree_serialization import (
    ALL_BFFREE_SCHEMAS,
    QHD_2D_AFFINE_NATIVE_CONTRACT,
    QHD_2D_AFFINE_SCHEMA,
    SUPPORTED_SCHEMAS,
)
from nd2wsi.cache import CORRECTED_SINGLE_FILE_FORMAT, SINGLE_FILE_FORMAT, read_manifest
from nd2wsi.convert import ensure_cache
from nd2wsi.direct_common import _TileCache
from nd2wsi.h_correction import _mean_blocks
from nd2wsi.h_persistence import load_model
from nd2wsi.region_export import prepare_export
from nd2wsi.server import _frame_args, create_server

pytest.importorskip("nd2")
pytest.importorskip("limnd2")

# Direct loopback opener bypassing any ambient HTTP_PROXY environment variable.
_LOOPBACK_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _post_json(url: str, payload: dict) -> tuple[int, dict]:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with _LOOPBACK_OPENER.open(req, timeout=30) as resp:
            return resp.status, json.load(resp)
    except urllib.error.HTTPError as exc:
        return exc.code, json.load(exc)


def _get_json(url: str) -> tuple[int, dict]:
    req = urllib.request.Request(url, method="GET")
    with _LOOPBACK_OPENER.open(req, timeout=30) as resp:
        return resp.status, json.load(resp)


def _make_2d_shaded_nd2(
    path: Path,
    *,
    height: int = 2880,
    width: int = 2880,
    dtype: str = "uint16",
    with_pedestal: bool = True,
    write_file: bool = True,
) -> tuple[Path, np.ndarray, np.ndarray]:
    """Build a realistic stitched fluorescence ND2 with 2D tile shading + stage tilt + dark pedestal."""
    rng = np.random.default_rng(20261209)
    yy = np.arange(height, dtype=np.float64)[:, None]
    xx = np.arange(width, dtype=np.float64)[None, :]

    cy, cx = 0.50 * height, 0.50 * width
    radius2 = ((yy - cy) / (0.46 * height)) ** 2 + ((xx - cx) / (0.46 * width)) ** 2
    tissue_mask = radius2 <= 1.0

    macro_fitc = (
        1800.0
        + 450.0 * np.sin(2.0 * np.pi * xx / (1.3 * width)) * np.cos(2.0 * np.pi * yy / (1.4 * height))
        + 320.0 * np.exp(-(((yy - 0.38 * height) / 420.0) ** 2 + ((xx - 0.61 * width) / 460.0) ** 2))
    )
    macro_cy3 = (
        1450.0
        + 380.0 * np.cos(2.0 * np.pi * xx / (1.5 * width))
        + 280.0 * np.exp(-(((yy - 0.62 * height) / 400.0) ** 2 + ((xx - 0.35 * width) / 440.0) ** 2))
    )
    fine_cells = rng.normal(0.0, 45.0, size=(height, width))

    # 2D periodic tile shading: px = 416 px (13 bins), py = 448 px (14 bins), >6.4 repeats on 2880x2880
    px, py = 416.0, 448.0
    tilt_phase = 0.22 * (yy - 0.5 * height) / height
    env = 0.85 + 0.30 * (xx / width) * (1.0 - 0.25 * yy / height)
    wave_x = 0.24 * np.cos(2.0 * np.pi * (xx / px + tilt_phase)) + 0.06 * np.sin(
        4.0 * np.pi * (xx / px + tilt_phase)
    )
    wave_y = 0.15 * np.cos(2.0 * np.pi * (yy / py) + 0.4)
    true_gain_fitc = np.exp(env * (wave_x + wave_y))
    true_gain_cy3 = np.exp(0.80 * env * wave_x)

    pedestal = 110.0 if (with_pedestal and dtype == "uint16") else (14.0 if with_pedestal else 0.0)
    scale_val = 1.0 if dtype == "uint16" else (1.0 / 16.0)

    clean_fitc = np.where(tissue_mask, np.maximum(macro_fitc + fine_cells, 120.0) * scale_val, 0.0)
    clean_cy3 = np.where(tissue_mask, np.maximum(macro_cy3 + 0.8 * fine_cells, 100.0) * scale_val, 0.0)
    dapi_plane = np.where(tissue_mask, (900.0 + 0.6 * fine_cells) * scale_val, 0.0) + pedestal
    bf_plane = np.broadcast_to(
        (3200.0 + 180.0 * np.sin(2.0 * np.pi * xx / px)) * scale_val,
        (height, width),
    )

    obs_fitc = pedestal + clean_fitc * true_gain_fitc + rng.normal(0.0, 3.0 * scale_val, size=(height, width))
    obs_cy3 = pedestal + clean_cy3 * true_gain_cy3 + rng.normal(0.0, 3.0 * scale_val, size=(height, width))

    dt = np.dtype(dtype)
    hi = float(np.iinfo(dt).max)
    cyx = np.stack(
        [
            np.clip(np.rint(obs_fitc), 0, hi).astype(dt),
            np.clip(np.rint(obs_cy3), 0, hi).astype(dt),
            np.clip(np.rint(dapi_plane), 0, hi).astype(dt),
            np.clip(np.rint(bf_plane), 0, hi).astype(dt),
        ],
        axis=0,
    )
    if write_file:
        write_synthetic_nd2(
            path,
            np.moveaxis(cyx, 0, -1),
            [
                ("FITC", "#00FF00"),
                ("CY3", "#FF9900"),
                ("DAPI", "#0088FF"),
                ("BF", "#FFFFFF"),
            ],
            pixel_um=0.325,
        )
    clean_ref = np.stack([pedestal + clean_fitc, pedestal + clean_cy3], axis=0)
    return path, cyx, clean_ref


def _raw32_for_targets(cyx: np.ndarray, target_indices: tuple[int, ...] = (0, 1, 2)) -> np.ndarray:
    return np.stack([_mean_blocks(cyx[idx], 32) for idx in target_indices], axis=0)


@pytest.fixture(scope="module")
def _shaded_arrays_by_dtype() -> dict[str, tuple[np.ndarray, np.ndarray, np.ndarray]]:
    out: dict[str, tuple[np.ndarray, np.ndarray, np.ndarray]] = {}
    for dt in ("uint16", "uint8"):
        _, cyx, clean_ref = _make_2d_shaded_nd2(
            Path(f"/tmp/unused_qhd_{dt}.nd2"),
            dtype=dt,
            with_pedestal=True,
            write_file=False,
        )
        out[dt] = (cyx, clean_ref, _raw32_for_targets(cyx, (0, 1, 2)))
    return out


def test_adopted_schema_registry_retires_eval_only_schemas_and_keeps_consensus_compat():
    assert bm.SCHEMA == QHD_2D_AFFINE_SCHEMA == "BF_free_qhd_2d_affine/1"
    assert SUPPORTED_SCHEMAS == frozenset(("BF_free_consensus/1", "BF_free_consensus_rank1/1"))
    assert ALL_BFFREE_SCHEMAS == frozenset(
        ("BF_free_qhd_2d_affine/1", "BF_free_consensus/1", "BF_free_consensus_rank1/1")
    )
    assert "BF_free_basic_2d_modulated/1" not in ALL_BFFREE_SCHEMAS
    assert "BF_free_variational_log_gsr/1" not in ALL_BFFREE_SCHEMAS


def test_bicubic_patch_spline_2d_exact_knots_and_subcrop_invariance():
    for ny, nx in ((7, 11), (5, 2), (2, 6), (2, 2), (1, 4), (4, 1), (1, 1)):
        gy = np.linspace(0.0, 300.0, ny, dtype=np.float64)
        gx = np.linspace(0.0, 500.0, nx, dtype=np.float64)
        val = np.sin(gy / 60.0)[:, None] * np.cos(gx / 80.0)[None, :] + 0.25 * (gy[:, None] / 300.0)
        sp = bq.BicubicPatchSpline2D(gy, gx, val)
        np.testing.assert_allclose(sp(gy, gx), val, rtol=1e-12, atol=1e-12)
        ys_full = np.arange(0.0, 300.0, 3.0)
        xs_full = np.arange(0.0, 500.0, 5.0)
        full = sp(ys_full, xs_full)
        np.testing.assert_array_equal(sp(ys_full[11:43], xs_full[17:61]), full[11:43, 17:61])


def test_conservative_dark_pedestal_distinguishes_empty_glass_from_modulated_tissue_and_exm_hydrogel():
    rng = np.random.default_rng(42)
    yy, xx = np.indices((96, 128), dtype=np.float64)
    # 1. Full-FOV uniform periodic tissue (no empty glass) -> dark_offset == 0.0
    full_fov = 1400.0 * (1.0 + 0.18 * np.cos(2.0 * np.pi * xx / 16.0)) + rng.normal(0.0, 5.0, (96, 128))
    d_full, _, info_full = bq.estimate_conservative_dark_pedestal(full_fov)
    assert d_full == 0.0 and info_full["mode"] != "empty_glass_pedestal"

    # 2. ~92% ExM hydrogel slide with elevated 650 ADU hydrogel floor -> dark_offset == 0.0
    exm_mask = ((yy - 48.0) / 46.0) ** 2 + ((xx - 64.0) / 62.0) ** 2 <= 1.0
    exm_img = np.where(exm_mask, 1600.0 * (1.0 + 0.15 * np.cos(2.0 * np.pi * xx / 18.0)), 650.0)
    d_exm, _, _ = bq.estimate_conservative_dark_pedestal(exm_img)
    assert d_exm == 0.0


@pytest.mark.parametrize("dtype", ["uint16", "uint8"])
def test_default_qhd_fit_roundtrip_subcrop_invariance_bounds_and_shading_reduction(
    tmp_path: Path,
    _shaded_arrays_by_dtype: dict[str, tuple[np.ndarray, np.ndarray, np.ndarray]],
    dtype: str,
):
    cyx, clean_ref, raw32 = _shaded_arrays_by_dtype[dtype]
    _, h, w = cyx.shape
    meta = {
        "sizes": {"Y": h, "X": w},
        "channel_names": ["FITC", "CY3", "DAPI", "BF"],
        "channel_mapping": {"FITC": 0, "CY3": 1, "DAPI": 2},
    }
    out_npz = tmp_path / f"qhd_{dtype}.npz"
    progress_ticks: list[float] = []
    # Call bm.fit WITHOUT algorithm kwarg to verify adopted production default
    model, result = bm.fit(raw32, meta, out_npz, progress=progress_ticks.append)
    try:
        assert model.model_schema == QHD_2D_AFFINE_SCHEMA
        assert result["schema"] == QHD_2D_AFFINE_SCHEMA
        assert result["algorithm"] == "qhd_2d_affine"
        assert result["uses_bf"] is False
        assert result["BF_modified"] is False
        assert result["DAPI_modified"] is False
        assert progress_ticks[0] == 0.0 and progress_ticks[-1] == 1.0
        assert progress_ticks == sorted(progress_ticks)

        assert model.indices == [0, 1, 2]
        assert model.enabled == [True, True, False]
        expected_ped = 110.0 if dtype == "uint16" else 14.0
        assert abs(model.dark_offset(0) - expected_ped) < 1.5
        assert model.dark_offset(2) == 0.0
        assert model.dark_offset(3) == 0.0
        for lo, hi in model.gain_bounds[:2]:
            assert 0.5 <= lo < 1.0 < hi <= 2.0
        assert model.gain_bounds[2] == (1.0, 1.0)

        # Reload from both path and read-only BytesIO stream
        reloaded = bm.Model(io.BytesIO(out_npz.read_bytes()))
        try:
            assert reloaded.path is None
            assert reloaded.model_schema == QHD_2D_AFFINE_SCHEMA
            assert reloaded.enabled == [True, True, False]

            full_corr_fitc = reloaded.correct(0, cyx[0], 0, 0)
            for y0, y1, x0, x1 in (
                (0, 512, 0, 512),
                (137, 619, 251, 973),
                (h - 211, h, w - 307, w),
            ):
                sub_corr = reloaded.correct(0, cyx[0, y0:y1, x0:x1], y0, x0)
                np.testing.assert_array_equal(sub_corr, full_corr_fitc[y0:y1, x0:x1])

            # DAPI (2) and BF (3) remain exact float32 identity
            np.testing.assert_array_equal(
                reloaded.correct(2, cyx[2, :256, :256], 0, 0),
                cyx[2, :256, :256].astype(np.float32),
            )
            np.testing.assert_array_equal(
                reloaded.correct(3, cyx[3, :256, :256], 0, 0),
                cyx[3, :256, :256].astype(np.float32),
            )

            # Shared tile-gain cache returns read-only arrays bit-identical to uncached evaluation
            cache = _TileCache(budget=32 * 1024 * 1024)
            uncached_gain = reloaded.gain(0, (512, 512), (512, 512)).copy()
            reloaded.share_gains(cache, "qhd-tag", 512)
            cached_gain = reloaded.gain(0, (512, 512), (512, 512))
            assert cached_gain.flags.writeable is False
            np.testing.assert_array_equal(cached_gain, uncached_gain)
            assert reloaded.gain(0, (512, 512), (512, 512)) is cached_gain

            # Shading error against ground-truth unshaded fluorescence decreases by >50%
            fg = clean_ref[0] > (150.0 if dtype == "uint16" else 18.0)
            raw_rel_err = float(
                np.std((cyx[0][fg].astype(np.float64) - clean_ref[0][fg]) / np.maximum(clean_ref[0][fg], 1.0))
            )
            corr_rel_err = float(
                np.std((full_corr_fitc[fg].astype(np.float64) - clean_ref[0][fg]) / np.maximum(clean_ref[0][fg], 1.0))
            )
            assert corr_rel_err < 0.50 * raw_rel_err
        finally:
            reloaded.data.close()
    finally:
        model.data.close()


def test_qhd_abstains_cleanly_on_unshaded_negative_control(tmp_path: Path):
    rng = np.random.default_rng(909)
    h, w = 1536, 1792
    yy = np.linspace(0.0, 1.0, h, dtype=np.float64)[:, None]
    xx = np.linspace(0.0, 1.0, w, dtype=np.float64)[None, :]
    smooth_bio = (
        1200.0
        + 700.0 * np.exp(-(((yy - 0.45) / 0.28) ** 2 + ((xx - 0.52) / 0.31) ** 2))
        + rng.normal(0.0, 65.0, size=(h, w))
    )
    fitc = np.clip(np.rint(smooth_bio), 50, 65535).astype(np.uint16)
    cy3 = np.clip(np.rint(0.8 * smooth_bio + rng.normal(0.0, 40.0, size=(h, w))), 50, 65535).astype(np.uint16)
    raw32 = np.stack([_mean_blocks(fitc, 32), _mean_blocks(cy3, 32)], axis=0)
    meta = {
        "sizes": {"Y": h, "X": w},
        "channel_names": ["FITC", "CY3"],
        "channel_mapping": {"FITC": 0, "CY3": 1},
    }
    model, result = bm.fit(raw32, meta, tmp_path / "neg_qhd.npz")
    try:
        assert model.enabled == [False, False]
        assert result["supported_channel_axis_count"] == 0
    finally:
        model.data.close()


def test_qhd_cancellation_and_malformed_archive_rejection(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    _shaded_arrays_by_dtype: dict[str, tuple[np.ndarray, np.ndarray, np.ndarray]],
):
    class Cancelled(Exception):
        pass

    cyx, _, raw32 = _shaded_arrays_by_dtype["uint16"]
    _, h, w = cyx.shape
    meta = {
        "sizes": {"Y": h, "X": w},
        "channel_names": ["FITC", "CY3", "DAPI", "BF"],
        "channel_mapping": {"FITC": 0, "CY3": 1, "DAPI": 2},
    }

    orig_min = bq.minimize_scalar
    in_opt = False

    def tracked_min(*args, **kwargs):
        nonlocal in_opt
        in_opt = True
        try:
            return orig_min(*args, **kwargs)
        finally:
            in_opt = False

    monkeypatch.setattr(bq, "minimize_scalar", tracked_min)
    preserved = tmp_path / "keep.npz"
    preserved.write_bytes(b"prior-npz")
    preserved.with_suffix(".json").write_text("prior-json", encoding="utf-8")
    with pytest.raises(Cancelled):
        bm.fit(raw32, meta, preserved, check=lambda: (_ for _ in ()).throw(Cancelled()) if in_opt else None)
    assert preserved.read_bytes() == b"prior-npz"
    assert preserved.with_suffix(".json").read_text(encoding="utf-8") == "prior-json"
    monkeypatch.undo()

    good_npz = tmp_path / "good.npz"
    good_model, _ = bm.fit(raw32, meta, good_npz)
    good_model.data.close()
    with np.load(good_npz, allow_pickle=False) as archive:
        base_fields = {k: archive[k].copy() for k in archive.files}

    for mutKind in ("retired_basic", "retired_gsr", "dapi_enabled", "bf_channel", "bad_scale", "bad_amp"):
        fields = {k: v.copy() for k, v in base_fields.items()}
        pred = json.loads(fields["prediction_json"].item())
        if mutKind == "retired_basic":
            fields["model_schema"] = np.asarray("BF_free_basic_2d_modulated/1")
        elif mutKind == "retired_gsr":
            fields["model_schema"] = np.asarray("BF_free_variational_log_gsr/1")
        elif mutKind == "dapi_enabled":
            fields["enabled"][2] = True
            pred["channel_models"][2]["applied"] = True
        elif mutKind == "bf_channel":
            fields["channel_names"][0] = "BF"
        elif mutKind == "bad_scale":
            pred["channel_models"][0]["model"]["scale"] = 3.5
        elif mutKind == "bad_amp":
            pred["channel_models"][0]["model"]["axis_models"][0]["amp_knots"][0][0] = 2.0
        fields["prediction_json"] = np.asarray(json.dumps(pred))
        buf = io.BytesIO()
        np.savez_compressed(buf, **fields)
        buf.seek(0)
        with pytest.raises(ValueError):
            bm.Model(buf)


def test_http_apply_standard_export_tag_native_tiff_parity_and_revoke(tmp_path: Path):
    slide, cyx, _ = _make_2d_shaded_nd2(
        tmp_path / "http_qhd.nd2",
        dtype="uint16",
        with_pedestal=True,
        write_file=True,
    )
    store = ensure_cache(slide, tile=512)
    initial_manifest = read_manifest(store)
    initial_kind = initial_manifest["kind"]
    assert initial_manifest.get("h_correction") is None

    httpd = create_server([store], port=0)
    sid = next(iter(httpd.registry.slides))
    base = f"http://127.0.0.1:{httpd.server_address[1]}/{httpd.token}/s/{sid}"

    def wait_until_settled() -> dict:
        active = {"preparing", "fitting", "preparing_display", "publishing", "rebuilding"}
        deadline = time.monotonic() + 120.0
        while time.monotonic() < deadline:
            code, st = _get_json(f"{base}/api/shading/status")
            assert code == 200
            if st["state"] not in active:
                return st
            time.sleep(0.05)
        raise TimeoutError("Shading Correction did not settle within 120s")

    with serving(httpd):
        code, st0 = _get_json(f"{base}/api/shading/status")
        assert code == 200 and st0["applied"] is False

        start_code, _ = _post_json(
            f"{base}/api/shading/start",
            {"generation": st0["generation"], "method": "bffree"},
        )
        assert start_code == 200
        done_status = wait_until_settled()
        assert done_status["state"] == "ready"
        assert done_status["applied"] is True

        persisted_manifest = read_manifest(store)
        corr = persisted_manifest["h_correction"]
        assert corr["model_schema"] == QHD_2D_AFFINE_SCHEMA
        assert corr["native_coordinate_contract"] == QHD_2D_AFFINE_NATIVE_CONTRACT
        assert corr["experimental"] is False
        assert corr["raw_kind"] == initial_kind

        verified = load_model(store, persisted_manifest)
        try:
            assert verified.model_schema == QHD_2D_AFFINE_SCHEMA
        finally:
            verified.data.close()

        # Standard production rendered-export filename tag: _shading-corrected_L0_... (no eval slug)
        st_obj = httpd.registry.slides[sid]
        exp_png = prepare_export(
            st_obj,
            {"x": ["0"], "y": ["0"], "w": ["64"], "h": ["64"], "format": ["png"]},
            resolve_frame=_frame_args,
        ).rendered()
        assert "_shading-corrected_L0_" in exp_png.filename
        assert "qhd-2d" not in exp_png.filename

        # Quantitative TIFF export remains bit-identical to untouched native Level-0 pixels
        exp_tif = prepare_export(
            st_obj,
            {"x": ["0"], "y": ["0"], "w": ["64"], "h": ["64"], "format": ["tiff"], "c": ["0"]},
            resolve_frame=_frame_args,
        )
        with exp_tif.file(lambda *_a, **_k: None) as f_out:
            import tifffile

            assert "shading-corrected" not in f_out.filename
            np.testing.assert_array_equal(tifffile.imread(f_out.path), cyx[0, :64, :64])

        # Revoke restores clean uncorrected nd2wsi-cache/4
        rev_code, _ = _post_json(
            f"{base}/api/shading/revoke",
            {"generation": httpd.registry.slides[sid].generation},
        )
        assert rev_code == 200
        rev_status = wait_until_settled()
        assert rev_status["state"] == "idle" and rev_status["applied"] is False
        revoked_manifest = read_manifest(store)
        assert revoked_manifest["format"] == SINGLE_FILE_FORMAT
        assert revoked_manifest.get("h_correction") is None
        assert revoked_manifest["kind"] == initial_kind


def test_initial_ensure_cache_builds_adopted_qhd_schema_by_default(tmp_path: Path):
    slide, _, _ = _make_2d_shaded_nd2(
        tmp_path / "initial_qhd.nd2",
        dtype="uint16",
        with_pedestal=True,
        write_file=True,
    )
    store = ensure_cache(slide, tile=512, shadow_correction=True)
    manifest = read_manifest(store)
    assert manifest["format"] == CORRECTED_SINGLE_FILE_FORMAT
    assert manifest["h_correction"]["applied"] is True
    assert manifest["h_correction"]["model_schema"] == QHD_2D_AFFINE_SCHEMA
    loaded = load_model(store, manifest)
    try:
        assert loaded.model_schema == QHD_2D_AFFINE_SCHEMA
        assert loaded.enabled == [True, True, False]
    finally:
        loaded.data.close()
