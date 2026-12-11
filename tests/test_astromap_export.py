"""AstroMap geometry, bounded reads, file lifetime and HTTP window isolation."""
from __future__ import annotations

import copy
import io
import json
import shutil
import subprocess
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from http_fixture import serving
from PIL import Image

from nd2wsi import astromap_export as am
from nd2wsi import roi_list
from nd2wsi.server import ViewerState, _frame_args, create_server


def make_state(*, width=80, height=60, rgb=False, root=None, levels=None, plate=None):
    levels = levels or [{"path": "0", "width": width, "height": height}]
    channels = [
        {"label": name, "color": color, "window": {"start": 0, "end": 255}}
        for name, color in zip(("R", "G", "B"), ("FF0000", "00FF00", "0000FF"))
    ]
    attrs = {"nd2wsi": {"source": "example.nd2", "levels": levels, "rgb": rgb},
             "omero": {"channels": channels}}
    if root is None:
        root = {levels[0]["path"]: np.stack([
            np.full((height, width), value, np.uint8) for value in (40, 100, 160)
        ])}
    return ViewerState(root, attrs, generation="current", plate=plate)


def payload(**changes):
    return {"generation": "current", "rois": [{"x": 5, "y": 6, "w": 12, "h": 9, "note": "A"}],
            "channels": [0, 1, 2], "window": None, "frame": None} | changes


def prepare(st=None, **changes):
    return am.prepare_astromap(st or make_state(), payload(**changes), resolve_frame=_frame_args)


def test_target_size_and_inclusive_coordinates_match_astromapper_without_mutation():
    assert am.output_size(40_000, 20_000) == (8000, 4000)
    assert am.output_size(300, 700) == (300, 700)
    assert am.output_size(8001, 4001) == (8000, 4000)
    assert am.output_size(4001, 8001) == (4000, 8000)
    rois = [{"x": 10_000, "y": 5000, "w": 2000, "h": 1000, "note": "capsule"},
            {"x": 0, "y": 0, "w": 1, "h": 1, "note": "skip", "enabled": False},
            {"x": 39_999, "y": 19_999, "w": 100, "h": 100, "note": ""}]
    before = copy.deepcopy(rois)
    boxes = am.convert_boxes(rois, (40_000, 20_000), (8000, 4000))
    assert am.coordinates_text(boxes) == (
        "INDEX\tX1\tY1\tX2\tY2\tNOTE\n"
        "1\t2000\t1000\t2399\t1199\tcapsule\n"
        "2\t7999\t3999\t7999\t3999\t3\n"
    )
    assert rois == before
    assert am.convert_boxes(rois, (40_000, 20_000), (8000, 4000)) == boxes


def test_notes_are_unicode_single_tsv_fields_and_partial_bounds_clip_correctly():
    boxes = am.convert_boxes([{"x": -3, "y": -2, "w": 8, "h": 7, "note": "조직\tA\r\nB"}],
                             (10, 10), (10, 10))
    assert am.coordinates_text(boxes).splitlines()[1].split("\t") == [
        "1", "0", "0", "4", "4", "조직 A  B"
    ]


@pytest.mark.parametrize("change", [
    {"rois": []}, {"channels": [True]}, {"channels": [1, 1]}, {"channels": [3]},
    {"rois": [{"x": float("nan"), "y": 1, "w": 1, "h": 1}]},
    {"rois": [{"x": 1, "y": 1, "w": 0, "h": 1}]},
    {"rois": [{"x": 200, "y": 1, "w": 10, "h": 1}]},
    {"rois": [{"enabled": False}]}, {"frame": {"t": 0, "p": 0, "z": 0}},
])
def test_invalid_request_is_rejected_before_rendering(change):
    with pytest.raises(am.AstromapError):
        prepare(**change)


def test_stale_generation_rejected_before_reading_or_allocating():
    with pytest.raises(am.AstromapConflict, match="pyramid changed"):
        prepare(generation="old")


