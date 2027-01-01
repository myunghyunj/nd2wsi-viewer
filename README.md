<p align="center">
  <img src="docs/icon.png" alt="" width="88">
</p>

<h1 align="center">nd2wsi-viewer</h1>

<p align="center">
  <strong>Browse whole slides and confocal stacks. Inspect channels. Export native regions.</strong><br>
  A local microscopy viewer for macOS and Windows.<br>
  <strong>Supported formats:</strong> ND2 · CZI · LIF · OME-TIFF / TIFF · SVS · <a href="docs/sdpc-support.md">SDPC</a> · ND2SVS · JPG · PNG
</p>

<p align="center">
  <a href="#download">Download</a> ·
  <a href="#features">Features</a> ·
  <a href="#performance-benchmarks">Benchmarks</a> ·
  <a href="docs/user-guide.md">User guide</a> ·
  <a href="https://github.com/myunghyunj/nd2wsi-viewer/releases">Release notes</a> ·
  <a href="docs/user-guide.md#numbered-regions-with-astromapper">Astromap</a>
</p>

## Recent updates

- **[Custom max zoom limit, full-chroma native tiles, and Enhance 2× toggle (2.8.0)](docs/release-notes-2.8.0.md).** Click the status-bar **Zoom** readout to set and save a maximum zoom ceiling (`100–800 %`, with `400 %` / `600 %` / `800 %` presets), serve finest-level JPEG tiles with full `4:4:4` chroma so red and blue channels stay crisp at high magnification, and add a display-only **Enhance 2×** diamond toggle (`✦`, off by default) in the bottom-right zoom controls while keeping raw pixel probes, Astromap measurements, and exports unchanged.
- **[Faster rendering, smoother navigation, and leaner bundles (2.7.0)](docs/release-notes-2.7.0.md).** Speed up 8/16-bit histograms and Auto-contrast ~40×, accelerate SIMD JPEG/PNG tile encoding and per-channel Zarr/SQLite chunk reads, eliminate blank flashes on LUT and plane changes with a stage backdrop, stop background pixel probes when Pixel Inspector is hidden, remove unused macOS Metal menu items, and trim packaged app size across macOS and Windows.
- **[Digital zoom parity on 2D slides (2.6.20)](docs/release-notes-2.6.20.md).** Allow 2D slides and stitched ND2 scans to zoom up to 4 screen pixels per image pixel across Retina macOS and Windows displays, lifting the Retina Mac zoom ceiling without excessive super-zoom while keeping 8× magnification for single-field plates.

<p align="center">
  <img src="docs/overview-sdpc.png" alt="Brightfield SVS slide with Slide Info in the light appearance" width="50%"><img src="docs/overview-nd2.png" alt="Fluorescence ND2 image with Channels &amp; LUTs in the dark appearance" width="50%">
</p>

## Download

| Platform | Download · 2.8.0 (SLACS-module) | Requirements |
| --- | --- | --- |
| macOS | [DMG](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.8.0_SLACS-module/nd2wsi-viewer-2.8.0_SLACS-module-macos-arm64.dmg) | Apple silicon · macOS 14 or later |
| Windows | [Installer](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.8.0_SLACS-module/nd2wsi-viewer-2.8.0_SLACS-module-windows-x64-setup.exe) · [Portable ZIP](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.8.0_SLACS-module/nd2wsi-viewer-2.8.0_SLACS-module-windows-x64.zip) | Windows 11 (x64, or ARM64 via x64 emulation) or 64-bit Windows 10 (`10240+`) · offline bundled WebView2 |

