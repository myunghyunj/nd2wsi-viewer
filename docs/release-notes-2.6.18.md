# nd2wsi-viewer 2.6.18 (SLACS edition)

Use the SLACS installers below to keep Stage Follow and the lab controls. This edition installs separately from the standard viewer and has separate manual updates.

## Saved channel setups and LUT clipboard

- Turning channels on or off (for example, hiding a brightfield `BF` channel on a multi-channel fluorescence scan) is now saved per file alongside each channel's intensity range, gamma, and custom colour, and restored before tiles load when you reopen the slide.
- Brand-new files open fresh with automatic contrast without locking in unedited defaults; your display setup is saved as soon as you customize a channel.
- Saved channel setups stay intact after applying or revoking 2D Shading Correction, and on macOS APFS drives when Finder or Spotlight updates file metadata without changing image data.
- **Copy LUT** and **Paste LUT** now transfer custom channel colours and channel on/off visibility together with minimum, maximum, and gamma across uniquely matched channel names, even when two scans store channels in a different order.

## Downloads

| Platform | Download | Verification |
| --- | --- | --- |
| Apple silicon, macOS 14 or later | [nd2wsi-viewer-2.6.18_SLACS-module-macos-arm64.dmg](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.6.18_SLACS-module/nd2wsi-viewer-2.6.18_SLACS-module-macos-arm64.dmg) | [SHA-256](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.6.18_SLACS-module/nd2wsi-viewer-2.6.18_SLACS-module-macos-arm64.dmg.sha256) |
| Windows x64 Setup | [nd2wsi-viewer-2.6.18_SLACS-module-windows-x64-setup.exe](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.6.18_SLACS-module/nd2wsi-viewer-2.6.18_SLACS-module-windows-x64-setup.exe) | [SHA-256](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.6.18_SLACS-module/nd2wsi-viewer-2.6.18_SLACS-module-windows-x64-setup.exe.sha256) |
| Windows x64 portable | [nd2wsi-viewer-2.6.18_SLACS-module-windows-x64.zip](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.6.18_SLACS-module/nd2wsi-viewer-2.6.18_SLACS-module-windows-x64.zip) | [SHA-256](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.6.18_SLACS-module/nd2wsi-viewer-2.6.18_SLACS-module-windows-x64.zip.sha256) |
| macOS decoder sources | [sdpc-codec-sources-macos-arm64.zip](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.6.18_SLACS-module/sdpc-codec-sources-macos-arm64.zip) | [SHA-256](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.6.18_SLACS-module/sdpc-codec-sources-macos-arm64.zip.sha256) |
| Windows decoder sources | [sdpc-codec-sources-windows-x64.zip](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.6.18_SLACS-module/sdpc-codec-sources-windows-x64.zip) | [SHA-256](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.6.18_SLACS-module/sdpc-codec-sources-windows-x64.zip.sha256) |

The Mac app is ad-hoc signed. Use the DMG for a manual update. For Windows signing details, see [build information](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.6.18_SLACS-module/build-info.json).
