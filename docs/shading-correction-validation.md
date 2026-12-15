# Shading correction

Shading correction reduces repeating 2D grid-like shadows and tile seam bands
that can appear across stitched fluorescence microscopy scans. It learns the
recurring illumination pattern directly from the slide's fluorescence and adapts
both its local amplitude and seam phase across the image. It is intended for
retrospective images with this acquisition problem.

In development scans, the grid was associated with uneven illumination across
stitched camera fields. The algorithm estimates the image pattern; it does not
diagnose the optical cause of shading in a new scan.

## How it works

A single fixed or 1D-only correction misses orthogonal tile seams and cannot
track non-rigid stage drift across a large stitched scan. Starting in
**v2.6.16**, the viewer fits a **2D Quadrature Harmonic + Conservative Dark
Pedestal** model (`BF_free_qhd_2d_affine/1`) independently per slide:

1. **Compact 32 × 32 block means & conservative dark pedestal.** Actual means of
   `32 × 32` native-pixel bins summarize the fluorescence channels (short final
   edge bins are excluded from fitting). An empty-glass detector estimates an
   additive camera dark offset only when contiguous locally-flat background
   clusters fall within physical camera pedestal bounds; full-FOV tissue or
   elevated hydrogel floors safely keep `dark_offset = 0`.
2. **Independent X and Y period discovery.** Patch-Welch harmonic spectral
   analysis discovers repeating tile periods `(Px, Py)` independently along both
   axes, gated by stage-tilt coherence and left/right frequency-drift checks so
   unshaded scans abstain cleanly.
3. **2D quadrature phase-tracking demodulation & $C^2$ bicubic patch splines.**
   Waveform-locked quadrature (`cos` / `sin`) demodulation tracks spatially
   varying illumination amplitude and local seam phase drift across both axes,
   applies `32`-pixel box `sinc` deconvolution, captures non-separable 2D
   tile-corner cross modes, and evaluates smoothly at native Level-0 resolution
   via subcrop-invariant $C^2$ bicubic patch splines.
4. **Bounded affine restoration.** Gain `G(x, y)` is strictly bounded within
   `[0.5, 2.0]` and calibrated to preserve channel intensity sums:
   `corrected = raw / G` when `dark_offset == 0`, or
   `max(dark_offset + (raw - dark_offset) / G, 0)` on positive pixels when an
   empty-glass dark pedestal is supported.

This is a spatial correction. It does not equalise overall brightness across
slides or normalise a time series.

## Where it applies

- Supported stitched, single-frame uncompressed **ND2** scans (`uint8` or
  `uint16`) with the original source available and at least one **FITC** or
  **CY3** channel.
- FITC and CY3 are assessed independently. A channel without sufficient
  periodic evidence abstains and retains its original pixel values. If neither
  channel is supported, the regular viewing pyramid is kept.
- **BF and DAPI remain bit-identical.** BF pixels, BF masks, camera-geometry
  priors and models from other slides never enter fitting. DAPI may contribute
  period proposals, but its applied gain is identically `1.0`.
- Plate/time-series acquisitions, Z projections, RGB images and other file
  formats remain outside the current correction scope.
- Previously saved `.nd2svs` caches using legacy schemas
  (`BF_free_consensus/1`, `BF_free_consensus_rank1/1`,
  `BF_free_periodic_x1/1`) remain readable with their provenance checks without
  rebuilding.

## What the development checks show

### 11-scan generality benchmark: Raw vs. BaSiC vs. Ours (2D QHD)

