# nd2wsi-viewer 2.8.2

## Cross-level Enhance 2× pyramid alignment and native saved-view export

- **Eliminate cross-level tile oscillation during zoom reversals:** Set OpenSeadragon `smoothTileEdgesMinZoom: Infinity` to bypass `CanvasDrawer`'s offscreen `sketchCanvas` pass on mixed-level fallback frames (preventing transient subpixel jitter, Retina fallback resolution crushing, and `>100 %` clipping on `1×` displays), and fix two `refreshTiles({ force: true })` call sites so toggling **Enhance 2×** (`✦`) or updating LUTs cleanly evicts superseded tiles.
- **Exact floor-pyramid tile coordinates & `nd2wsi-enhance2x/2` box-mean overviews:** Divide tile bounds by exact `info.width / ds` rather than truncated `Math.floor(info.width / ds)` in `viewer-geometry-v1.js` so odd-width pyramids align across levels without lateral drift, and upgrade **Enhance 2×** caches to `nd2wsi-enhance2x/2` (deriving `L1` via exact `4 × 4` box-mean reduction of the deconvolved `2×` `L0` grid and `L2..Lk` via `2 × 2` cascade, backed by a `384 MB` decoded-chunk LRU and pooled read-only SQLite handles).
- **Native Save-panel JSON exports:** Route **Save view** (`.view.json`), **Export GeoJSON** (`.geojson`), and **Compare** landmark exports through HTTP attachment downloads (`/s/<sid>/api/json-export`) so macOS and Windows packaged builds present the native Save dialog reliably.
- Windows release checks upgrade a 2.8.1 installation and verify that an annotation file survives both the upgrade and removal.

Source pixel values, export formats and `.nd2svs` viewing caches remain bit-compatible; `2.8.1` `nd2wsi-enhance2x/1` caches automatically prompt for a one-time `nd2wsi-enhance2x/2` rebuild when **`✦`** is clicked.

## Downloads

| Platform | Download | Verification |
| --- | --- | --- |
| Apple silicon, macOS 14 or later | [nd2wsi-viewer-2.8.2-macos-arm64.dmg](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.8.2/nd2wsi-viewer-2.8.2-macos-arm64.dmg) | [SHA-256](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.8.2/nd2wsi-viewer-2.8.2-macos-arm64.dmg.sha256) |
| Windows x64 Setup | [nd2wsi-viewer-2.8.2-windows-x64-setup.exe](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.8.2/nd2wsi-viewer-2.8.2-windows-x64-setup.exe) | [SHA-256](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.8.2/nd2wsi-viewer-2.8.2-windows-x64-setup.exe.sha256) |
| Windows x64 portable | [nd2wsi-viewer-2.8.2-windows-x64.zip](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.8.2/nd2wsi-viewer-2.8.2-windows-x64.zip) | [SHA-256](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.8.2/nd2wsi-viewer-2.8.2-windows-x64.zip.sha256) |
| macOS decoder sources | [sdpc-codec-sources-macos-arm64.zip](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.8.2/sdpc-codec-sources-macos-arm64.zip) | [SHA-256](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.8.2/sdpc-codec-sources-macos-arm64.zip.sha256) |
| Windows decoder sources | [sdpc-codec-sources-windows-x64.zip](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.8.2/sdpc-codec-sources-windows-x64.zip) | [SHA-256](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.8.2/sdpc-codec-sources-windows-x64.zip.sha256) |

The Mac app is ad-hoc signed. Use **Check for Updates…** from an installed copy or download the DMG manually. For Windows signing details, see [build information](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.8.2/build-info.json).
