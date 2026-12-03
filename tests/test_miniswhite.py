"""Native TIFF samples, rendered pixels and exported TIFF presentation must agree."""

import csv
import io
from xml.etree import ElementTree as ET

import numpy as np
import pytest
import tifffile
from PIL import Image

from nd2wsi import ometiff, render
from nd2wsi.astromap_export import prepare_astromap
from nd2wsi.server_registry import ViewerState


def pixels(source):
    with Image.open(io.BytesIO(source) if isinstance(source, bytes) else source) as im:
        return np.array(im.convert("RGB"))


@pytest.mark.parametrize("storage", ["tiled", "strip", "lazy-strip"])
@pytest.mark.parametrize("binary", [False, True])
def test_miniswhite_display_roi_and_csv(tmp_path, storage, binary):
    src, roi = tmp_path / "gray.tif", tmp_path / "roi.ome.tif"
    codes = np.zeros((32, 32), dtype=bool if binary else np.uint8)
    codes[:, 12:] = True if binary else 255
    if not binary:
        codes[:, 8:12] = 127
    tifffile.imwrite(src, codes, photometric="miniswhite", compression="deflate",
                     tile=(16, 16) if storage == "tiled" else None)
    expected = pixels(src)
    root, attrs = ometiff.open_direct(src, eager_max_bytes=1 if storage == "lazy-strip" else None)
    try:
        np.testing.assert_array_equal(root["0"][0, :, :], codes.astype("uint8"), strict=True)
        tile = render.render_tile(root, attrs, 0, 0, 0, [0], "png")
        region = render.export_roi_rendered(root, attrs, 0, 0, 0, 32, 32, [0], "png")
        np.testing.assert_array_equal(pixels(tile), expected)
        np.testing.assert_array_equal(pixels(region), expected)
        assert not pixels(render.render_tile(root, attrs, 0, 0, 0, [], "png")).any()
        if not binary:
            lookup = render.render_tile(root, attrs, 0, 0, 0, [0], "png", "0:254:2", "ff0000")
            np.testing.assert_array_equal(pixels(lookup)[0, 9], [180, 0, 0])
        state = ViewerState(root, attrs, generation="current")
        plan = prepare_astromap(state, {"generation": "current", "measurements": True,
                                "rois": [{"x": 0, "y": 0, "w": 4, "h": 4}]},
                                resolve_frame=lambda *args, **kwargs: None)
        with plan.write(tmp_path).open(encoding="utf-8-sig") as saved:
            row = next(csv.DictReader(saved))
        assert float(row["mean_native"]) == 0 and int(row["finite_pixels"]) == 16
        render.export_roi_tiff(root, attrs, roi, 0, 3, 2, 25, 24, [0])
    finally:
        root.close(delay=0)
    with tifffile.TiffFile(roi) as exported:
        page = exported.pages[0]
        assert page.photometric == tifffile.PHOTOMETRIC.MINISWHITE
        assert page.bitspersample == (1 if binary else 8)
        info = ET.fromstring(exported.ome_metadata).find(".//{*}Pixels")
        assert info.get("Type") == ("bit" if binary else "uint8")
        np.testing.assert_array_equal(page.asarray(), codes[2:26, 3:28], strict=True)
    np.testing.assert_array_equal(pixels(roi), expected[2:26, 3:28])


def test_miniswhite_stack_keeps_native_samples(tmp_path):
    src = tmp_path / "stack.ome.tif"
    data = np.zeros((2, 32, 32), dtype=np.uint8)
    data[1, :, 16:] = 255
    tifffile.imwrite(src, data, ome=True, metadata={"axes": "ZYX"},
                     compression="deflate", photometric="miniswhite")
    stack = ometiff.OmeTiffStackSource(src)
    try:
        np.testing.assert_array_equal(stack.frame(0, 0, 1)[0], data[1], strict=True)
        shown = pixels(stack.render_frame(0, 0, 1, 2, [0], "png"))
        np.testing.assert_array_equal(shown[..., 0], 255 - data[1, ::2, ::2])
    finally:
        stack.close()


def test_fluorescent_channels_keep_additive_display_and_data(tmp_path):
    src, roi = tmp_path / "channels.ome.tif", tmp_path / "roi.ome.tif"
    data = np.zeros((2, 32, 32), dtype=np.uint8)
    data[0, :, 16:] = 255
    data[1, :, :16] = 255
    tifffile.imwrite(src, data, ome=True, metadata={"axes": "CYX"},
                     compression="deflate", photometric="minisblack")
    root, attrs = ometiff.open_direct(src)
    try:
        shown = pixels(render.render_tile(root, attrs, 0, 0, 0, [0, 1], "png",
                                         "0:255,0:255", "ff0000,00ff00"))
        np.testing.assert_array_equal(shown[0, [0, 31]], [[0, 255, 0], [255, 0, 0]])
        render.export_roi_tiff(root, attrs, roi, 0, 0, 0, 32, 32, [1, 0])
    finally:
        root.close(delay=0)
    with tifffile.TiffFile(roi) as exported:
        assert all(p.photometric == tifffile.PHOTOMETRIC.MINISBLACK for p in exported.pages)
        np.testing.assert_array_equal(exported.asarray(), data[::-1], strict=True)


@pytest.mark.parametrize("bits", [4, 12])
def test_packed_miniswhite_roi_keeps_code_range(tmp_path, bits):
    pytest.importorskip("imagecodecs")
    src, roi = tmp_path / "packed.tif", tmp_path / "roi.ome.tif"
    dtype = np.uint8 if bits == 4 else np.uint16
    maximum = (1 << bits) - 1
    ramp = np.arange(16, dtype=dtype) * (maximum // 15)
    codes = np.tile(ramp, (16, 1))
    bitstream = "".join(f"{int(v):0{bits}b}" for v in codes.ravel())
    packed = int(bitstream, 2).to_bytes(len(bitstream) // 8, "big")
    tifffile.imwrite(src, iter([packed]), shape=codes.shape, dtype=dtype,
                     photometric="miniswhite", bitspersample=bits, tile=(16, 16), metadata=None)
    root, attrs = ometiff.open_direct(src)
    try:
        shown = pixels(render.render_tile(root, attrs, 0, 0, 0, [0], "png"))[..., 0]
        np.testing.assert_array_equal(shown[0], np.arange(255, -1, -17, dtype="i4"))
        render.export_roi_tiff(root, attrs, roi, 0, 1, 1, 13, 13, [0])
    finally:
        root.close(delay=0)
    with tifffile.TiffFile(roi) as exported:
        assert exported.pages[0].bitspersample == bits
        assert exported.pages[0].photometric == tifffile.PHOTOMETRIC.MINISWHITE
        np.testing.assert_array_equal(exported.asarray(), codes[1:14, 1:14], strict=True)
