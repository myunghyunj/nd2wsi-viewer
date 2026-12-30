# nd2wsi-viewer 2.6.20 (SLACS edition)

Use the SLACS installers below to keep Stage Follow and the lab controls. This edition installs separately from the standard viewer and has separate manual updates.

## Digital zoom on 2D slides and scans

- 2D slides and stitched ND2 scans now allow digital zoom up to `4` screen pixels per image pixel regardless of display pixel density (`800 %` device-pixel zoom on `2×` Retina macOS displays, `400 %` on `1×` Windows displays), resolving limited zoom on macOS (`.dmg`) displays without excessive super-zoom while keeping `8×` magnification for single-field plates.
- Scale bar labels, pyramid level indicators, and view handoffs remain calibrated across the expanded zoom range on both Retina and standard-density screens.
- Windows release checks upgrade a 2.6.19 SLACS installation and verify that an annotation file survives both the upgrade and removal.

Image processing, export formats and viewing caches are unchanged.

## Downloads

| Platform | Download | Verification |
| --- | --- | --- |
| Apple silicon, macOS 14 or later | [nd2wsi-viewer-2.6.20_SLACS-module-macos-arm64.dmg](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.6.20_SLACS-module/nd2wsi-viewer-2.6.20_SLACS-module-macos-arm64.dmg) | [SHA-256](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.6.20_SLACS-module/nd2wsi-viewer-2.6.20_SLACS-module-macos-arm64.dmg.sha256) |
| Windows x64 Setup | [nd2wsi-viewer-2.6.20_SLACS-module-windows-x64-setup.exe](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.6.20_SLACS-module/nd2wsi-viewer-2.6.20_SLACS-module-windows-x64-setup.exe) | [SHA-256](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.6.20_SLACS-module/nd2wsi-viewer-2.6.20_SLACS-module-windows-x64-setup.exe.sha256) |
| Windows x64 portable | [nd2wsi-viewer-2.6.20_SLACS-module-windows-x64.zip](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.6.20_SLACS-module/nd2wsi-viewer-2.6.20_SLACS-module-windows-x64.zip) | [SHA-256](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.6.20_SLACS-module/nd2wsi-viewer-2.6.20_SLACS-module-windows-x64.zip.sha256) |
| macOS decoder sources | [sdpc-codec-sources-macos-arm64.zip](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.6.20_SLACS-module/sdpc-codec-sources-macos-arm64.zip) | [SHA-256](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.6.20_SLACS-module/sdpc-codec-sources-macos-arm64.zip.sha256) |
| Windows decoder sources | [sdpc-codec-sources-windows-x64.zip](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.6.20_SLACS-module/sdpc-codec-sources-windows-x64.zip) | [SHA-256](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.6.20_SLACS-module/sdpc-codec-sources-windows-x64.zip.sha256) |

The Mac app is ad-hoc signed. Use the DMG for a manual update. For Windows signing details, see [build information](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.6.20_SLACS-module/build-info.json).