def test_repeated_exports_preserve_source_and_coordinates_and_make_exact_pair(tmp_path):
    st = make_state()
    original = st.root["0"].copy()
    plan = prepare(st)
    bundles = []
    for index in range(2):
        folder = tmp_path / str(index)
        folder.mkdir()
        path = plan.write(folder)
        with zipfile.ZipFile(path) as bundle:
            assert bundle.namelist() == ["example.jpg", "example.txt"]
            assert bundle.read("example.txt") == b"INDEX\tX1\tY1\tX2\tY2\tNOTE\n1\t5\t6\t16\t14\tA\n"
            with Image.open(io.BytesIO(bundle.read("example.jpg"))) as jpg:
                assert jpg.size == (80, 60)
                assert jpg.mode == "RGB"
            bundles.append(bundle.read("example.jpg"))
        assert sorted(p.name for p in folder.iterdir()) == ["example_astromap.zip"]
    assert bundles[0] == bundles[1]
    np.testing.assert_array_equal(st.root["0"], original)


def test_lut_and_selected_rgb_components_match_viewer_before_overlay():
    plan = prepare(make_state(rgb=True), channels=[2], window="0:255,0:255,0:200:2")
    with plan.render_image() as image:
        expected = int(np.sqrt(160 / 200) * 255)
        assert image.getpixel((50, 40)) == (0, 0, expected)


def test_hidden_channels_need_no_source_reads_and_overlay_is_blended_in_place():
    plan = prepare(make_state(root={}), channels=[])
    with plan.render_image() as image:
        assert image.getpixel((40, 40)) == (0, 0, 0)
        assert image.getpixel((5, 6)) == (255, 255, 255)
        assert image.getpixel((8, 9)) == (100, 85, 40)


def test_large_virtual_odd_pyramid_reads_only_selected_channel_in_bounded_tiles(monkeypatch):
    monkeypatch.setattr(am, "MAX_EDGE", 257)
    calls = []

    class Virtual:
        dtype = np.dtype("uint16")

        def __init__(self, w, h, level):
            self.shape, self.level = (3, h, w), level

        def __getitem__(self, key):
            channel, ys, xs = key
            assert self.level == "2", "Full-resolution image must never be read"
            assert channel == 1, "Hidden channels must not be read"
            assert xs.stop - xs.start <= am.READ_EDGE + 4
            assert ys.stop - ys.start <= am.READ_EDGE + 4
            calls.append(key)
            return np.full((ys.stop - ys.start, xs.stop - xs.start), 100, self.dtype)

    levels = [{"path": "1", "width": 100_003, "height": 50_007},
              {"path": "2", "width": 523, "height": 263},
              {"path": "3", "width": 130, "height": 65}]
    root = {lv["path"]: Virtual(lv["width"], lv["height"], lv["path"]) for lv in levels}
    st = make_state(width=100_003, height=50_007, levels=levels, root=root)
    plan = prepare(st, channels=[1], rois=[{"x": 100_002, "y": 50_006, "w": 1, "h": 1}])
    assert plan.level_path == "2"
    assert plan.size == (257, 128)
    assert plan.boxes[0] == am.ExportBox(256, 127, 256, 127, "1")
    with plan.render_image() as image:
        assert image.getpixel((0, 0)) == (0, 100, 0)
        assert image.getpixel((254, 127)) == (0, 100, 0)
    assert len(calls) > 1


def test_plate_frame_is_explicit_and_export_uses_selected_site():
    calls = []
    root = make_state().root
    plate = SimpleNamespace(T=3, P=4, Z=5, z_home=2,
                            frame_shape=root["0"].shape, dtype=root["0"].dtype,
                            frame_view=lambda *frame: calls.append(frame) or root["0"])
    st = make_state(plate=plate)
    for frame in (None, {"p": 1}, {"t": 0, "p": False, "z": 2}, {"t": 0, "p": 7, "z": 2}):
        with pytest.raises(am.AstromapError):
            prepare(st, frame=frame)
    plan = prepare(st, frame={"t": 2, "p": 3, "z": 4})
    assert calls == [(2, 3, 4)]
    assert plan.root["0"] is root["0"]
    assert plan.stem == "example_t2_p3_z4"


