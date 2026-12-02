"""Compare TIFF source values and metadata to the opened slide and its ROI export."""

from contextlib import contextmanager
from types import SimpleNamespace
from xml.etree import ElementTree as ET

import numpy as np
import pytest
import tifffile

from nd2wsi import ometiff, render
from nd2wsi.region_export import ExportRequestError, prepare_export


@contextmanager
def open_slide(path, **kwargs):
    root, attrs = ometiff.open_direct(path, **kwargs)
    try:
        yield root, attrs
    finally:
        root.close(delay=0)


@pytest.mark.parametrize("dtype,low", [
    (np.uint32, 16_777_216), (np.int32, -16_777_217), (np.int16, -1000), (np.int8, -20),
])
@pytest.mark.parametrize("storage", ["tiled", "strip", "lazy-strip"])
@pytest.mark.parametrize("byteorder", ["<", ">"])
def test_adjacent_integer_intensities_survive_native_roi(tmp_path, dtype, low, storage, byteorder):
    source, output = tmp_path / "counts.ome.tif", tmp_path / "roi.ome.tif"
    values = np.full((32, 32), low + 1, dtype=dtype)
    values[0, 1] = low
    tifffile.imwrite(source, values, ome=True, byteorder=byteorder, metadata={"axes": "YX"},
                     tile=(16, 16) if storage == "tiled" else None)
    with open_slide(source, eager_max_bytes=1 if storage == "lazy-strip" else None) as (root, attrs):
        viewed = root["0"][:, :, :]
        np.testing.assert_array_equal(viewed[0], values, strict=True)
        display = render.composite(viewed, [0], [(low, low + 1)], [(255, 255, 255)], False)
        np.testing.assert_array_equal(display[0, :2, 0], [255, 0])
        render.export_roi_tiff(root, attrs, output, 0, 0, 0, 32, 32, [0])

    np.testing.assert_array_equal(tifffile.imread(output), values, strict=True)


def test_native_tiff_export_refuses_inconsistent_tile_dtype(tmp_path):
    source = tmp_path / "source.ome.tif"
    tifffile.imwrite(source, np.full((16, 16), 70000, dtype=np.uint32))
    with open_slide(source) as (root, attrs):
        attrs["nd2wsi"]["dtype"] = "uint16"
        with pytest.raises(ValueError, match="ROI tile dtype uint32 differs"):
            render.export_roi_tiff(root, attrs, tmp_path / "roi.tif", 0, 0, 0, 16, 16, [0])


def test_omitted_y_unit_defaults_to_micrometres_on_view_and_export(tmp_path):
    source, output = tmp_path / "axes.ome.tif", tmp_path / "roi.ome.tif"
    # OME 2016-06 defines an independent default of µm for PhysicalSizeYUnit.
    tifffile.imwrite(
        source, np.zeros((32, 32), dtype=np.uint16), ome=True,
        metadata={
            "axes": "YX", "PhysicalSizeX": 250, "PhysicalSizeXUnit": "nm",
            "PhysicalSizeY": 0.5,
        },
    )
    with tifffile.TiffFile(source) as tf:
        source_meta = ET.fromstring(tf.ome_metadata).find(".//{*}Pixels").attrib
        assert "PhysicalSizeYUnit" not in source_meta
    with open_slide(source) as (root, attrs):
        viewer_yx = tuple(attrs["nd2wsi"]["pixel_size_um"])
        render.export_roi_tiff(root, attrs, output, 0, 0, 0, 32, 32, [0])
    with tifffile.TiffFile(output) as tf:
        exported = ET.fromstring(tf.ome_metadata).find(".//{*}Pixels").attrib
    exported_yx = tuple(float(exported["PhysicalSize" + axis]) for axis in "YX")
    assert (viewer_yx, exported_yx) == ((0.5, 0.25), (0.5, 0.25))
    assert all(exported.get("PhysicalSize" + axis + "Unit", "µm") == "µm" for axis in "YX")


