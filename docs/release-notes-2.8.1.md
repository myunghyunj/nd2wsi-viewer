# nd2wsi-viewer 2.8.1

## Pre-baked whole-slide Enhance 2× cache and seamless 2× tile rendering

- **Pre-baked whole-slide `Enhance 2×` (`✦`) pyramid cache:** Clicking **`✦`** in the bottom-right zoom controls now confirms estimated time and disk usage, then pre-computes and saves a Blosc-LZ4 per-channel `2×` optical-clearing + Airy PSF deconvolved pyramid cache under `nd2wsi/enhance2x/` (`1024 × 1024` `Level 0` chunks plus matching haze-cleared `1×` overview levels `L1..Lk`). Once baked, panning, zooming, and **live LUT / gamma / channel visibility / custom colour** edits render at `~6–9 ms/tile` without re-baking, reopening the slide reuses the cache automatically, normal clicks toggle **Enhance 2×** On/Off in `0 ms`, and **Option / Alt-click** (or right-click) **`✦`** removes the cache anytime.
- **Zero coordinate transformation issues & seamless `2×` tile geometry:** Fix an OpenSeadragon WebGL and Canvas `sourceBounds` scaling bug in `2.8.0` where `1024 × 1024` **Enhance 2×** tiles drew only their top-left `512 × 512` quadrant across `512 px` tile seams. Because baked `2×` chunks map 1-to-1 onto the slide's native `(level, tx, ty)` tile grid, native dimensions, `pixel_size_um`, annotations, **Astromap** ROIs/CSVs, **Pixel Inspector (`I`)**, linked **Compare**, and **ND2 / OME-TIFF / PNG / JPEG** exports never shift by even a fraction of a pixel.
- Windows release checks upgrade a 2.8.0 installation and verify that an annotation file survives both the upgrade and removal.

Source pixel values, export formats and `.nd2svs` viewing caches remain bit-compatible.

## Downloads

| Platform | Download | Verification |
| --- | --- | --- |
| Apple silicon, macOS 14 or later | [nd2wsi-viewer-2.8.1-macos-arm64.dmg](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.8.1/nd2wsi-viewer-2.8.1-macos-arm64.dmg) | [SHA-256](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.8.1/nd2wsi-viewer-2.8.1-macos-arm64.dmg.sha256) |
| Windows x64 Setup | [nd2wsi-viewer-2.8.1-windows-x64-setup.exe](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.8.1/nd2wsi-viewer-2.8.1-windows-x64-setup.exe) | [SHA-256](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.8.1/nd2wsi-viewer-2.8.1-windows-x64-setup.exe.sha256) |
| Windows x64 portable | [nd2wsi-viewer-2.8.1-windows-x64.zip](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.8.1/nd2wsi-viewer-2.8.1-windows-x64.zip) | [SHA-256](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.8.1/nd2wsi-viewer-2.8.1-windows-x64.zip.sha256) |
| macOS decoder sources | [sdpc-codec-sources-macos-arm64.zip](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.8.1/sdpc-codec-sources-macos-arm64.zip) | [SHA-256](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.8.1/sdpc-codec-sources-macos-arm64.zip.sha256) |
| Windows decoder sources | [sdpc-codec-sources-windows-x64.zip](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.8.1/sdpc-codec-sources-windows-x64.zip) | [SHA-256](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.8.1/sdpc-codec-sources-windows-x64.zip.sha256) |

The Mac app is ad-hoc signed. Use **Check for Updates…** from an installed copy or download the DMG manually. For Windows signing details, see [build information](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.8.1/build-info.json).