def test_sparse_level_bilinear_halo_has_no_tile_seams(monkeypatch):
    monkeypatch.setattr(am, "MAX_EDGE", 600)
    pixels = np.random.default_rng(9).integers(0, 256, (3, 800, 4800), dtype=np.uint8)
    st = make_state(width=4800, height=800, rgb=True, root={"0": pixels})
    plan = prepare(st, rois=[{"x": 4799, "y": 799, "w": 1, "h": 1}])
    with plan.render_image() as image, Image.fromarray(np.moveaxis(pixels, 0, -1)) as source:
        with source.resize(plan.size, Image.Resampling.BILINEAR) as full_resize:
            actual, expected = np.asarray(image), np.asarray(full_resize)
            # Only the final pixel has the requested annotation overlay.
            np.testing.assert_array_equal(actual[:-1], expected[:-1])
            np.testing.assert_array_equal(actual[-1, :-1], expected[-1, :-1])


def test_large_plate_frame_rejected_before_decode_or_all_channel_cache():
    def forbidden(*args):
        pytest.fail("Oversized plate frames must be rejected before any read")

    plate = SimpleNamespace(T=1, P=1, Z=1, z_home=0, frame_shape=(3, 10_000, 10_000),
                            dtype=np.dtype("uint16"), frame_view=forbidden, root_for=forbidden)
    with pytest.raises(am.AstromapError, match="64 MiB"):
        prepare(make_state(plate=plate), frame={"t": 0, "p": 0, "z": 0})


def test_downloads_scope_retry_eviction_expiry_and_failed_build_cleanup(tmp_path, monkeypatch):
    store = am.AstromapDownloads(tmp_path, ttl=600, limit=1)
    owner, other = object(), object()
    result = store.create(prepare(), owner)
    key = urllib.parse.parse_qs(urllib.parse.urlparse(result["download_url"]).query)["token"][0]
    with pytest.raises(am.AstromapError):
        with store.download(key, other):
            pytest.fail("a different slide must not read the artifact")
    with pytest.raises(BrokenPipeError):
        with store.download(key, owner) as (_, source):
            assert source.read(2) == b"PK"
            raise BrokenPipeError("cancelled download")
    with store.download(key, owner):
        pass  # retry is permitted
    with store.download(key, owner):
        with pytest.raises(am.AstromapConflict):
            store.create(prepare(), owner)  # an in-use artifact cannot be evicted
    replacement = store.create(prepare(), owner)
    with pytest.raises(am.AstromapError):
        with store.download(key, owner):
            pass
    assert replacement["download_url"] != result["download_url"]
    assert len(list(tmp_path.iterdir())) == 1
    with store._lock:
        for item in store._items.values():
            item.expires = 0
        store._prune()
    assert not list(tmp_path.iterdir())

    def failed_write(self, folder):
        (folder / "incomplete.jpg").write_bytes(b"partial")
        raise OSError("disk full")

    monkeypatch.setattr(am.AstromapPlan, "write", failed_write)
    with pytest.raises(OSError, match="disk full"):
        store.create(prepare(), owner)
    assert not list(tmp_path.iterdir())
    store.close()


@contextmanager
def http_server(st):
    server = create_server([], port=0)
    sid = "1234abcd"
    server.registry.slides[sid] = st
    base = f"http://127.0.0.1:{server.server_address[1]}/{server.token}/s/{sid}/"
    with serving(server):
        yield server, base