Eleven unique anonymized single-frame stitched fluorescence **ND2** whole-slide
acquisitions (`uint16`, `~0.660 µm/px`; eight 4-channel `FITC`/`CY3`/`DAPI`/`BF`
scans and three 3-channel `FITC`/`DAPI`/`BF` scans) were benchmarked across
**Raw**, **BaSiC**
([Peng, T. et al., *Nature Communications* 8, 14836, 2017](https://doi.org/10.1038/ncomms14836)),
and **Ours (2D QHD)** (`nd2wsi/bffree_qhd.py`, `BF_free_qhd_2d_affine/1`).
**Scans 1–3** are rendered in the [README](../README.md#shading-correction)
comparison figure with anonymized provenance in
[shading-correction-current.json](shading-correction-current.json).

- **Fair Virtual-Tile BaSiC protocol (`basicpy 2.0.0`):** Because stitched
  whole-slide ND2 mosaics no longer retain separate un-stitched camera tiles,
  official `basicpy==2.0.0` was evaluated with `get_darkfield=False`
  (multiplicative flat-field estimation without false dark-offset subtraction on
  elevated hydrogel floors), using each slide's oracle highest-SNR tile pitch
  `(Px, Py)`, phase-locked seam alignment (cropping the mosaic to exact
  integer-tile boundaries), and dark fiducial/void masking so dark slide
  borders do not bias the flat-field template.
- **Symmetric metrics (`8 × 8` block means):**
  - *1D Harmonic Suppression (dB)*: reduction in periodic tile-frequency
    harmonic power along X and Y axes (`raw_snr >= 10`), averaged over eligible
    axes and channels per scan.
  - *2D Tile Shading Reduction (%)*: percentage reduction in 2D quadrant-folded
    mean-tile shading RMS after removing the separable macro tissue baseline.

| Scan | Native shape `(H × W)` | Target channels | Reference pitch `(Px, Py)` px | BaSiC 1D Supp. | **Ours 1D Supp.** | BaSiC 2D Red. | **Ours 2D Red.** |
| :--- | :---: | :--- | :---: | :---: | :---: | :---: | :---: |
| **Scan 1 (README row 1)** | `22,520 × 43,360` | FITC/CY3 | `(1798, 1702)` | +21.70 dB | **+23.28 dB** | 82.9% | **89.8%** |
| **Scan 2 (README row 2)** | `12,954 × 26,813` | FITC/CY3 | `(1774, 1838)` | +14.34 dB | **+16.15 dB** | 71.2% | **88.3%** |
| **Scan 3 (README row 3)** | `21,733 × 25,050` | FITC | `(1792, 1868)` | +9.12 dB | **+12.62 dB** | 60.6% | **79.3%** |
| **Scan 4** | `17,331 × 11,428` | FITC/CY3 | `(1612, 1708)` | +13.98 dB | **+15.29 dB** | 85.4% | **92.6%** |
| **Scan 5** | `25,009 × 23,611` | FITC | `(1772, 1792)` | +9.85 dB | **+12.01 dB** | 77.0% | **84.3%** |
| **Scan 6** | `16,592 × 28,289` | FITC/CY3 | `(1708, 1871)` | +6.06 dB | **+11.77 dB** | 43.9% | **82.8%** |
| **Scan 7** | `20,552 × 35,254` | FITC/CY3 | `(1844, 1858)` | +12.07 dB | +11.60 dB | 76.0% | 69.2% |
| **Scan 8** | `18,471 × 26,912` | FITC/CY3 | `(1791, 1876)` | +10.18 dB | +9.96 dB | 68.1% | **75.7%** |
| **Scan 9** | `16,183 × 23,159` | FITC/CY3 | `(1765, 1786)` | +7.58 dB | **+8.74 dB** | 50.3% | **64.6%** |
| **Scan 10** | `23,371 × 14,812` | FITC | `(1829, 1794)` | +4.58 dB | **+6.40 dB** | 53.0% | **71.4%** |
| **Scan 11** | `19,680 × 26,196` | FITC/CY3 (`CY3` abstained) | `(1723, 1805)` | +2.83 dB | **+5.06 dB** | 41.0% | 37.9% |
| **Mean (11 scans; 9/11 1D · 9/11 2D wins)** | — | — | — | +10.21 dB | **+12.08 dB** | 64.5% | **76.0%** |

- **Why 2D QHD outperforms a stationary flat-field on stitched mosaics:** Even
  when BaSiC is given the oracle tile pitch and seam alignment, a single static
  flat-field template cannot follow non-rigid stage drift, subtle tile-pitch
  shifts, or locally varying seam-band amplitudes across tens of thousands of
  pixels (visible as residual horizontal bands on Scan 2 and vertical stripes on
  Scan 3). 2D QHD tracks spatially varying quadrature phase and amplitude along
  both axes plus warped-phase 2D corner cross modes, requires no external tile
  pitch, keeps `DAPI` and `BF` bit-identical, and abstains conservatively on
  borderline channels (e.g., Scan 11 `CY3`).

### Whole-slide benchmark (`v2.6.15` 1D Consensus vs `v2.6.16` 2D QHD)

Three anonymized single-frame stitched 4-channel (`FITC`, `CY3`, `DAPI`, `BF`,
`uint16`, `~0.660 µm/px`) whole-slide ND2 acquisitions were benchmarked
head-to-head on Apple silicon by fitting each slide independently on actual
`32 × 32` block means and applying both models across **100% of native Level-0
pixels** (**3,978,192,064** `FITC`/`CY3` pixels plus **1,989,096,032** `DAPI`
and **1,989,096,032** `BF` pixels). Zero `DAPI` or `BF` pixels changed under
either method, all outputs were finite with gains in `[0.5, 2.0]`, and all
source files and existing caches remained untouched.

**Slide 1** (corresponding to Scan 1 above) exhibits severe 2D checkerboard
shading across both axes; **Slide 2** has mild X-only green background banding
with unshaded `CY3`; **Slide 3** has only faint (~1.7% RMS) background striping
and acts as a near-unshaded abstention check.

| Slide | Channel | Method | Fit (s) | Native Apply (s) | Accepted Periods `(Px, Py)` px | Gain `[min, max]` | 2D Harmonic Suppression (Total / X / Y) | Mean-Tile RMS (RAW → Post) | Tile p2p / Seam Red. | Grad Corr vs RAW | Signal Sum Ratio |
| :--- | :---: | :--- | :---: | :---: | :---: | :---: | :--- | :---: | :---: | :---: | :---: |
| **Slide 1** (`22520 × 43360`) | FITC | v2.6.15 (1D) | 3.60 | 11.82 | `(1797.8, —)` | `[0.8730, 1.1397]` | Tot `1.34 dB (26.6%)` / X `9.16 dB (87.9%)` / Y `-0.19 dB (-4.6%)` | `10.21% → 8.69%` | `5.5%` / `-2.0%` | 0.997830 | 1.000824 |
| **Slide 1** (`22520 × 43360`) | FITC | **v2.6.16 (2D QHD)** | **4.11** | 49.80 | **`(1800.3, 1701.4)`** | `[0.7522, 1.8773]` | **Tot `11.63 dB (93.1%)` / X `15.68 dB (97.3%)` / Y `17.44 dB (98.2%)`** | **`10.21% → 2.63%`** | **`55.3%` / `34.7%`** | 0.995384 | **0.999986** |
| **Slide 1** (`22520 × 43360`) | CY3 | v2.6.15 (1D) | 3.60 | 14.82 | `(—, 1710.2)` | `[0.8308, 1.2036]` | Tot `3.63 dB (56.6%)` / X `0.23 dB (5.1%)` / Y `10.56 dB (91.2%)` | `12.57% → 8.01%` | `31.3%` / `24.1%` | 0.995170 | 1.000925 |
| **Slide 1** (`22520 × 43360`) | CY3 | **v2.6.16 (2D QHD)** | **4.11** | 49.94 | **`(1803.3, 1704.8)`** | `[0.6780, 2.0000]` | **Tot `10.99 dB (92.0%)` / X `13.45 dB (95.5%)` / Y `16.69 dB (97.9%)`** | **`12.57% → 2.54%`** | **`67.9%` / `37.7%`** | 0.992543 | **0.999980** |
| **Slide 2** (`19680 × 26196`) | FITC | v2.6.15 (1D) | 1.36 | 6.38 | `(1733.8, —)` | `[0.9835, 1.0163]` | Tot `0.72 dB (15.2%)` / X `3.45 dB (54.8%)` / Y `0.00 dB (0.0%)` | `1.67% → 1.16%` | `14.0%` / `0.1%` | 0.999971 | 0.999942 |
| **Slide 2** (`19680 × 26196`) | FITC | **v2.6.16 (2D QHD)** | **0.57** | 8.48 | **`(1730.6, —)`** | `[0.9555, 1.0469]` | **Tot `1.01 dB (20.7%)` / X `5.93 dB (74.5%)` / Y `0.00 dB (0.1%)`** | **`1.67% → 0.86%`** | **`24.2%` / `0.2%`** | 0.999919 | **1.000000** |
| **Slide 2** (`19680 × 26196`) | CY3 | v2.6.15 / v2.6.16 | — | 0.27 / 0.13 | abstained | `[1.0000, 1.0000]` | `0.00 dB (0.0%)` | `2.84% → 2.84%` | `0.0%` / `0.0%` | 1.000000 | 1.000000 |
| **Slide 3** (`18471 × 26912`) | FITC | v2.6.15 (1D) | 2.05 | 6.08 | `(1778.2, —)` | `[0.9748, 1.0240]` | Tot `2.59 dB (45.0%)` / X `6.93 dB (79.7%)` / Y `-0.00 dB (-0.1%)` | `1.76% → 1.18%` | `16.5%` / `7.9%` | 0.999931 | 0.999929 |
| **Slide 3** (`18471 × 26912`) | FITC | **v2.6.16 (2D QHD)** | **0.23** | 0.13 | abstained | `[1.0000, 1.0000]` | `0.00 dB (0.0%)` | `1.76% → 1.76%` | `0.0%` / `0.0%` | 1.000000 | 1.000000 |
| **Slide 3** (`18471 × 26912`) | CY3 | v2.6.15 / v2.6.16 | — | 0.26 / 0.13 | abstained | `[1.0000, 1.0000]` | `0.00 dB (0.0%)` | `2.26% → 2.26%` | `0.0%` / `0.0%` | 1.000000 | 1.000000 |

- **Why 2D QHD matters:** On Slide 1, legacy 1D Consensus corrected only one
  axis per channel (`X` on FITC, leaving `Y` at `-0.19 dB`; `Y` on CY3, leaving
  `X` at `+0.23 dB`). `v2.6.16` suppressed both X and Y harmonic bands by
  **95.5%–98.2%** (`13.45–17.44 dB`), cutting total 2D periodic harmonic power
  by **93.1%** (`11.63 dB`) on FITC and **92.0%** (`10.99 dB`) on CY3 while
  preserving global intensity sums (`0.999980–1.000000`) and native gradient
  structure (`0.9925–0.9999` across corrected channels).
- **Conservative dark pedestal & abstention:** All three hydrogel scans kept
  `dark_offset = 0.0` (no false pedestal subtraction on elevated hydrogel
  floors), and `v2.6.16` abstained cleanly on unshaded or borderline channels
  (Slide 2 `CY3`, Slide 3 `FITC` and `CY3`).

### Prior 1D consensus development check (`v2.6.15` baseline, October 2026)

For historical reference, the earlier 1D consensus method
(`BF_free_consensus/1`) was previously evaluated across four anonymized
development acquisitions covering **6,631,195,254** `FITC`/`CY3` pixels and
**3,315,597,627** `DAPI` pixels (zero `DAPI` values changed, whole-image
corrected/RAW signal sum `0.999955`, gradient correlation `0.999564`, remaining
1D x-profile periodic power `0.5196` of RAW globally and `0.9233` locally, with
orthogonal Y-axis seams uncorrected).

## Source values, saved corrections and limits

The original ND2 is never rewritten. The fitted model and corrected viewing
pyramid are saved locally in the slide's `.nd2svs` cache. **Revoke** restores
uncorrected viewing, and native source-data exports (`ND2` / `OME-TIFF`) plus
live pixel readouts always retain original values. Rendered image exports
(`PNG` / `JPEG` / `SVG`) use the currently displayed correction and LUTs.

Engineering tests cover the frozen 2D QHD calculation, native $C^2$ bicubic
spline evaluation and bit-exact subcrop invariance, conservative dark-pedestal
gates, unshaded negative-control abstention, exact `BF`/`DAPI` identity,
save/reopen and backward compatibility with prior schemas, malformed models,
cancellation, cache replacement, **Revoke**, and original-value export.

There is no independent illumination ground truth in retrospective tissue
scans. A repeating specimen structure can resemble an illumination pattern, and
extreme edge vignetting beyond the `[0.5, 2.0]` physical gain bounds or local
non-periodic illumination variation can remain. Global signal sums and gradient
correlations do not establish preservation of every cell, quantitative assay
validity, or biological equivalence. Review local detail as well as the overview
before using corrected rendered images for interpretation.

The implementation is documented in the
[2D QHD model](../nd2wsi/bffree_qhd.py),
[channel policy & dispatch](../nd2wsi/bffree_model.py),
[schema serialization](../nd2wsi/bffree_serialization.py), and legacy read-compat
[1D consensus model](../nd2wsi/bffree_consensus.py).
