# nd2wsi-viewer 2.6.17 (SLACS edition)

Use the SLACS installers below to keep Stage Follow and the lab controls. This edition installs separately from the standard viewer. It also includes the initial shading correction prompt and 2D shading correction from versions 2.6.15 and 2.6.16.

## Windows Setup

Close the viewer and open the Setup EXE. Choose **Install** on a new computer, **Upgrade** for an older installation of this edition, or **Reinstall** for the same version. Setup finds the registered folder automatically. **Remove** opens a confirmation screen and keeps your slides, annotations and viewing caches.

Portable ZIP copies are independent. Extract the entire ZIP into a new folder.

## Export fixes

- An export that crosses the edge of a slide now contains only the overlapping pixels. Empty regions and regions entirely outside the slide show an error.
- OME-Zarr exports keep dotted sample names such as `case.01` and `case.02`.
- OME-TIFF and measurement CSV exports keep the source filename without its folder. Check filenames and annotation notes before sharing.
- Updated Pillow and pypdf.

## Downloads

| Platform | Download | Verification |
| --- | --- | --- |
| Apple silicon, macOS 14 or later | [nd2wsi-viewer-2.6.17_SLACS-module-macos-arm64.dmg](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.6.17_SLACS-module/nd2wsi-viewer-2.6.17_SLACS-module-macos-arm64.dmg) | [SHA-256](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.6.17_SLACS-module/nd2wsi-viewer-2.6.17_SLACS-module-macos-arm64.dmg.sha256) |
| Windows x64 Setup | [nd2wsi-viewer-2.6.17_SLACS-module-windows-x64-setup.exe](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.6.17_SLACS-module/nd2wsi-viewer-2.6.17_SLACS-module-windows-x64-setup.exe) | [SHA-256](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.6.17_SLACS-module/nd2wsi-viewer-2.6.17_SLACS-module-windows-x64-setup.exe.sha256) |
| Windows x64 portable | [nd2wsi-viewer-2.6.17_SLACS-module-windows-x64.zip](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.6.17_SLACS-module/nd2wsi-viewer-2.6.17_SLACS-module-windows-x64.zip) | [SHA-256](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.6.17_SLACS-module/nd2wsi-viewer-2.6.17_SLACS-module-windows-x64.zip.sha256) |
| macOS decoder sources | [sdpc-codec-sources-macos-arm64.zip](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.6.17_SLACS-module/sdpc-codec-sources-macos-arm64.zip) | [SHA-256](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.6.17_SLACS-module/sdpc-codec-sources-macos-arm64.zip.sha256) |
| Windows decoder sources | [sdpc-codec-sources-windows-x64.zip](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.6.17_SLACS-module/sdpc-codec-sources-windows-x64.zip) | [SHA-256](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.6.17_SLACS-module/sdpc-codec-sources-windows-x64.zip.sha256) |

The Mac app is ad-hoc signed. Use the DMG for a manual update. For Windows signing details, see [build information](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.6.17_SLACS-module/build-info.json).
