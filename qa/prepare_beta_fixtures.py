"""Generate and check the two disposable beta microscopy fixtures.

Usage: python qa/prepare_beta_fixtures.py OUT

Both files contain 512 x 384 unsigned 16-bit scenes with Green reference and
Red reference channels. The bright rectangle encloses a uniform interior at
144 <= x < 368 and 112 <= y < 272. Draw anywhere inside for the same raw
channel means. The sample 64 x 64 ROI starts at pixel (224, 160).
"""

import argparse
import csv
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree import ElementTree

import numpy as np
import tifffile

from nd2wsi import ometiff
from nd2wsi.astromap_export import prepare_astromap
from nd2wsi.server import ViewerState, _frame_args

CHANNELS = ("Green reference", "Red reference")
FULL = (("Specimen A", 0.5, 0.5, (1000, 2000)),
        ("Specimen B", 0.25, 0.25, (3000, 6000)))
X_ONLY = (("Specimen X only", 0.75, None, (700, 1400)),)
ROI = {"number": 1, "x": 224, "y": 160, "w": 64, "h": 64}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def write_slide(path, scenes):
    if path.exists():
        return  # A rerun validates the existing specimen.
    with TemporaryDirectory(dir=path.parent) as scratch:
        pending = Path(scratch) / path.name
        with tifffile.TiffWriter(pending, ome=True) as writer:
            for index, (name, x_um, y_um, means) in enumerate(scenes):
                image = np.full((2, 384, 512), 80, dtype=np.uint16)
                levels = np.array(means, dtype=np.uint16)[:, None, None]
                image[:, 108:276, 140:372] = 2 * levels
                image[:, 112:272, 144:368] = levels
                y, x = np.ogrid[:384, :512]
                for cy, cx, radius, channel in (
                    (58, 68, 25, 0), (58, 446, 17, 1),
                    (324, 72, 21, 1), (320, 446, 28, 0),
                ):
                    distance = (y - cy)**2 + (x - cx)**2
                    ring = (distance <= radius**2) & (distance >= (radius - 3)**2)
                    image[channel, ring] = 3 * means[channel]
                image[0, 300:360, 244:250] = 3 * means[0]
                if index == 1:
                    image[1, 326:332, 219:276] = 3 * means[1]

                metadata = {"axes": "CYX", "Name": name,
                            "PhysicalSizeX": x_um, "PhysicalSizeXUnit": "µm",
                            "Channel": {"Name": list(CHANNELS), "Color": [16711935, -16776961]}}
                if y_um is not None:
                    metadata.update(PhysicalSizeY=y_um, PhysicalSizeYUnit="µm")
                writer.write(image, photometric="minisblack", tile=(64, 64),
                             compression="deflate", metadata=metadata)
        pending.rename(path)


def check_slide(path, scenes):
    with tifffile.TiffFile(path) as tiff:
        pixels = ElementTree.fromstring(tiff.ome_metadata).findall(".//{*}Pixels")
    labels = [scene["name"] for scene in ometiff.inspect_ometiff_series(path)]
    require(labels == [scene[0] for scene in scenes], f"{path.name}: scene names {labels}")
    for p, (name, x_um, y_um, means) in enumerate(scenes):
        xml = pixels[p].attrib
        require(float(xml["PhysicalSizeX"]) == x_um, f"{name}: XML X calibration")
        require(("PhysicalSizeY" in xml) == (y_um is not None), f"{name}: XML Y presence")
        if y_um is not None:
            require(float(xml["PhysicalSizeY"]) == y_um, f"{name}: XML Y calibration")
        root, attrs = ometiff.open_direct(path, series=p)
        try:
            image = root["0"]
            require(image.shape == (2, 384, 512) and image.dtype == np.dtype("uint16"),
                    f"{name}: image layout {image.shape}, {image.dtype}")
            for channel, value in enumerate(means):
                require(np.all(image[channel, 112:272, 144:368] == value),
                        f"{name}: central native intensity for {CHANNELS[channel]}")
            if y_um is not None:
                require(tuple(attrs["nd2wsi"]["pixel_size_um"]) == (y_um, x_um),
                        f"{name}: reader calibration")
            state = ViewerState(root, attrs, generation="fixture-verification")
            plan = prepare_astromap(state, {
                "generation": state.generation, "measurements": True, "rois": [ROI],
            }, resolve_frame=_frame_args)
            with TemporaryDirectory(dir=path.parent) as tmp:
                with plan.write(Path(tmp)).open(encoding="utf-8-sig", newline="") as stream:
                    rows = list(csv.DictReader(stream))
            require([row["channel"] for row in rows] == list(CHANNELS), f"{name}: CSV channels")
            for row, mean in zip(rows, means, strict=True):
                require((int(row["p"]), int(row["x"]), int(row["y"]), int(row["width_px"]),
                         int(row["height_px"]), int(row["area_px"]), int(row["finite_pixels"]),
                         float(row["mean_native"])) == (p, 224, 160, 64, 64, 4096, 4096, mean),
                        f"{name}: unexpected CSV row {row}")
                area = row["area_um2"]
                if y_um is None:
                    require(area == "", f"{name}: X alone cannot establish area; got {area} µm²")
                else:
                    require(float(area) == 4096 * x_um * y_um, f"{name}: CSV area {area}")
            print(f"{path.name} | {name} | native means {means} | "
                  f"4096 px | area_um2={rows[0]['area_um2']!r}", flush=True)
        finally:
            root.close(delay=0)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path, help="disposable fixture directory")
    out = parser.parse_args().out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    for filename, spec in (("two-scenes.ome.tif", FULL), ("x-only.ome.tif", X_ONLY)):
        path = out / filename
        write_slide(path, spec)
        check_slide(path, spec)


if __name__ == "__main__":
    main()