On macOS, drag `nd2wsi-viewer SLACS.app` into **Applications**; on first launch, choose **System Settings → Privacy & Security → Open Anyway** once (ad-hoc signed; automatic public-viewer update checks are disabled on `SLACS-module` builds). On Windows, close the viewer and open **Installer**. Choose **Install**, **Upgrade** or **Reinstall** as offered. Choose **Remove** to open the uninstall confirmation. For a portable copy, extract the entire **Portable ZIP** keeping `_internal` beside `nd2wsi-viewer.exe` (both bundle the offline Microsoft Edge WebView2 Runtime), and allow the SmartScreen unsigned-publisher prompt if shown (verify against the accompanying `.sha256` checksum). See the [installation guide](docs/user-guide.md#get-started).

Click the start screen, drop a slide into the window, use **+**, or pick from **Recent**. Tiled **SVS**, **SDPC**, pyramidal **OME-TIFF / TIFF**, **ND2SVS**, **JPG**, and **PNG** files open directly; stitched **ND2**, **CZI**, and **LIF** scans prepare a reusable `.nd2svs` viewing cache on first open.

Try the public CC0 examples:
[three-channel cells, 28 MB](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/testdata-v1/example_cell.nd2) ·
[two-channel tissue, 47 MB](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/testdata-v1/example_tissue.nd2).

## Features

### Channels & LUTs

![Channels & LUTs with separate FITC, CY3, DAPI and BF histograms](docs/channels-luts.png)

- Set each channel's visibility, intensity range, gamma, and colour (click a colour swatch for presets or **Reset to metadata**; **Option / Alt-click** a channel toggle to solo it).
- Drag the histogram controls (**Shift-drag** moves all channels together), enter exact values, or use **Auto** for contrast.
- **Copy / Paste** transfers minimum, maximum, gamma, custom colours, and channel visibility between matching channel names.
- Press **`I`** for a live cursor readout of raw source pixel values, or **`⌘I`** (`Ctrl+I`) for **Slide Info** (calibration provenance, dimensions, and embedded SVS/SDPC label and macro photos).
- Each file's last-used channel visibility, minimum, maximum, gamma and custom channel colours are restored automatically when you reopen it, including after restarting the app or applying Shading Correction.

**Auto-fit** fits the histogram axis to the signal; it does not change contrast.
These display controls leave source pixels unchanged.

### High-magnification zoom & Enhance 2×

- **Configurable max zoom ceiling (`100–800 %`).** Click the status-bar **Zoom** readout to set and persist your preferred zoom limit (`400 %`, `600 %`, or `800 %` presets, or any custom percentage from `100 %` to `800 %`), enforced consistently in device pixels across macOS Retina (`2×`) and `1×` Windows displays.
- **Full-chroma `4:4:4` native tiles.** Finest-level (`Level 0`) JPEG tiles encode with `4:4:4` chroma (`subsampling=0`) by default, eliminating the `2×2` red and blue chroma blur that standard `4:2:0` subsampling introduces on `CY3` and `DAPI` channels at `200–800 %` zoom without altering source data or overview speed.
- **Display-only Enhance 2× (`✦`).** Toggle the four-point diamond button (`✦`, **off by default**) at the bottom of the floating zoom controls (`+` / `−` / `⌾` / `✦`) for high-zoom visual inspection of widefield and Expansion Microscopy (ExM) scans. Active fluorescence channels apply sub-diffraction single-pixel shot-noise suppression (`σ = 0.60 px`), SNR-gated 16-bit linear-photon damped Richardson-Lucy optical PSF restoration (`σ ≈ 0.85 px`, 4 iterations), and `2×` bicubic super-sampling (`512 × 512 → 1024 × 1024`) across seamless `8 px` chunk-cached tile halos, while transmitted brightfield (`BF` / `DIC`) and RGB pathology slides use halo-free edge sharpening.
- **Zero disk inflation & strict quantitative isolation.** Enhancing only the active viewport tiles adds `0 GB` on disk and preserves native pixel coordinates (whereas offline `2×` / `4×` whole-slide upscaling inflates multi-GB `.nd2` scans `4×`–`16×` and shifts ROI coordinates). **Pixel Inspector (`I`)**, **Astromap** CSV measurements, and **Export** (**ND2**, **OME-TIFF**, **PNG / JPEG**) remain completely isolated from `Enhance 2×` and always read unmodified source pixels.

### Z-stacks, time series and plates

Scrub **Z planes** in micrometres, jump to the sharpest plane with **Autofocus (`F`)**, and play or swipe through **time series** across **ND2**, **CZI**, **LIF**, and multi-plane **OME-TIFF** stacks (including **LambdaScan** spectral series). Multi-well **ND2** plates and uniform 2D multi-series **LIF** files open in a site grid; heterogeneous multi-series **LIF** and multi-scene **CZI** containers provide a toolbar **Series** picker (`Series 1 / N`) to switch scenes directly (or convert an individual scene via `nd2wsi convert --position N`). [Navigation guide](docs/user-guide.md#time-series-of-a-plate).

### Annotations & Astromap

Add calibrated rulers (`M`), pins (`P`) and boxes (`B`) with notes, saved automatically beside the slide with 50-step undo/redo (**`⌘Z` / `⌘⇧Z`**, or **`Ctrl+Z` / `Ctrl+Y`**; press **`?`** for shortcuts). Export marks with **Export GeoJSON** (`⌘⇧E`), or use **Import…** (**Open…**) to add QuPath-compatible `.geojson` features in full-resolution pixel coordinates or load native `.annotations.json` files. Open **Astromap** (`⌘⇧A` / `Ctrl+Shift+A`) to manage numbered ROI boxes, step through regions with `←` / `→` at constant zoom, import AstroMapper `.txt` coordinates with skipped-row review and optional `1 px` recovery, and export **JPG + TXT** or landscape **PDF** ROI reports. [Annotation guide](docs/user-guide.md#measuring-and-marking) · [Astromap guide](docs/user-guide.md#numbered-regions-with-astromapper).

### Export

Select a region (or **Whole Slide** / **Full Field**) from the active 2D plane and export visible source channels as **OME-TIFF** (`.tif`, 8–32-bit integer and 32/64-bit floating-point samples, at any export scale) or native-scale **ND2** (`uint8` / `uint16` non-raster slides), or export the current colours and contrast as **PNG / JPEG**. Add a calibrated **Scale bar + JPEG** or an editable vector **Scale bar + SVG** on calibrated slides. Native-resolution data exports preserve source channel values (or decoded RGB for colour slides); reduced-scale exports resample them. [Export options](docs/user-guide.md#cutting-out-a-region).

### Link and compare

![Linked immunofluorescence, Masson's trichrome and H&E serial sections](docs/compare-serial-sections-linked.png)

Compare up to four images at the same physical scale (`⌘\`). Reflect opposite-side glass mounts with **Flip ↔**, **Flip ↕**, or **Transpose**, and match recognizable tissue features with **Align** to calibrate orientation and manually align serial sections. With **Link scale + frame**, hold **Shift** (or **Option / Alt**) while dragging, or press the arrow keys, to adjust one view; release to resume linked movement with the new offset. This supports visual comparison of serial sections; it does not establish cell-to-cell correspondence.
[Comparison controls](docs/user-guide.md#comparing-scans-and-serial-sections).

### Translucent viewer

![Floating fluorescence reference with opacity and navigation controls](docs/translucent-viewer.png)

Click the **cloud** in the top toolbar to float the current fluorescence slide or **JPG / PNG** image above other apps. Adjust its opacity, navigate Astromap or imported **JPG + TXT** ROIs, or lock the view while you work underneath it.

### Shading correction

![Three representative fluorescence whole-slide scans comparing Raw, BaSiC (Peng et al., Nat. Commun. 2017), and our 2D QHD shading correction](docs/shading-correction-current.png)

*Three representative stitched ND2 scans comparing **Raw**, **BaSiC**
([Peng et al., *Nature Communications* 8, 14836, 2017](https://doi.org/10.1038/ncomms14836);
`basicpy 2.0.0` on seam-aligned virtual tiles), and **Ours (2D QHD)** under
identical per-slide display LUTs (`DAPI` and `BF` unchanged). Across 11
whole-slide ND2 scans, 2D QHD outperforms BaSiC on 9/11 scans (mean
**+12.1 dB vs. +10.2 dB** 1D harmonic suppression; **76.0% vs. 64.5%** 2D tile
shading reduction).*

Reduce the 2D grid of shadows and drifted tile-seam bands left by uneven
illumination in single-frame stitched **ND2** scans, along both tile directions.
**FITC** and **CY3** are corrected; **BF** and **DAPI** stay untouched, and a
channel without a visible pattern is left as is. Undo it anytime with **Revoke**;
raw **ND2 / TIFF** exports and pixel readouts always keep the original values.
[How it works, full 11-scan benchmark, and limits](docs/shading-correction-validation.md).

## Performance benchmarks

Representative measurements across the local tile server, `.nd2svs` pyramid pipeline, and desktop viewer (`2.7.0`–`2.8.0`):

| Pipeline stage | Result | Implementation |
| --- | --- | --- |
| **8/16-bit LUT histograms & Auto-contrast** | **~40× faster** (`~180 ms → ~4.3 ms` on a `4 MPx` 4-channel `uint16` sample) | Single-pass `np.bincount` cumulative histograms with bit-exact `float64` parity |
| **Whole-slide `.nd2svs` viewing cache build** | **~23 s** (`~185 MB/s` on a `4.2 GB`, `20,351 × 27,842 px` / `567 MPx` 4-channel `uint16` stitched ND2 scan) | Coalesced sequential `os.readv` reads, zero-copy Blosc/LZ4 chunk codecs, batched SQLite commits, and live `Level 0` reads without duplicating raw source data |
| **Native tile compositing & `4:4:4` JPEG / PNG encode** | **3–5× faster** cold tiles; **`0 ms` disk I/O** on warm LUT drags or `Enhance 2×` toggles | Bounded per-channel raw chunk cache, precomputed 8/16-bit RGB lookup tables, batched SQLite `IN` queries, `TCP_NODELAY`, and zero-copy SIMD `libjpeg-turbo` (`4:4:4` on `Level 0`, `4:2:0` on overviews) / `imagecodecs` PNG |
| **Real-time `Enhance 2×` (`✦`) optical restoration** | **~6× faster** than `scipy.ndimage` spline super-sampling (`~215 ms` vs. `~1.35 s` per `512 → 1024 px` 4-channel tile; `~130 KB` `4:4:4` tile; **`0 GB` extra disk**) | Separable `float32` (`[0.18, 0.64, 0.18]`) damped Richardson-Lucy PSF restoration, chunk-aligned `8 px` halo stitching, and SIMD `BICUBIC` resampling on active viewport tiles only |
| **Viewport responsiveness & app bundle footprint** | **`0` blank flashes** on LUT/Z/T transitions; **`0` idle `/api/pixel` probes**; **`60 FPS`** linked Compare pan; **`-16 %` macOS DMG** (`128.8 MB → 108.2 MB`) | Persistent `#stage-backdrop` canvas snapshot, inspector-gated pixel probing, `400`-tile Retina cache (`16` tiles/frame), vectorized `float32` Astromap ROI statistics, and pruned transitive runtime dependencies |

## Your files stay local

No upload or account is required, and original images are not modified. Viewing caches and annotation sidecars live in an `nd2wsi` folder beside the image (**move that folder with the source image** to keep them together; a compact `.nd2svs` viewing cache still needs its source file for native level-0 pixels and editing, whereas `nd2wsi convert` pyramids are self-contained). Saved per-file LUTs, recent-file history, and UI preferences stay in local application data.

[Storage and portability](docs/user-guide.md#what-the-viewer-writes-on-your-disk) ·
[Plate, time and Z navigation](docs/user-guide.md#time-series-of-a-plate) ·
[Source installation and development](docs/development.md)

Built by Myunghyun Jeong for day-to-day microscopy work.
[Report an issue](https://github.com/myunghyunj/nd2wsi-viewer/issues) with the app
version, platform and file type.

## License

[MIT](LICENSE). The example acquisitions are CC0; see [their license](TESTDATA_LICENSE.md).
Bundled third-party software notices (including OpenSeadragon under BSD-3-Clause and the LGPL SDPC HEVC decoder accompanying binary releases) are listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
