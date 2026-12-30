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
  <a href="docs/user-guide.md">User guide</a> ·
  <a href="https://github.com/myunghyunj/nd2wsi-viewer/releases">Release notes</a> ·
  <a href="docs/user-guide.md#numbered-regions-with-astromapper">Astromap</a>
</p>

## Recent updates

- **[Digital zoom parity on 2D slides (2.6.20)](docs/release-notes-2.6.20.md).** Allow 2D slides and stitched ND2 scans to zoom up to 4 screen pixels per image pixel across Retina macOS and Windows displays, lifting the Retina Mac zoom ceiling without excessive super-zoom while keeping 8× magnification for single-field plates.
- **[Dependency and installer checks (2.6.19)](docs/release-notes-2.6.19.md).** This maintenance release updates Numcodecs to 0.16.6 and checks the macOS app identity and Windows upgrade path for each edition.
- **[Saved channel setups and LUT clipboard parity (2.6.18)](docs/release-notes-2.6.18.md).** Remember per-file channel on/off visibility alongside contrast, gamma, and custom colours across restarts and 2D Shading Correction, open brand-new files fresh without auto-saving unedited defaults, and copy/paste custom colours and visibility by channel name.
- **[Windows Setup and export fixes (2.6.17)](docs/release-notes-2.6.17.md).** Install, upgrade, reinstall or remove the viewer from one EXE. Crops stop at the slide boundary and OME-Zarr exports keep sample numbers.
- **2D quadrature phase-tracking Shading Correction (`2.6.16`).** Upgrade retrospective BF-free fluorescence Shading Correction (`FITC` / `CY3`) to a 2D quadrature harmonic + conservative dark-pedestal model (`BF_free_qhd_2d_affine/1`) with $C^2$ bicubic patch splines and `32`-pixel `sinc` deconvolution, removing 2D tile grids and stage-drifted seam bands across both X and Y axes while keeping `DAPI` / `BF` bit-identical and preserving read compatibility with existing `BF_free_consensus/1` `.nd2svs` caches. [2.6.16 release notes](docs/release-notes-2.6.16.md).
- **Initial pyramidal cache Shading Correction prompt (`2.6.15`).** Prompt Yes/No before initial pyramidal cache generation on uncached eligible ND2 scans (both on the start screen and when adding tabs, and individually per eligible file when opening multiple files at once), automatically falling back to a regular pyramid if no valid pattern is detected (`unchanged`), **No** is selected, or the prompt is dismissed. [2.6.15 release notes](docs/release-notes-2.6.15.md).
- **Reliable macOS SVG & file exports (`2.6.14`).** Keep large SVG, OME-TIFF, ND2, and Astromap downloads active while the macOS Save dialog stays open (preventing truncated SVG files and Adobe Illustrator `[STEX]` open errors), stage macOS downloads atomically so **Replace** overwrites existing exports cleanly, and pin `limnd2` `0.4.0` to its SHA-256-verified GitHub release wheel. [2.6.14 release notes](docs/release-notes-2.6.14.md).
- **Quantitative TIFF corrections and reproducible views (`2.6.13`).** Open the correct channel metadata and pixel calibration for each OME-TIFF specimen, export native Astromap ROI measurements, and share named fields of view or comparison landmarks. Concurrent annotation edits now produce a recovery draft. [2.6.13 release notes](docs/release-notes-2.6.13.md).
- **Faster direct-to-SQLite `.nd2svs` pyramid caching & sequential ND2 overview streaming (`2.6.12`):** write Zarr v2 metadata and Blosc-compressed tiles straight into a single staging `.nd2svs` SQLite container with bounded batching, coordinate accounting, and reopened `rowid`-ordered SHA-256 verification (cutting temporary staging disk usage by ~50%), and stream uncompressed interleaved ND2 planes sequentially during `overview=True` builds (**5.7×–6.9× faster** end-to-end overview caching and **~72–75% lower peak RSS** on 14–17 GiB four-channel exFAT scans on Apple silicon) with bit-identical pixels and full 2.6.10/2.6.11 cache compatibility. [2.6.12 release notes](docs/release-notes-2.6.12.md).
- **AstroMapper multi-step resize import, SLACS Stage Follow fixes, multi-channel OME-TIFF fixes & security/lifecycle hardening (`2.6.11`):** keep valid Stage Follow target inputs intact across duplicate stationary position reports, refresh locked translucent click-through regions automatically on panel resize, and release hidden-overlay claims promptly; accept 1-step and 2-step downscaled JPG/PNG AstroMapper reference images with dimension-bearing mismatch diagnostics, UTF-16 BOM ROI text support, PNG reference parity in the translucent viewer, 4,096-character ROI notes, integer-snapped dragged ROI boxes, and aligned 32 MiB ROI TXT export/import limits; fix standards-compliant multi-IFD OME-TIFF 2016-06 output for multi-channel exports, degraded-overview ND2 export guards, and pre-stream export error reporting; and harden Zarr v2 metadata/symlink validation, overwrite conversion safety and `.replaced-*` backup preservation, atomic shading-correction recovery, live-LUT reliability, and NFC/NFD locks with Windows long-path (`\\?\`) support. [2.6.11 release notes](docs/release-notes-2.6.11.md).
- **Live translucent LUT updates & cross-OS exFAT cache portability (`2.6.10`):** sync contrast, gamma, colour, and channel edits live into the translucent viewer during continuous drags with paint-complete redraw gating, preserved lock/ROI alignment, and shading-rebuild expiry notices; preserve `.nd2svs` caches and Korean/non-ASCII sidecars seamlessly between macOS and Windows on external exFAT drives with timestamp-skew tolerance and NFC/NFD Unicode normalization. [2.6.10 release notes](docs/release-notes-2.6.10.md).
- **Pre-1709 Windows 10 & LTSC workstation Setup support (`2.6.9`):** remove the Windows 10 build `16299` gate in per-user NSIS Setup so 64-bit Windows 10 (`10240+`, including Enterprise 2015/2016 LTSC microscope PCs) and Windows Server 2016+ install cleanly when `.NET Framework 4.6.2+` and WebView2 (`>= 109`) are present, with pre-1607 system-DPI overlay scaling, bundled MSVC CRT verification, and PowerShell `5.0` verifier compatibility. [2.6.9 release notes](docs/release-notes-2.6.9.md).
- **Manually drawn Astromap ROIs in the translucent overlay (`2.6.8`):** carry over all enabled Astromap regions (both manually drawn and imported) into the translucent tracing window with their numbering, notes, and active selection intact. [2.6.8 release notes](docs/release-notes-2.6.8.md).
- **Fluid translucent zoom, exact zoom popover, Windows hardening & codebase modularization (`2.6.7`):** replace coarse 20% translucent scroll jumps with continuous cursor-anchored zoom (**Shift** fine ~1%, **Alt/Option** ultra-fine ~0.2%) and a clickable magnification readout for exact numeric entry (`1.25x`, `125%`) and `±0.001`/`±0.01` stepping; allow OneDrive Cloud Files placeholders while blocking symlinks/junctions, keep offline SMB recent files non-blocking, isolate WebView2 `UserDataFolder` per session, and harden Windows installer/Defender retries; fix cross-frame channel-swatch serialization and background focus stealing; and modularize core reader, server, and frontend scripts. [2.6.7 release notes](docs/release-notes-2.6.7.md).
- **Windows installer fixes, cleaner Astromap ROI bubbles, large JPEG memory budget & security hardening (`2.6.6`):** keep the Windows Setup **Install** button active with 64-bit free-space checks, instant fresh-install path checks, bundled WebView2 offline support, and clean in-place upgrades; show Astromapper ROI number bubbles only on the active (yellow) region when clicked or stepped with Left/Right keys; fix overly conservative Windows RAM estimates so 200+ MPx RGB JPEGs open smoothly; and harden launchers, Zarr/format parsing, HTTP headers, and UI focus/z-order handling. [2.6.6 release notes](docs/release-notes-2.6.6.md).
- **OME-TIFF / TIFF, multi-series scenes, workflow polish, concurrency bounds & Windows installer (`2.6.5`):** open pyramidal `.ome.tif` / `.tif` / `.qptiff` slides directly and multi-plane stacks interactively, switch `.lif`, `.czi`, `.ome.tif`, and multipoint `.nd2` series from the toolbar, customize channel colours or `Option/Alt`-click to solo a channel, undo/redo annotation edits (`⌘Z` / `⌘⇧Z`), reopen recent slides from the start screen, export `2016-06` OME-XML `.tif` regions, bound multi-tab memory and reader pools on multi-GB scans, and install per-user on Windows with `-setup.exe`. [2.6.5 release notes](docs/release-notes-2.6.5.md).
- **Astromap TXT import recovery (`2.6.4`):** review skipped rows, import valid regions, and optionally restore zero-area legacy rectangles to one pixel without changing the source TXT. [2.6.4 release notes](docs/release-notes-2.6.4.md).
- **Path safety, nested LIF mosaics & 16-bit SVS (`2.6.3`):** fix `#` / `?` path truncation during cache creation and conversion, stitch hierarchical Leica `.lif` tile scans, preserve `uint16` precision across 16-bit RGB `.svs` viewing and TIFF export, scope CZI `--t` to the selected scene, and write single-file `.nd2svs` pyramids from `nd2wsi convert`. [2.6.3 release notes](docs/release-notes-2.6.3.md).
- **Interactive CZI & LIF Z-stacks (`2.6.1–2.6.2`):** scrub physical `µm` Z planes, run sharpness autofocus (`F`), play time series, browse LambdaScan and uniform multi-series `.lif` site grids, decode mixed-depth channels accurately, and isolate annotations per `(T, P, Z)` plane. [2.6.1](docs/release-notes-2.6.1.md) · [2.6.2](docs/release-notes-2.6.2.md).
- **Zeiss CZI & Leica LIF support (`2.6.0`):** open 2D scans, stitched mosaics, confocal Z-stacks, and LIGHTNING deconvolved `.czi` and `.lif` acquisitions with `.nd2svs` pyramid caching, physical calibration, fluorophore colours, and native-value ROI export. [2.6.0 release notes](docs/release-notes-2.6.0.md).

<p align="center">
  <img src="docs/overview-sdpc.png" alt="Brightfield SVS slide with Slide Info in the light appearance" width="50%"><img src="docs/overview-nd2.png" alt="Fluorescence ND2 image with Channels &amp; LUTs in the dark appearance" width="50%">
</p>

## Download

| Platform | Download · 2.6.20 (SLACS-module) | Requirements |
| --- | --- | --- |
| macOS | [DMG](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.6.20_SLACS-module/nd2wsi-viewer-2.6.20_SLACS-module-macos-arm64.dmg) | Apple silicon · macOS 14 or later |
| Windows | [Installer](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.6.20_SLACS-module/nd2wsi-viewer-2.6.20_SLACS-module-windows-x64-setup.exe) · [Portable ZIP](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.6.20_SLACS-module/nd2wsi-viewer-2.6.20_SLACS-module-windows-x64.zip) | Windows 11 (x64, or ARM64 via x64 emulation) or 64-bit Windows 10 (`10240+`) · offline bundled WebView2 |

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
