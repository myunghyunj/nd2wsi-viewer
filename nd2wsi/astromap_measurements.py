"""Full-resolution measurements of the current AstroMapper rectangles."""
from __future__ import annotations

import csv
import math
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from typing import Any

import numpy as np

from .astromap_export import READ_EDGE, ExportBox


def _csv_text(value: str) -> str:
    # Notes, slide names and channel labels can originate outside the viewer.
    return "'" + value if value.lstrip().startswith(("=", "+", "-", "@")) else value


def _native_mean(array, channel, box):
    """Count finite samples and reduce in tiles, keeping integer sums exact."""
    dtype = np.dtype(array.dtype)

    def blocks():
        for y in range(box.y1, box.y2 + 1, READ_EDGE):
            for x in range(box.x1, box.x2 + 1, READ_EDGE):
                yield np.asarray(array[channel, y:min(y + READ_EDGE, box.y2 + 1),
                                       x:min(x + READ_EDGE, box.x2 + 1)])

    count = 0
    if dtype.kind in "bui":
        integer_sum = 0
        for block in blocks():
            # 512² samples of <=32 bits fit in int64, even unsigned.
            if dtype.itemsize <= 4:
                integer_sum += int(block.sum(dtype=np.int64))
            else:
                high = (block >> 32).sum(dtype=np.int64)
                low = (block & 0xffffffff).sum(dtype=np.int64)
                integer_sum += (int(high) << 32) + int(low)
            count += block.size
        return count, Decimal(integer_sum) / Decimal(count) if count else None

    if dtype == np.dtype(np.float32):
        # Each <=512x512 float32 block has <=262,144 samples; a float64 pairwise
        # NumPy sum per block cannot overflow and retains >29 extra mantissa bits
        # without boxing millions of scalars through a Python generator.
        block_sums: list[float] = []
        for block in blocks():
            mask = np.isfinite(block)
            n_fin = int(mask.sum())
            if n_fin:
                count += n_fin
                block_sums.append(float(np.where(mask, block, np.float32(0.0)).sum(dtype=np.float64)))
        total = math.fsum(block_sums)
        return count, float(total / count) if count else None

    def finite_values():
        nonlocal count
        for block in blocks():
            finite = block[np.isfinite(block)]
            count += finite.size
            yield from finite.flat

    try:
        # A single compensated sum across tile boundaries retains small signed
        # intensities next to bright positive and negative values.
        total = math.fsum(finite_values())
    except OverflowError:
        # The sum may exceed float64 even though its mean is representable.
        # Only these extreme inputs require a second pass with exact arithmetic.
        count = 0
        total = sum((Fraction.from_float(float(v)) for v in finite_values()), Fraction())
    return count, float(total / count) if count else None


@dataclass(frozen=True)
class MeasurementPlan:
    array: Any
    source: str
    source_identity: str | None
    generation: str
    selection: tuple
    labels: list[str]
    pixel_area: float | None
    size: tuple[int, int]
    boxes: tuple[ExportBox, ...]
    numbers: list[int]
    stem: str

    def write(self, directory: Path) -> Path:
        output = directory / f"{self.stem}_measurements.csv"
        with output.open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(("source", "source_identity", "generation", "t", "p", "z", "roi", "note", "x", "y",
                             "width_px", "height_px", "area_px", "area_um2", "channel_index",
                             "channel", "finite_pixels", "mean_native", "pixel_support"))
            for number, box in zip(self.numbers, self.boxes, strict=True):
                width, height = box.x2 - box.x1 + 1, box.y2 - box.y1 + 1
                area = width * height
                for channel, label in enumerate(self.labels):
                    count, mean = _native_mean(self.array, channel, box)
                    writer.writerow((_csv_text(self.source), self.source_identity, self.generation, *self.selection,
                                     number, _csv_text(box.note), box.x1, box.y1, width, height,
                                     area, area * self.pixel_area if self.pixel_area else None,
                                     channel, _csv_text(label), count, mean, "full_rectangle_including_fill"))
        return output


def calibrated_area(pixel_size):
    if pixel_size is None or len(pixel_size) != 2:
        return None
    if not all(isinstance(v, (int, float)) and math.isfinite(v) and v > 0 for v in pixel_size):
        return None
    return pixel_size[0] * pixel_size[1]
