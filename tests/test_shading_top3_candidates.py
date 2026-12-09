"""End-to-end regression tests for the top-3 BF-free shading candidate algorithms.

Verifies:
1. All 3 evaluated algorithms (qhd_2d_affine, basic_2d_modulated, variational_log_gsr)
   fit on 32x32 target fluorescence block means, suppress periodic shading, maintain
   bit-exact subcrop invariance, obey [0.5, 2.0] gain bounds, keep DAPI and BF exact
   identity, support shared tile-gain caching, round-trip through .npz + load_model
   cryptographic provenance checks, and abstain cleanly on negative controls.
2. Direct one-pass algorithm switching (Algorithm 1 -> Algorithm 2 -> Algorithm 3 -> Revoke)
   works via ShadingCorrectionController and /api/shading/start (replace_existing=True),
   reverts channels that abstain in the new algorithm back to true native RAW without
   leaking prior corrected pixels, preserves raw_kind across switches for clean Revoke,
   and tags rendered PNG/JPG/SVG exports with per-algorithm slugs while keeping TIFF/ND2
   exports bit-identical to original native pixels.
3. Initial pyramidal cache Shading Correction (ensure_cache, /api/open, Api.open_paths)
   forwards shading_algorithm cleanly.
4. Frontend Node.js integration for both #shading-algorithm-picker (apply, active badge,
   one-pass switch vs revoke toggle) and #initial-shading-algorithm-picker (initial open).
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import Mock

import numpy as np
import pytest
from http_fixture import serving
from nd2_fixture import write_synthetic_nd2
from node_host import NODE, run_node

from nd2wsi import app, bffree_model, convert
from nd2wsi.bffree_candidates import BicubicPatchSpline2D
from nd2wsi.bffree_serialization import (
    CANDIDATE_ALGORITHMS,
    DEFAULT_CANDIDATE_ALGORITHM,
    SCHEMA_BY_ALGORITHM,
    slug_for_schema,
)
from nd2wsi.cache import read_manifest
from nd2wsi.convert import ensure_cache
from nd2wsi.direct_common import _TileCache
from nd2wsi.h_correction import _mean_blocks
from nd2wsi.h_persistence import load_model, prepare_apply, prepare_revoke
from nd2wsi.region_export import prepare_export
from nd2wsi.server import _frame_args, create_server
from nd2wsi.server_registry import SlideRegistry

pytest.importorskip("nd2")
pytest.importorskip("limnd2")

STATIC = Path(__file__).resolve().parents[1] / "nd2wsi" / "static"


def _make_2d_shaded_nd2(
    path: Path,
    *,
    height: int = 3600,
    width: int = 3584,
    dtype: str = "uint16",
    with_pedestal: bool = True,
    write_file: bool = True,
) -> tuple[Path, np.ndarray, np.ndarray]:
    """Build a realistic stitched fluorescence ND2 with 2D tile shading + stage tilt + dark pedestal."""
    rng = np.random.default_rng(20261209)
    yy = np.arange(height, dtype=np.float64)[:, None]
    xx = np.arange(width, dtype=np.float64)[None, :]

    # Smooth specimen tissue + empty-glass corner border so pedestal detector has realistic support
    cy, cx = 0.50 * height, 0.50 * width
    radius2 = ((yy - cy) / (0.47 * height)) ** 2 + ((xx - cx) / (0.47 * width)) ** 2
    tissue_mask = radius2 <= 1.0

    macro_fitc = (
        1800.0
        + 450.0 * np.sin(2.0 * np.pi * xx / (1.3 * width)) * np.cos(2.0 * np.pi * yy / (1.4 * height))
        + 320.0 * np.exp(-(((yy - 0.38 * height) / 520.0) ** 2 + ((xx - 0.61 * width) / 560.0) ** 2))
    )
    macro_cy3 = (
        1450.0
        + 380.0 * np.cos(2.0 * np.pi * xx / (1.5 * width))
        + 280.0 * np.exp(-(((yy - 0.62 * height) / 500.0) ** 2 + ((xx - 0.35 * width) / 540.0) ** 2))
    )
    fine_cells = rng.normal(0.0, 45.0, size=(height, width))

    # 2D periodic tile shading: period_x = 512 px (16 bins of 32), period_y = 576 px (18 bins of 32)
    # with subtle stage tilt + 2nd harmonic + smooth spatial amplitude envelope
    px, py = 512.0, 576.0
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
        yxc = np.moveaxis(cyx, 0, -1)
        write_synthetic_nd2(
            path,
            yxc,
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
            Path(f"/tmp/unused_{dt}.nd2"),
            dtype=dt,
            with_pedestal=True,
            write_file=False,
        )
        out[dt] = (cyx, clean_ref, _raw32_for_targets(cyx, (0, 1, 2)))
    return out


def _post_json(url: str, payload: dict) -> tuple[int, dict]:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, json.load(resp)
    except urllib.error.HTTPError as exc:
        return exc.code, json.load(exc)


def _get_json(url: str) -> tuple[int, dict]:
    req = urllib.request.Request(url, method="GET")
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.status, json.load(resp)


def test_bicubic_patch_spline_2d_exact_knots_and_subcrop_invariance():
    for ny, nx in ((7, 11), (5, 2), (2, 6), (2, 2), (1, 4), (4, 1), (1, 1)):
        gy = np.linspace(0.0, 300.0, ny, dtype=np.float64)
        gx = np.linspace(0.0, 500.0, nx, dtype=np.float64)
        val = np.sin(gy / 60.0)[:, None] * np.cos(gx / 80.0)[None, :] + 0.25 * (gy[:, None] / 300.0)
        sp = BicubicPatchSpline2D(gy, gx, val)
        np.testing.assert_allclose(sp(gy, gx), val, rtol=1e-12, atol=1e-12)
        ys_full = np.arange(0.0, 300.0, 3.0)
        xs_full = np.arange(0.0, 500.0, 5.0)
        full = sp(ys_full, xs_full)
        np.testing.assert_array_equal(sp(ys_full[11:43], xs_full[17:61]), full[11:43, 17:61])


@pytest.mark.parametrize("algorithm", CANDIDATE_ALGORITHMS)
@pytest.mark.parametrize("dtype", ["uint16", "uint8"])
def test_candidate_fit_roundtrip_subcrop_invariance_bounds_and_shading_reduction(
    tmp_path: Path,
    _shaded_arrays_by_dtype: dict[str, tuple[np.ndarray, np.ndarray, np.ndarray]],
    algorithm: str,
    dtype: str,
):
    cyx, clean_ref, raw32 = _shaded_arrays_by_dtype[dtype]
    _, h, w = cyx.shape
    meta = {
        "sizes": {"Y": h, "X": w},
        "channel_names": ["FITC", "CY3", "DAPI", "BF"],
        "channel_mapping": {"FITC": 0, "CY3": 1, "DAPI": 2},
    }
    out_npz = tmp_path / f"model_{algorithm}_{dtype}.npz"
    progress_ticks: list[float] = []
    model, result = bffree_model.fit(
        raw32,
        meta,
        out_npz,
        progress=progress_ticks.append,
        algorithm=algorithm,
    )
    try:
        expected_schema = SCHEMA_BY_ALGORITHM[algorithm]
        assert model.model_schema == expected_schema
        assert result["schema"] == expected_schema
        assert result["algorithm"] == algorithm
        assert result["uses_bf"] is False
        assert result["BF_modified"] is False
        assert result["DAPI_modified"] is False
        assert progress_ticks[0] == 0.0 and progress_ticks[-1] == 1.0

        # FITC & CY3 accepted; DAPI exact identity; BF not in model.indices at all
        assert model.indices == [0, 1, 2]
        assert model.enabled == [True, True, False]
        for lo, hi in model.gain_bounds[:2]:
            assert 0.5 <= lo < 1.0 < hi <= 2.0
        assert model.gain_bounds[2] == (1.0, 1.0)

        # Reload via generic bffree_model.Model(path) dispatcher
        reloaded = bffree_model.Model(out_npz)
        try:
            assert reloaded.model_schema == expected_schema
            assert reloaded.enabled == [True, True, False]

            # Bit-exact subcrop invariance across interior, tile-aligned, and odd-edge regions
            full_corr_fitc = reloaded.correct(0, cyx[0], 0, 0)
            for y0, y1, x0, x1 in (
                (0, 512, 0, 512),
                (137, 419, 251, 773),
                (h - 211, h, w - 307, w),
            ):
                sub_corr = reloaded.correct(0, cyx[0, y0:y1, x0:x1], y0, x0)
                np.testing.assert_array_equal(sub_corr, full_corr_fitc[y0:y1, x0:x1])

            # DAPI (index 2) and BF (index 3) remain exact float32 identity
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
            reloaded.share_gains(cache, "test-tag", 512)
            cached_gain = reloaded.gain(0, (512, 512), (512, 512))
            assert cached_gain.flags.writeable is False
            np.testing.assert_array_equal(cached_gain, uncached_gain)
            assert reloaded.gain(0, (512, 512), (512, 512)) is cached_gain

            # Shading error against ground-truth unshaded fluorescence decreases markedly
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


@pytest.mark.parametrize("algorithm", CANDIDATE_ALGORITHMS)
def test_candidates_abstain_cleanly_on_unshaded_negative_control(tmp_path: Path, algorithm: str):
    rng = np.random.default_rng(909)
    h, w = 1536, 1792
    yy = np.linspace(0.0, 1.0, h, dtype=np.float64)[:, None]
    xx = np.linspace(0.0, 1.0, w, dtype=np.float64)[None, :]
    # Pure smooth biological gradient + cell clumps + noise, zero periodic tile grid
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
    model, result = bffree_model.fit(
        raw32,
        meta,
        tmp_path / f"neg_{algorithm}.npz",
        algorithm=algorithm,
    )
    try:
        assert model.enabled == [False, False]
        assert result["supported_channel_axis_count"] == 0
    finally:
        model.data.close()


def test_http_one_pass_switch_across_all_three_algorithms_exports_slugs_and_revokes(tmp_path: Path):
    slide, cyx, _ = _make_2d_shaded_nd2(
        tmp_path / "switch_eval.nd2",
        dtype="uint16",
    )
    store = ensure_cache(slide, tile=512)
    initial_manifest = read_manifest(store)
    initial_kind = initial_manifest["kind"]
    assert initial_manifest.get("h_correction") is None

    httpd = create_server([store], port=0)
    sid = next(iter(httpd.registry.slides))
    assert httpd.registry.slides[sid].source_path == slide.resolve()
    base = f"http://127.0.0.1:{httpd.server_address[1]}/{httpd.token}/s/{sid}"

    def wait_until_settled() -> dict:
        deadline = time.monotonic() + 60.0
        while time.monotonic() < deadline:
            code, st_body = _get_json(f"{base}/api/shading/status")
            assert code == 200
            if st_body["state"] not in ("preparing", "fitting", "preparing_display", "rebuilding", "publishing"):
                return st_body
            time.sleep(0.05)
        raise AssertionError("Shading Correction worker did not finish within timeout")

    with serving(httpd):
        st0 = wait_until_settled()
        assert st0["applied"] is False
        assert st0["default_algorithm"] == DEFAULT_CANDIDATE_ALGORITHM
        assert [item["id"] for item in st0["algorithms"]] == list(CANDIDATE_ALGORITHMS)

        seen_generations = {st0["generation"]}
        seen_level1_means: list[float] = []

        for idx, alg in enumerate(CANDIDATE_ALGORITHMS):
            current_gen = httpd.registry.slides[sid].generation
            payload: dict[str, object] = {
                "generation": current_gen,
                "method": "bffree",
                "algorithm": alg,
            }
            if idx > 0:
                # Without replace_existing, starting while already applied must fail with 409
                bad_code, bad_body = _post_json(f"{base}/api/shading/start", payload)
                assert bad_code == 409
                assert "Revoke" in bad_body["error"]
                payload["replace_existing"] = True

            code, _ = _post_json(f"{base}/api/shading/start", payload)
            assert code == 200
            done_status = wait_until_settled()
            assert done_status["state"] == "ready"
            assert done_status["applied"] is True
            assert done_status["algorithm"] == alg
            assert done_status["model_schema"] == SCHEMA_BY_ALGORITHM[alg]
            assert done_status["generation"] not in seen_generations
            seen_generations.add(done_status["generation"])

            # Verify persisted container passes full cryptographic & provenance verification
            st_obj = httpd.registry.slides[sid]
            persisted_manifest = read_manifest(store)
            assert persisted_manifest["h_correction"]["raw_kind"] == initial_kind
            verified_model = load_model(store, persisted_manifest)
            try:
                assert verified_model.model_schema == SCHEMA_BY_ALGORITHM[alg]
            finally:
                verified_model.data.close()

            # Verify rendered PNG export carries the exact per-algorithm slug
            exp_png = prepare_export(
                st_obj,
                {"x": ["0"], "y": ["0"], "w": ["64"], "h": ["64"], "format": ["png"]},
                resolve_frame=_frame_args,
            ).rendered()
            expected_slug = slug_for_schema(SCHEMA_BY_ALGORITHM[alg])
            assert f"_shading-corrected_{expected_slug}_" in exp_png.filename

            # Verify quantitative TIFF export still reads untouched native Level-0 pixels
            exp_tif = prepare_export(
                st_obj,
                {"x": ["0"], "y": ["0"], "w": ["64"], "h": ["64"], "format": ["tiff"], "c": ["0"]},
                resolve_frame=_frame_args,
            )
            with exp_tif.file(lambda *_a, **_k: None) as f_out:
                import tifffile

                assert "shading-corrected" not in f_out.filename
                np.testing.assert_array_equal(tifffile.imread(f_out.path), cyx[0, :64, :64])

            seen_level1_means.append(float(np.asarray(st_obj.root["1"][0, :64, :64]).mean()))

        # Revoke after 3 one-pass switches restores the exact original raw_kind pyramid
        rev_code, _ = _post_json(
            f"{base}/api/shading/revoke",
            {"generation": httpd.registry.slides[sid].generation},
        )
        assert rev_code == 200
        rev_status = wait_until_settled()
        assert rev_status["state"] == "idle"
        assert rev_status["applied"] is False
        assert rev_status["algorithm"] is None
        revoked_manifest = read_manifest(store)
        assert revoked_manifest.get("h_correction") is None
        assert revoked_manifest["kind"] == initial_kind


def test_direct_replacement_reverts_newly_abstaining_channel_to_raw_without_pixel_leak(tmp_path: Path):
    """When Model A corrects [FITC, CY3] and Model B only corrects [FITC], CY3 must revert to RAW."""
    import threading

    from nd2wsi.metal import reduce2x_or_cpu

    slide, cyx, _ = _make_2d_shaded_nd2(
        tmp_path / "channel_revert.nd2",
        dtype="uint16",
    )
    store = ensure_cache(slide, tile=512)
    reg = SlideRegistry()
    try:
        sid = reg.add_store(store, source_path=slide)
        st = reg.slides[sid]
        _, h, w = cyx.shape
        raw32 = _raw32_for_targets(cyx, (0, 1, 2))
        meta = {
            "sizes": {"Y": h, "X": w},
            "channel_names": ["FITC", "CY3", "DAPI", "BF"],
            "channel_mapping": {"FITC": 0, "CY3": 1, "DAPI": 2},
        }

        # Step 1: Fit & apply Model A (qhd_2d_affine) which corrects BOTH FITC (0) and CY3 (1)
        model_a, rec_a = bffree_model.fit(
            raw32, meta, tmp_path / "model_a.npz", algorithm="qhd_2d_affine"
        )
        try:
            assert model_a.enabled == [True, True, False]
            rep_a = prepare_apply(st, model_a, rec_a, threading.Event(), lambda _f: None)
            try:
                st.replace_pyramid(rep_a)
            finally:
                rep_a.close()
        finally:
            model_a.data.close()

        # Confirm CY3 (channel 1) in Level 1 now differs from raw 2x2 reduction
        expected_raw_cy3_l1 = reduce2x_or_cpu(cyx[1], np.dtype("uint16")).astype(np.float32)
        cy3_after_a = np.asarray(st.root["1"][1, :, :])
        assert not np.allclose(cy3_after_a, expected_raw_cy3_l1, atol=1.0)

        # Step 2: Build a raw32 where CY3 is flat unshaded noise so Model B abstains on CY3
        rng = np.random.default_rng(77)
        flat_cy3 = rng.integers(800, 950, size=(h, w), dtype=np.uint16)
        raw32_b = np.stack([raw32[0], _mean_blocks(flat_cy3, 32), raw32[2]], axis=0)
        model_b, rec_b = bffree_model.fit(
            raw32_b, meta, tmp_path / "model_b.npz", algorithm="basic_2d_modulated"
        )
        try:
            assert model_b.enabled == [True, False, False]
            rep_b = prepare_apply(
                st, model_b, rec_b, threading.Event(), lambda _f: None, allow_replace=True
            )
            try:
                st.replace_pyramid(rep_b)
            finally:
                rep_b.close()
        finally:
            model_b.data.close()

        # CY3 in Level 1 MUST match clean native RAW reduction, NOT Model A's corrected pixels!
        cy3_after_b = np.asarray(st.root["1"][1, :, :])
        np.testing.assert_array_equal(cy3_after_b, expected_raw_cy3_l1)

        # Revoke still works cleanly
        rep_rev = prepare_revoke(st, threading.Event(), lambda _f: None)
        try:
            st.replace_pyramid(rep_rev)
        finally:
            rep_rev.close()
        assert st.manifest.get("h_correction") is None
    finally:
        reg.close_all(immediate=True)


@pytest.mark.parametrize("algorithm", CANDIDATE_ALGORITHMS)
def test_initial_ensure_cache_and_bridge_forward_selected_algorithm(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    algorithm: str,
):
    slide, _, _ = _make_2d_shaded_nd2(
        tmp_path / f"initial_{algorithm}.nd2",
        dtype="uint16",
    )
    store = ensure_cache(slide, tile=512, shadow_correction=True, shading_algorithm=algorithm)
    manifest = read_manifest(store)
    assert manifest["h_correction"]["applied"] is True
    assert manifest["h_correction"]["model_schema"] == SCHEMA_BY_ALGORITHM[algorithm]
    verified = load_model(store, manifest)
    try:
        assert verified.model_schema == SCHEMA_BY_ALGORITHM[algorithm]
    finally:
        verified.data.close()

    # Also verify Api.open_paths forwards shading_algorithms cleanly
    captured: list[dict] = []
    monkeypatch.setattr(
        convert,
        "ensure_cache",
        lambda path, **kw: (captured.append(dict(kw)), store)[1],
    )
    api = app.Api(None)
    monkeypatch.setattr(app, "start_server", lambda s, **kw: (Mock(registry=Mock()), "http://127.0.0.1:9/t/"))
    url = api.open_paths(
        [str(slide)],
        shadow_choices={str(slide): True},
        shading_algorithms={str(slide): algorithm},
    )
    assert url == "http://127.0.0.1:9/t/"
    assert captured[-1]["shadow_correction"] is True
    assert captured[-1]["shading_algorithm"] == algorithm


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_frontend_algorithm_pickers_apply_switch_and_initial_open():
    script = r"""
