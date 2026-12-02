"""Validate independent X/Y spacings from original OME pixels to exported ROI and measurements."""

import csv
from pathlib import Path
from types import SimpleNamespace
from xml.etree import ElementTree as ET

import numpy as np
import pytest
import tifffile
from node_host import run_node

from nd2wsi import ometiff, render
from nd2wsi.astromap_export import prepare_astromap


def test_inspector_labels_partial_calibration_by_axis():
    inspector = Path(__file__).resolve().parents[1] / "nd2wsi" / "static" / "slide-inspector-v1.js"
    run_node("""
      const assert = require("node:assert/strict");
      const {calibrationLabel} = require(process.argv[1]);
      for (const [data, expected] of [
        [{calibration:{axes_um:{x:2.5},source:"ome-xml"}}, "X 2.5 µm/px · ome-xml"],
        [{calibration:{axes_um:{y:0.5},source:"ome-xml"}}, "Y 0.5 µm/px · ome-xml"],
        [{pixelSizeUm:[0.75,0.25]}, "0.25 × 0.75 µm/px"],
        [{pixelSizeUm:null}, "Unknown"],
        [{pixelSizeUm:[null,null]}, "Unknown"],
        [null, "Unknown"],
      ]) assert.equal(calibrationLabel(data), expected);
    """, inspector, check=True)


@pytest.mark.parametrize("stack", [False, True])
@pytest.mark.parametrize("ome_sizes,resolution,expected", [
    ({"PhysicalSizeX": 250, "PhysicalSizeXUnit": "nm"}, None, {"X": 0.25}),
    ({"PhysicalSizeY": 0.75}, None, {"Y": 0.75}),
    ({"PhysicalSizeX": 250, "PhysicalSizeXUnit": "nm", "PhysicalSizeY": 0.75},
     None, {"X": 0.25, "Y": 0.75}),
    ({"PhysicalSizeX": 250, "PhysicalSizeXUnit": "nm"}, (10000, 20000), {"X": 0.25, "Y": 0.5}),
    ({"PhysicalSizeY": 0.75}, (10000, 20000), {"X": 1.0, "Y": 0.75}),
])
def test_independent_axis_calibration(tmp_path, stack, ome_sizes, resolution, expected):
    path = tmp_path / "axes.ome.tif"
    shape = (2, 32, 32) if stack else (32, 32)
    tifffile.imwrite(path, np.full(shape, 42, dtype=np.uint16), ome=True, photometric="minisblack",
                     metadata={"axes": "ZYX" if stack else "YX", **ome_sizes},
                     **({"resolution": resolution, "resolutionunit": "CENTIMETER"} if resolution else {}))
    if stack:
        plate = ometiff.OmeTiffStackSource(path, tile=16)
        attrs = plate.attrs
        root = {"0": plate.frame_view(0, 0, 1)}
    else:
        plate = None
        root, attrs = ometiff.open_direct(path, tile=16)
    try:
        state = SimpleNamespace(attrs=attrs, root=root, plate=plate, manifest={}, generation="fixture")
        payload = {"generation": "fixture", "measurements": True,
                   "rois": [{"x": 1, "y": 2, "w": 2, "h": 2}]}
        if stack:
            payload["frame"] = {"t": 0, "p": 0, "z": 1}
        plan = prepare_astromap(state, payload, resolve_frame=lambda *_a, **_kw: (0, 0, 1))
        with plan.write(tmp_path).open(encoding="utf-8-sig") as stream:
            [row] = csv.DictReader(stream)
        assert int(row["area_px"]) == int(row["finite_pixels"]) == 4
        assert float(row["mean_native"]) == 42
        meta = attrs["nd2wsi"]
        if len(expected) == 2:
            assert meta["pixel_size_um"] == [expected["Y"], expected["X"]]
            assert float(row["area_um2"]) == 4 * expected["X"] * expected["Y"]
        else:
            assert meta["pixel_size_um"] is None
            assert meta["calibration"]["axes_um"] == {axis.lower(): v for axis, v in expected.items()}
            assert row["area_um2"] == ""

        level = 0 if stack else 1
        multiscale = attrs["multiscales"][0]
        scale = multiscale["datasets"][level]["coordinateTransformations"][0]["scale"]
        for index, axis in enumerate("YX", 1):
            assert multiscale["axes"][index].get("unit") == ("micrometer" if axis in expected else None)
            assert scale[index] == expected.get(axis, 1.0) * 2**level
        out = tmp_path / "roi.ome.tif"
        render.export_roi_tiff(root, attrs, out, level, 0, 0, 8, 8, [0])
        with tifffile.TiffFile(out) as tf:
            physical = ET.fromstring(tf.ome_metadata).find(".//{*}Pixels").attrib
            for axis in "XY":
                if axis in expected:
                    assert float(physical["PhysicalSize" + axis]) == expected[axis] * 2**level
                    assert physical["PhysicalSize" + axis + "Unit"] == "µm"
                else:
                    assert "PhysicalSize" + axis not in physical
                    assert "PhysicalSize" + axis + "Unit" not in physical
            assert int(tf.pages[0].tags["ResolutionUnit"].value) == (3 if len(expected) == 2 else 1)
    finally:
        if plate is None:
            root.close(delay=0)
        else:
            plate.close()
