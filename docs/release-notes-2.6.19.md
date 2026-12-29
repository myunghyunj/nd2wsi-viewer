# nd2wsi-viewer 2.6.19 (SLACS edition)

Use the SLACS installers below to keep Stage Follow and the lab controls. This edition installs separately from the standard viewer and has separate manual updates.

## Dependency and release checks

- The viewer now ships with Numcodecs 0.16.6, which addresses [GHSA-jqc8-qjfv-5m6r](https://github.com/advisories/GHSA-jqc8-qjfv-5m6r).
- macOS packaging verifies the app name, bundle identifier, version and update settings against the intended edition. The standard and SLACS apps keep separate identities.
- Windows release checks upgrade a 2.6.18 installation and verify that an annotation file survives both the upgrade and removal.

This maintenance release keeps the existing image processing, export formats and viewing caches.

## Downloads

| Platform | Download | Verification |
| --- | --- | --- |
| Apple silicon, macOS 14 or later | [nd2wsi-viewer-2.6.19_SLACS-module-macos-arm64.dmg](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.6.19_SLACS-module/nd2wsi-viewer-2.6.19_SLACS-module-macos-arm64.dmg) | [SHA-256](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.6.19_SLACS-module/nd2wsi-viewer-2.6.19_SLACS-module-macos-arm64.dmg.sha256) |
| Windows x64 Setup | [nd2wsi-viewer-2.6.19_SLACS-module-windows-x64-setup.exe](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.6.19_SLACS-module/nd2wsi-viewer-2.6.19_SLACS-module-windows-x64-setup.exe) | [SHA-256](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.6.19_SLACS-module/nd2wsi-viewer-2.6.19_SLACS-module-windows-x64-setup.exe.sha256) |
| Windows x64 portable | [nd2wsi-viewer-2.6.19_SLACS-module-windows-x64.zip](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.6.19_SLACS-module/nd2wsi-viewer-2.6.19_SLACS-module-windows-x64.zip) | [SHA-256](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.6.19_SLACS-module/nd2wsi-viewer-2.6.19_SLACS-module-windows-x64.zip.sha256) |
| macOS decoder sources | [sdpc-codec-sources-macos-arm64.zip](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.6.19_SLACS-module/sdpc-codec-sources-macos-arm64.zip) | [SHA-256](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.6.19_SLACS-module/sdpc-codec-sources-macos-arm64.zip.sha256) |
| Windows decoder sources | [sdpc-codec-sources-windows-x64.zip](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.6.19_SLACS-module/sdpc-codec-sources-windows-x64.zip) | [SHA-256](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.6.19_SLACS-module/sdpc-codec-sources-windows-x64.zip.sha256) |

The Mac app is ad-hoc signed. Use the DMG for a manual update. For Windows signing details, see [build information](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.6.19_SLACS-module/build-info.json).
