# nd2wsi-viewer 2.8.1

## Seamless Enhance 2× tile rendering and widefield haze clearing

- Fix an OpenSeadragon WebGL and Canvas `sourceBounds` scaling bug where `1024 × 1024` **Enhance 2×** (`✦`) tiles rendered only their top-left `512 × 512` quadrant across `512 px` tile boundaries (`Level 0`). Finest-level `sourceBounds` now scale `2×` whenever `enhance=2x` is active while keeping normalized slide coordinates unchanged.
- Upgrade display-only fluorescence **Enhance 2×** (`✦`) restoration with shift-invariant widefield defocus-haze clearing (`σ ≈ 5.3 px`) and Biggs-Andrews vector-accelerated Airy PSF Richardson-Lucy deconvolution (`σ = 1.20 px`) across `18 px` tile halos, noticeably improving sub-cellular chromatin, puncta, and filament separation without altering raw pixel probes, Astromap CSV measurements, or exports.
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