@pytest.mark.parametrize("overview_slot", [0, 1, 2])
def test_scene_labels_and_calibration_match_the_selected_pixels(tmp_path, overview_slot):
    path = tmp_path / "scenes.ome.tif"
    source = [
        ("Specimen A", 0.5),
        ("Specimen B", 0.25),
    ]
    source.insert(overview_slot, ("Overview", 4.0))
    with tifffile.TiffWriter(path, ome=True) as writer:
        for index, (name, pixel_size) in enumerate(source):
            values = np.full((32 + index, 40 + index), index + 1, dtype=np.uint16)
            writer.write(
                values, photometric="minisblack",
                metadata={
                    "axes": "YX", "Name": name, "PhysicalSizeX": pixel_size,
                    "PhysicalSizeY": 2 * pixel_size, "Channel": {"Name": [name + " channel"]},
                },
            )
    observed = {}
    for scene in ometiff.inspect_ometiff_series(path):
        with open_slide(path, series=scene["index"]) as (root, attrs):
            marker = int(root["0"][0, 0:1, 0:1].item())
            observed[marker] = (
                scene["name"], attrs["omero"]["channels"][0]["label"],
                tuple(attrs["nd2wsi"]["pixel_size_um"]),
            )
    # Auxiliary images stay out of the picker. Both specimen scenes carry
    # the identity and calibration of their own pixels.
    expected = {
        marker: (name, name + " channel", (2 * size, size))
        for marker, (name, size) in enumerate(source, start=1)
        if name != "Overview"
    }
    assert observed == expected


@pytest.mark.parametrize("planar", ["contig", "separate"])
@pytest.mark.parametrize("photometric,extras,rgb", [
    ("minisblack", (0, 0, 0), False),
    ("rgb", (0,), False),
    ("rgb", (1,), True),
    ("rgb", (2,), True),
])
def test_four_samples_retain_acquisition_channels(tmp_path, planar, photometric, extras, rgb):
    source, output = tmp_path / "bands.tif", tmp_path / "bands-roi.ome.tif"
    cyx = np.zeros((4, 32, 32), np.uint16)
    cyx[:, 3, 5] = [170, 400, 1024, 27_000]
    data = np.moveaxis(cyx, 0, -1) if planar == "contig" else cyx
    tifffile.imwrite(source, data, photometric=photometric, planarconfig=planar,
                     extrasamples=extras, tile=(16, 16), metadata=None)
    count = 3 if rgb else 4
    with open_slide(source) as (root, attrs):
        assert attrs["nd2wsi"]["rgb"] is rgb
        np.testing.assert_array_equal(root["0"][:, :, :], cyx[:count], strict=True)
        render.export_roi_tiff(root, attrs, output, 0, 0, 0, 32, 32, list(range(count)))
    expected = np.moveaxis(cyx[:3], 0, -1) if rgb else cyx
    np.testing.assert_array_equal(tifffile.imread(output), expected, strict=True)


@pytest.mark.parametrize("dtype", [np.int64, np.uint64])
def test_64_bit_integer_samples_stay_native_and_ome_export_reports_unsupported(tmp_path, dtype):
    source, output = tmp_path / "counts.tif", tmp_path / "roi.ome.tif"
    values = np.full((32, 32), 2**53 + 1, dtype=dtype)
    tifffile.imwrite(source, values)
    with open_slide(source) as (root, attrs):
        np.testing.assert_array_equal(root["0"][0, :, :], values, strict=True)
        expected = "OME-TIFF has no native pixel type for " + values.dtype.name
        with pytest.raises(ExportRequestError, match=expected):
            prepare_export(SimpleNamespace(attrs=attrs), {"format": ["tiff"]},
                           resolve_frame=lambda *a, **k: None)
        with pytest.raises(ValueError, match=expected):
            render.export_roi_tiff(root, attrs, output, 0, 0, 0, 32, 32, [0])
        assert not output.exists()


@pytest.mark.parametrize("tile", [None, (16, 16)])
def test_bilevel_mask_preserves_numeric_zero_and_one(tmp_path, tile):
    source, output = tmp_path / "mask.tif", tmp_path / "roi.ome.tif"
    values = np.indices((32, 32)).sum(axis=0) % 2 == 0
    tifffile.imwrite(source, values, tile=tile)
    with open_slide(source) as (root, attrs):
        np.testing.assert_array_equal(root["0"][0, :, :], values.astype("uint8"), strict=True)
        render.export_roi_tiff(root, attrs, output, 0, 0, 0, 32, 32, [0])
    with tifffile.TiffFile(source) as original, tifffile.TiffFile(output) as exported:
        src_page, roi_page = original.pages[0], exported.pages[0]
        assert roi_page.bitspersample == src_page.bitspersample == 1
        assert roi_page.photometric == src_page.photometric
        np.testing.assert_array_equal(roi_page.asarray(), values, strict=True)