def test_http_export_download_pair_stale_generation_and_lifecycle_lease(monkeypatch):
    st = make_state()
    original_write = am.AstromapPlan.write
    writes = []

    def verify_lease(self, folder):
        assert st.busy.active == 1
        writes.append(folder)
        return original_write(self, folder)

    monkeypatch.setattr(am.AstromapPlan, "write", verify_lease)
    with http_server(st) as (server, base):
        req = urllib.request.Request(base + "api/astromap", json.dumps(payload()).encode(),
                                     {"Content-Type": "application/json"})
        with urllib.request.urlopen(req) as response:
            result = json.load(response)
        assert st.busy.active == 0
        assert (result["width"], result["height"], result["count"]) == (80, 60, 1)
        with urllib.request.urlopen(urllib.parse.urljoin(base, result["download_url"])) as response:
            assert response.headers["Content-Type"] == "application/zip"
            assert "attachment" in response.headers["Content-Disposition"]
            with zipfile.ZipFile(io.BytesIO(response.read())) as bundle:
                assert bundle.namelist() == ["example.jpg", "example.txt"]
        req = urllib.request.Request(base + "api/astromap", json.dumps(payload(generation="stale")).encode(),
                                     {"Content-Type": "application/json"})
        with pytest.raises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(req)
        assert error.value.code == 409
        assert len(writes) == 1
    assert all(not folder.exists() for folder in writes)


def test_render_image_clamps_boundary_tile_resize_box_for_float_overshoot(monkeypatch):
    # Both lw=23 -> ow=21 and real-world lw=8002 -> ow=8000 strictly exceed lw
    # in IEEE-754 float64 (ow * (lw / ow) > lw), crashing unclamped Pillow resize.
    assert 21 * (23 / 21) > 23.0
    assert 8000 * (8002 / 8000) > 8002.0
    monkeypatch.setattr(am, "MAX_EDGE", 21)
    st_fp = make_state(width=23, height=23, rgb=True)
    plan_fp = prepare(st_fp, rois=[{"x": 0, "y": 0, "w": 23, "h": 23}])
    assert plan_fp.size == (21, 21)
    with plan_fp.render_image() as img_fp:
        assert img_fp.size == (21, 21)

    monkeypatch.setattr(am, "MAX_EDGE", 8000)

    class Strip:
        dtype = np.dtype("uint8")

        def __init__(self, w, h):
            self.shape = (3, h, w)

        def __getitem__(self, key):
            _, ys, xs = key
            return np.full((ys.stop - ys.start, xs.stop - xs.start), 120, self.dtype)

    st_8002 = make_state(
        width=8002,
        height=64,
        rgb=True,
        levels=[{"path": "0", "width": 8002, "height": 64}],
        root={"0": Strip(8002, 64)},
    )
    plan_8002 = prepare(st_8002, rois=[{"x": 7990, "y": 0, "w": 12, "h": 64}])
    assert plan_8002.size == (8000, 63)
    with plan_8002.render_image() as img_8002:
        assert img_8002.size == (8000, 63)


