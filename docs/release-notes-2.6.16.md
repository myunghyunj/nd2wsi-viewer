# nd2wsi-viewer 2.6.16

This release upgrades retrospective BF-free fluorescence Shading Correction from a single-axis 1D profile to a full **2D Quadrature Harmonic + Dark Pedestal** model (`BF_free_qhd_2d_affine/1`), eliminating 2D tile illumination grids and stage-drift seam bands across stitched whole-slide scans while preserving full read compatibility with existing `.nd2svs` caches.

- **2D quadrature phase-tracking Shading Correction (`BF_free_qhd_2d_affine/1`).** Both the toolbar **Shading Correction** action and the initial pyramidal cache **Shading Correction** prompt now fit a non-separable 2D affine illumination model on `32×32` `FITC` / `CY3` block means. Independent X and Y patch-Welch harmonic discovery, 2D quadrature (`cos`/`sin`) local phase and amplitude tracking, `32`-pixel box `sinc` deconvolution, 2D tile-corner cross modes, and $C^2$ bicubic patch splines track non-rigid stage seam drift and spatial illumination variation across both axes without ringing or derivative kinks.
- **Conservative sCMOS dark-pedestal restoration & scientific invariants.** Empty-glass background detection estimates additive camera dark offset only when contiguous locally-flat background clusters fall within physical camera offset bounds, safely keeping `dark_offset = 0` on full-FOV tissue or elevated hydrogel baselines. `BF` pixels and camera geometry priors are never read, `DAPI` and `BF` remain exact identity, gains stay bounded within `[0.5, 2.0]`, unshaded acquisitions abstain cleanly, and quantitative `TIFF` / `ND2` ROI exports remain bit-identical to original native Level-0 pixels.
- **Seamless backward cache compatibility.** Existing `.nd2svs` caches saved with `BF_free_consensus/1`, `BF_free_consensus_rank1/1`, or `BF_free_periodic_x1/1` continue to open with their full cryptographic provenance checks without needing to be rebuilt.

### Downloads

| Platform | Artifact | Requirements |
| --- | --- | --- |
| macOS (Apple silicon) | [`nd2wsi-viewer-2.6.16-macos-arm64.dmg`](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.6.16/nd2wsi-viewer-2.6.16-macos-arm64.dmg) ([`.sha256`](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.6.16/nd2wsi-viewer-2.6.16-macos-arm64.dmg.sha256)) | Apple silicon, macOS 14 or later |
| LGPL SDPC sources (macOS) | [`sdpc-codec-sources-macos-arm64.zip`](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.6.16/sdpc-codec-sources-macos-arm64.zip) ([`.sha256`](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.6.16/sdpc-codec-sources-macos-arm64.zip.sha256)) | Corresponding LGPL decoder sources with `.sha256` checksums |

- macOS: Apple silicon, macOS 14 or later. The app is ad-hoc signed; Sparkle update metadata is signed. It is not Developer ID signed or notarized.
- Windows: Windows builds remain on `2.6.14`; see [2.6.14 release notes](release-notes-2.6.14.md) for the current Windows installer and portable ZIP downloads.
- Corresponding LGPL SDPC decoder sources and checksums accompany the macOS release.
