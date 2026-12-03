"""Quantitative OME-TIFF regression checks. Run from an nd2wsi-viewer checkout:

    python -m pytest -q /path/to/nd2wsi_audit_ome.py

Each check creates its own small, valid image in pytest's temporary directory.
"""

from contextlib import contextmanager
from xml.etree import ElementTree as ET

import numpy as np
import tifffile

from nd2wsi import ometiff, render


@contextmanager
def open_slide(path, **kwargs):
    root, attrs = ometiff.open_direct(path, **kwargs)
    try:
        yield root, attrs
    finally:
        root.close(delay=0)


def test_adjacent_uint32_intensities_survive_native_roi(tmp_path):
    source, output = tmp_path / "counts.ome.tif", tmp_path / "roi.ome.tif"
    values = np.full((32, 32), 16_777_217, dtype=np.uint32)
    values[0, 1] = 16_777_216
    tifffile.imwrite(source, values, ome=True, metadata={"axes": "YX"})
    with open_slide(source) as (root, attrs):
        viewed = np.asarray(root["0"][0, 0:1, 0:2]).ravel()
        render.export_roi_tiff(root, attrs, output, 0, 0, 0, 32, 32, [0])

    exported = tifffile.imread(output)
    result = viewed.tolist(), exported[0, :2].tolist(), str(exported.dtype)
    expected_pair = values[0, :2].tolist()
    assert result == (expected_pair, expected_pair, "uint32")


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


def test_scene_labels_and_calibration_match_the_selected_pixels(tmp_path):
    path = tmp_path / "scenes.ome.tif"
    source = [
        ("Overview", 4.0),
        ("Specimen A", 0.5),
        ("Specimen B", 0.25),
    ]
    with tifffile.TiffWriter(path, ome=True) as writer:
        for index, (name, pixel_size) in enumerate(source):
            values = np.full((32 + index, 40 + index), index + 1, dtype=np.uint16)
            writer.write(
                values, photometric="minisblack",
                metadata={
                    "axes": "YX", "Name": name, "PhysicalSizeX": pixel_size,
                    "PhysicalSizeY": pixel_size, "Channel": {"Name": [name + " channel"]},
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
    # The viewer may expose or hide the overview. Both specimen scenes must
    # carry the identity and calibration of their own pixels.
    expected = {
        marker: (name, name + " channel", (size, size))
        for marker, (name, size) in enumerate(source, start=1)
        if marker in observed or marker in (2, 3)
    }
    assert observed == expected
