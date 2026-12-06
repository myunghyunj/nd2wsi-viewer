# nd2wsi-viewer 2.6.14

This patch release fixes truncated and failed file exports on macOS when keeping the Save dialog open or replacing an existing file, and hardens reproducible `limnd2` dependency resolution in CI and release builds.

- **Reliable macOS SVG and region exports.** Stream file downloads and rendered/native region exports with write-readiness polling instead of a fixed socket write timeout so pausing in the macOS Save dialog never truncates large **Scale bar + SVG**, **OME-TIFF**, **ND2**, or **Astromap** exports mid-stream (preventing `[STEX]` parse errors when opening exported SVGs in Adobe Illustrator). Stage macOS WebKit downloads into sibling temporary files with expected byte-length verification and atomic replacement so choosing **Replace** overwrites existing files reliably and interrupted downloads leave no partial files behind.
- **Reproducible `limnd2` wheel pinning.** Resolve the optional `limnd2` (`0.4.0`) ND2 writer directly from Laboratory Imaging's immutable GitHub release wheel with SHA-256 verification so clean CI runners and packaged builds remain unaffected by `pypi.laboratory-imaging.com` index outages.

### Downloads

| Platform | Artifact | Requirements |
| --- | --- | --- |
| macOS (Apple silicon) | [`nd2wsi-viewer-2.6.14-macos-arm64.dmg`](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.6.14/nd2wsi-viewer-2.6.14-macos-arm64.dmg) ([`.sha256`](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.6.14/nd2wsi-viewer-2.6.14-macos-arm64.dmg.sha256)) | Apple silicon, macOS 14 or later |
| Windows x64 (Setup) | [`nd2wsi-viewer-2.6.14-windows-x64-setup.exe`](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.6.14/nd2wsi-viewer-2.6.14-windows-x64-setup.exe) ([`.sha256`](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.6.14/nd2wsi-viewer-2.6.14-windows-x64-setup.exe.sha256)) | Windows 11 x64 / ARM64 (emulated) or 64-bit Windows 10 (`10240+`) · WebView2 |
| Windows x64 (Portable) | [`nd2wsi-viewer-2.6.14-windows-x64.zip`](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.6.14/nd2wsi-viewer-2.6.14-windows-x64.zip) ([`.sha256`](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.6.14/nd2wsi-viewer-2.6.14-windows-x64.zip.sha256)) | Extract full archive keeping `_internal` beside `nd2wsi-viewer.exe` · WebView2 |
| LGPL SDPC sources | [`sdpc-codec-sources-macos-arm64.zip`](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.6.14/sdpc-codec-sources-macos-arm64.zip) ([`.sha256`](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.6.14/sdpc-codec-sources-macos-arm64.zip.sha256)) · [`sdpc-codec-sources-windows-x64.zip`](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.6.14/sdpc-codec-sources-windows-x64.zip) ([`.sha256`](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.6.14/sdpc-codec-sources-windows-x64.zip.sha256)) | Corresponding LGPL decoder sources with `.sha256` checksums |

- macOS: Apple silicon, macOS 14 or later. The app is ad-hoc signed; Sparkle update metadata is signed. It is not Developer ID signed or notarized.
- Windows: x64 per-user NSIS Setup installer (`-setup.exe`, no administrator UAC prompt) and portable ZIP; also supports Windows 11 ARM64 through x64 emulation. For the portable ZIP, extract the whole archive and keep `_internal` beside the executable. WebView2 is required; the installer and executable are not Authenticode-signed.
- Corresponding LGPL SDPC decoder sources and checksums are included for both platforms.
