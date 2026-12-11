"""Tests for Milestone 1: initial shading eligibility preflight and one-pass nd2wsi-cache/5 build."""
from __future__ import annotations

import os
import threading
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from nd2_fixture import write_synthetic_nd2
from PIL import Image

from nd2wsi import bffree_model, convert
from nd2wsi import h_correction as hc
from nd2wsi import h_persistence as hp
from nd2wsi.cache import (
    CORRECTED_SINGLE_FILE_FORMAT,
    SINGLE_FILE_FORMAT,
    CacheLock,
    cache_container,
    directory_cache_container,
    quick_fingerprint,
    read_manifest,
    write_manifest,
)
from nd2wsi.convert import ensure_cache, existing_cache_store, open_store
from nd2wsi.direct import open_nd2_backed
from nd2wsi.direct_common import box_mean
from nd2wsi.reader import PlaneSelection
from nd2wsi.server_registry import SlideRegistry
from nd2wsi.storage.single_file import SQLiteStore
from nd2wsi.window_sessions import create_window_session

pytest.importorskip("limnd2")
nd2 = pytest.importorskip("nd2")


def _periodic_slide_array(height: int = 256, width: int = 6144) -> np.ndarray:
    """Create a synthetic (Y, X, C) uint16 slide with periodic illumination on FITC and CY3."""
    rng = np.random.default_rng(19)
    y = np.arange(height, dtype=np.float64)[:, None]
    x = np.arange(width, dtype=np.float64)[None, :]
    fitc_gain = 1.0 + 0.16 * np.cos(2 * np.pi * x / 512.0 + 0.3)
    cy3_gain = 1.0 + 0.14 * np.cos(2 * np.pi * x / 640.0 + 0.7)
    dapi_gain = 1.0 + 0.10 * np.cos(2 * np.pi * x / 576.0 + 0.2)
    fitc = 1400.0 * fitc_gain + rng.normal(0.0, 4.0, (height, width)) + 0.0 * y
    cy3 = 1100.0 * cy3_gain + rng.normal(0.0, 4.0, (height, width)) + 0.0 * y
    dapi = 900.0 * dapi_gain + rng.normal(0.0, 4.0, (height, width))
    bf = np.full((height, width), 600.0, dtype=np.float64) + rng.normal(0.0, 2.0, (height, width))
    stack = np.stack([fitc, cy3, dapi, bf], axis=-1)
    return np.clip(np.rint(stack), 0, 65535).astype(np.uint16)