const fs = require('node:fs');
const path = require('node:path');
const vm = require('vm');
const assert = require('node:assert/strict');

const staticDir = process.argv[1];
const S = require(path.join(staticDir, 'shading-correction-v1.js'));
const Prompt = require(path.join(staticDir, 'initial-shading-prompt-v1.js'));
const shellSource = fs.readFileSync(path.join(staticDir, 'shell-v1.js'), 'utf8');
const paneSource = fs.readFileSync(path.join(staticDir, 'app.js'), 'utf8');

function production(source, name) {
  const at = source.indexOf('function ' + name + '(');
  if (at < 0) throw new Error('missing ' + name);
  return source.slice(at, source.indexOf('\n}', at) + 2);
}

function makeRichDom(ids) {
  const byId = new Map();
  function makeNode(tag, id = '') {
    const handlers = {};
    const classes = new Set();
    const node = {
      tag, id, open: false, hidden: false, disabled: false, textContent: '', className: '', type: '',
      dataset: {}, attrs: {}, children: [], classes,
      classList: {
        toggle(name, on) { on ? classes.add(name) : classes.delete(name); },
        add(name) { classes.add(name); },
        remove(name) { classes.delete(name); },
        contains(name) { return classes.has(name); },
      },
      setAttribute(k, v) { this.attrs[k] = String(v); },
      getAttribute(k) { return this.attrs[k] ?? null; },
      append(...xs) { for (const x of xs) { this.children.push(x); if (x?.id) byId.set(x.id, x); } },
      replaceChildren(...xs) { this.children = [...xs]; },
      addEventListener(k, fn) { (handlers[k] = handlers[k] || []).push(fn); },
      click() { this.dispatch('click'); },
      dispatch(k, ev = {}) {
        const event = { target: this, preventDefault() {}, stopPropagation() {}, ...ev };
        for (const fn of handlers[k] || []) fn(event);
        return event;
      },
      showModal() { this.open = true; },
      close() { this.open = false; },
      focus() { doc.activeElement = this; },
      getBoundingClientRect: () => ({ left: 10, right: 450, top: 10, bottom: 380 }),
      querySelector(sel) { return sel.startsWith('#') ? byId.get(sel.slice(1)) : null; },
    };
    if (id) byId.set(id, node);
    return node;
  }
  const doc = {
    activeElement: null,
    body: makeNode('body'),
    getElementById: id => byId.get(id) || null,
    createElement: tag => makeNode(tag),
  };
  for (const [id, tag] of ids) makeNode(tag, id);
  return { doc, byId, makeNode };
}