def test_http_astromap_accepts_over_1mb_utf8_payload():
    st = make_state()
    # 500 ROIs with 3-byte UTF-8 notes -> > 1.5 MB JSON body (exceeds legacy 1 MB cap).
    note = "조직" * 600  # 1,200 chars, 3,600 UTF-8 bytes
    rois = [{"x": 5, "y": 6, "w": 12, "h": 9, "note": note} for _ in range(500)]
    body = json.dumps(payload(rois=rois), ensure_ascii=False).encode("utf-8")
    assert 1_500_000 < len(body) < roi_list.MAX_BYTES
    with http_server(st) as (_server, base):
        req = urllib.request.Request(
            base + "api/astromap",
            body,
            {"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req) as response:
            result = json.load(response)
        assert result["count"] == 500
        with urllib.request.urlopen(urllib.parse.urljoin(base, result["download_url"])) as response:
            with zipfile.ZipFile(io.BytesIO(response.read())) as bundle:
                lines = bundle.read("example.txt").decode("utf-8").splitlines()
                assert len(lines) == 501
                assert lines[1].endswith(f"\t{note}")


def test_http_astromap_1500_korean_notes_over_16mib_roundtrips_through_translucent_importer(
    tmp_path: Path,
):
    st = make_state()
    # 1,500 ROIs with 4,096-char Korean notes (~12,288 UTF-8 bytes each) -> ~17.6 MiB TXT,
    # exceeding the old 16 MiB cap while fitting inside the aligned 32 MiB export/import limit.
    note = "조직" * 2048
    assert len(note) == 4096
    rois = [{"x": 5, "y": 6, "w": 12, "h": 9, "note": note} for _ in range(1500)]
    body = json.dumps(payload(rois=rois), ensure_ascii=False).encode("utf-8")
    assert 16 * 1024 * 1024 < len(body) < roi_list.MAX_BYTES

    with http_server(st) as (_server, base):
        req = urllib.request.Request(
            base + "api/astromap",
            body,
            {"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req) as response:
            result = json.load(response)
        assert result["count"] == 1500
        with urllib.request.urlopen(urllib.parse.urljoin(base, result["download_url"])) as response:
            zip_bytes = response.read()

    txt_path = tmp_path / "example.txt"
    jpg_path = tmp_path / "example.jpg"
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as bundle:
        txt_path.write_bytes(bundle.read("example.txt"))
        jpg_path.write_bytes(bundle.read("example.jpg"))

    assert 16 * 1024 * 1024 < txt_path.stat().st_size < roi_list.MAX_BYTES

    # Translucent viewer backend reader accepts the >16 MiB exported TXT + JPG pair cleanly.
    loaded = roi_list.load_roi_file(txt_path, width=80, height=60, image_path=jpg_path)
    assert loaded["ok"] is True
    assert loaded["coordinateSize"] == {"width": 80, "height": 60}
    lines = loaded["text"].splitlines()
    assert len(lines) == 1501
    assert lines[1].endswith(f"\t{note}")
    assert lines[-1].endswith(f"\t{note}")

    node = shutil.which("node")
    if node is not None:
        importer_js = Path(__file__).resolve().parents[1] / "nd2wsi/static/astromap-import-v1.js"
        script = (
            "const fs = require('node:fs');"
            "const imp = require(process.argv[1]);"
            "const text = fs.readFileSync(process.argv[2], 'utf8');"
            "const size = { width: 80, height: 60 };"
            "const review = imp.review(text, size);"
            "const mapped = imp.mapToSource(review.rows, size, size);"
            "process.stdout.write(JSON.stringify({"
            "  count: review.count,"
            "  skipped: review.skippedCount,"
            "  mapped: mapped.length,"
            "  firstLen: mapped[0].text.length,"
            "  lastLen: mapped[mapped.length - 1].text.length,"
            "  firstMatch: mapped[0].text === '조직'.repeat(2048),"
            "  lastMatch: mapped[mapped.length - 1].text === '조직'.repeat(2048),"
            "}));"
        )
        proc = subprocess.run(
            [node, "-e", script, str(importer_js), str(txt_path)],
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
        parsed = json.loads(proc.stdout)
        assert parsed == {
            "count": 1500,
            "skipped": 0,
            "mapped": 1500,
            "firstLen": 4096,
            "lastLen": 4096,
            "firstMatch": True,
            "lastMatch": True,
        }


def test_measurements_csv_download_uses_original_pixels_and_all_channels():
    import csv

    class Corrected(dict):
        pass

    original = np.arange(3 * 24, dtype=np.float32).reshape(3, 4, 6)
    original[0, 0, 0] = np.nan
    root = Corrected({"0": np.zeros_like(original)})
    root.raw_level0 = original
    st = make_state(width=6, height=4, root=root)
    st.attrs["nd2wsi"]["source"] = r"C:\private-study\example.nd2"
    st.attrs["nd2wsi"].update(pixel_size_um=[0.5, 0.3], dtype="float32")
    st.attrs["nd2wsi"]["levels"][0]["downsample"] = 1
    st.manifest["h_correction"] = {"applied": True}
    data = payload(measurements=True, channels=[], rois=[
        {"number": 3, "x": 0, "y": 0, "w": 2, "h": 2, "note": "sample, 1"},
    ])
    with http_server(st) as (_, base):
        req = urllib.request.Request(base + "api/astromap", json.dumps(data).encode(),
                                     {"Content-Type": "application/json"})
        with urllib.request.urlopen(req) as response:
            result = json.load(response)
        with urllib.request.urlopen(urllib.parse.urljoin(base, result["download_url"])) as response:
            assert response.headers.get_content_type() == "text/csv"
            rows = list(csv.DictReader(io.StringIO(response.read().decode("utf-8-sig"))))
    assert len(rows) == 3
    assert all(row["source"] == "example.nd2" for row in rows)
    assert [row["channel"] for row in rows] == ["R", "G", "B"]
    for channel, row in enumerate(rows):
        assert row["note"] == "sample, 1" and row["roi"] == "3"
        assert row["pixel_support"] == "full_rectangle_including_fill"
        assert row["area_px"] == "4" and float(row["area_um2"]) == pytest.approx(0.6)
        assert int(row["finite_pixels"]) == (3 if channel == 0 else 4)
        assert float(row["mean_native"]) == pytest.approx(np.nanmean(original[channel, :2, :2]))


def test_measurements_require_full_resolution_and_use_canonical_plate_scene(tmp_path):
    import csv

    values = np.ones((3, 60, 80), dtype=np.uint8)
    calls = []
    plate = SimpleNamespace(T=2, P=1, Z=4, z_home=0, frame_shape=values.shape,
                            dtype=values.dtype, frame_view=lambda *args: calls.append(args) or values)
    st = make_state(plate=plate)
    st.attrs["nd2wsi"]["selection"] = {"p": 4}
    plan = prepare(st, measurements=True, frame={"t": 1, "p": 0, "z": 2})
    assert calls == [(1, 0, 2)]
    with plan.write(tmp_path).open(encoding="utf-8-sig", newline="") as saved:
        row = next(csv.DictReader(saved))
    assert [row[key] for key in ("t", "p", "z", "area_um2")] == ["1", "4", "2", ""]
    st.attrs["nd2wsi"]["kind"] = "overview-degraded"
    with pytest.raises(am.AstromapError, match="original acquisition"):
        prepare(st, measurements=True)


@pytest.mark.parametrize(("dtype", "samples", "mean"), [
    ("uint64", [2**64 - 1, 2**64 - 2], "18446744073709551614.5"),
    ("int64", [-2**63, -2**63 + 1], "-9223372036854775807.5"),
    ("float64", [1.7e308, 1.7e308], "1.7e308"),
    ("float64", [1e16, 1.0, -1e16], str(1 / 3)),
    ("float64", [np.nan, np.inf], ""),
])
def test_csv_means_at_dtype_limits(tmp_path, dtype, samples, mean):
    import csv
    from decimal import Decimal

    a = np.array(samples, dtype=dtype).reshape(1, 1, -1)
    st = make_state(width=len(samples), height=1, root={"0": a})
    st.attrs["omero"]["channels"] = st.attrs["omero"]["channels"][:1]
    plan = prepare(st, measurements=True, rois=[{"x": 0, "y": 0, "w": len(samples), "h": 1}])
    with plan.write(tmp_path).open(encoding="utf-8-sig") as saved:
        value = next(csv.DictReader(saved))["mean_native"]
    if mean:
        assert Decimal(value) == Decimal(mean)
    else:
        assert value == ""