def _write_eligible_nd2(
    path: Path,
    *,
    height: int = 256,
    width: int = 6144,
    channels: list[tuple[str, str]] | None = None,
    periodic: bool = True,
    dtype: type = np.uint16,
) -> tuple[Path, np.ndarray]:
    if channels is None:
        channels = [
            ("FITC", "#00FF00"),
            ("CY3", "#FF0000"),
            ("DAPI", "#0000FF"),
            ("BF", "#FFFFFF"),
        ]
    if periodic:
        full = _periodic_slide_array(height, width)
        img = full[..., : len(channels)]
        if dtype == np.uint8:
            img = np.clip(img // 256, 0, 255).astype(np.uint8)
    else:
        rng = np.random.default_rng(7)
        img = rng.integers(300, 320, size=(height, width, len(channels)), dtype=dtype)
    write_synthetic_nd2(path, img, channels, pixel_um=0.5)
    return path, np.moveaxis(img, -1, 0)


def _mean2_float(arr: np.ndarray) -> np.ndarray:
    h, w = arr.shape[0] // 2, arr.shape[1] // 2
    return arr[: h * 2, : w * 2].reshape(h, 2, w, 2).mean(axis=(1, 3), dtype=np.float64).astype(np.float32)


def test_eligibility_accepts_uncached_single_frame_uncompressed_nd2_without_pixel_reads(
    tmp_path, monkeypatch
):
    slide, _ = _write_eligible_nd2(tmp_path / "eligible.nd2", height=600, width=700)
    monkeypatch.setattr(
        hc,
        "_prepare_initial_bffree_raw32",
        lambda *a, **k: pytest.fail("eligibility preflight must not read pixels"),
    )
    res = hc.initial_shading_eligibility(slide)
    assert res["eligible"] is True
    assert res["path"] == str(slide)
    assert res["resolved_path"] == str(slide.resolve())
    assert res["name"] == "eligible.nd2"
    assert isinstance(res["estimated_seconds"], int) and res["estimated_seconds"] >= 30
    assert res["reason"] == ""


def test_eligibility_rejects_cached_nd2_and_preserves_broken_legacy_stores_readonly(tmp_path):
    slide, _ = _write_eligible_nd2(tmp_path / "cached.nd2", height=600, width=700)
    # Broken legacy store in pyramids/ must NOT be quarantined by preflight (read_only=True).
    broken_legacy = tmp_path / "pyramids" / "cached.nd2.ome.zarr"
    broken_legacy.mkdir(parents=True)
    (broken_legacy / "corrupt_marker").write_text("not a store")
    assert hc.initial_shading_eligibility(slide)["eligible"] is True
    assert broken_legacy.exists()

    # Once cached via regular ensure_cache, preflight rejects it.
    store = ensure_cache(slide, tile=512)
    assert store.exists()
    res = hc.initial_shading_eligibility(slide)
    assert res["eligible"] is False
    assert res["estimated_seconds"] is None
    assert "cache" in res["reason"].lower()


def test_eligibility_rejects_agent_window_symlink_non_nd2_and_missing(tmp_path):
    slide, _ = _write_eligible_nd2(tmp_path / "sample.nd2", height=600, width=700)
    agent_session = create_window_session("agent", tmp_path / "sessions")
    try:
        agent_res = hc.initial_shading_eligibility(slide, window_session=agent_session)
        assert agent_res["eligible"] is False
        assert agent_res["estimated_seconds"] is None
    finally:
        agent_session.mark_closed()

    user_session = create_window_session("user", tmp_path / "sessions_user")
    try:
        assert hc.initial_shading_eligibility(slide, window_session=user_session)["eligible"] is True
    finally:
        user_session.mark_closed()

    link = tmp_path / "alias.nd2"
    os.symlink(slide, link)
    link_res = hc.initial_shading_eligibility(link)
    assert link_res["eligible"] is False
    assert link_res["resolved_path"] == str(slide.resolve())
    assert link_res["name"] == "alias.nd2"
    assert "symlink" in link_res["reason"].lower()

    png = tmp_path / "sample.png"
    Image.new("RGB", (600, 600), (10, 20, 30)).save(png)
    assert hc.initial_shading_eligibility(png)["eligible"] is False

    svs_fake = tmp_path / "sample.svs"
    svs_fake.write_bytes(b"not-nd2")
    assert hc.initial_shading_eligibility(svs_fake)["eligible"] is False

    missing = tmp_path / "does_not_exist.nd2"
    assert hc.initial_shading_eligibility(missing)["eligible"] is False

    corrupt = tmp_path / "corrupt.nd2"
    corrupt.write_bytes(b"not a valid nd2 container")
    corrupt_res = hc.initial_shading_eligibility(corrupt)
    assert corrupt_res["eligible"] is False
    assert corrupt_res["estimated_seconds"] is None


def test_eligibility_rejects_newer_cache_format(tmp_path):
    slide, _ = _write_eligible_nd2(tmp_path / "newer.nd2", height=600, width=700)
    container = cache_container(slide.resolve(), PlaneSelection())
    container.parent.mkdir(parents=True, exist_ok=True)
    with SQLiteStore.create_exclusive(container) as st:
        st.write_bytes(
            "manifest.json",
            b'{"format":"nd2wsi-cache/99","complete":true}',
        )
    res = hc.initial_shading_eligibility(slide)
    assert res["eligible"] is False
    assert "newer" in res["reason"].lower()


@pytest.mark.parametrize(
    "kind,channels,shape",
    [
        ("dapi_only", [("DAPI", "#0000FF")], (600, 700)),
        ("bf_only", [("BF", "#FFFFFF")], (600, 700)),
        ("duplicate_fitc", [("FITC", "#00FF00"), ("FITC", "#00FF00")], (600, 700)),
        ("too_small_height", [("FITC", "#00FF00")], (224, 700)),
        ("fits_single_tile", [("FITC", "#00FF00")], (400, 400)),
        ("rgb_nd2", [("Red", "#FF0000"), ("Green", "#00FF00"), ("Blue", "#0000FF")], (600, 700)),
    ],
)
def test_eligibility_rejects_ineligible_channels_and_dimensions(tmp_path, kind, channels, shape):
    h, w = shape
    if kind == "rgb_nd2":
        # 3-component RGB with Brightfield-like single RGB plane
        import limnd2

        path = tmp_path / f"{kind}.nd2"
        img = np.zeros((h, w, 3), dtype=np.uint8)
        attrs = limnd2.ImageAttributes.create(
            width=w, height=h, component_count=3, bits=8, sequence_count=1
        )
        with limnd2.Nd2Writer(str(path)) as f:
            f.imageAttributes = attrs
            f.setImage(0, img)
            mf = limnd2.MetadataFactory(pixel_calibration=0.5)
            mf.addPlane(name="RGB", color="#FFFFFF")
            f.pictureMetadata = mf.createMetadata()
        res = hc.initial_shading_eligibility(path)
        assert res["eligible"] is False
        return

    slide, _ = _write_eligible_nd2(
        tmp_path / f"{kind}.nd2",
        height=h,
        width=w,
        channels=channels,
        periodic=False,
    )
    res = hc.initial_shading_eligibility(slide)
    assert res["eligible"] is False


def test_eligibility_rejects_plate_zstack_legacy_compressed_and_memory_limit(tmp_path, monkeypatch):
    import limnd2

    # Multi-frame Z-stack (both small plate-like and large Z-stack)
    z_path = tmp_path / "zstack.nd2"
    attrs = limnd2.ImageAttributes.create(
        width=700, height=600, component_count=1, bits=16, sequence_count=2
    )
    with limnd2.Nd2Writer(str(z_path)) as f:
        f.imageAttributes = attrs
        f.setImage(0, np.zeros((600, 700, 1), dtype=np.uint16))
        f.setImage(1, np.zeros((600, 700, 1), dtype=np.uint16))
        f.experiment = limnd2.ExperimentFactory(z={"count": 2, "step": 1.0}).createExperiment()
        mf = limnd2.MetadataFactory(pixel_calibration=0.5)
        mf.addPlane(name="FITC", color="#00FF00")
        f.pictureMetadata = mf.createMetadata()
    assert hc.initial_shading_eligibility(z_path)["eligible"] is False

    # Large non-plate Z-stack (> PLATE_MAX_FRAME_PX) must also fail Gate 4
    slide, _ = _write_eligible_nd2(tmp_path / "mocked.nd2", height=600, width=700)

    class _FakeReader:
        def __init__(self, *, is_legacy=False, compression="none", sizes=None, seq_count=1, dtype="uint16"):
            self.is_legacy = is_legacy
            self.attributes = SimpleNamespace(compressionType=compression, sequenceCount=seq_count)
            self.sizes = sizes or {"C": 1, "Y": 600, "X": 700}
            self.is_rgb = False
            self.dtype = np.dtype(dtype)
            self.metadata = SimpleNamespace(
                channels=[SimpleNamespace(channel=SimpleNamespace(name="FITC"))]
            )

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    monkeypatch.setattr("nd2wsi.reader.is_source_backable", lambda *_: (True, ""))

    for reader_inst in (
        _FakeReader(is_legacy=True),
        _FakeReader(compression="zlib"),
        _FakeReader(sizes={"Z": 2, "C": 1, "Y": 600, "X": 700}, seq_count=2),
        _FakeReader(sizes={"T": 2, "C": 1, "Y": 600, "X": 700}, seq_count=2),
        _FakeReader(dtype="float32"),
    ):
        monkeypatch.setattr(nd2, "ND2File", lambda *_a, _r=reader_inst, **_k: _r)
        assert hc.initial_shading_eligibility(slide)["eligible"] is False

    # Working-memory bound failure fails closed
    monkeypatch.setattr(nd2, "ND2File", lambda *_a, **_k: _FakeReader())
    monkeypatch.setattr(
        bffree_model,
        "_workspace_plan",
        lambda *_: (_ for _ in ()).throw(bffree_model.Unsupported("working_memory_budget_exceeded")),
    )
    assert hc.initial_shading_eligibility(slide)["eligible"] is False


def test_single_pass_initial_corrected_cache_builds_nd2wsi_cache_5_and_is_revocable(tmp_path):
    import json

    from nd2wsi.storage.single_file import read_entry

    slide, native_cyx = _write_eligible_nd2(tmp_path / "scan.nd2", height=256, width=6144)
    assert hc.initial_shading_eligibility(slide)["eligible"] is True

    progress_events: list[float] = []
    status_events: list[str] = []
    store = ensure_cache(
        slide,
        tile=512,
        on_progress=progress_events.append,
        on_status=status_events.append,
        shadow_correction=True,
    )

    assert progress_events and progress_events[-1] == 1.0
    assert progress_events == sorted(progress_events)
    assert all(0.0 <= p <= 1.0 for p in progress_events)

    manifest = read_manifest(store)
    assert manifest is not None
    assert manifest["format"] == CORRECTED_SINGLE_FILE_FORMAT == "nd2wsi-cache/5"
    assert manifest["kind"] == "overview"
    assert manifest["storage"]["container"] == "nd2svs-sqlite/3"
    corr = manifest["h_correction"]
    assert corr["applied"] is True
    assert corr["method"] == "bffree"
    assert corr["raw_kind"] == "overview"
    assert corr["raw_dtype"] == "uint16"
    assert corr["channel_indices"] == [0, 1]  # FITC and CY3 enabled; DAPI and BF identity

    with SQLiteStore(store, read_only=True) as ro:
        assert ro._connection.execute("PRAGMA user_version").fetchone()[0] == 3
    provenance = json.loads(read_entry(store, hp.PROVENANCE_KEY))
    assert isinstance(provenance["original_cache_generation"], str)
    assert len(provenance["original_cache_generation"]) == 32

    loaded = hp.load_model(store, manifest)
    try:
        assert loaded.enabled == [True, True, False]
        zroot, attrs = open_store(store)
        try:
            assert "0" not in zroot.array_keys()
            assert [ds["path"] for ds in attrs["multiscales"][0]["datasets"]] == ["1", "2", "3", "4"]
            assert attrs["nd2wsi"]["kind"] == "overview"
            assert attrs["nd2wsi"]["dtype"] == "uint16"
            assert attrs["nd2wsi"]["display_dtype"] == "float32"
            assert attrs["nd2wsi"]["h_correction"] == corr

            for ci in (0, 1):
                expected = loaded.correct(ci, native_cyx[ci], 0, 0)
                for lv in ("1", "2", "3", "4"):
                    expected = _mean2_float(expected)
                    assert zroot[lv].dtype == np.dtype("float32")
                    np.testing.assert_array_equal(zroot[lv][ci], expected)

            # Uncorrected channels (DAPI=2, BF=3): Level 1 matches box-mean-floor-v1
            for ci in (2, 3):
                expected_l1 = box_mean(native_cyx[ci], 2, np.uint16).astype(np.float32)
                np.testing.assert_array_equal(zroot["1"][ci], expected_l1)
                expected_prev = expected_l1
                for lv in ("2", "3", "4"):
                    expected_prev = _mean2_float(expected_prev)
                    np.testing.assert_array_equal(zroot[lv][ci], expected_prev)
        finally:
            zroot.close()

        reopened, _ = open_nd2_backed(slide, store)
        try:
            np.testing.assert_array_equal(
                reopened.raw_level0[:, 20:60, 100:220],
                native_cyx[:, 20:60, 100:220],
            )
            np.testing.assert_array_equal(
                reopened["0"][0, 20:60, 100:220],
                loaded.correct(0, native_cyx[0, 20:60, 100:220], 20, 100),
            )
            np.testing.assert_array_equal(
                reopened["0"][2, 20:60, 100:220],
                native_cyx[2, 20:60, 100:220].astype(np.float32),
            )
        finally:
            reopened.close(delay=0)
    finally:
        loaded.data.close()

    # Preflight must now consider this slide cached -> ineligible.
    assert hc.initial_shading_eligibility(slide)["eligible"] is False
    assert existing_cache_store(slide, read_only=True) == store

    # Fast path returns existing store immediately.
    assert ensure_cache(slide, tile=512) == store

    # Registry + ShadingCorrectionController recognize ready applied state and can revoke back to v4.
    reg = SlideRegistry()
    sid = reg.add_store(store)
    try:
        st = reg.get(sid)
        ctrl = hc.ShadingCorrectionController(st)
        status = ctrl.status()
        assert status["state"] == "ready"
        assert status["applied"] is True
        assert status["method"] == "bffree"
        assert status["channels"] == ["FITC", "CY3"]

        replacement = hp.prepare_revoke(st, threading.Event(), lambda _: None)
        st.replace_pyramid(replacement)
        replacement.close()
        revoked_manifest = read_manifest(store)
        assert revoked_manifest is not None
        assert revoked_manifest["format"] == SINGLE_FILE_FORMAT
        assert "h_correction" not in revoked_manifest
        with SQLiteStore(store, read_only=True) as ro:
            assert ro._connection.execute("PRAGMA user_version").fetchone()[0] == 2
        ctrl.close()
    finally:
        reg.remove(sid)


def test_shadow_correction_unchanged_falls_back_automatically_to_regular_cache_4(tmp_path):
    slide, native_cyx = _write_eligible_nd2(
        tmp_path / "flat.nd2",
        height=600,
        width=600,
        channels=[("FITC", "#00FF00"), ("DAPI", "#0000FF")],
        periodic=False,
    )
    progress_events: list[float] = []
    status_events: list[str] = []

    store = ensure_cache(
        slide,
        tile=512,
        on_progress=progress_events.append,
        on_status=status_events.append,
        shadow_correction=True,
    )

    assert any("No valid shading pattern found" in msg for msg in status_events)
    assert progress_events and progress_events[-1] == 1.0
    assert progress_events == sorted(progress_events)

    manifest = read_manifest(store)
    assert manifest is not None
    assert manifest["format"] == SINGLE_FILE_FORMAT == "nd2wsi-cache/4"
    assert manifest["kind"] == "overview"
    assert "h_correction" not in manifest
    with SQLiteStore(store, read_only=True) as ro:
        assert ro._connection.execute("PRAGMA user_version").fetchone()[0] == 2
    root, _ = open_store(store)
    try:
        np.testing.assert_array_equal(root["1"][:], box_mean(native_cyx, 2, np.uint16))
    finally:
        root.close()

    # CacheLock must have been released cleanly.
    with CacheLock(store):
        pass


def test_shadow_correction_unsupported_fit_falls_back_to_regular_cache_4(tmp_path, monkeypatch):
    slide, _ = _write_eligible_nd2(
        tmp_path / "unsupported_fit.nd2", height=600, width=700, periodic=False
    )
    monkeypatch.setattr(
        bffree_model,
        "fit",
        lambda *_a, **_k: (_ for _ in ()).throw(bffree_model.Unsupported("working_memory_budget_exceeded")),
    )
    progress_events: list[float] = []
    status_events: list[str] = []

    store = ensure_cache(
        slide,
        tile=512,
        on_progress=progress_events.append,
        on_status=status_events.append,
        shadow_correction=True,
    )

    assert any("No valid shading pattern found" in msg for msg in status_events)
    assert progress_events and progress_events[-1] == 1.0
    assert progress_events == sorted(progress_events)
    manifest = read_manifest(store)
    assert manifest is not None
    assert manifest["format"] == SINGLE_FILE_FORMAT
    assert "h_correction" not in manifest


def test_no_choice_builds_regular_cache_4_and_preserves_existing_cache(tmp_path):
    slide, _ = _write_eligible_nd2(tmp_path / "regular.nd2", height=256, width=6144)
    store = ensure_cache(slide, tile=512, shadow_correction=False)
    manifest = read_manifest(store)
    assert manifest is not None
    assert manifest["format"] == SINGLE_FILE_FORMAT
    assert "h_correction" not in manifest

    # Calling ensure_cache(..., shadow_correction=True) when a valid cache already exists preserves it.
    assert ensure_cache(slide, tile=512, shadow_correction=True) == store
    assert read_manifest(store)["format"] == SINGLE_FILE_FORMAT


def test_source_mutation_during_fit_propagates_without_fallback(tmp_path, monkeypatch):
    slide, _ = _write_eligible_nd2(
        tmp_path / "mutated.nd2", height=600, width=700, periodic=False
    )

    def mutate_during_fit(*_a, **_k):
        slide.write_bytes(b"replaced while fitting" * 100)
        raise bffree_model.Unsupported("simulated failure after source mutation")

    monkeypatch.setattr(bffree_model, "fit", mutate_during_fit)
    with pytest.raises(RuntimeError, match="changed while building"):
        ensure_cache(slide, tile=512, shadow_correction=True)

    container = cache_container(slide.resolve(), PlaneSelection())
    assert not container.exists()
    assert not list(container.parent.glob("*.building-*"))


def test_existing_legacy_directory_cache_is_imported_before_initial_corrected_build(tmp_path):
    slide, native_cyx = _write_eligible_nd2(tmp_path / "legacy_import.nd2", height=600, width=700)
    old_dir = directory_cache_container(slide.resolve(), PlaneSelection())
    store_dir = old_dir / "store.ome.zarr"
    convert.convert(slide, store_dir, tile=512, overview=True, progress=False)
    root, attrs = open_store(store_dir)
    if hasattr(root, "close"):
        root.close()
    write_manifest(
        old_dir,
        slide,
        quick_fingerprint(slide),
        PlaneSelection().describe(),
        attrs["nd2wsi"]["selection"]["z"],
        512,
        native_cyx.shape,
        "uint16",
        kind="overview",
        storage=attrs["nd2wsi"]["storage"],
    )

    assert hc.initial_shading_eligibility(slide)["eligible"] is False
    out = ensure_cache(slide, tile=512, shadow_correction=True)
    manifest = read_manifest(out)
    assert manifest is not None
    assert manifest["format"] == SINGLE_FILE_FORMAT
    assert "h_correction" not in manifest


def test_shadow_correction_with_none_callbacks_succeeds_for_corrected_and_fallback(tmp_path):
    corrected_slide, _ = _write_eligible_nd2(
        tmp_path / "no_cb_corrected.nd2", height=256, width=6144, periodic=True
    )
    corrected_store = ensure_cache(
        corrected_slide,
        tile=512,
        on_progress=None,
        on_status=None,
        shadow_correction=True,
    )
    corrected_manifest = read_manifest(corrected_store)
    assert corrected_manifest is not None
    assert corrected_manifest["format"] == CORRECTED_SINGLE_FILE_FORMAT
    assert corrected_manifest["h_correction"]["applied"] is True

    fallback_slide, _ = _write_eligible_nd2(
        tmp_path / "no_cb_fallback.nd2",
        height=600,
        width=600,
        channels=[("FITC", "#00FF00"), ("DAPI", "#0000FF")],
        periodic=False,
    )
    fallback_store = ensure_cache(
        fallback_slide,
        tile=512,
        on_progress=None,
        on_status=None,
        shadow_correction=True,
    )
    fallback_manifest = read_manifest(fallback_store)
    assert fallback_manifest is not None
    assert fallback_manifest["format"] == SINGLE_FILE_FORMAT
    assert "h_correction" not in fallback_manifest