(async () => {
  // Part A: Shell #shading-algorithm-picker (initial apply + active badge + one-pass switch vs revoke)
  const { doc, byId } = makeRichDom([
    ['shading-correction', 'button'],
    ['shading-status', 'span'],
    ['shading-progress', 'div'],
    ['shading-progress-title', 'strong'],
    ['shading-cancel', 'button'],
    ['shading-stage', 'span'],
    ['shading-pct', 'span'],
    ['shading-progress-bar', 'progress'],
    ['shading-eta', 'div'],
    ['shading-confirm', 'dialog'],
    ['shading-confirm-title', 'h2'],
    ['shading-confirm-persistence', 'p'],
    ['shading-algorithm-picker', 'div'],
    ['shading-confirm-estimate', 'p'],
    ['shading-confirm-cancel', 'button'],
    ['shading-confirm-continue', 'button'],
  ]);
  const messages = [];
  const ctx = vm.createContext({
    $: id => byId.get(id) || null,
    document: doc,
    window: { Nd2ShadingCorrection: S },
    shadingStates: new Map(),
    shadingTokens: new Map([['a', 'tok-a']]),
    active: 'a',
    readyFrames: new Set(['a']),
    quitPreparation: null,
    shadingCommandSeq: 0,
    shadingConfirmation: null,
    VIEWPORT_PROTOCOL_VERSION: 2,
    postToSlide: (sid, data) => { messages.push({ sid, data }); return true; },
  });
  for (const fn of [
    'refreshShadingButton', 'receiveShadingState', 'activateShadingCorrection',
    'dismissShadingOutcome', 'refreshShadingConfirmation', 'shadingConfirmationMatches',
    'closeShadingConfirmation', 'continueShadingConfirmation', 'dismissShadingConfirmation',
  ]) vm.runInContext(production(shellSource, fn), ctx);

  // 1. Unapplied slide: defaults to qhd_2d_affine, user selects basic_2d_modulated
  ctx.receiveShadingState('a', {
    sid: 'a', shellToken: 'tok-a', paneInstanceId: 'pane-a', seq: 1,
    state: 'idle', supported: true, applied: false, can_cancel: false,
    methods: { h: { supported: false }, bffree: { supported: true } },
    algorithms: S.ALGORITHMS, default_algorithm: 'qhd_2d_affine',
    channels: [], generation: 'g1', estimated_seconds: 120, contextKey: 'a:g1',
  });
  assert.equal(ctx.activateShadingCorrection(), true);
  const picker = byId.get('shading-algorithm-picker');
  assert.equal(picker.children.length, 3);
  assert.equal(picker.children[0].dataset.algorithm, 'qhd_2d_affine');
  assert.equal(picker.children[0].getAttribute('aria-checked'), 'true');
  // Click algorithm #2 (basic_2d_modulated)
  picker.children[1].click();
  assert.equal(picker.children[1].getAttribute('aria-checked'), 'true');
  assert.equal(ctx.continueShadingConfirmation(), true);
  assert.equal(messages.length, 1);
  assert.equal(messages[0].data.action, 'start');
  assert.equal(messages[0].data.algorithm, 'basic_2d_modulated');
  assert.equal(messages[0].data.replace_existing, undefined);

  // 2. Applied slide (qhd_2d_affine active): tooltip names active algorithm, dialog offers Revoke + Switch
  ctx.receiveShadingState('a', {
    sid: 'a', shellToken: 'tok-a', paneInstanceId: 'pane-a', seq: 2,
    state: 'ready', supported: true, applied: true, can_cancel: false,
    method: 'bffree', algorithm: 'qhd_2d_affine',
    methods: { h: { supported: false }, bffree: { supported: true } },
    algorithms: S.ALGORITHMS, default_algorithm: 'qhd_2d_affine',
    channels: ['FITC'], generation: 'g2', estimated_seconds: 90, contextKey: 'a:g2',
  });
  assert.ok(byId.get('shading-correction').title.includes('1 · 2D Quadrature Phase + Dark Offset'));
  assert.equal(ctx.activateShadingCorrection(), true);
  // 4 entries: __revoke__ (checked), qhd_2d_affine (Active/disabled), basic_2d_modulated, variational_log_gsr
  assert.equal(picker.children.length, 4);
  assert.equal(picker.children[0].dataset.algorithm, '__revoke__');
  assert.equal(picker.children[0].getAttribute('aria-checked'), 'true');
  assert.equal(picker.children[1].disabled, true);
  assert.equal(byId.get('shading-confirm-continue').textContent, 'Revoke');
  assert.equal(byId.get('shading-confirm').classes.has('revoke'), true);

  // Click algorithm #3 (variational_log_gsr) -> flips to one-pass Switch Algorithm!
  picker.children[3].click();
  assert.equal(byId.get('shading-confirm-continue').textContent, 'Switch Algorithm');
  assert.equal(byId.get('shading-confirm').classes.has('revoke'), false);

  // Verify app.js receiveShadingCommand accepts the switch command and POSTs replace_existing: true
  const paneRequests = [];
  const controller = S.createController({
    readContext: () => ({ sourceId: 'a', generation: 'g2', frame: null, key: 'a:g2' }),
    fetch: (url, options) => new Promise(resolve => paneRequests.push({ url, options, resolve })),
    setTimer: () => 1, clearTimer: () => {},
  });
  controller.load();
  paneRequests[0].resolve({
    ok: true, status: 200,
    json: async () => ({
      state: 'ready', generation: 'g2', supported: true, applied: true,
      method: 'bffree', algorithm: 'qhd_2d_affine',
      methods: { h: { supported: false }, bffree: { supported: true } },
      channels: ['FITC'], pct: 100, can_cancel: false,
    }),
  });
  for (let i = 0; i < 10; i++) await Promise.resolve();

  const paneCtx = vm.createContext({
    state: {
      shadingShellToken: 'tok-a',
      shadingCommandSeq: 0,
      viewportRelay: { commandGate: { paneInstanceId: 'pane-a' } },
      shading: controller,
    },
    window: { Nd2ShadingCorrection: S },
    currentSlideSid: () => 'a',
    postShadingState: () => {},
  });
  vm.runInContext(production(paneSource, 'receiveShadingCommand'), paneCtx);

  assert.equal(ctx.continueShadingConfirmation(), true);
  const switchCmd = messages[1].data;
  assert.equal(switchCmd.action, 'start');
  assert.equal(switchCmd.algorithm, 'variational_log_gsr');
  assert.equal(switchCmd.replace_existing, true);

  paneCtx.receiveShadingCommand(switchCmd);
  assert.equal(paneRequests.length, 2);
  assert.equal(paneRequests[1].url, 'api/shading/start');
  assert.deepEqual(JSON.parse(paneRequests[1].options.body), {
    generation: 'g2',
    method: 'bffree',
    algorithm: 'variational_log_gsr',
    replace_existing: true,
  });

  // Part B: Initial prompt #initial-shading-algorithm-picker selects algorithm #3 and forwards it
  const promptDom = makeRichDom([
    ['initial-shading-prompt', 'dialog'],
    ['initial-shading-prompt-title', 'h2'],
    ['initial-shading-prompt-count', 'span'],
    ['initial-shading-prompt-close', 'button'],
    ['initial-shading-prompt-file', 'div'],
    ['initial-shading-prompt-body', 'p'],
    ['initial-shading-algorithm-picker', 'div'],
    ['initial-shading-prompt-estimate', 'p'],
    ['initial-shading-prompt-no', 'button'],
    ['initial-shading-prompt-yes', 'button'],
  ]);
  const mgr = Prompt.createPromptManager();
  const pChoice = mgr.resolveChoices(
    [{ path: '/slides/new.nd2', resolved_path: '/slides/new.nd2', name: 'new.nd2', eligible: true, estimated_seconds: 90 }],
    { doc: promptDom.doc }
  );
  await Promise.resolve();
  const initPicker = promptDom.byId.get('initial-shading-algorithm-picker');
  assert.equal(initPicker.children.length, 3);
  assert.equal(initPicker.children[0].getAttribute('aria-checked'), 'true');
  initPicker.children[2].click();
  assert.equal(initPicker.children[2].getAttribute('aria-checked'), 'true');
  promptDom.byId.get('initial-shading-prompt-yes').click();
  const resolved = await pChoice;
  assert.deepEqual(resolved.choices, { '/slides/new.nd2': true });
  assert.deepEqual(resolved.algorithms, { '/slides/new.nd2': 'variational_log_gsr' });

  process.stdout.write(JSON.stringify({ ok: true }));
})().catch(e => { console.error(e); process.exit(1); });
"""
    res = run_node(script, STATIC, check=True)
    assert json.loads(res.stdout) == {"ok": True}
