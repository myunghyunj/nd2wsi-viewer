# nd2wsi-viewer 2.8.0 (SLACS-module)

## Custom max zoom limit, full-chroma native tiles, and Enhance 2× toggle

- Click the status-bar **Zoom** readout to choose and persist a maximum zoom ceiling between `100 %` and `800 %` (with one-click `400 %`, `600 %`, and `800 %` presets plus custom numeric entry), enforced consistently in device pixels across macOS Retina and `1×` displays.
- Finest-level (`Level 0`) JPEG tiles now encode with full `4:4:4` chroma (`subsampling=0`) by default, eliminating `4:2:0` red/blue chroma subsampling blur on multi-channel fluorescence slides without changing source pixels or slowing overview navigation.
- Add a display-only **Enhance 2×** diamond toggle (`✦`, off by default) at the bottom of the floating zoom controls (`+` / `−` / `⌾` / `✦`): when enabled at native magnification, fluorescence channels apply sub-diffraction shot-noise suppression, damped linear-photon Richardson-Lucy optical PSF restoration, and `2×` super-sampling across seamless `8 px` tile halos (with brightfield-safe `2×` edge sharpening for RGB/transmitted slides).
- Raw source pixel readouts (**Pixel Inspector**), **Astromap** intensity CSV measurements, and **Export** regions (**ND2**, **TIFF**, **PNG**, **JPEG**, and scale-bar exports) remain completely isolated from the display-only **Enhance 2×** toggle.
- Windows release checks upgrade a 2.7.0 SLACS installation and verify that an annotation file survives both the upgrade and removal.

Source pixel values, export formats and `.nd2svs` viewing caches remain bit-compatible.

## Downloads

| Platform | Download | Verification |
| --- | --- | --- |
| Apple silicon, macOS 14 or later | [nd2wsi-viewer-2.8.0_SLACS-module-macos-arm64.dmg](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.8.0_SLACS-module/nd2wsi-viewer-2.8.0_SLACS-module-macos-arm64.dmg) | [SHA-256](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.8.0_SLACS-module/nd2wsi-viewer-2.8.0_SLACS-module-macos-arm64.dmg.sha256) |
| Windows x64 Setup | [nd2wsi-viewer-2.8.0_SLACS-module-windows-x64-setup.exe](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.8.0_SLACS-module/nd2wsi-viewer-2.8.0_SLACS-module-windows-x64-setup.exe) | [SHA-256](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.8.0_SLACS-module/nd2wsi-viewer-2.8.0_SLACS-module-windows-x64-setup.exe.sha256) |
| Windows x64 portable | [nd2wsi-viewer-2.8.0_SLACS-module-windows-x64.zip](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.8.0_SLACS-module/nd2wsi-viewer-2.8.0_SLACS-module-windows-x64.zip) | [SHA-256](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.8.0_SLACS-module/nd2wsi-viewer-2.8.0_SLACS-module-windows-x64.zip.sha256) |
| macOS decoder sources | [sdpc-codec-sources-macos-arm64.zip](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.8.0_SLACS-module/sdpc-codec-sources-macos-arm64.zip) | [SHA-256](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.8.0_SLACS-module/sdpc-codec-sources-macos-arm64.zip.sha256) |
| Windows decoder sources | [sdpc-codec-sources-windows-x64.zip](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.8.0_SLACS-module/sdpc-codec-sources-windows-x64.zip) | [SHA-256](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.8.0_SLACS-module/sdpc-codec-sources-windows-x64.zip.sha256) |

The Mac app is ad-hoc signed. Use the DMG for a manual update. For Windows signing details, see [build information](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.8.0_SLACS-module/build-info.json).
