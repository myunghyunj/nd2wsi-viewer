# nd2wsi-viewer 2.7.0 (SLACS edition)

Use the SLACS installers below to keep Stage Follow and the lab controls. This edition installs separately from the standard viewer and has separate manual updates.

## Faster rendering, smoother navigation, and leaner bundles

- Single-pass `np.bincount` histograms and Auto-contrast compute 8-bit and 16-bit channel distributions and background-to-`99.5 %` display windows ~`40×` faster with exact numerical parity.
- Tile encoding and display compositing use zero-copy SIMD `libjpeg-turbo` JPEG encoding, fast `imagecodecs` PNG encoding, bit-exact 8/16-bit RGB lookup tables, per-channel raw chunk caching (including directory `.ome.zarr` stores), batched SQLite chunk queries, zero-copy Blosc/LZ4 tile decoding, `TCP_NODELAY` local HTTP responses, and vectorized `float32` Astromap ROI mean calculations.
- Main-viewer LUT, channel, and Z/T plane switches capture a temporary stage backdrop canvas to eliminate blank tile flashes while redrawing, suppress background cursor pixel probes whenever Pixel Inspector (`I`) is hidden, expand Retina tile caches (`400` tiles, `16` tiles/frame), sync Compare viewports at `60 FPS` (`16 ms`), and remove unused experimental Metal items from the macOS **File** menu.
- macOS and Windows bundles exclude unused Tcl/Tk, test suites, bytecode caches, and unused scientific subpackages (`scipy.io`, `scipy.cluster`, `scipy.odr`, `scipy.datasets`, `dask.dataframe`, `dask.bag`, `dask.diagnostics`, `xsdata.cli`, `xsdata.codegen`), reducing download and disk size while hardening macOS DMG packaging with automatic `hdiutil` retries.
- Windows release checks upgrade a 2.6.20 SLACS installation and verify that an annotation file survives both the upgrade and removal.

Source pixel values, export formats and `.nd2svs` viewing caches remain bit-compatible.

## Downloads

| Platform | Download | Verification |
| --- | --- | --- |
| Apple silicon, macOS 14 or later | [nd2wsi-viewer-2.7.0_SLACS-module-macos-arm64.dmg](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.7.0_SLACS-module/nd2wsi-viewer-2.7.0_SLACS-module-macos-arm64.dmg) | [SHA-256](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.7.0_SLACS-module/nd2wsi-viewer-2.7.0_SLACS-module-macos-arm64.dmg.sha256) |
| Windows x64 Setup | [nd2wsi-viewer-2.7.0_SLACS-module-windows-x64-setup.exe](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.7.0_SLACS-module/nd2wsi-viewer-2.7.0_SLACS-module-windows-x64-setup.exe) | [SHA-256](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.7.0_SLACS-module/nd2wsi-viewer-2.7.0_SLACS-module-windows-x64-setup.exe.sha256) |
| Windows x64 portable | [nd2wsi-viewer-2.7.0_SLACS-module-windows-x64.zip](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.7.0_SLACS-module/nd2wsi-viewer-2.7.0_SLACS-module-windows-x64.zip) | [SHA-256](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.7.0_SLACS-module/nd2wsi-viewer-2.7.0_SLACS-module-windows-x64.zip.sha256) |
| macOS decoder sources | [sdpc-codec-sources-macos-arm64.zip](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.7.0_SLACS-module/sdpc-codec-sources-macos-arm64.zip) | [SHA-256](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.7.0_SLACS-module/sdpc-codec-sources-macos-arm64.zip.sha256) |
| Windows decoder sources | [sdpc-codec-sources-windows-x64.zip](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.7.0_SLACS-module/sdpc-codec-sources-windows-x64.zip) | [SHA-256](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.7.0_SLACS-module/sdpc-codec-sources-windows-x64.zip.sha256) |

The Mac app is ad-hoc signed. Use the DMG for a manual update. For Windows signing details, see [build information](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.7.0_SLACS-module/build-info.json).
